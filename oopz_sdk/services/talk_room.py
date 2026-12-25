from __future__ import annotations

import asyncio
import base64
import logging
from typing import TYPE_CHECKING, Any, Literal

from oopz_sdk import models
from oopz_sdk.exceptions import OopzApiError
from oopz_sdk.models import TextMuteInterval, VoiceMuteInterval
from oopz_sdk.services import BaseService, _require_int, _require_non_empty_str, _require_str

if TYPE_CHECKING:
    from oopz_sdk.client.bot import OopzBot

logger = logging.getLogger(__name__)

RankCycle = Literal["day", "week", "month"]


def _encode_password(password: str) -> str:
    return base64.b64encode(_require_str(password, "password").encode()).decode()


class TalkRoom(BaseService):
    """娱乐派对语音厅的进退、事件订阅、公屏消息、查询和管理。"""

    _bot: OopzBot

    def __init__(self, owner, config, transport, signer, cache):
        super().__init__(owner, config, transport, signer, cache)
        self._lock = asyncio.Lock()
        self._room_id: str | None = None
        self._gateway_open = False

    @property
    def room_id(self) -> str | None:
        """当前加入的语音厅 ID。"""
        return self._room_id

    async def _on_open(self) -> None:
        async with self._lock:
            self._gateway_open = True
            if self._room_id is None:
                return
            try:
                await self._bot.ws.send_subscribe_talk_room_events([self._room_id])
            except Exception as exc:
                # 抛给网关会被当成致命错误。连接已断开，网关重连后会再次订阅。
                logger.warning("订阅语音厅事件失败，等待网关重连: %s", exc)

    def _on_close(self) -> None:
        self._gateway_open = False

    async def join(self, room_id: str, password: str = "") -> None:
        """进入语音厅，上锁的厅需要密码。网关尚未启动时，等连接建立后再订阅事件。"""
        room_id = _require_non_empty_str(room_id, "room_id")
        password = _encode_password(password)
        async with self._lock:
            if self._bot.is_stopping():
                raise RuntimeError("Bot 正在停止，无法进入语音厅")
            if self._room_id == room_id:
                return
            if self._room_id is not None:
                raise RuntimeError("请先调用 talk_rooms.leave() 退出当前语音厅")

            me = await self._bot.person.get_self_detail()
            await self.transport.request_json(
                "POST", "/trs/room/v1/enter",
                body={
                    "roomId": room_id,
                    "pid": me.pid,
                    "password": password,
                    "needSign": True,
                    "followType": "normal",
                },
            )
            self._room_id = room_id
            if self._gateway_open:
                try:
                    await self._bot.ws.send_subscribe_talk_room_events([room_id])
                except (Exception, asyncio.CancelledError):
                    await self._exit()
                    raise

    async def _exit(self) -> None:
        await self.transport.request_json(
            "POST", "/trs/room/v1/exit", body={"roomId": self._room_id}
        )
        self._room_id = None

    async def leave(self) -> None:
        """退出当前语音厅，保留进厅时平台添加的账号订阅。"""
        async with self._lock:
            room_id = self._room_id
            if room_id is None:
                return
            await self._exit()
            # 退厅后账号仍订阅该厅，自动订阅打开时继续接收它的事件。
            if self._config.auto_subscribe_talk_rooms:
                return
            ws = self._bot.ws
            if self._gateway_open and not ws.transport.closed:
                await ws.send_subscribe_talk_room_events([room_id], subscribe=False)

    async def unsubscribe(self, room_id: str) -> models.OperationResult:
        """取消账号对语音厅的订阅。取消当前所在的厅会同时退厅。"""
        room_id = _require_non_empty_str(room_id, "room_id")
        async with self._lock:
            result = await self._operate("/trs/subscribe/v1/cancel", room_id)
            if self._room_id == room_id:
                self._room_id = None
            ws = self._bot.ws
            if self._gateway_open and not ws.transport.closed:
                try:
                    await ws.send_subscribe_talk_room_events([room_id], subscribe=False)
                except Exception as exc:
                    # 账号订阅已经取消，断线重连后也不会再收到该厅的事件。
                    logger.warning("取消语音厅事件订阅时连接已断开: %s", exc)
            return result

    async def _operate(self, path: str, room_id: str, **body: Any) -> models.OperationResult:
        room_id = _require_non_empty_str(room_id, "room_id")
        response = await self.transport.request_json("POST", path, body={"roomId": room_id, **body})
        return models.OperationResult.from_api(response)

    async def _query(self, path: str, room_id: str, **params: Any) -> Any:
        room_id = _require_non_empty_str(room_id, "room_id")
        return await self._request_data("GET", path, params={"roomId": room_id, **params})

    async def _query_list(self, path: str, room_id: str) -> list[Any]:
        data = await self._query(path, room_id)
        if data is None:
            return []
        if not isinstance(data, list):
            raise OopzApiError("invalid talk room list payload: expected list", payload=data)
        return data

    async def send_message(self, room_id: str, content: str) -> models.OperationResult:
        """向指定语音厅的公屏发送文字。"""
        _require_non_empty_str(content, "content")
        return await self._operate("/trs/chat/v1/sendMessage", room_id, content=content)

    # ------------------------------------------------------------------
    # 厅信息和设置
    # ------------------------------------------------------------------

    async def get_room_info(self, room_id: str) -> models.TalkRoomInfo:
        """获取语音厅详情。"""
        return models.TalkRoomInfo.from_api(await self._query("/trs/room/v1/info", room_id))

    async def edit_room(
            self,
            room_id: str,
            *,
            name: str | None = None,
            announcement: str | None = None,
    ) -> models.OperationResult:
        """修改厅名和公告，没有传的保持不变。"""
        if name is None and announcement is None:
            raise ValueError("name or announcement is required for edit_room")
        if name is not None:
            name = _require_non_empty_str(name, "name")
        if announcement is not None:
            announcement = _require_str(announcement, "announcement")
        if name is None or announcement is None:
            # 接口每次都要提交两项，缺的一项用当前值补上，避免被清空。
            info = await self.get_room_info(room_id)
            name = info.name if name is None else name
            announcement = info.announcement if announcement is None else announcement
        return await self._operate(
            "/trs/room/v1/edit", room_id, name=name, announcement=announcement
        )

    async def set_mic_mode(
            self, room_id: str, mode: models.TalkRoomMicMode | str
    ) -> models.OperationResult:
        """切换抢麦或排麦模式。"""
        return await self._operate(
            "/trs/room/v1/micMode", room_id, micMode=models.TalkRoomMicMode(mode).value
        )

    async def get_room_password(self, room_id: str) -> str:
        """获取进厅密码，没有设置时返回空字符串。"""
        data = await self._query("/trs/room/v1/getPwd", room_id)
        return base64.b64decode(data or "").decode()

    async def set_room_password(self, room_id: str, password: str) -> models.OperationResult:
        """设置进厅密码，传空字符串取消密码。"""
        encoded = _encode_password(password)
        # 客户端只能输入 1~15 位数字，设成别的就没人进得来。
        if password and not (password.isascii() and password.isdigit() and len(password) <= 15):
            raise ValueError("password must be 1-15 digits")
        return await self._operate("/trs/room/v1/password", room_id, password=encoded)

    # ------------------------------------------------------------------
    # 成员、角色和榜单
    # ------------------------------------------------------------------

    async def get_user_rooms(self, uids: list[str]) -> dict[str, models.TalkRoomSummary]:
        """查询用户当前所在的语音厅，结果只包含在厅里的用户。"""
        rooms: dict[str, models.TalkRoomSummary] = {}
        batch_size = 40
        for start in range(0, len(uids), batch_size):
            data = await self._request_data(
                "POST", "/trs/room/v1/users/current", body={"uids": uids[start: start + batch_size]}
            )
            if not isinstance(data, dict):
                raise OopzApiError("invalid user rooms payload: expected dict", payload=data)
            for uid, room in (data.get("userRooms") or {}).items():
                if room and room.get("roomId"):
                    rooms[uid] = models.TalkRoomSummary.from_api(room)
        return rooms

    async def get_room_members(self, room_id: str, page: int = 0) -> models.TalkRoomMembersPage:
        """分页获取正在厅里的用户，页码从 0 开始。"""
        return await self._get_members_page("/trs/room/v1/livingList", room_id, page)

    async def get_room_fans(
            self, room_id: str, page: int = 0, *, online_only: bool = False
    ) -> models.TalkRoomMembersPage:
        """分页获取厅粉丝，页码从 0 开始。"""
        return await self._get_members_page(
            "/trs/room/v1/getFansList", room_id, page, type=1 if online_only else 2
        )

    async def _get_members_page(
            self, path: str, room_id: str, page: int, **body: Any
    ) -> models.TalkRoomMembersPage:
        data = await self._request_data("POST", path, body={
            "roomId": _require_non_empty_str(room_id, "room_id"),
            "page": _require_int(page, "page", min_value=0),
            **body,
        })
        return models.TalkRoomMembersPage.from_api(data)

    async def get_role_members(self, room_id: str, page: int = 0) -> models.TalkRoomMembersPage:
        """分页获取厅主、管理等有角色的成员，页码从 0 开始。"""
        data = await self._query(
            "/trs/role/v1/nonAudience/users",
            room_id,
            page=_require_int(page, "page", min_value=0),
            hasDefaultRole="false",
        )
        return models.TalkRoomMembersPage.from_api(data)

    async def get_user_state(self, room_id: str, uid: str) -> models.TalkRoomUserState:
        """获取用户在厅内的角色和禁言、禁麦、上麦状态。"""
        data = await self._request_data("POST", "/trs/role/v1/compare", body={
            "roomId": _require_non_empty_str(room_id, "room_id"),
            "target": _require_non_empty_str(uid, "uid"),
        })
        return models.TalkRoomUserState.from_api(data)

    async def set_user_role(self, room_id: str, uid: str, role_id: int) -> models.OperationResult:
        """设置用户的厅内角色，角色 ID 取自 ``get_room_info()`` 的 ``roles``。"""
        return await self._operate(
            "/trs/role/v1/bind",
            room_id,
            target=_require_non_empty_str(uid, "uid"),
            roleId=_require_int(role_id, "role_id"),
        )

    async def get_contribution_rank(
            self, room_id: str, cycle: RankCycle = "day", page: int = 0
    ) -> list[models.TalkRoomRankItem]:
        """获取厅内的日、周、月贡献榜，页码从 0 开始。"""
        return await self._get_rank("/trs/rank/v1/contribution", room_id, cycle, page)

    async def get_charm_rank(
            self, room_id: str, cycle: RankCycle = "day", page: int = 0
    ) -> list[models.TalkRoomRankItem]:
        """获取厅内的日、周、月魅力榜，页码从 0 开始。"""
        return await self._get_rank("/trs/rank/v1/charm", room_id, cycle, page)

    async def _get_rank(
            self, path: str, room_id: str, cycle: RankCycle, page: int
    ) -> list[models.TalkRoomRankItem]:
        if cycle not in ("day", "week", "month"):
            raise ValueError("cycle must be day, week or month")
        data = await self._query(
            path, room_id, page=_require_int(page, "page", min_value=0), cycleType=cycle
        )
        if not isinstance(data, dict):
            raise OopzApiError("invalid talk room rank payload: expected dict", payload=data)
        return [models.TalkRoomRankItem.from_api(item) for item in data.get("ranks") or []]

    # ------------------------------------------------------------------
    # 禁言、禁麦、移出和封禁
    # ------------------------------------------------------------------

    async def mute_user(
            self,
            room_id: str,
            uid: str,
            duration: TextMuteInterval | int | None = TextMuteInterval.M5,
    ) -> models.OperationResult:
        """禁止用户在公屏发言。``duration`` 传整数时表示分钟。"""
        if duration is None:
            duration = TextMuteInterval.M5
        if not isinstance(duration, TextMuteInterval):
            duration = TextMuteInterval.pick(int(duration))
        return await self._operate(
            "/trs/text/v1/disable",
            room_id,
            target=_require_non_empty_str(uid, "uid"),
            duration=duration.minutes * 60,
        )

    async def unmute_user(self, room_id: str, uid: str) -> models.OperationResult:
        """解除用户的公屏禁言。"""
        return await self._operate(
            "/trs/text/v1/able", room_id, target=_require_non_empty_str(uid, "uid")
        )

    async def mute_mic(
            self,
            room_id: str,
            uid: str,
            duration: VoiceMuteInterval | int | None = VoiceMuteInterval.M5,
    ) -> models.OperationResult:
        """禁止用户在麦上发言。``duration`` 传整数时表示分钟。"""
        if duration is None:
            duration = VoiceMuteInterval.M5
        if not isinstance(duration, VoiceMuteInterval):
            duration = VoiceMuteInterval.pick(int(duration))
        return await self._operate(
            "/trs/micphone/v1/disable",
            room_id,
            target=_require_non_empty_str(uid, "uid"),
            duration=duration.minutes * 60,
        )

    async def unmute_mic(self, room_id: str, uid: str) -> models.OperationResult:
        """解除用户的禁麦。"""
        return await self._operate(
            "/trs/micphone/v1/able", room_id, target=_require_non_empty_str(uid, "uid")
        )

    async def remove_from_room(self, room_id: str, uid: str) -> models.OperationResult:
        """把用户移出语音厅。"""
        return await self._operate(
            "/trs/room/v1/remove", room_id, target=_require_non_empty_str(uid, "uid")
        )

    async def block_user_in_room(self, room_id: str, uid: str) -> models.OperationResult:
        """封禁用户并移出语音厅。"""
        return await self._operate(
            "/trs/room/v1/ban", room_id, target=_require_non_empty_str(uid, "uid")
        )

    async def unblock_user_in_room(self, room_id: str, uid: str) -> models.OperationResult:
        """解除用户在语音厅的封禁。"""
        return await self._operate(
            "/trs/room/v1/unblock", room_id, target=_require_non_empty_str(uid, "uid")
        )

    async def get_room_blocks(self, room_id: str) -> list[models.UserInfo]:
        """获取语音厅的封禁名单。"""
        items = await self._query_list("/trs/room/v1/blockList", room_id)
        return [models.UserInfo.from_api(item) for item in items]

    # ------------------------------------------------------------------
    # 麦位和排麦
    # ------------------------------------------------------------------

    async def get_mic_seats(self, room_id: str) -> list[models.TalkRoomMicSeat]:
        """获取所有麦位和麦上的用户。"""
        items = await self._query_list("/trs/mic/v1/list", room_id)
        return [models.TalkRoomMicSeat.from_api(item) for item in items]

    async def invite_to_mic(self, room_id: str, uid: str, seat_no: int) -> models.OperationResult:
        """邀请用户上指定的麦位，对应客户端的“抱上麦”。"""
        return await self._operate(
            "/trs/mic/v1/invite",
            room_id,
            targetId=_require_non_empty_str(uid, "uid"),
            seatNo=_require_int(seat_no, "seat_no", min_value=1),
        )

    async def remove_from_mic(self, room_id: str, uid: str, seat_no: int) -> models.OperationResult:
        """让用户下麦，对应客户端的“抱下麦”。"""
        return await self._operate(
            "/trs/mic/v1/kick",
            room_id,
            targetId=_require_non_empty_str(uid, "uid"),
            seatNo=_require_int(seat_no, "seat_no", min_value=1),
        )

    async def clear_mic_seats(self, room_id: str) -> models.OperationResult:
        """清空麦位，让麦上的用户全部下麦。"""
        return await self._operate("/trs/mic/v1/clear", room_id)

    async def reset_charm(self, room_id: str, seat_no: int | None = None) -> models.OperationResult:
        """把指定麦位的魅力值清零，不传 ``seat_no`` 时清零所有麦位。"""
        body = {} if seat_no is None else {"seatNo": _require_int(seat_no, "seat_no", min_value=1)}
        return await self._operate("/trs/room/v1/resetAttractive", room_id, **body)

    async def get_mic_queue(self, room_id: str) -> list[models.TalkRoomMember]:
        """获取排麦队列。"""
        items = await self._query_list("/trs/micQueue/v1/list", room_id)
        return [models.TalkRoomMember.from_api(item) for item in items]

    async def approve_mic(self, room_id: str, uid: str, seat_no: int) -> models.OperationResult:
        """同意排麦的用户上指定的麦位。"""
        return await self._operate(
            "/trs/mic/v1/approve",
            room_id,
            targetId=_require_non_empty_str(uid, "uid"),
            seatNo=_require_int(seat_no, "seat_no", min_value=1),
        )

    async def remove_from_mic_queue(self, room_id: str, uid: str) -> models.OperationResult:
        """把用户移出排麦队列。"""
        return await self._operate(
            "/trs/micQueue/v1/remove", room_id, targetId=_require_non_empty_str(uid, "uid")
        )

    async def clear_mic_queue(self, room_id: str) -> models.OperationResult:
        """清空排麦队列。"""
        return await self._operate("/trs/micQueue/v1/clear", room_id)

    async def apply_mic(
            self, room_id: str, seat_no: int | None = None, *, token: str = ""
    ) -> models.TalkRoomMicApplyResult:
        """申请让 Bot 上麦，不传 ``seat_no`` 时由平台安排麦位。

        接受邀请，或排麦申请获得同意后，把推送里的 ``token`` 和 ``seatNo`` 一起传入。
        """
        body: dict[str, Any] = {
            "roomId": _require_non_empty_str(room_id, "room_id"),
            "specifiedSeat": seat_no is not None,
        }
        if seat_no is not None:
            body["seatNo"] = _require_int(seat_no, "seat_no", min_value=1)
        if token:
            body["token"] = token
        data = await self._request_data("POST", "/trs/mic/v1/up/apply", body=body)
        return models.TalkRoomMicApplyResult.from_api(data)

    async def cancel_mic_apply(self, room_id: str) -> models.OperationResult:
        """让 Bot 退出排麦队列。"""
        return await self._operate("/trs/micQueue/v1/cancel", room_id)

    async def reject_mic_invite(self, room_id: str, uid: str) -> models.OperationResult:
        """拒绝上麦邀请，``uid`` 是邀请人。"""
        return await self._operate(
            "/trs/mic/v1/reject", room_id, targetId=_require_non_empty_str(uid, "uid")
        )

    async def leave_mic(self, room_id: str, seat_no: int) -> models.OperationResult:
        """让 Bot 从指定的麦位下麦。"""
        return await self._operate(
            "/trs/mic/v1/down", room_id, seatNo=_require_int(seat_no, "seat_no", min_value=1)
        )
