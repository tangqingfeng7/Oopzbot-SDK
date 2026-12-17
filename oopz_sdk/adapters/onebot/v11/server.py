from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Iterator, Literal, Mapping, TypeAlias

from aiohttp import (
    ClientError, ClientSession, ClientTimeout, ClientWebSocketResponse,
    WSMsgType, web,
)

from .types import JsonDict, parse_bool
from ..server import close_connections, handle_ws_action, reverse_ws_loop

WsRole = Literal["api", "event", "universal"]
WebSocket: TypeAlias = web.WebSocketResponse | ClientWebSocketResponse

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class OneBotV11ServerConfig:
    """OneBot v11 通信层配置。


    - HTTP action: /:action 和 /:action/
    - 正向 WebSocket: /api, /event, /
    - HTTP POST: 事件上报 URL
    - 反向 WebSocket: API / Event / Universal 三类客户端
    """

    host: str = "127.0.0.1"
    port: int = 6700

    access_token: str = ""
    secret: str = ""

    enable_http: bool = True
    enable_ws: bool = True
    enable_http_post: bool = True
    enable_ws_reverse: bool = True

    # HTTP POST，上报地址
    http_post_urls: list[str] = field(default_factory=list)
    http_post_timeout: float = 0.0

    # 反向 WS。
    # ws_reverse_url 表示 Universal 单连接；
    ws_reverse_url: str = ""
    # ws_reverse_api_url / ws_reverse_event_url 表示 API / Event 分离连接。
    ws_reverse_api_url: str = ""
    ws_reverse_event_url: str = ""
    ws_reverse_reconnect_interval: float = 3.0

    send_connect_event: bool = True


