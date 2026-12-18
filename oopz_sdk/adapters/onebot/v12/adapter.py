from __future__ import annotations

import base64
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Mapping
from uuid import uuid4

from PIL import UnidentifiedImageError

from oopz_sdk.exceptions import OopzApiError
from oopz_sdk.models.event import HeartbeatEvent, ServerIdEvent
from oopz_sdk.models.segment import Image
from oopz_sdk.version import __version__
from ..events import EventPublisher
from ..utils import (
    InvalidSegment, model_to_userinfo_extra, model_to_profile_extra, private_channel, require_image_url, require_success,
)
from .event import to_onebot_event
from .message import from_onebot_message
from .types import (
    ActionResponse,
    JsonDict,
    MessageRecord,
    MessageStore,
    OneBotSelf,
    failed,
    make_ob_message_id,
    ok,
    parse_oopz_timestamp,
    require_str,
)

logger = logging.getLogger(__name__)

BAD_REQUEST = 10001
UNSUPPORTED_ACTION = 10002
BAD_PARAM = 10003
BAD_SEGMENT_DATA = 10006
INTERNAL_HANDLER_ERROR = 20002

ActionHandler = Callable[[Mapping[str, Any]], Awaitable[Any]]

if TYPE_CHECKING:
    from oopz_sdk import OopzBot, models


def _require_text(params: Mapping[str, Any], key: str) -> str:
    value = params.get(key)
    if not isinstance(value, str) or not (trimmed := value.strip()):
        raise ValueError(f"{key} must be a non-empty string")
    return trimmed


