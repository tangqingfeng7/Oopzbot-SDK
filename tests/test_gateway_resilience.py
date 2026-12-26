"""网关收到坏事件、适配器出错或需要走代理时的行为。"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from aiohttp import web

from oopz_sdk import OopzBot, OopzConnectionError, ProxyConfig
from oopz_sdk.testing.factories import make_config
from oopz_sdk.transport.ws import WebSocketTransport


def _frame(event: int, body: object) -> str:
    return json.dumps({"event": event, "body": body})


def _message(message_id: str) -> str:
    return _frame(9, {"data": {
        "messageId": message_id, "area": "a", "channel": "c", "person": "peer", "text": "hi",
    }})


@asynccontextmanager
async def _running_bot(*frames: str):
    """连接本机网关并依次收到 frames，退出时停机。"""
    async def gateway(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.receive()  # 鉴权帧
        for frame in frames:
            await ws.send_str(frame)
        # 持续读取才会回应客户端的关闭帧。
        async for _ in ws:
            pass
        return ws

    app = web.Application()
    app.router.add_get("/", gateway)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()

    config = make_config()
    config.ws_url = f"ws://127.0.0.1:{runner.addresses[0][1]}/"
    config.warmup_self_identity = False
    bot = OopzBot(config)
    received: list[str] = []
    errors: list[Exception] = []
    done = asyncio.Event()

    @bot.on_error
    async def on_error(ctx, error):
        errors.append(error)

    @bot.on_message
    async def on_message(message, ctx):
        received.append(message.message_id)
        if message.message_id == "last":
            done.set()

    async def run() -> asyncio.Task:
        task = asyncio.create_task(bot.start())
        waiter = asyncio.create_task(done.wait())
        await asyncio.wait({task, waiter}, timeout=5, return_when=asyncio.FIRST_COMPLETED)
        waiter.cancel()
        return task

    try:
        yield bot, run, received, errors
    finally:
        await bot.stop()
        await runner.cleanup()


@pytest.mark.parametrize("bad_frame", [
    pytest.param("ping", id="not-json"),
    pytest.param(_frame(18, ""), id="empty-body"),
    pytest.param(_frame(9, {"data": "oops"}), id="message-data-not-object"),
    pytest.param(_frame(32, {"messageId": 123, "area": "a", "channel": "c"}), id="wrong-field-type"),
])
def test_bad_event_is_reported_and_skipped(bad_frame: str) -> None:
    async def scenario() -> None:
        async with _running_bot(_message("first"), bad_frame, _message("last")) as (bot, run, received, errors):
            task = await run()
            assert received == ["first", "last"]
            assert len(errors) == 1
            assert not task.done()
            assert bot.is_ready()

    asyncio.run(scenario())


def test_adapter_failure_does_not_block_other_receivers() -> None:
    class Broken:
        async def emit_event(self, event):
            raise RuntimeError("database is locked")

    class Working:
        def __init__(self) -> None:
            self.events: list[str] = []

        async def emit_event(self, event):
            self.events.append(event.message.message_id)

    async def scenario() -> None:
        async with _running_bot(_message("first"), _message("last")) as (bot, run, received, errors):
            working = Working()
            bot.add_adapter(Broken())
            bot.add_adapter(working)
            task = await run()
            assert working.events == received == ["first", "last"]
            assert [str(error) for error in errors] == ["database is locked"] * 2
            assert not task.done()

    asyncio.run(scenario())


@pytest.mark.parametrize("fields", [
    {"websocket": "{url}"},
    {"https": "{url}"},
    {"http": "http://127.0.0.1:1", "https": "http://127.0.0.1:1", "websocket": "{url}"},
], ids=["websocket", "https-fallback", "websocket-first"])
def test_gateway_connects_through_proxy(fields: dict[str, str]) -> None:
    async def scenario() -> None:
        requests: list[str] = []

        async def proxy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            requests.append((await reader.readuntil(b"\r\n\r\n")).split(b"\r\n")[0].decode())
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(proxy, "127.0.0.1", 0)
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        config = make_config()
        config.ws_url = "wss://gateway.invalid"
        config.proxy = ProxyConfig(**{key: value.format(url=url) for key, value in fields.items()})
        transport = WebSocketTransport(config)
        try:
            with pytest.raises(OopzConnectionError):
                await transport.connect()
        finally:
            await transport.close()
            server.close()
        assert requests == ["CONNECT gateway.invalid:443 HTTP/1.1"]

    asyncio.run(scenario())