class OneBotV11Server:
    """OneBot v11 独立 server。

    不复用 v12 server 的路径和角色模型，避免把 v11 做成 /onebot/v11 单入口。
    """

    def __init__(
        self,
        adapter,
        config: OneBotV11ServerConfig | None = None,
    ) -> None:
        self.adapter = adapter
        self.config = config or OneBotV11ServerConfig()

        self.app = web.Application()
        self.runner: web.AppRunner | None = None
        self.site: web.TCPSite | None = None

        self._lifecycle = asyncio.Lock()
        self._session: ClientSession | None = None
        self._reverse_tasks: list[asyncio.Task[None]] = []
        self._ws_clients: dict[WebSocket, WsRole] = {}

        self._setup_routes()

    async def start(self) -> None:
        async with self._lifecycle:
            if self._session is not None:
                return

            if self.config.enable_http or self.config.enable_ws:
                self.runner = web.AppRunner(self.app)
                try:
                    await self.runner.setup()
                    self.site = web.TCPSite(self.runner, host=self.config.host, port=self.config.port)
                    await self.site.start()
                except BaseException:
                    await self.runner.cleanup()
                    self.runner = None
                    self.site = None
                    raise
                logger.info(
                    "OneBot v11 server started at http://%s:%s",
                    self.config.host,
                    self.config.port,
                )

            self._session = ClientSession()
            self.adapter.add_event_sink(self.broadcast_event)
            if self.config.enable_ws_reverse:
                for url, role in self._reverse_targets():
                    self._reverse_tasks.append(asyncio.create_task(reverse_ws_loop(
                        self._session, url, partial(self._serve_ws, role=role),
                        headers=self._reverse_ws_headers(role), interval=self.config.ws_reverse_reconnect_interval,
                    )))

    async def stop(self) -> None:
        async with self._lifecycle:
            session, self._session = self._session, None
            if session is None:
                return
            self.adapter.remove_event_sink(self.broadcast_event)
            try:
                await close_connections(session, self._reverse_tasks, self._ws_clients)
            finally:
                self._reverse_tasks.clear()
                self._ws_clients.clear()
                if self.runner is not None:
                    await self.runner.cleanup()
                    self.runner = None
                    self.site = None

    def _setup_routes(self) -> None:
        if self.config.enable_ws:
            self.app.router.add_get("/", self._handle_ws_universal)
            self.app.router.add_get("/api", self._handle_ws_api)
            self.app.router.add_get("/api/", self._handle_ws_api)
            self.app.router.add_get("/event", self._handle_ws_event)
            self.app.router.add_get("/event/", self._handle_ws_event)

        if self.config.enable_http:
            self.app.router.add_get("/{action}", self._handle_http_action)
            self.app.router.add_post("/{action}", self._handle_http_action)
            self.app.router.add_get("/{action}/", self._handle_http_action)
            self.app.router.add_post("/{action}/", self._handle_http_action)

    # ------------------------------------------------------------------
    # HTTP API: /:action
    # ------------------------------------------------------------------

    async def _handle_http_action(self, request: web.Request) -> web.Response:
        auth_status = self._auth_status(request)
        if auth_status != 200:
            return web.Response(status=auth_status)

        action = request.match_info.get("action", "")
        params, error_status = await self._read_http_params(request)
        # 关闭 WebSocket 握手期间，HTTP 监听仍在运行。
        if self.runner is not None and self._session is None:
            raise web.HTTPServiceUnavailable()
        if error_status is not None:
            return web.Response(status=error_status)

        response = await self.adapter.call_action(action, params)
        status = 404 if response["retcode"] == 1404 else 200
        return self._json_response(response, status=status)

    @staticmethod
    async def _read_http_params(request: web.Request) -> tuple[JsonDict, int | None]:
        if request.method == "GET":
            return {k: v for k, v in request.query.items() if k != "access_token"}, None

        if not request.can_read_body:
            return {}, None

        content_type = request.content_type.lower()
        if content_type == "application/json":
            try:
                data = await request.json()
            except (ValueError, LookupError):
                return {}, 400
            if data is None:
                return {}, None
            if not isinstance(data, Mapping):
                return {}, 400
            return dict(data), None

        if content_type == "application/x-www-form-urlencoded":
            try:
                data = await request.post()
            except (ValueError, LookupError):
                return {}, 400
            return dict(data), None

        # 空 body 允许不写 Content-Type；非空 body 但类型不支持则 406。
        body = await request.read()
        if not body.strip():
            return {}, None
        return {}, 406

    # ------------------------------------------------------------------
    # Forward WebSocket: /api, /event, /
    # ------------------------------------------------------------------

    async def _handle_ws_api(self, request: web.Request) -> web.StreamResponse:
        return await self._handle_ws(request, "api")

    async def _handle_ws_event(self, request: web.Request) -> web.StreamResponse:
        return await self._handle_ws(request, "event")

    async def _handle_ws_universal(self, request: web.Request) -> web.StreamResponse:
        return await self._handle_ws(request, "universal")

    async def _handle_ws(self, request: web.Request, role: WsRole) -> web.StreamResponse:
        auth_status = self._auth_status(request)
        if auth_status != 200:
            return web.Response(status=auth_status)

        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        logger.info("OneBot v11 forward WebSocket connected: role=%s", role)
        await self._serve_ws(ws, role)
        return ws

    async def _serve_ws(self, ws: WebSocket, role: WsRole) -> None:
        if self.config.send_connect_event and role != "api":
            await self._ws_send_json(ws, self._connect_event())
        if self._session is None:
            await ws.close()
            return
        self._ws_clients[ws] = role
        try:
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    logger.warning("OneBot v11 WebSocket error: %s", ws.exception())
                    break
                if role == "event" or msg.type not in (WSMsgType.TEXT, WSMsgType.BINARY):
                    continue
                if self._session is None:
                    break
                result = await handle_ws_action(self.adapter, msg.data)
                if ws.closed:
                    break
                await self._ws_send_json(ws, result)
        finally:
            self._ws_clients.pop(ws, None)
            logger.info("OneBot v11 WebSocket disconnected: role=%s", role)

    # ------------------------------------------------------------------
    # Event broadcast: WebSocket + HTTP POST
    # ------------------------------------------------------------------

    async def broadcast_event(self, event: JsonDict) -> None:
        session = self._session
        if session is None:
            return
        await self._broadcast_http_post(event)
        for ws, role in list(self._ws_clients.items()):
            if self._session is not session:
                return
            if role == "api":
                continue
            if ws.closed:
                self._ws_clients.pop(ws, None)
                continue
            try:
                await self._ws_send_json(ws, event)
            except Exception:
                logger.exception("failed to send OneBot v11 event to WebSocket")
                self._ws_clients.pop(ws, None)

    async def _broadcast_http_post(self, event: JsonDict) -> None:
        urls = self.config.http_post_urls
        session = self._session
        if not self.config.enable_http_post or not urls or session is None:
            return

        raw = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = self._http_post_headers(raw)
        timeout = ClientTimeout(total=self.config.http_post_timeout or None)

        for url in urls:
            if self._session is not session:
                return
            try:
                async with session.post(url, data=raw, headers=headers, timeout=timeout) as resp:
                    if resp.status == 204:
                        continue
                    text = await resp.text()
                    if resp.status >= 400:
                        logger.warning(
                            "OneBot v11 HTTP POST failed: url=%s status=%s body=%s",
                            url,
                            resp.status,
                            text[:500],
                        )
                        continue
                for action, params in self._quick_actions(event, text):
                    if self._session is not session:
                        return
                    result = await self.adapter.call_action(action, params)
                    if result["status"] == "failed":
                        logger.warning("OneBot v11 快速操作 %s 失败: %s", action, result["message"])
            except (ClientError, asyncio.TimeoutError) as exc:
                if self._session is not session:
                    return
                logger.warning("OneBot v11 HTTP POST 请求失败 %s: %s", url, exc)
            except Exception:
                logger.exception("OneBot v11 处理上报响应失败: %s", url)

    @staticmethod
    def _quick_actions(event: JsonDict, text: str) -> Iterator[tuple[str, JsonDict]]:
        if not text.strip():
            return
        try:
            op = json.loads(text)
        except json.JSONDecodeError:
            return
        if not isinstance(op, Mapping):
            return

        if event.get("request_type") == "friend" and "approve" in op:
            yield "set_friend_add_request", {
                "flag": event["flag"], "approve": op["approve"], "remark": op.get("remark", ""),
            }
            return

        message_type = event.get("message_type")
        if message_type not in ("private", "group"):
            return
        user_id, group_id = event.get("user_id"), event.get("group_id")
        content = op.get("reply")
        if isinstance(content, dict):
            content = [content]
        if isinstance(content, list):
            # 先过滤空文字段，避免自动提及把空回复变成一条单独的 @。
            content = [seg for seg in content if seg != {"type": "text", "data": {"text": ""}}]
        if isinstance(content, (str, list)) and content:
            reply = {"message": content, "auto_escape": parse_bool(op.get("auto_escape"))}
            if message_type == "private" and user_id:
                yield "send_private_msg", {"user_id": user_id, **reply}
            elif message_type == "group" and group_id is not None:
                if user_id and parse_bool(op.get("at_sender"), default=True):
                    if isinstance(content, str) and reply["auto_escape"]:
                        content = [{"type": "text", "data": {"text": content}}]
                    if isinstance(content, list):
                        reply["message"] = [{"type": "at", "data": {"qq": user_id}}, *content]
                    else:
                        reply["message"] = f"[CQ:at,qq={user_id}]{content}"
                yield "send_group_msg", {"group_id": group_id, **reply}
        if op.get("delete") is True and event.get("message_id") is not None:
            yield "delete_msg", {"message_id": event["message_id"]}
        if message_type != "group" or group_id is None or not user_id:
            return
        member = {"group_id": group_id, "user_id": user_id}
        if op.get("ban") is True:
            ban = member.copy()
            if "ban_duration" in op:
                ban["duration"] = op["ban_duration"]
            yield "set_group_ban", ban
        if op.get("kick") is True:
            yield "set_group_kick", {**member, "reject_add_request": op.get("reject_add_request", False)}

    # ------------------------------------------------------------------
    # Reverse WebSocket
    # ------------------------------------------------------------------

    def _reverse_targets(self) -> list[tuple[str, WsRole]]:
        targets: list[tuple[str, WsRole]] = []

        if self.config.ws_reverse_url:
            targets.append((self.config.ws_reverse_url, "universal"))

        if self.config.ws_reverse_api_url:
            targets.append((self.config.ws_reverse_api_url, "api"))

        if self.config.ws_reverse_event_url:
            targets.append((self.config.ws_reverse_event_url, "event"))

        return targets

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _auth_status(self, request: web.Request) -> int:
        token = self.config.access_token
        if not token:
            return 200

        auth = request.headers.get("Authorization", "")
        query_token = request.query.get("access_token", "")
        provided = bool(auth or query_token)

        if auth == f"Bearer {token}" or query_token == token:
            return 200
        return 403 if provided else 401

    def _http_post_headers(self, raw_body: bytes) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "X-Self-ID": str(self.adapter.self_id),
        }
        if self.config.secret:
            digest = hmac.new(self.config.secret.encode("utf-8"), raw_body, hashlib.sha1).hexdigest()
            headers["X-Signature"] = f"sha1={digest}"
        return headers

    def _reverse_ws_headers(self, role: WsRole) -> dict[str, str]:
        role_header = {"api": "API", "event": "Event", "universal": "Universal"}[role]
        headers = {
            "X-Self-ID": str(self.adapter.self_id),
            "X-Client-Role": role_header,
            "User-Agent": "CQHttp/4.15.0",
        }
        if self.config.access_token:
            headers["Authorization"] = f"Bearer {self.config.access_token}"
        return headers

    def _connect_event(self) -> JsonDict:
        return {
            "time": int(time.time()),
            "self_id": self.adapter.self_id,
            "post_type": "meta_event",
            "meta_event_type": "lifecycle",
            "sub_type": "connect",
        }

    @staticmethod
    def _json_response(data: Any, *, status: int = 200) -> web.Response:
        return web.Response(
            text=json.dumps(data, ensure_ascii=False),
            status=status,
            content_type="application/json",
        )

    @staticmethod
    async def _ws_send_json(ws: WebSocket, data: Any) -> None:
        await ws.send_str(json.dumps(data, ensure_ascii=False))
