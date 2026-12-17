from __future__ import annotations

import logging
import math
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, TYPE_CHECKING

from oopz_sdk.adapters.onebot.v12.types import MessageRecord, MessageStore
from oopz_sdk.exceptions import OopzApiError
from oopz_sdk.models.event import HeartbeatEvent, MessageEvent, ServerIdEvent
from oopz_sdk.models.segment import Mention
from oopz_sdk.version import __version__

from .event import to_v11_event
from .message import from_v11_message
from .types import (
    ActionResponse,
    IdStore,
    JsonDict,
    failed,
    make_group_source,
    ok,
    parse_group_source,
    parse_message_source,
    parse_oopz_timestamp,
    parse_user_source,
    parse_bool,
    require_bool,
    require_int,
    require_str,
)
from ..utils import model_to_userinfo_extra, model_to_profile_extra, require_success

logger = logging.getLogger(__name__)

EventSink = Callable[[JsonDict], Awaitable[None] | None]

if TYPE_CHECKING:
    from oopz_sdk import OopzBot, models

ActionHandler = Callable[[Mapping[str, Any]], Awaitable[Any]]


class OneBotV11Adapter:
    """
    Oopz -> OneBot v11 适配器。

    v11 的 user_id、group_id、message_id 和 self_id 使用数字。
    IdStore 保存数字与 Oopz 标识的对应关系。
    """

    protocol = "onebot.v11"
    bad_request_code = 1400

    def __init__(
            self,
            oopz_bot: OopzBot,
            self_oopz_id: str,
            *,
            platform: str = "oopz",
            db_path: str | Path | None = None,
            enable_area_scoped_group_ban: bool = False,
            enable_set_group_leave_as_area_leave: bool = False,
            enable_set_group_kick_as_area_kick: bool = False,
    ) -> None:
        self.oopz_bot = oopz_bot
        self.platform = platform

        if db_path is None:
            db_path = Path.cwd() / ".oopz_sdk" / "onebot_v11.sqlite3"

        self.ids = IdStore(db_path, person_uid=oopz_bot.config.person_uid, self_id=str(self_oopz_id))
        self.self_oopz_id = self.ids.account
        self.self_id = self.ids.login_id
        self.store = MessageStore(db_path, version=11)

        self._event_sinks: list[EventSink] = []
        self._event_queue: deque[JsonDict] = deque(maxlen=1000)

        self.enable_area_scoped_group_ban = enable_area_scoped_group_ban
        self.enable_set_group_leave_as_area_leave = enable_set_group_leave_as_area_leave
        self.enable_set_group_kick_as_area_kick = enable_set_group_kick_as_area_kick
        self._actions: dict[str, ActionHandler] = self._build_actions()

    # ------------------------------------------------------------------
    # Action 注册表
    # ------------------------------------------------------------------

    def _build_actions(self) -> dict[str, ActionHandler]:
        actions: dict[str, ActionHandler] = {
            # meta / internal
            "get_supported_actions": self.get_supported_actions,
            ".get_supported_actions": self.get_supported_actions,
            "get_latest_events": self.get_latest_events,
            "get_status": self.get_status,
            "get_version_info": self.get_version_info,
            "get_version": self.get_version_info,
            "can_send_image": self.can_send_image,
            "can_send_record": self.can_send_record,

            # message
            "send_msg": self.send_msg,
            "send_private_msg": self.send_private_msg,
            "send_group_msg": self.send_group_msg,
            "delete_msg": self.delete_msg,
            "recall_message": self.delete_msg,
            "get_msg": self.get_msg,

            # user / friend
            "get_login_info": self.get_login_info,
            "get_stranger_info": self.get_stranger_info,
            "get_friend_list": self.get_friend_list,
            "set_friend_add_request": self.set_friend_add_request,

            # group compatibility
            "get_group_info": self.get_group_info,
            "get_group_list": self.get_group_list,
            "get_group_member_info": self.get_group_member_info,
            "set_group_name": self.set_group_name,
            "get_group_member_list": self.get_group_member_list,

            # maintenance
            "cleanup_message_mapping": self.cleanup_message_mapping,
        }

        if self.enable_area_scoped_group_ban:
            actions["set_group_ban"] = self.set_group_ban

        if self.enable_set_group_leave_as_area_leave:
            actions["set_group_leave"] = self.set_group_leave

        if self.enable_set_group_kick_as_area_kick:
            actions["set_group_kick"] = self.set_group_kick
        return actions

    async def emit_event(self, event: Any) -> JsonDict:
        if isinstance(event, (HeartbeatEvent, ServerIdEvent)):
            return {}

        payload = await to_v11_event(
            event, self_id=self.self_oopz_id, ids=self.ids, bot=self.oopz_bot, store=self.store,
        )
        if isinstance(event, MessageEvent):
            msg = event.message
            self.store.save(MessageRecord(
                ob_message_id=str(payload["message_id"]), oopz_message_id=msg.message_id,
                detail_type=payload["message_type"],
                area="" if event.is_private else msg.area, channel=msg.channel,
                target=payload["extra"].get("oopz_target_id", ""), user_id=msg.sender_id,
                created_at=payload["time"], raw=payload,
            ))
        self._event_queue.append(payload)
        logger.debug("emit onebot v11 event: %s", payload)

        for sink in list(self._event_sinks):
            try:
                result = sink(payload)
                if result is not None:
                    await result
            except Exception:
                logger.exception("failed to emit onebot v11 event")

        return payload

    def add_event_sink(self, sink: EventSink) -> None:
        self._event_sinks.append(sink)

    def remove_event_sink(self, sink: EventSink) -> None:
        try:
            self._event_sinks.remove(sink)
        except ValueError:
            pass

    async def call_action_payload(self, payload: Mapping[str, Any]) -> ActionResponse:
        action = payload.get("action")
        echo = payload.get("echo")
        if not isinstance(action, str) or not action:
            return failed(self.bad_request_code, "action must be a non-empty string", echo=echo)

        return await self.call_action(action, payload.get("params"), echo=echo)

    async def call_action(
            self,
            action: str,
            params: Mapping[str, Any] | None = None,
            *,
            echo: Any = None,
    ) -> ActionResponse:
        if self.oopz_bot.is_stopping() and action != "get_status":
            return failed(1500, "bot is stopping", echo=echo)
        if params is not None and not isinstance(params, Mapping):
            return failed(self.bad_request_code, "params must be an object", echo=echo)

        handler = self._actions.get(action)
        if handler is None:
            return failed(1404, f"unsupported action: {action}", echo=echo)

        try:
            data = await handler(params or {})
            return ok(data, echo=echo)
        except ValueError as exc:
            return failed(self.bad_request_code, str(exc), echo=echo)
        except NotImplementedError as exc:
            return failed(1404, str(exc), echo=echo)
        except OopzApiError as exc:
            return failed(1500, str(exc), echo=echo)
        except Exception as exc:
            logger.exception("onebot v11 action failed: %s", action)
            return failed(1500, str(exc), echo=echo)

    async def get_supported_actions(self, params: Mapping[str, Any]) -> list[str]:
        return list(self._actions)

    async def get_status(self, params: Mapping[str, Any]) -> JsonDict:
        online = self.oopz_bot.is_ready()
        return {"online": online, "good": online}

    async def get_version_info(self, params: Mapping[str, Any]) -> JsonDict:
        return {
            "app_name": "oopz_sdk",
            "app_version": __version__,
            "protocol_version": "v11",
        }

    async def can_send_image(self, params: Mapping[str, Any]) -> JsonDict:
        return {"yes": True}

    async def can_send_record(self, params: Mapping[str, Any]) -> JsonDict:
        return {"yes": False}

    async def get_latest_events(self, params: Mapping[str, Any]) -> list[JsonDict]:
        limit = int(params.get("limit") or 0)
        events = list(self._event_queue)
        return events[-limit:] if limit > 0 else events

    async def cleanup_message_mapping(self, params: Mapping[str, Any]) -> JsonDict:
        return {"deleted": self.store.cleanup(params.get("older_than_seconds"))}

    async def get_login_info(self, params: Mapping[str, Any] | None = None) -> JsonDict:
        profile: models.Profile = await self.oopz_bot.person.get_self_detail()
        return {
            "user_id": self.self_id,
            "nickname": profile.name,
            "extra": model_to_profile_extra(profile)
        }

    async def send_msg(self, params: Mapping[str, Any]) -> JsonDict:
        message_type = str(params.get("message_type") or "")
        if not message_type:
            group = params.get("group_id") is not None
            private = params.get("user_id") is not None
            if group == private:
                raise ValueError("send_msg requires either group_id or user_id when message_type is omitted")
            message_type = "group" if group else "private"
        if message_type == "private":
            return await self.send_private_msg(params)
        if message_type == "group":
            return await self.send_group_msg(params)
        raise ValueError("message_type must be private or group")

    async def send_private_msg(self, params: Mapping[str, Any]) -> JsonDict:
        user_id = require_int(params, "user_id")
        message = params.get("message")

        parts = self._send_parts(message, params.get("auto_escape"))
        target = self._resolve_user_id(user_id)
        messages = self.oopz_bot.messages
        session = await messages.open_private_session(target)
        result = await messages.send_private_message(*parts, target=target, channel=session.session_id)
        message_id = self._save_sent_message(result, message, channel=session.session_id, target=target)
        return {"message_id": message_id}

    async def send_group_msg(self, params: Mapping[str, Any]) -> JsonDict:
        group_id = require_int(params, "group_id")

        group = self.ids.try_resolve_id(group_id)
        if group is not None:
            area, channel = parse_group_source(group.source)
        else:
            area, channel = self._message_location(params)

        if not area or not channel:
            raise ValueError("unknown group_id; provide oopz_area_id and oopz_channel_id")

        message = params.get("message")

        parts = self._send_parts(message, params.get("auto_escape"))
        result = await self.oopz_bot.messages.send_message(*parts, area=area, channel=channel)

        message_id = self._save_sent_message(result, message, area=area, channel=channel)
        return {"message_id": message_id}

    async def delete_msg(self, params: Mapping[str, Any]) -> None:
        message_id = require_int(params, "message_id")
        record = self.store.get(str(message_id))
        target = ""
        if record is not None:
            oopz_message_id = record.oopz_message_id
            area, channel, target = record.area, record.channel, record.target
            private = record.detail_type == "private"
        elif (id_record := self.ids.try_resolve_id(message_id)) is not None:
            # 私信的数字 ID 关联机器人标识和会话，收件人由调用方补充。
            area, channel, account, oopz_message_id = parse_message_source(id_record.source)
            private = bool(account)
        else:
            oopz_message_id = str(message_id)
            area, channel = self._message_location(params)
            private = not area and bool(channel or params.get("target") or params.get("user_id"))

        if private:
            if not target:
                if params.get("target"):
                    target = require_str(params, "target")
                else:
                    target = self._resolve_user_id(require_int(params, "user_id"))
            result = await self.oopz_bot.messages.recall_private_message(
                message_id=oopz_message_id, channel=channel, target=target, area=area or None,
            )
        else:
            if not area or not channel:
                raise ValueError("message mapping not found; provide oopz_area_id and oopz_channel_id")
            result = await self.oopz_bot.messages.recall_message(
                message_id=oopz_message_id, area=area, channel=channel, target=target,
            )

        require_success(result, "recall failed")

    async def get_msg(self, params: Mapping[str, Any]) -> JsonDict:
        message_id = require_int(params, "message_id")
        record = self.store.get(str(message_id))

        if record is None:
            raise ValueError(f"message mapping not found: {message_id}")

        raw = record.raw or {}

        message_type = "private" if record.detail_type == "private" else "group"
        data: JsonDict = {
            "time": int(raw.get("time") or record.created_at),
            "message_type": message_type,
            "message_id": message_id,
            "real_id": message_id,
            "sender": raw.get("sender") or {"user_id": self.self_id, "nickname": ""},
            "message": raw.get("message") or [],
        }

        if message_type == "group":
            if "group_id" in raw:
                data["group_id"] = raw["group_id"]
            elif record.area and record.channel:
                source = make_group_source(area=record.area, channel=record.channel)
                data["group_id"] = self.ids.create_id(source).number

        return data

    async def get_stranger_info(self, params: Mapping[str, Any]) -> JsonDict:
        user_id = require_int(params, "user_id")
        uid = self._resolve_user_id(user_id)
        info: models.Profile = await self.oopz_bot.person.get_person_detail_full(uid)
        return {
            "user_id": self.self_id if uid == self.ids.person_uid else user_id,
            "nickname": info.name,
            "sex": "unknown",
            "age": 0,
            "extra": model_to_profile_extra(info)
        }

    async def get_friend_list(self, params: Mapping[str, Any] | None = None) -> list[JsonDict]:
        friends = await self.oopz_bot.person.get_friendship()
        return [
            {
                "user_id": self.ids.user_id(friend.uid),
                "nickname": friend.name,
                "remark": "",
                "extra": {"oopz_user_id": friend.uid},
            }
            for friend in friends
        ]

    async def get_group_info(self, params: Mapping[str, Any]) -> JsonDict:
        group_id = require_int(params, "group_id")
        area, channel = self._resolve_group_id(group_id)
        setting = await self.oopz_bot.channels.get_channel_setting_info(channel=channel)
        return {
            "group_id": group_id,
            "group_name": setting.name or channel,
            "member_count": 0,
            "max_member_count": 0,
            "extra": {
                "oopz_area_id": area,
                "oopz_channel_id": channel,
            }
        }

    async def get_group_list(self, params: Mapping[str, Any] | None = None) -> list[JsonDict]:
        areas = await self.oopz_bot.areas.get_joined_areas()
        result: list[JsonDict] = []

        for area in areas:
            area_id = area.area_id
            groups = await self.oopz_bot.areas.get_area_channels(area_id)
            for group in groups:
                for channel in group.channels:
                    channel_id = channel.channel_id
                    if not channel_id:
                        continue

                    group_id = self.ids.create_id(make_group_source(area=area_id, channel=channel_id)).number
                    result.append(
                        {
                            "group_id": group_id,
                            "group_name": channel.name or channel_id,
                            "member_count": 0,
                            "max_member_count": 0,
                            "extra": {
                                "oopz_area_id": area_id,
                                "oopz_channel_id": channel_id,
                            }
                        }
                    )

        return result

    async def get_group_member_info(self, params: Mapping[str, Any]) -> JsonDict:
        group_id = require_int(params, "group_id")
        area, channel = self._resolve_group_id(group_id)
        uid = self._resolve_user_id(require_int(params, "user_id"))
        info = await self.oopz_bot.person.get_person_info(uid)
        nicknames = await self.oopz_bot.areas.get_user_area_nicknames(area, uid)
        detail = await self.oopz_bot.areas.get_area_user_detail(area, uid)
        owner_roles = await self._owner_roles(area)
        member = self._group_member(
            info, group_id, area, channel, nicknames.get(uid, ""),
            is_owner=any(role.role_id in owner_roles for role in detail.roles),
        )
        member["shut_up_timestamp"] = int(detail.disable_text_to or 0) // 1000
        return member

    async def get_group_member_list(self, params: Mapping[str, Any]) -> list[JsonDict]:
        group_id = require_int(params, "group_id")
        area, channel = self._resolve_group_id(group_id)
        members = await self.oopz_bot.areas.get_all_area_members(area)
        roles = {member.uid: member.role for member in members if member.uid}
        if not roles:
            return []

        uids = list(roles)
        owner_roles = await self._owner_roles(area)
        nicknames = await self.oopz_bot.areas.get_user_area_nicknames(area, uids)
        users = await self.oopz_bot.person.get_person_infos_batch(uids)
        return [
            self._group_member(
                info, group_id, area, channel, nicknames.get(info.uid, ""),
                is_owner=roles[info.uid] in owner_roles,
            )
            for info in users
        ]

    async def _owner_roles(self, area: str) -> set[int]:
        info = await self.oopz_bot.areas.get_area_info(area)
        return {role.role_id for role in info.role_list if role.name == "域主"}

    def _group_member(
        self, info: models.UserInfo, group_id: int, area: str, channel: str, card: str, *, is_owner: bool,
    ) -> JsonDict:
        return {
            "group_id": group_id,
            "user_id": self.ids.user_id(info.uid),
            "nickname": info.name,
            "card": card,
            "sex": "unknown",
            "age": 0,
            "area": "",
            "join_time": 0,
            "last_sent_time": 0,
            "level": str(info.memberLevel),
            "role": "owner" if is_owner else "member",
            "unfriendly": False,
            "title": "",
            "title_expire_time": 0,
            "card_changeable": False,
            "extra": {
                **model_to_userinfo_extra(info),
                "oopz_area_id": area,
                "oopz_channel_id": channel,
                "oopz_user_id": info.uid,
            },
        }

    async def set_group_kick(self, params: Mapping[str, Any]) -> JsonDict:
        group_id = require_int(params, "group_id")
        user_id = require_int(params, "user_id")
        reject_add_request = "reject_add_request" in params and require_bool(params, "reject_add_request")

        area, _ = self._resolve_group_id(group_id)
        uid = self._resolve_user_id(user_id)

        if reject_add_request:
            result = await self.oopz_bot.moderation.block_user_in_area(area, uid)
        else:
            result = await self.oopz_bot.moderation.remove_from_area(area, uid)
        require_success(result, "set_group_kick failed")
        return {}

    async def set_group_ban(self, params: Mapping[str, Any]) -> JsonDict:
        group_id = require_int(params, "group_id")
        user_id = require_int(params, "user_id")
        # OneBot 按秒计时，Oopz 按分钟选择禁言档位。
        duration_seconds = require_int(params, "duration") if "duration" in params else 30 * 60
        if duration_seconds < 0:
            raise ValueError("duration must be non-negative")

        area, _ = self._resolve_group_id(group_id)
        uid = self._resolve_user_id(user_id)

        if duration_seconds > 0:
            result = await self.oopz_bot.moderation.mute_user(area, uid, math.ceil(duration_seconds / 60))
        else:
            result = await self.oopz_bot.moderation.unmute_user(area, uid)
        require_success(result, "set_group_ban failed")
        return {}

    async def set_group_name(self, params: Mapping[str, Any]) -> JsonDict:
        group_id = require_int(params, "group_id")
        group_name = params.get("group_name")
        if not isinstance(group_name, str):
            raise ValueError("group_name must be a string")
        group_name = group_name.strip()

        if group_name == "":
            return {}

        area, channel = self._resolve_group_id(group_id)

        result = await self.oopz_bot.channels.update_channel(area, channel, name=group_name)
        require_success(result, "set_group_name failed")
        return {}

    async def set_group_leave(self, params: Mapping[str, Any]) -> JsonDict:
        group_id = require_int(params, "group_id")
        area, _ = self._resolve_group_id(group_id)
        result = await self.oopz_bot.areas.leave_area(area)
        require_success(result, "set_group_leave failed")
        return {}

    async def set_friend_add_request(self, params: Mapping[str, Any]) -> JsonDict:
        approve = require_bool(params, "approve") if "approve" in params else True
        remark = str(params.get("remark") or "")
        flag = require_str(params, "flag")

        prefix = "oopz_friend_request:"
        if not flag.startswith(prefix):
            raise ValueError("invalid friend request flag")

        rest = flag[len(prefix):]
        parts = rest.split(":", 1)

        if len(parts) != 2:
            raise ValueError("invalid friend request flag")

        request_id_text, uid = parts
        uid = uid.strip()

        if not uid:
            raise ValueError("invalid friend request flag: missing uid")

        try:
            friend_request_id = int(request_id_text)
        except ValueError as exc:
            raise ValueError("invalid friend request flag: invalid request id") from exc

        result = await self.oopz_bot.person.post_friendship_response(uid, friend_request_id, approve)
        require_success(result, "friend request failed")
        if approve and remark:
            result = await self.oopz_bot.person.set_user_remark_name(uid, remark)
            require_success(result, "set friend remark failed")
        return {}

    def _resolve_user_id(self, user_id: int | str) -> str:
        if str(user_id) == str(self.self_id):
            uid = self.ids.person_uid
        else:
            record = self.ids.try_resolve_id(user_id)
            uid = parse_user_source(record.source) if record else ""
        if not uid:
            raise ValueError(f"unknown user_id: {user_id}")
        return uid

    def _resolve_group_id(self, group_id: int | str) -> tuple[str, str]:
        record = self.ids.try_resolve_id(group_id)
        if record is None:
            raise ValueError(f"unknown group_id: {group_id}")
        return parse_group_source(record.source)

    @staticmethod
    def _message_location(params: Mapping[str, Any]) -> tuple[str, str]:
        """发送和撤回共用同一套域、频道参数别名。"""
        area_key = next((k for k in ("oopz_area_id", "area", "guild_id") if params.get(k)), None)
        channel_key = next((k for k in ("oopz_channel_id", "channel_id") if params.get(k)), None)
        return (
            require_str(params, area_key) if area_key else "",
            require_str(params, channel_key) if channel_key else "",
        )

    def _send_parts(self, message: Any, auto_escape: Any) -> list[Any]:
        if isinstance(message, str) and parse_bool(auto_escape):
            parts = [message]
        else:
            parts = from_v11_message(message).parts
        if not any(parts):
            raise ValueError("message cannot be empty")
        # 消息服务会从 Mention 和 MentionAll 自动生成提醒列表。
        return [
            Mention(self._resolve_user_id(part.person)) if isinstance(part, Mention) else part
            for part in parts
        ]

    def _save_sent_message(
        self, result: models.MessageSendResult, message: Any, *, channel: str, area: str = "", target: str = "",
    ) -> int:
        message_id = self.ids.message_id(
            area=area, channel=channel, message_id=result.message_id, private=bool(target),
        )
        self.store.save(
            MessageRecord(
                ob_message_id=str(message_id),
                oopz_message_id=result.message_id,
                detail_type="private" if target else "group",
                area=area,
                channel=channel,
                target=target,
                user_id=self.ids.person_uid,
                created_at=parse_oopz_timestamp(result.timestamp),
                raw={"message": message},
            ),
            from_send=True,
        )
        return message_id