class OneBotV12Adapter(EventPublisher):
    """
    Oopz -> OneBot v12 适配器。
    """

    protocol = "onebot.v12"
    bad_request_code = BAD_REQUEST

    def __init__(
        self,
        oopz_bot: OopzBot,
        self_id: str,
        *,
        platform: str = "oopz",
        db_path: str | Path | None = None,
    ) -> None:
        super().__init__(oopz_bot)
        self.platform = platform
        self.person_uid = oopz_bot.config.person_uid
        self.self_id = self_id or self.person_uid
        self.self_info: OneBotSelf = {"platform": platform, "user_id": self.self_id}
        self._self_alias = {self.self_id: self.person_uid}

        self.store = MessageStore(db_path, version=12)

        self._actions: dict[str, ActionHandler] = self._build_actions()
        oopz_bot.on_ready(self._send_status_update)
        oopz_bot.on("offline")(self._send_status_update)

    # ------------------------------------------------------------------
    # Action 注册表
    # ------------------------------------------------------------------

    def _build_actions(self) -> dict[str, ActionHandler]:
        return {
            "get_supported_actions": self.get_supported_actions,
            "get_latest_events": self.get_latest_events,

            "get_status": self.get_status,
            "get_version": self.get_version,

            "send_message": self.send_message,
            "upload_file": self.upload_file,

            "delete_message": self.delete_message,
            "recall_message": self.delete_message,
            "delete_msg": self.delete_message,

            "get_self_info": self.get_self_info,
            "get_user_info": self.get_user_info,
            "get_friend_list": self.get_friend_list,

            "get_guild_info": self.get_guild_info,
            "get_guild_list": self.get_guild_list,
            "set_guild_name": self.set_guild_name,
            "get_guild_member_info": self.get_guild_member_info,

            "get_channel_info": self.get_channel_info,
            "get_channel_list": self.get_channel_list,
            "set_channel_name": self.set_channel_name,
            "get_channel_member_info": self.get_channel_member_info,
            "get_channel_member_list": self.get_channel_member_list,

            "cleanup_message_mapping": self.cleanup_message_mapping,
        }

    # ------------------------------------------------------------------
    # 事件：Oopz Event -> OneBot Event
    # ------------------------------------------------------------------

    async def emit_event(self, event: Any) -> JsonDict:
        """
        转换后推送给所有 sink。
        """
        # 心跳事件不推送给外部，避免干扰。
        if isinstance(event, (HeartbeatEvent, ServerIdEvent)):
            return {}

        payload = to_onebot_event(
            event,
            self_info=self.self_info,
            store=self.store,
            person_uid=self.person_uid,
        )

        return await self._publish(payload)

    # ------------------------------------------------------------------
    # Action 入口
    # ------------------------------------------------------------------

    async def call_action_payload(self, payload: Mapping[str, Any]) -> ActionResponse:
        echo = payload.get("echo")

        action = payload.get("action")
        if not isinstance(action, str) or not action:
            return failed(BAD_REQUEST, "action must be a non-empty string", echo=echo)

        params = payload.get("params")
        if params is None:
            return failed(BAD_REQUEST, "params must be an object", echo=echo)
        return await self.call_action(action, params, echo=echo)

    async def call_action(
        self,
        action: str,
        params: Mapping[str, Any] | None = None,
        *,
        echo: Any = None,
    ) -> ActionResponse:
        if self.oopz_bot.is_stopping() and action != "get_status":
            return failed(INTERNAL_HANDLER_ERROR, "bot is stopping", echo=echo)
        if params is not None and not isinstance(params, Mapping):
            return failed(BAD_REQUEST, "params must be an object", echo=echo)

        handler = self._actions.get(action)
        if handler is None:
            return failed(UNSUPPORTED_ACTION, f"unsupported action: {action}", echo=echo)

        try:
            data = await handler(params or {})
            return ok(data, echo=echo)
        except NotImplementedError as exc:
            return failed(UNSUPPORTED_ACTION, str(exc), echo=echo)
        except UnidentifiedImageError:
            code = BAD_PARAM if action == "upload_file" else BAD_SEGMENT_DATA
            return failed(code, "invalid image data", echo=echo)
        except InvalidSegment as exc:
            return failed(BAD_SEGMENT_DATA, str(exc), echo=echo)
        except ValueError as exc:
            return failed(BAD_PARAM, str(exc), echo=echo)
        except OopzApiError as exc:
            return failed(INTERNAL_HANDLER_ERROR, str(exc), echo=echo)
        except Exception as exc:
            logger.exception("onebot v12 action failed: %s", action)
            return failed(INTERNAL_HANDLER_ERROR, str(exc), echo=echo)

    async def get_supported_actions(self, params: Mapping[str, Any]) -> list[str]:
        return list(self._actions)

    async def cleanup_message_mapping(self, params: Mapping[str, Any]) -> JsonDict:
        return {"deleted": self.store.cleanup(params.get("older_than_seconds"))}

    def _resolve_user_id(self, params: Mapping[str, Any]) -> str:
        user_id = require_str(params, "user_id")
        return self._self_alias.get(user_id, user_id)

    def _user_id(self, uid: str) -> str:
        return self.self_id if uid == self.person_uid else uid

    async def upload_file(self, params: Mapping[str, Any]) -> JsonDict:
        """NoneBot 插件先上传图片，再把返回的 file_id 放进图片段。"""
        name = _require_text(params, "name")
        kind = params.get("type")
        if kind == "path":
            image = Image(file=Path(_require_text(params, "path")))
        elif kind == "data":
            image = Image(file=base64.b64decode(_require_text(params, "data"), validate=True))
        elif kind == "url":
            image = Image(url=require_image_url(_require_text(params, "url")))
        else:
            raise ValueError("upload_file type must be path, data or url")
        image.display_name = name
        uploaded = await self.oopz_bot.media.prepare_image(image)
        return {"file_id": uploaded.file_key}

    async def send_message(self, params: Mapping[str, Any]) -> JsonDict:
        detail_type = require_str(params, "detail_type")
        parts = from_onebot_message(params.get("message"), self_alias=self._self_alias)
        if not any(parts.parts):
            raise ValueError("message cannot be empty")
        area = channel = target = ""
        if detail_type == "private":
            target = self._resolve_user_id(params)
        elif detail_type == "channel":
            area = require_str(params, "guild_id")
            channel = require_str(params, "channel_id")
        elif detail_type == "group":
            raise NotImplementedError("use detail_type='channel' with guild_id and channel_id")
        else:
            raise ValueError(f"unsupported detail_type: {detail_type!r}")

        reference = parts.reference_message_id
        record = None
        if reference is not None:
            record = self.store.get_reply(reference, detail_type, area, channel)
            reference = record.oopz_message_id

        messages = self.oopz_bot.messages
        options = {
            "mention_list": parts.mention_list,
            "is_mention_all": parts.is_mention_all,
            "reference_message_id": reference,
        }
        if target:
            channel = await private_channel(self.oopz_bot, target, record)
            result = await messages.send_private_message(*parts.parts, channel=channel, target=target, **options)
        else:
            result = await messages.send_message(*parts.parts, area=area, channel=channel, **options)

        author = self.person_uid
        message_id = make_ob_message_id(
            oopz_message_id=result.message_id, detail_type=detail_type,
            area=area, channel=channel, target=self.self_id if target else "", user_id=author,
        )
        timestamp = parse_oopz_timestamp(result.timestamp)
        self.store.save(
            MessageRecord(
                ob_message_id=message_id, oopz_message_id=result.message_id,
                detail_type=detail_type, area=area, channel=channel,
                target=target, user_id=author, created_at=timestamp,
            ),
            from_send=True,
        )
        return {"message_id": message_id, "time": timestamp, "original_message_id": result.message_id}

    async def delete_message(self, params: Mapping[str, Any]) -> None:
        ob_message_id = require_str(params, "message_id")
        record = self.store.get(ob_message_id)

        if record is None:
            # fallback：允许外部直接传 Oopz 原始 message_id + guild/channel
            if ob_message_id.startswith("oopz:"):
                raise ValueError(f"message mapping not found: {ob_message_id}")

            result = await self.oopz_bot.messages.recall_message(
                message_id=ob_message_id,
                area=require_str(params, "guild_id"),
                channel=require_str(params, "channel_id"),
                target=require_str(params, "target") if params.get("target") else "",
            )
        elif record.detail_type == "private":
            result = await self.oopz_bot.messages.recall_private_message(
                message_id=record.oopz_message_id,
                channel=record.channel,
                target=record.target or self._resolve_user_id(params),
                area=record.area or None,
            )
        else:
            result = await self.oopz_bot.messages.recall_message(
                message_id=record.oopz_message_id,
                area=record.area,
                channel=record.channel,
                target=record.target,
            )

        require_success(result, "recall failed")

    # ------------------------------------------------------------------
    # 基础信息
    # ------------------------------------------------------------------

    async def get_self_info(self, params: Mapping[str, Any]) -> JsonDict:
        profile: models.Profile = await self.oopz_bot.person.get_self_detail()

        return {
            "user_id": self.self_id,
            "user_name": profile.name,
            "user_displayname": "",
            "platform": self.platform,
            "extra": model_to_profile_extra(profile),
        }

    async def _user_remarks(self) -> dict[str, str]:
        person = self.oopz_bot.person
        names = await person.get_person_remark_name(self.person_uid)
        return {item.uid: item.remark_name for item in names.user_remark_names}

    async def get_user_info(self, params: Mapping[str, Any]) -> JsonDict:
        user_id = self._resolve_user_id(params)
        remarks = await self._user_remarks()
        profile = await self.oopz_bot.person.get_person_detail_full(uid=user_id)

        return {
            "user_id": self._user_id(user_id),
            "user_name": profile.name,
            "user_displayname": "",
            "user_remark": remarks.get(user_id, ""),
            "extra": model_to_profile_extra(profile),
        }

    async def get_friend_list(self, params: Mapping[str, Any]) -> list[JsonDict]:
        remarks = await self._user_remarks()
        friendships = await self.oopz_bot.person.get_friendship()

        return [
            {
                "user_id": self._user_id(friend.uid),
                "user_name": friend.name,
                "user_displayname": "",
                "user_remark": remarks.get(friend.uid, ""),
            }
            for friend in friendships
        ]

    async def get_status(self, params: Mapping[str, Any]) -> JsonDict:
        online = self.oopz_bot.is_ready()
        return {
            "good": online,
            "bots": [
                {
                    "self": self.self_info,
                    "online": online,
                }
            ],
        }

    async def status_update_event(self) -> JsonDict:
        return {
            "id": f"oopz.meta.status_update.{uuid4().hex}",
            "time": time.time(),
            "type": "meta",
            "detail_type": "status_update",
            "sub_type": "",
            "status": await self.get_status({}),
        }

    async def _send_status_update(self, ctx, event=None) -> None:
        await self._publish(await self.status_update_event())

    async def get_version(self, params: Mapping[str, Any]) -> JsonDict:
        return {
            "impl": "oopz_sdk",
            "version": __version__,
            "onebot_version": "12",
        }

    # ------------------------------------------------------------------
    # Guild / Area
    # ------------------------------------------------------------------

    async def get_guild_info(self, params: Mapping[str, Any]) -> JsonDict:
        guild_id = require_str(params, "guild_id")
        model: models.AreaInfo = await self.oopz_bot.areas.get_area_info(area=guild_id)

        return {
            "guild_id": guild_id,
            "guild_name": model.name,
            "extra": {
                "avatar": model.avatar,
                "banner": model.banner,
                "code": model.code,
                "desc": model.desc,
                "disable_text_to": model.disable_text_to,
                "disable_voice_to": model.disable_voice_to,
                "edit_count": model.edit_count,
                "home_page_channel_id": model.home_page_channel_id,
                "area_id": model.area_id,
                "is_public": model.is_public,
                "name": model.name,
                "now": model.now,
                "private_channels": model.private_channels,
                "role_list": [rl.model_dump() for rl in model.role_list],
                "subscribed": model.subscribed,
                "area_role_infos": model.area_role_infos.model_dump(),
            },
        }

    async def get_guild_list(self, params: Mapping[str, Any]) -> list[JsonDict]:
        guild_list: list[models.JoinedAreaInfo] = await self.oopz_bot.areas.get_joined_areas()

        return [
            {
                "guild_id": area.area_id,
                "guild_name": area.name,
                "extra": {
                    "code": area.code,
                    "avatar": area.avatar,
                    "banner": area.banner,
                    "level": area.level,
                    "owner": area.owner,
                },
            }
            for area in guild_list
        ]

    async def set_guild_name(self, params: Mapping[str, Any]) -> None:
        guild_id = require_str(params, "guild_id")
        guild_name = _require_text(params, "guild_name")

        result = await self.oopz_bot.areas.edit_area_name(area=guild_id, name=guild_name)
        require_success(result, "set_guild_name failed")

    async def get_guild_member_info(self, params: Mapping[str, Any]) -> JsonDict:
        guild_id = require_str(params, "guild_id")
        user_id = self._resolve_user_id(params)

        nickname_dict = await self.oopz_bot.areas.get_user_area_nicknames(
            area=guild_id,
            uids=[user_id],
        )
        user_name = await self.oopz_bot.person.get_person_detail_full(uid=user_id)

        return {
            "user_id": self._user_id(user_id),
            "user_name": user_name.name,
            "user_displayname": nickname_dict.get(user_id, ""),
            "extra": model_to_profile_extra(user_name),
        }

    # ------------------------------------------------------------------
    # Channel
    # ------------------------------------------------------------------

    async def get_channel_info(self, params: Mapping[str, Any]) -> JsonDict:
        guild_id = require_str(params, "guild_id")
        channel_id = require_str(params, "channel_id")

        model: models.ChannelSetting = await self.oopz_bot.channels.get_channel_setting_info(
            channel=channel_id
        )

        return {
            "channel_id": channel_id,
            "channel_name": model.name,
            "extra": {
                "channel_type": model.channel_type,
                "guild_id": model.area_id or guild_id,
                "category_id": model.group_id,

                "text_gap_second": model.text_gap_second,
                "voice_quality": model.voice_quality,
                "voice_delay": model.voice_delay,
                "max_member": model.max_member,

                "voice_control_enabled": model.voice_control_enabled,
                "text_control_enabled": model.text_control_enabled,

                "text_roles": model.text_roles,
                "voice_roles": model.voice_roles,

                "access_control_enabled": model.access_control_enabled,
                "accessible_roles": model.accessible_roles,
                "accessible_members": model.accessible_members,

                "member_public": model.member_public,
                "secret": model.secret,
                "has_password": model.has_password,
            },
        }

    async def get_channel_list(self, params: Mapping[str, Any]) -> list[JsonDict]:
        guild_id = require_str(params, "guild_id")

        model: list[models.ChannelGroupInfo] = await self.oopz_bot.areas.get_area_channels(
            area=guild_id
        )

        result: list[JsonDict] = []

        for group in model:
            for channel in group.channels:
                result.append(
                    {
                        "channel_id": channel.channel_id,
                        "channel_name": channel.name,
                        "guild_id": channel.area_id or guild_id,
                        "extra": {
                            "channel_type": channel.channel_type,
                            "category_id": channel.group_id,
                            "text_gap_second": channel.settings.text_gap_second,
                            "voice_quality": channel.settings.voice_quality,
                            "voice_delay": channel.settings.voice_delay,
                            "max_member": channel.settings.max_member,

                            "voice_control_enabled": channel.settings.voice_control_enabled,
                            "text_control_enabled": channel.settings.text_control_enabled,

                            "text_roles": channel.settings.text_roles,
                            "voice_roles": channel.settings.voice_roles,

                            "member_public": channel.settings.member_public,
                            "secret": channel.secret,
                        },
                    }
                )

        return result

    async def set_channel_name(self, params: Mapping[str, Any]) -> None:
        guild_id = require_str(params, "guild_id")
        channel_id = require_str(params, "channel_id")
        channel_name = _require_text(params, "channel_name")

        result = await self.oopz_bot.channels.update_channel(
            area=guild_id,
            channel_id=channel_id,
            name=channel_name,
        )
        require_success(result, "set_channel_name failed")

    def _channel_member(self, uid: str, model: models.UserInfo, nicknames: Mapping[str, str]) -> JsonDict:
        return {
            "user_id": self._user_id(model.uid or uid),
            "user_name": model.name,
            "user_displayname": nicknames.get(uid, ""),
            "extra": model_to_userinfo_extra(model),
        }

    async def get_channel_member_info(self, params: Mapping[str, Any]) -> JsonDict:
        guild_id = require_str(params, "guild_id")
        channel_id = require_str(params, "channel_id")
        user_id = self._resolve_user_id(params)

        model: models.UserInfo = await self.oopz_bot.person.get_person_info(user_id)
        nickname_dict = await self.oopz_bot.areas.get_user_area_nicknames(
            area=guild_id,
            uids=[user_id],
        )

        data = self._channel_member(user_id, model, nickname_dict)
        data["guild_id"] = guild_id
        data["channel_id"] = channel_id
        return data

    async def get_channel_member_list(self, params: Mapping[str, Any]) -> list[JsonDict]:
        guild_id = require_str(params, "guild_id")
        channel_id = require_str(params, "channel_id")

        rooms = await self.oopz_bot.channels.get_voice_channel_members(area=guild_id)
        members = rooms.channel_members.get(channel_id)
        if not members:
            return []
        uids = [member.uid for member in members]
        users = await self.oopz_bot.person.get_person_infos_batch(uids)
        nicknames = await self.oopz_bot.areas.get_user_area_nicknames(area=guild_id, uids=uids)
        return [self._channel_member(user.uid, user, nicknames) for user in users]
