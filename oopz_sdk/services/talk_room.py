from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from oopz_sdk.models import OperationResult
from oopz_sdk.services import BaseService, _require_non_empty_str

if TYPE_CHECKING:
    from oopz_sdk.client.bot import OopzBot


class TalkRoom(BaseService):
    """娱乐派对语音厅的进退、事件订阅和公屏消息。"""

    _bot: OopzBot

    def __init__(self, owner, config, transport, signer, cache):
        super().__init__(owner, config, transport, signer, cache)
        self._lock = asyncio.Lock()
        self._room_id: str | None = None
        self._added_subscription: str | None = None
        self._gateway_open = False

    @property
    def room_id(self) -> str | None:
        """当前加入的语音厅 ID。"""
        return self._room_id

    async def _on_open(self) -> None:
        async with self._lock:
            self._gateway_open = True
            if self._room_id is not None:
                await self._bot.ws.send_subscribe_talk_room_events([self._room_id])

    def _on_close(self) -> None:
        self._gateway_open = False

    async def join(self, room_id: str) -> None:
        """进入公开语音厅。网关尚未启动时，等连接建立后再订阅事件。"""
        room_id = _require_non_empty_str(room_id, "room_id")
        async with self._lock:
            if self._bot.is_stopping():
                raise RuntimeError("Bot 正在停止，无法进入语音厅")
            if self._room_id == room_id:
                return
            if self._room_id is not None or self._added_subscription is not None:
                raise RuntimeError("请先调用 talk_rooms.leave() 退出当前语音厅")

            me = await self._bot.person.get_self_detail()
            # 进厅会自动添加账号订阅，退厅时保留原先已订阅的厅。
            items = await self._request_data("GET", "/trs/subscribe/v1/list")
            subscribed = any(
                item.get("itemType") == "TALKROOM" and item["id"] == room_id for item in items
            )
            await self.transport.request_json(
                "POST", "/trs/room/v1/enter",
                body={
                    "roomId": room_id,
                    "pid": me.pid,
                    "password": "",
                    "needSign": True,
                    "followType": "normal",
                },
            )
            self._room_id = room_id
            if not subscribed:
                self._added_subscription = room_id
            if self._gateway_open:
                try:
                    await self._bot.ws.send_subscribe_talk_room_events([room_id])
                except (Exception, asyncio.CancelledError):
                    await self._exit()
                    raise

    async def _exit(self) -> None:
        if self._room_id is not None:
            await self.transport.request_json(
                "POST", "/trs/room/v1/exit", body={"roomId": self._room_id}
            )
            self._room_id = None
        if self._added_subscription is not None:
            await self.transport.request_json(
                "POST", "/trs/subscribe/v1/cancel", body={"roomId": self._added_subscription}
            )
            self._added_subscription = None

    async def leave(self) -> None:
        """退出当前语音厅，取消本次进厅添加的订阅。"""
        async with self._lock:
            room_id = self._room_id
            try:
                await self._exit()
            finally:
                # 账号订阅清理失败时，当前连接仍要停止接收已退出的厅的事件。
                ws = self._bot.ws
                if room_id and self._room_id is None and self._gateway_open and not ws.transport.closed:
                    await ws.send_subscribe_talk_room_events([room_id], subscribe=False)

    async def send_message(self, room_id: str, content: str) -> OperationResult:
        """向指定语音厅的公屏发送文字。"""
        room_id = _require_non_empty_str(room_id, "room_id")
        _require_non_empty_str(content, "content")
        response = await self.transport.request_json(
            "POST", "/trs/chat/v1/sendMessage", body={"roomId": room_id, "content": content}
        )
        return OperationResult.from_api(response)
