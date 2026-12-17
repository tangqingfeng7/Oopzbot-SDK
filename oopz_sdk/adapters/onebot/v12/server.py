from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Mapping, TypeAlias
from uuid import uuid4

from aiohttp import (
    ClientError, ClientSession, ClientWebSocketResponse, ContentTypeError,
    WSMsgType, web,
)

from oopz_sdk.version import __version__

from ..server import close_connections, handle_ws_action, reverse_ws_loop
from ..utils import failed

JsonDict = dict[str, Any]
WebSocket: TypeAlias = web.WebSocketResponse | ClientWebSocketResponse

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class OneBotV12ServerConfig:
    """OneBot v12 通信层配置。

    v12 暂时继续使用项目原来的统一入口：
    - HTTP action: /onebot/v12/{action}
    - HTTP payload: /onebot/v12
    - WebSocket: /onebot/v12
    - HTTP webhook / reverse WebSocket: 统一事件与 action 连接
    """

    host: str = "127.0.0.1"
    port: int = 6727
    path_prefix: str = "/onebot"
    version: str = "v12"

    access_token: str = ""

    enable_http: bool = True
    enable_ws: bool = True

    webhook_urls: list[str] = field(default_factory=list)
    ws_reverse_urls: list[str] = field(default_factory=list)
    ws_reverse_reconnect_interval: float = 3.0

    send_connect_event: bool = True


