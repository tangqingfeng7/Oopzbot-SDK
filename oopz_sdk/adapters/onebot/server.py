"""OneBot v11 和 v12 的 HTTP 响应、WebSocket 通信和停机清理。"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from aiohttp import ClientConnectorError, ClientSession, ClientWebSocketResponse, WSServerHandshakeError, web

from .utils import ActionResponse, failed

if TYPE_CHECKING:
    from .v11.adapter import OneBotV11Adapter
    from .v11.server import OneBotV11Server
    from .v12.adapter import OneBotV12Adapter
    from .v12.server import OneBotV12Server

logger = logging.getLogger(__name__)

# 按完整动作计量，图片经过 Base64 编码后体积增加约三分之一。
MAX_ACTION_SIZE = 16 * 1024 * 1024


def json_response(data: Any, *, status: int = 200) -> web.Response:
    return web.Response(text=json.dumps(data, ensure_ascii=False), status=status, content_type="application/json")


async def start_listener(app: web.Application, host: str, port: int) -> tuple[web.AppRunner, web.TCPSite]:
    runner = web.AppRunner(app)
    try:
        await runner.setup()
        site = web.TCPSite(runner, host=host, port=port)
        await site.start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner, site


async def close_connections(server: OneBotV11Server | OneBotV12Server) -> None:
    session, server._session = server._session, None
    if session is None:
        return
    server.adapter.remove_event_sink(server.broadcast_event)
    try:
        async with session:
            # 反向连接由 ws_connect 的上下文关闭，正向连接由服务端发起关闭握手。
            for task in server._reverse_tasks:
                task.cancel()
            forward = [ws.close() for ws in server._ws_clients if isinstance(ws, web.WebSocketResponse)]
            await asyncio.gather(*server._reverse_tasks, *forward, return_exceptions=True)
    finally:
        server._reverse_tasks.clear()
        server._ws_clients.clear()
        if server.runner is not None:
            await server.runner.cleanup()
            server.runner = None
            server.site = None


async def handle_ws_action(adapter: OneBotV11Adapter | OneBotV12Adapter, data: str | bytes) -> ActionResponse:
    try:
        payload = json.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
    except UnicodeDecodeError:
        return failed(adapter.bad_request_code, "binary payload must be utf-8 json")
    except json.JSONDecodeError:
        return failed(adapter.bad_request_code, "invalid json")
    if not isinstance(payload, dict):
        return failed(adapter.bad_request_code, "payload must be object")
    return await adapter.call_action_payload(payload)


async def reverse_ws_loop(
    session: ClientSession,
    url: str,
    serve: Callable[[ClientWebSocketResponse], Awaitable[None]],
    *,
    headers: dict[str, str],
    interval: float,
    protocols: tuple[str, ...] = (),
) -> None:
    failures = 0
    while not session.closed:
        try:
            async with session.ws_connect(
                url, headers=headers, protocols=protocols, heartbeat=30, max_msg_size=MAX_ACTION_SIZE,
            ) as ws:
                failures = 0
                await serve(ws)
        except ClientConnectorError as exc:
            failures += 1
            log = logger.warning if failures == 1 else logger.debug
            log("OneBot 反向 WebSocket 连接失败，%s 秒后重试 %s: %s", interval, url, exc.os_error)
        except WSServerHandshakeError as exc:
            logger.warning("OneBot 反向 WebSocket 握手失败 %s: HTTP %s %s", url, exc.status, exc.message)
        except Exception:
            logger.exception("OneBot 反向 WebSocket 连接异常 %s", url)
        await asyncio.sleep(interval)
