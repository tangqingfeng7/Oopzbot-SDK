"""OneBot v11 和 v12 共用的 WebSocket 动作解析和反向连接。"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Awaitable, Callable

from aiohttp import ClientConnectorError, ClientSession, ClientWebSocketResponse, WSServerHandshakeError, web

from .utils import ActionResponse, failed

if TYPE_CHECKING:
    from .v11.adapter import OneBotV11Adapter
    from .v12.adapter import OneBotV12Adapter

logger = logging.getLogger(__name__)


async def close_connections(
    session: ClientSession,
    reverse_tasks: list[asyncio.Task[None]],
    clients: Iterable[web.WebSocketResponse | ClientWebSocketResponse],
) -> None:
    # 反向连接由 ws_connect 的上下文关闭，正向连接由服务端发起关闭握手。
    for task in reverse_tasks:
        task.cancel()
    forward = [ws.close() for ws in clients if isinstance(ws, web.WebSocketResponse)]
    try:
        await asyncio.gather(*reverse_tasks, *forward, return_exceptions=True)
    finally:
        await session.close()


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
            async with session.ws_connect(url, headers=headers, protocols=protocols, heartbeat=30) as ws:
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