class OneBotV12Server:
    """OneBot v12 server。
    """

    def __init__(
        self,
        adapter,
        config: OneBotV12ServerConfig | None = None,
    ) -> None:
        self.adapter = adapter
        self.config = config or OneBotV12ServerConfig()

        self.app = web.Application()
        self.runner: web.AppRunner | None = None
        self.site: web.TCPSite | None = None

        self._ws_clients: set[WebSocket] = set()
        self._lifecycle = asyncio.Lock()
        self._session: ClientSession | None = None
        self._reverse_tasks: list[asyncio.Task[None]] = []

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
                    "OneBot v12 server started at http://%s:%s%s",
                    self.config.host,
                    self.config.port,
                    self._base_path(),
                )

            self._session = ClientSession()
            self.adapter.add_event_sink(self.broadcast_event)
            for url in self.config.ws_reverse_urls:
                self._reverse_tasks.append(asyncio.create_task(reverse_ws_loop(
                    self._session, url, self._serve_ws,
                    headers=self._client_headers(), interval=self.config.ws_reverse_reconnect_interval,
                    protocols=("12.oopz_sdk",),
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
        base = self._base_path()

        if self.config.enable_http:
            self.app.router.add_get(base + "/status", self._handle_http_action)
            self.app.router.add_post(base + "/{action}", self._handle_http_action)
            self.app.router.add_get(base + "/{action}", self._handle_http_action)
            self.app.router.add_get(base + "/{action}/", self._handle_http_action)
            self.app.router.add_post(base + "/{action}/", self._handle_http_action)
            self.app.router.add_post(base, self._handle_http_action)

        if self.config.enable_ws:
            self.app.router.add_get(base, self._handle_ws)

    async def _handle_http_action(self, request: web.Request) -> web.Response:
        if not self._check_auth(request):
            return web.Response(status=401)

        action = request.match_info.get("action")
        if request.method in ("GET", "HEAD"):
            if action is None:
                action = "get_status"
            body = {k: v for k, v in request.query.items() if k != "access_token"}
        else:
            body = await self._read_json(request)
        if self.runner is not None and self._session is None:
            raise web.HTTPServiceUnavailable()
        if not isinstance(body, Mapping):
            return self._json_response(failed(self.adapter.bad_request_code, "request body must be object"))

        if action is None:
            return self._json_response(await self.adapter.call_action_payload(body))
        return self._json_response(await self.adapter.call_action(action, body))

    async def _handle_ws(self, request: web.Request) -> web.StreamResponse:
        if not self._check_auth(request):
            return web.Response(status=401)

        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        logger.info("OneBot v12 forward WebSocket connected")
        await self._serve_ws(ws)
        return ws

    async def _serve_ws(self, ws: WebSocket) -> None:
        # 正反向连接都先发初始状态，再接收业务事件。
        if self.config.send_connect_event:
            await ws.send_json(await self._connect_event())
            await ws.send_json(await self.adapter.status_update_event())
        if self._session is None:
            await ws.close()
            return
        self._ws_clients.add(ws)
        try:
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    logger.warning("OneBot v12 WebSocket error: %s", ws.exception())
                    break
                if msg.type not in (WSMsgType.TEXT, WSMsgType.BINARY):
                    continue
                if self._session is None:
                    break
                result = await handle_ws_action(self.adapter, msg.data)
                if ws.closed:
                    break
                await ws.send_json(result)
        finally:
            self._ws_clients.discard(ws)
            logger.info("OneBot v12 WebSocket disconnected")

    async def broadcast_event(self, event: JsonDict) -> None:
        await self._broadcast_ws(event)
        if (
            event.get("detail_type") == "status_update"
            and not event["status"]["good"]
            and self.adapter.oopz_bot.is_stopping()
        ):
            # 整体停机时离线上报先于退房，所有地址共用两秒。
            try:
                await asyncio.wait_for(self._broadcast_webhook(event), timeout=2)
            except asyncio.TimeoutError:
                logger.warning("OneBot v12 离线 Webhook 上报超时")
        else:
            await self._broadcast_webhook(event)

    async def _broadcast_ws(self, event: JsonDict) -> None:
        for ws in list(self._ws_clients):
            if self._session is None:
                return
            if ws.closed:
                self._ws_clients.discard(ws)
                continue
            try:
                await ws.send_json(event)
            except Exception:
                logger.exception("failed to send OneBot v12 event to WebSocket")
                self._ws_clients.discard(ws)

    async def _broadcast_webhook(self, event: JsonDict) -> None:
        session = self._session
        if not self.config.webhook_urls or session is None:
            return
        headers = {
            "Content-Type": "application/json",
            "X-OneBot-Version": "12",
            "X-Impl": "oopz_sdk",
            **self._client_headers(),
        }
        for url in self.config.webhook_urls:
            if self._session is not session:
                return
            try:
                async with session.post(url, json=event, headers=headers) as resp:
                    if resp.status == 204:
                        continue
                    if resp.status != 200:
                        logger.warning("OneBot v12 webhook failed: url=%s status=%s", url, resp.status)
                        continue
                    # 部分接收端用空的 200 确认收件。json() 会复用已读取的响应体。
                    if not (await resp.read()).strip():
                        continue
                    actions = await resp.json()
                if not isinstance(actions, list) or not all(isinstance(item, Mapping) for item in actions):
                    logger.warning("OneBot v12 webhook expected an action list: %s", url)
                    continue
                for action in actions:
                    if self._session is not session:
                        return
                    result = await self.adapter.call_action_payload(action)
                    if result["status"] == "failed":
                        logger.warning("OneBot v12 webhook action failed: %s", result["message"])
            except (ContentTypeError, UnicodeDecodeError, json.JSONDecodeError):
                logger.warning("Invalid OneBot v12 webhook response: %s", url)
            except (ClientError, asyncio.TimeoutError) as exc:
                if self._session is not session:
                    return
                logger.warning("OneBot v12 Webhook 请求失败 %s: %s", url, exc)
            except Exception:
                logger.exception("OneBot v12 处理上报响应失败: %s", url)

    def _base_path(self) -> str:
        prefix = "/" + str(self.config.path_prefix or "/onebot").strip("/")
        version = str(self.config.version or "").strip("/")
        return f"{prefix}/{version}" if version else prefix

    async def _connect_event(self) -> JsonDict:
        return {
            "id": f"oopz.meta.connect.{uuid4().hex}",
            "time": time.time(),
            "type": "meta",
            "detail_type": "connect",
            "sub_type": "",
            "version": await self.adapter.get_version({}),
        }

    def _client_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {
            "User-Agent": f"OneBot/12 (oopz) oopz_sdk/{__version__}",
        }
        if self.config.access_token:
            headers["Authorization"] = f"Bearer {self.config.access_token}"
        return headers

    async def _read_json(self, request: web.Request) -> Any:
        try:
            text = await request.text()
            return json.loads(text) if text.strip() else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None

    def _check_auth(self, request: web.Request) -> bool:
        token = self.config.access_token
        if not token:
            return True
        auth = request.headers.get("Authorization", "")
        if auth in {f"Bearer {token}", f"Token {token}"}:
            return True
        if request.query.get("access_token", "") == token:
            return True
        protocols = request.headers.get("Sec-WebSocket-Protocol", "")
        return token in (protocol.strip() for protocol in protocols.split(","))

    @staticmethod
    def _json_response(data: Any, *, status: int = 200) -> web.Response:
        return web.Response(
            text=json.dumps(data, ensure_ascii=False),
            status=status,
            content_type="application/json",
        )
