"""
原生语音后端测试。

`FakeGateway` 用 aiortc 扮演 Agora 网关：信令走本机 WebSocket，媒体真实经过
ICE、DTLS、SRTP 和 Opus 编解码，因此能确认对端真的听到了声音。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import threading
import wave
from array import array
from typing import Any
from unittest.mock import AsyncMock, call

import pytest
from aiohttp import web
from aioice.ice import get_host_addresses
from aiortc import (
    RTCCertificate,
    RTCDtlsFingerprint,
    RTCDtlsParameters,
    RTCDtlsTransport,
    RTCIceGatherer,
    RTCIceParameters,
    RTCIceTransport,
    RTCRtpReceiver,
)
from aiortc.rtcrtpparameters import (
    RTCRtpCodecParameters,
    RTCRtpDecodingParameters,
    RTCRtpReceiveParameters,
)

from oopz_sdk import OopzApiError, OopzAuthError, OopzBot, OopzConfig, OopzConnectionError
from oopz_sdk.models import ChannelSign, OperationResult, VoiceDisconnectedEvent, VoicePlayEndEvent
from oopz_sdk.testing.factories import make_config
from oopz_sdk.services.voice import create_voice_backend
from oopz_sdk.transport import agora, voice_native
from oopz_sdk.transport.agora import AgoraError
from oopz_sdk.transport.voice_audio import (
    FRAME_BYTES,
    SILENCE,
    AudioDecodeError,
    AudioPlayer,
)
from oopz_sdk.transport.voice_browser import BrowserVoiceTransport
from oopz_sdk.transport.voice_native import NativeVoiceTransport

needs_network = pytest.mark.skipif(
    not get_host_addresses(use_ipv4=True, use_ipv6=False), reason="ICE 需要一个非回环网卡地址"
)


def tone(seconds: float, *, rate: int = 44100, frequency: float = 440.0) -> bytes:
    """生成单声道正弦波 WAV。"""
    samples = array(
        "h",
        (int(12000 * math.sin(2 * math.pi * frequency * i / rate)) for i in range(int(rate * seconds))),
    )
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(samples.tobytes())
    return out.getvalue()


def peak(pcm: bytes) -> int:
    return max(map(abs, array("h", pcm)), default=0)


def crossings(pcm: bytes) -> int:
    """左声道由负变正的次数，等于包含的波形周期数。"""
    left = array("h", pcm)[::2]
    return sum(a < 0 <= b for a, b in zip(left, left[1:]))


async def wait_until(condition, timeout: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "等待超时"
        await asyncio.sleep(0.02)


class FakeGateway:
    """最小的 Agora 网关，行为按网页端抓包编写。"""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.sockets: list[web.WebSocketResponse] = []
        self.heard: list[bytes] = []
        self.join_errors: list[int] = []
        self.publish_errors: list[int] = []
        self.unpublish_delay = 0.0
        self.port = 0

    def sent(self, kind: str) -> list[dict[str, Any]]:
        return [m.get("_message") or {} for m in self.messages if m["_type"] == kind]

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/", self._handle)
        self._runner = web.AppRunner(app, shutdown_timeout=0.1)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for ws in self.sockets:
            await ws.close()
        await self._runner.cleanup()

    async def _handle(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.append(ws)
        gatherer = RTCIceGatherer(iceServers=[])
        await gatherer.gather()
        ice = RTCIceTransport(gatherer)
        dtls = RTCDtlsTransport(ice, [RTCCertificate.generateCertificate()])
        tasks: list[asyncio.Task] = []
        receivers: dict[int, RTCRtpReceiver] = {}
        try:
            async for msg in ws:
                data = json.loads(msg.data)
                self.messages.append(data)
                kind, body, reply = data["_type"], data.get("_message") or {}, {}
                errors = {"join_v3": self.join_errors, "publish": self.publish_errors}.get(kind)
                if errors:
                    await ws.send_json(
                        {"_id": data["_id"], "_result": "failed", "_message": {"error_code": errors.pop(0)}}
                    )
                    continue
                if kind == "join_v3":
                    reply = self._join_reply(ice, dtls)
                    tasks.append(asyncio.create_task(self._connect(ice, dtls, body["ortc"])))
                elif kind == "publish":
                    ssrc = body["ortc"][0]["ssrcs"][0]["ssrcId"]
                    receivers[ssrc] = receiver = RTCRtpReceiver("audio", dtls)
                    tasks.append(asyncio.create_task(self._listen(receiver, ssrc)))
                elif kind == "unpublish":
                    await asyncio.sleep(self.unpublish_delay)
                    await receivers.pop(body["ortc"][0]["ssrcs"][0]["ssrcId"]).stop()
                await ws.send_json({"_id": data["_id"], "_result": "success", "_message": reply})
        finally:
            for task in tasks:
                task.cancel()
            for receiver in receivers.values():
                await receiver.stop()
            await dtls.stop()
            await ice.stop()
        return ws

    @staticmethod
    def _join_reply(ice: RTCIceTransport, dtls: RTCDtlsTransport) -> dict[str, Any]:
        local = ice.iceGatherer.getLocalParameters()
        fingerprint = dtls.getLocalParameters().fingerprints[0]
        return {
            "uid": 1234,
            "ortc": {
                "cname": "gateway",
                "iceParameters": {
                    "iceUfrag": local.usernameFragment,
                    "icePwd": local.password,
                    "candidates": [
                        {
                            "foundation": "udpcandidate",
                            "ip": c.ip,
                            "port": c.port,
                            "priority": c.priority,
                            "protocol": "udp",
                            "type": "host",
                        }
                        for c in ice.iceGatherer.getLocalCandidates()
                    ],
                },
                "dtlsParameters": {
                    "role": "client",
                    "fingerprints": [
                        {"algorithm": fingerprint.algorithm, "fingerprint": fingerprint.value}
                    ],
                },
                "rtpCapabilities": {
                    "sendrecv": {
                        "audioCodecs": agora.RTP_CAPABILITIES["sendrecv"]["audioCodecs"],
                        "audioExtensions": agora.RTP_CAPABILITIES["sendrecv"]["audioExtensions"],
                    }
                },
            },
        }

    @staticmethod
    async def _connect(ice: RTCIceTransport, dtls: RTCDtlsTransport, ortc: dict[str, Any]) -> None:
        remote = ortc["iceParameters"]
        await ice.start(
            RTCIceParameters(usernameFragment=remote["iceUfrag"], password=remote["icePwd"])
        )
        dtls._set_role("client")
        await dtls.start(
            RTCDtlsParameters(
                fingerprints=[
                    RTCDtlsFingerprint(algorithm=f["hashFunction"], value=f["fingerprint"])
                    for f in ortc["dtlsParameters"]["fingerprints"]
                ]
            )
        )

    async def _listen(self, receiver: RTCRtpReceiver, ssrc: int) -> None:
        # RTCRtpReceiver 由 RTCPeerConnection 使用时才会自动建 track。
        from aiortc.rtcrtpreceiver import RemoteStreamTrack

        receiver._track = RemoteStreamTrack(kind="audio")
        await receiver.receive(
            RTCRtpReceiveParameters(
                codecs=[
                    RTCRtpCodecParameters(
                        mimeType="audio/opus", clockRate=48000, channels=2, payloadType=111
                    )
                ],
                encodings=[RTCRtpDecodingParameters(ssrc=ssrc, payloadType=111)],
            )
        )
        while True:
            frame = await receiver._track.recv()
            self.heard.append(bytes(frame.planes[0])[: frame.samples * 4])


class Room:
    """已连上假网关的语音后端。"""

    def __init__(self, gateway: FakeGateway, backend: NativeVoiceTransport):
        self.gateway = gateway
        self.backend = backend

    async def join(self) -> bool:
        return await self.backend.join(
            app_id=0, token="token", room_id="room", uid="1234", oopz_uid="oopz-uid"
        )


def run_in_room(monkeypatch, scenario) -> None:
    async def choose_server(self) -> dict[str, Any]:
        return {"addresses": [{"ip": "gateway", "port": 1}], "ap_response": {"code": 0}}

    async def main() -> None:
        gateway = FakeGateway()
        await gateway.start()
        monkeypatch.setattr(agora.AgoraSession, "_choose_server", choose_server)
        monkeypatch.setattr(
            agora, "gateway_urls", lambda address: ([f"ws://127.0.0.1:{gateway.port}/"], [])
        )
        monkeypatch.setattr(voice_native, "RECONNECT_DELAYS", (0, 0.1, 0.1))
        backend = NativeVoiceTransport(OopzConfig())
        try:
            await scenario(Room(gateway, backend))
        finally:
            await backend.close()
            await gateway.stop()
        assert not any(t.name == "oopz-voice" for t in threading.enumerate())

    asyncio.run(asyncio.wait_for(main(), 60))


@needs_network
def test_play_reaches_the_gateway_as_audible_tone(monkeypatch) -> None:
    async def scenario(room: Room) -> None:
        assert await room.join()
        assert await room.backend.get_state() == "joined"

        result = await room.backend.play_bytes(tone(1.5))
        assert result["ok"], result
        assert result["duration"] == pytest.approx(1.5, abs=0.05)
        assert result["agoraUid"] == 1234
        assert await room.backend.get_state() == "playing"

        # 播完后自动取消发布，回到 joined
        await wait_until(lambda: room.gateway.sent("unpublish"))
        assert await room.backend.get_state() == "joined"

        loud = [pcm for pcm in room.gateway.heard if peak(pcm) > 6000]
        assert len(loud) * 0.02 == pytest.approx(1.5, abs=0.25)
        middle = b"".join(loud[10:60])  # 恰好 1 秒
        assert crossings(middle) == pytest.approx(440, abs=5)

        join = room.gateway.sent("join_v3")[0]
        assert (join["channel_key"], join["channel_name"], join["role"]) == ("token", "room", "host")
        publish, unpublish = room.gateway.sent("publish")[0], room.gateway.sent("unpublish")[0]
        assert publish["ortc"][0]["ssrcs"] == unpublish["ortc"][0]["ssrcs"]

    run_in_room(monkeypatch, scenario)


@needs_network
def test_identity_payload_matches_web_client(monkeypatch) -> None:
    async def scenario(room: Room) -> None:
        await room.join()
        assert await room.backend.send_identity("oopz-uid", "1234")
        assert await room.backend.set_voice_state(mic_muted=True, speaker_muted=True)
        payloads = [
            json.loads(base64.b64decode(m["payload"])) for m in room.gateway.sent("data_stream")
        ]
        assert payloads[0] == {"m": 0, "uid": "oopz-uid", "cid": 1234, "hm": 0}
        assert payloads[-1] == {"m": 1, "uid": "oopz-uid", "cid": 1234, "hm": 1}

    run_in_room(monkeypatch, scenario)


def voice_bot(backend) -> OopzBot:
    bot = OopzBot(make_config())
    bot.voice.backend = backend
    bot.channels.enter_channel = AsyncMock(return_value=ChannelSign(roomId="room", supplierSign="token"))
    bot.channels.leave_voice_channel = AsyncMock(return_value=OperationResult(ok=True))
    bot.channels.get_voice_channel_for_user = AsyncMock(return_value=None)
    return bot


@needs_network
def test_play_end_and_bot_shutdown(monkeypatch) -> None:
    async def scenario(room: Room) -> None:
        bot = voice_bot(room.backend)
        ended = asyncio.Event()
        events = []

        @bot.on_voice_play_end
        async def on_end(ctx, event):
            events.append((ctx.bot, event))
            ended.set()

        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            assert (await bot.voice.play_bytes(tone(1.5)))["ok"]
            # 切歌时上一首已停止，但网关还没确认取消发布。
            room.gateway.unpublish_delay = 0.35
            assert (await bot.voice.play_bytes(tone(0.5)))["ok"]
            room.gateway.unpublish_delay = 0.0
            assert await bot.voice.pause()
            await asyncio.sleep(0.6)
            assert not events
            assert await bot.voice.resume()
            await asyncio.wait_for(ended.wait(), 5)
            assert len(events) == 1
            owner, event = events[0]
            assert owner is bot and isinstance(event, VoicePlayEndEvent)
            assert (event.area, event.channel) == ("a", "c")
            assert event.duration == pytest.approx(0.5, abs=0.05)
            assert (await bot.voice.play_bytes(tone(1.0)))["ok"]
            await bot.voice.stop()
            await asyncio.sleep(0.3)
            assert len(events) == 1
        finally:
            await bot.stop()
        assert bot.voice.current_sign is None
        bot.channels.leave_voice_channel.assert_awaited_once_with(area="a", channel="c", target=bot.config.person_uid)

    run_in_room(monkeypatch, scenario)


@needs_network
@pytest.mark.parametrize("action", ["cancel", "join"])
def test_close_while_unpublishing_finishes_before_reuse(monkeypatch, action) -> None:
    async def scenario(room: Room) -> None:
        bot = voice_bot(room.backend)
        voice = bot.voice
        try:
            await voice.join(area="a", channel="old", rtc_uid=1234)
            assert (await voice.play_bytes(tone(5)))["ok"]
            room.gateway.unpublish_delay = 0.35
            closing = asyncio.create_task(voice.close())
            await wait_until(lambda: room.gateway.sent("unpublish"))
            if action == "cancel":
                closing.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await closing
                assert not room.backend.available
                assert await voice.get_state() == "idle"
            else:
                _, sign = await asyncio.gather(closing, voice.join(area="a", channel="new", rtc_uid=1234))
                assert sign is voice.current_sign
                assert await voice.get_state() == "joined"
            bot.channels.leave_voice_channel.assert_awaited_once_with(
                area="a", channel="old", target=bot.config.person_uid,
            )
        finally:
            await bot.stop()

    run_in_room(monkeypatch, scenario)


def test_stop_cancelled_during_play_end_cleanup_closes_backend() -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        bot.voice.backend.get_state.return_value = "joined"
        bot.voice.backend.play_bytes.return_value = {"ok": True, "duration": 1}
        started, cleaning = asyncio.Event(), asyncio.Event()

        @bot.on_voice_play_end
        async def finished(ctx, event):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await asyncio.Event().wait()

        await bot.voice.join(area="a", channel="c", rtc_uid=1234)
        await bot.voice.play_bytes(b"track")
        await asyncio.wait_for(started.wait(), 2)
        stopping = asyncio.create_task(bot.stop())
        await asyncio.wait_for(cleaning.wait(), 2)
        stopping.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(stopping, 2)
        bot.voice.backend.close.assert_awaited_once()
        bot.channels.leave_voice_channel.assert_awaited_once()
        assert not bot.voice._room_tasks and not bot.is_stopping()

    asyncio.run(main())


@needs_network
def test_stop_during_track_switch_suppresses_play_end(monkeypatch) -> None:
    async def scenario(room: Room):
        bot = voice_bot(room.backend)
        ended = AsyncMock()
        bot.on_voice_play_end(ended)
        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            assert (await bot.voice.play_bytes(tone(8)))["ok"]
            room.gateway.unpublish_delay = 0.35
            switch = asyncio.create_task(bot.voice.play_bytes(tone(5)))
            await wait_until(lambda: room.gateway.sent("unpublish"))
            await bot.voice.stop()
            assert await switch == {"ok": False, "error": "superseded"}
            await asyncio.sleep(0.4)
            assert await bot.voice.get_state() == "joined"
            ended.assert_not_awaited()
        finally:
            await bot.stop()

    run_in_room(monkeypatch, scenario)


@needs_network
def test_disconnect_cancels_download_in_play_end_handler(monkeypatch) -> None:
    async def scenario(room: Room):
        bot = voice_bot(room.backend)
        downloading = asyncio.Event()
        disconnected = asyncio.Event()
        callbacks = []

        async def download(url, proxy):
            downloading.set()
            await asyncio.Event().wait()

        @bot.on_voice_play_end
        async def play_next(ctx, event):
            callbacks.append(asyncio.current_task())
            await bot.voice.play_url("https://example.test/next.wav")

        @bot.on_voice_disconnected
        async def lost(ctx, event):
            disconnected.set()

        monkeypatch.setattr("oopz_sdk.services.voice.download_audio", download)
        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            assert (await bot.voice.play_bytes(tone(0.5)))["ok"]
            await asyncio.wait_for(downloading.wait(), 4)
            await room.gateway.sockets[-1].send_json({"_type": "on_notification", "_message": {"code": 2003}})
            await asyncio.wait_for(disconnected.wait(), 3)
            assert callbacks[0].cancelled()
            assert bot.voice.current_sign is None
            assert len(room.gateway.sent("publish")) == 1
        finally:
            await bot.stop()

    run_in_room(monkeypatch, scenario)


@needs_network
def test_play_end_during_download_and_failed_publish(monkeypatch) -> None:
    async def scenario(room: Room) -> None:
        bot = voice_bot(room.backend)
        durations = asyncio.Queue()

        @bot.on_voice_play_end
        async def finished(ctx, event):
            durations.put_nowait(event.duration)

        async def download(url, proxy):
            assert await asyncio.wait_for(durations.get(), 4) == pytest.approx(0.5, abs=0.05)
            return tone(8), "audio/wav"

        monkeypatch.setattr("oopz_sdk.services.voice.download_audio", download)
        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            assert (await bot.voice.play_bytes(tone(0.5)))["ok"]
            assert (await bot.voice.play_url("https://example.test/music.wav"))["ok"]
            room.gateway.publish_errors.append(2031)
            result = await bot.voice.play_bytes(tone(1))
            assert not result["ok"] and "2031" in result["error"]
            assert await bot.voice.get_state() == "joined"
            await asyncio.sleep(0.4)
            assert durations.empty()
        finally:
            await bot.stop()

    run_in_room(monkeypatch, scenario)


@needs_network
@pytest.mark.parametrize("delay", ["decode", "broadcast"])
def test_previous_track_finishes_before_decode_failure(monkeypatch, delay) -> None:
    async def scenario(room: Room) -> None:
        bot = voice_bot(room.backend)
        ended = asyncio.Queue()
        bot.on_voice_play_end(lambda ctx, event: ended.put_nowait(event.duration))
        original_open = AudioPlayer.open
        decoding, release = threading.Event(), threading.Event()

        async def slow_open(source):
            decoding.set()
            await wait_until(release.is_set)
            return await original_open(source)

        async def broadcast():
            await wait_until(release.is_set)
            return True

        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            if delay == "decode":
                assert (await bot.voice.play_bytes(tone(0.7)))["ok"]
                monkeypatch.setattr(AudioPlayer, "open", slow_open)
                switch = asyncio.create_task(bot.voice.play_bytes(b"invalid audio"))
                await wait_until(decoding.is_set)
                await wait_until(lambda: room.gateway.sent("unpublish"), timeout=4)
                release.set()
                assert not (await switch)["ok"]
            else:
                monkeypatch.setattr(room.backend, "_broadcast_state", broadcast)
                playing = asyncio.create_task(bot.voice.play_bytes(tone(0.7)))
                await wait_until(lambda: room.gateway.sent("unpublish"), timeout=4)
                assert not (await bot.voice.play_bytes(b"invalid audio"))["ok"]
                release.set()
                assert (await playing)["ok"]
            assert await asyncio.wait_for(ended.get(), 2) == pytest.approx(0.7, abs=0.05)
            assert len(room.gateway.sent("publish")) == 1
        finally:
            release.set()
            await bot.stop()

    run_in_room(monkeypatch, scenario)


@pytest.mark.parametrize("action", ["leave", "switch_room", "disconnect"])
def test_play_end_handler_stays_in_its_room(action) -> None:
    async def main():
        backend = AsyncMock()
        backend.play_bytes.return_value = {"ok": True, "duration": 1}
        backend.get_state.return_value = "joined"
        bot = voice_bot(backend)
        waiting, cancelled, disconnected = asyncio.Event(), asyncio.Event(), asyncio.Event()

        @bot.on_voice_disconnected
        async def lost(ctx, event):
            disconnected.set()

        @bot.on_voice_play_end
        async def play_next(ctx, event):
            waiting.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        try:
            await bot.voice.join(area="a", channel="old", rtc_uid=1234)
            await bot.voice.play_bytes(b"track")
            await asyncio.wait_for(waiting.wait(), 2)
            if action == "leave":
                await bot.voice.leave()
            elif action == "switch_room":
                await bot.voice.join(area="a", channel="new", rtc_uid=1234)
            else:
                backend.get_state.return_value = "idle"
                await asyncio.wait_for(disconnected.wait(), 2)
            assert cancelled.is_set()
        finally:
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("action", ["cancel", "disconnect", "command"])
def test_voice_example_stops_queue(monkeypatch, tmp_path, action) -> None:
    from examples import voice_join_and_play

    async def main():
        bot = voice_bot(AsyncMock())
        bot.person.get_self_detail = AsyncMock(return_value=type("Profile", (), {"pid": 1234})())
        playing, stopped = asyncio.Event(), asyncio.Event()

        async def gateway():
            await bot.dispatcher.dispatch("ready", None, bot._make_context())
            if action == "command":
                for channel in ("elsewhere", "text"):
                    data = {
                        "area": "a", "channel": channel, "person": bot.config.person_uid,
                        "text": "加入语音", "messageId": channel,
                    }
                    await bot._handle_ws_message(json.dumps({"event": 9, "body": {"data": data}}))
                    if channel == "elsewhere":
                        await asyncio.sleep(0)
                        bot.channels.enter_channel.assert_not_awaited()
            await stopped.wait()

        async def play_file(*args, **kwargs):
            if playing.is_set():
                bot.voice.backend.get_state.return_value = "idle"
                return {"ok": False, "error": "not joined"}
            playing.set()
            return {"ok": True, "duration": 30}

        bot.voice.backend.play_file.side_effect = play_file
        bot.ws.send_subscribe_area_events = AsyncMock()
        bot.ws.start = gateway
        bot.ws.stop = AsyncMock(side_effect=stopped.set)

        async def config_from_env(*, ignore_self_messages):
            bot.config.ignore_self_messages = ignore_self_messages
            return bot.config

        monkeypatch.setenv("OOPZ_AREA_ID", "a")
        monkeypatch.setenv("OOPZ_CHANNEL_ID", "text")
        monkeypatch.setenv("OOPZ_VOICE_CHANNEL_ID", "c")
        monkeypatch.setattr(voice_join_and_play, "OopzBot", lambda config: bot)
        monkeypatch.setattr(OopzConfig, "from_env_async", config_from_env)
        track = tmp_path / "first.wav"
        track.write_bytes(tone(0.1))
        bot.voice.backend.get_state.return_value = "joined"
        task = asyncio.create_task(voice_join_and_play.main([str(track)] * 3, on_command=action == "command"))
        await asyncio.wait_for(playing.wait(), 2)
        if action in ("cancel", "command"):
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
            bot.voice.backend.play_file.assert_awaited_once()
            bot.channels.leave_voice_channel.assert_awaited_once()
        else:
            await asyncio.wait_for(task, 2)
            assert bot.voice.backend.play_file.await_count == 2
            bot.channels.leave_voice_channel.assert_not_awaited()
        assert stopped.is_set()

    asyncio.run(main())


@pytest.mark.parametrize("action", ["stop", "switch_room", "play_file", "play_bytes", "play_url", "removed", "missing"])
def test_pending_download_cannot_restart_playback(monkeypatch, tmp_path, action) -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        voice = bot.voice
        voice.backend.play_bytes.return_value = voice.backend.play_file.return_value = {"ok": True, "duration": 5}
        started = asyncio.Event()
        release = asyncio.Event()

        async def download(url, proxy):
            if url.endswith("old"):
                started.set()
                await release.wait()
                return b"old", "audio/wav"
            return b"new", "audio/wav"

        monkeypatch.setattr("oopz_sdk.services.voice.download_audio", download)
        try:
            await voice.join(area="a", channel="c", rtc_uid=1234)
            pending = asyncio.create_task(voice.play_url("https://example.test/old"))
            await asyncio.wait_for(started.wait(), 2)
            if action == "stop":
                await voice.stop()
            elif action == "switch_room":
                await voice.leave()
                await voice.join(area="a", channel="other", rtc_uid=1234)
            elif action == "removed":
                body = {"area": "a", "channel": "c", "persons": [bot.config.person_uid]}
                await bot._handle_ws_message(json.dumps({"event": 19, "body": json.dumps(body)}))
            elif action == "play_url":
                await voice.play_url("https://example.test/new")
            elif action == "play_file":
                track = tmp_path / "song.wav"
                track.write_bytes(tone(0.1))
                await voice.play_file(str(track))
            elif action == "missing":
                with pytest.raises(FileNotFoundError):
                    await voice.play_file(str(tmp_path / "missing.wav"))
                release.set()
                assert (await pending)["ok"]
                assert voice.backend.play_bytes.await_args.args == (b"old",)
                return
            else:
                await voice.play_bytes(b"new")
            release.set()
            assert await pending == {"ok": False, "error": "superseded"}
            if action in ("play_bytes", "play_url"):
                voice.backend.play_bytes.assert_awaited_once()
                assert voice.backend.play_bytes.await_args.args == (b"new",)
            else:
                voice.backend.play_bytes.assert_not_awaited()
        finally:
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("switch", ["success", "decode_error", "publish_error", "cancel"])
def test_late_play_result_keeps_duration_of_last_published_track(switch) -> None:
    async def main():
        backend = AsyncMock(spec=NativeVoiceTransport)
        backend.last_finished = None
        bot = voice_bot(backend)
        published, release = asyncio.Event(), asyncio.Event()
        ended = asyncio.Queue()

        async def play(data, **kwargs):
            if data == b"first":
                published.set()
                await release.wait()
                return {"ok": True, "duration": 10}
            if switch == "success":
                return {"ok": True, "duration": 20}
            if switch != "decode_error":
                backend.get_state.return_value = "joined"
                backend.get_status.return_value = {"state": "joined", "hasTrack": False}
                if switch == "cancel":
                    raise asyncio.CancelledError
                return {"ok": False, "error": "publish failed"}
            return {"ok": False, "error": "cannot decode audio"}

        backend.play_bytes.side_effect = play
        backend.get_state.return_value = "playing"
        backend.get_status.return_value = {"state": "playing", "hasTrack": True, "duration": 10}
        bot.on_voice_play_end(lambda ctx, event: ended.put_nowait(event.duration))
        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            first = asyncio.create_task(bot.voice.play_bytes(b"first"))
            await asyncio.wait_for(published.wait(), 2)
            if switch == "cancel":
                with pytest.raises(asyncio.CancelledError):
                    await bot.voice.play_bytes(b"second")
            else:
                assert (await bot.voice.play_bytes(b"second"))["ok"] == (switch == "success")
            assert backend.get_status.await_count == (0 if switch == "success" else 1)
            release.set()
            if switch != "decode_error":
                assert await first == {"ok": False, "error": "superseded"}
            else:
                assert await first == {"ok": True, "duration": 10}
            backend.get_state.return_value = "joined"
            if switch in ("publish_error", "cancel"):
                assert bot.voice._playing_duration is None
                assert not bot.voice._pending_plays
            else:
                backend.last_finished = (2, 20) if switch == "success" else (1, 10)
                assert await asyncio.wait_for(ended.get(), 2) == (20 if switch == "success" else 10)
        finally:
            await bot.stop()

    asyncio.run(main())


@needs_network
def test_failed_publish_during_previous_track_broadcast(monkeypatch) -> None:
    async def scenario(room: Room) -> None:
        bot = voice_bot(room.backend)
        published, release = threading.Event(), threading.Event()
        ended = AsyncMock()
        bot.on_voice_play_end(ended)

        async def broadcast():
            published.set()
            await wait_until(release.is_set)
            return True

        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            monkeypatch.setattr(room.backend, "_broadcast_state", broadcast)
            first = asyncio.create_task(bot.voice.play_bytes(tone(5)))
            await wait_until(published.is_set)
            room.gateway.publish_errors.append(2031)
            second = await bot.voice.play_bytes(tone(1))
            assert not second["ok"] and "2031" in second["error"]
            release.set()
            assert await first == {"ok": False, "error": "superseded"}
            assert await bot.voice.get_state() == "joined"
            await asyncio.sleep(0.3)
            ended.assert_not_awaited()
        finally:
            release.set()
            await bot.stop()

    run_in_room(monkeypatch, scenario)


@needs_network
@pytest.mark.parametrize("finish", ["neither", "first", "second"])
def test_cancel_during_broadcast_keeps_published_track_duration(monkeypatch, finish) -> None:
    async def scenario(room: Room) -> None:
        bot = voice_bot(room.backend)
        ended = asyncio.Queue()
        bot.on_voice_play_end(lambda ctx, event: ended.put_nowait(event.duration))
        broadcasting = threading.Event()

        async def broadcast():
            broadcasting.set()
            await asyncio.Event().wait()

        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            assert (await bot.voice.play_bytes(tone(0.7 if finish == "first" else 5)))["ok"]
            if finish == "first":
                original_open = AudioPlayer.open
                old = room.backend._player

                async def open_after_end(source):
                    await old.finished.wait()
                    return await original_open(source)

                monkeypatch.setattr(AudioPlayer, "open", open_after_end)
            monkeypatch.setattr(room.backend, "_broadcast_state", broadcast)
            switch = asyncio.create_task(bot.voice.play_bytes(tone(1.2)))
            await wait_until(broadcasting.is_set)
            if finish == "second":
                await wait_until(lambda: room.backend._player is None, timeout=4)
            switch.cancel()
            with pytest.raises(asyncio.CancelledError):
                await switch
            assert await bot.voice.get_state() == ("joined" if finish == "second" else "playing")
            assert await asyncio.wait_for(ended.get(), 4) == pytest.approx(1.2, abs=0.05)
            assert ended.empty()
        finally:
            await bot.stop()

    run_in_room(monkeypatch, scenario)


@needs_network
def test_short_track_finishes_between_polls_before_broadcast_cancel(monkeypatch) -> None:
    async def scenario(room: Room) -> None:
        bot = voice_bot(room.backend)
        ended = asyncio.Queue()
        bot.on_voice_play_end(lambda ctx, event: ended.put_nowait(event.duration))
        poll = asyncio.Event()
        get_state = room.backend.get_state
        decoding = threading.Event()

        async def next_poll():
            await poll.wait()
            return await get_state()

        async def broadcast():
            await asyncio.Event().wait()

        async def decode(source):
            decoding.set()
            await asyncio.Event().wait()

        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            monkeypatch.setattr(room.backend, "get_state", next_poll)
            monkeypatch.setattr(room.backend, "_broadcast_state", broadcast)
            playing = asyncio.create_task(bot.voice.play_bytes(tone(0.08)))
            await wait_until(lambda: room.gateway.sent("unpublish"), timeout=4)
            poll.set()
            playing.cancel()
            with pytest.raises(asyncio.CancelledError):
                await playing
            assert await asyncio.wait_for(ended.get(), 2) == pytest.approx(0.08, abs=0.01)

            # 取消下一首解码不能重复通知已经上报的短音轨。
            monkeypatch.setattr(AudioPlayer, "open", decode)
            following = asyncio.create_task(bot.voice.play_bytes(tone(0.5)))
            await wait_until(decoding.is_set)
            following.cancel()
            with pytest.raises(asyncio.CancelledError):
                await following
            await asyncio.sleep(0.3)
            assert ended.empty()
        finally:
            poll.set()
            await bot.stop()

    run_in_room(monkeypatch, scenario)


@needs_network
@pytest.mark.parametrize("published", [False, True])
def test_cancel_switch_while_first_track_is_still_broadcasting(monkeypatch, published) -> None:
    async def scenario(room: Room) -> None:
        bot = voice_bot(room.backend)
        ended = asyncio.Queue()
        bot.on_voice_play_end(lambda ctx, event: ended.put_nowait(event.duration))
        first_sent, switching, release = threading.Event(), threading.Event(), threading.Event()

        async def broadcast():
            if not first_sent.is_set():
                first_sent.set()
                await wait_until(release.is_set)
            else:
                switching.set()
                await asyncio.Event().wait()

        async def decoding(source):
            switching.set()
            await asyncio.Event().wait()

        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            monkeypatch.setattr(room.backend, "_broadcast_state", broadcast)
            first = asyncio.create_task(bot.voice.play_bytes(tone(5 if published else 1.2)))
            await wait_until(first_sent.is_set)
            if not published:
                monkeypatch.setattr(AudioPlayer, "open", decoding)
            switch = asyncio.create_task(bot.voice.play_bytes(tone(0.7)))
            await wait_until(switching.is_set)
            switch.cancel()
            with pytest.raises(asyncio.CancelledError):
                await switch
            expected = 0.7 if published else 1.2
            assert await asyncio.wait_for(ended.get(), 3) == pytest.approx(expected, abs=0.05)
            release.set()
            result = await first
            assert result["ok"] is not published
            if published:
                assert result["error"] == "superseded"
            await asyncio.sleep(0.3)
            assert ended.empty()
        finally:
            release.set()
            await bot.stop()

    run_in_room(monkeypatch, scenario)


@needs_network
def test_cancelled_switch_does_not_report_natural_end(monkeypatch) -> None:
    async def scenario(room: Room) -> None:
        bot = voice_bot(room.backend)
        ended = AsyncMock()
        bot.on_voice_play_end(ended)
        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            assert (await bot.voice.play_bytes(tone(5)))["ok"]
            player = room.backend._player
            assert player is not None
            decoding = player._fill_task
            assert decoding is not None
            room.gateway.unpublish_delay = 0.6
            switch = asyncio.create_task(bot.voice.play_bytes(tone(1)))
            await wait_until(lambda: any(msg["_type"] == "unpublish" for msg in room.gateway.messages))
            switch.cancel()
            with pytest.raises(asyncio.CancelledError):
                await switch
            assert await bot.voice.get_state() == "joined"
            await asyncio.sleep(0.4)
            ended.assert_not_awaited()
            assert decoding.done() and player._decoder is None
        finally:
            await bot.stop()

    run_in_room(monkeypatch, scenario)


def test_superseded_join_preserves_auth_error_and_new_room() -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        first = asyncio.Event()
        error = OopzAuthError("login expired", status_code=401)

        async def enter(*, channel, **kwargs):
            if channel == "old":
                first.set()
                raise error
            return ChannelSign(roomId=channel, supplierSign="token")

        bot.channels.enter_channel.side_effect = enter
        try:
            old = asyncio.create_task(bot.voice.join(area="a", channel="old", rtc_uid=1234))
            await first.wait()
            new = await bot.voice.join(area="a", channel="new", rtc_uid=1234)
            with pytest.raises(OopzAuthError) as raised:
                await old
            assert raised.value is error
            assert bot.voice.current_sign is new
            assert new.rtc_channel_name == "new"
            bot.channels.leave_voice_channel.assert_not_awaited()
        finally:
            await bot.stop()

    asyncio.run(main())


def test_leave_preserves_backend_error_when_platform_also_fails() -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        await bot.voice.join(area="a", channel="c", rtc_uid=1234)
        error = OopzConnectionError("backend failed")
        bot.voice.backend.leave.side_effect = error
        bot.channels.leave_voice_channel.side_effect = OopzApiError("platform failed")
        with pytest.raises(OopzConnectionError) as raised:
            await bot.voice.leave()
        assert raised.value is error
        bot.channels.leave_voice_channel.assert_awaited_once()
        assert bot.voice.current_sign is None and not bot.voice._room_tasks
        await bot.stop()

    asyncio.run(main())


async def pause_at(operation, request):
    """让请求停在指定的异步调用，下一次调用恢复原行为。"""
    started = asyncio.Event()
    response = asyncio.get_running_loop().create_future()

    async def wait(*args, **kwargs):
        started.set()
        return await response

    operation.side_effect = wait
    task = asyncio.create_task(request)
    await asyncio.wait_for(started.wait(), 2)
    operation.side_effect = None
    return task, response


@pytest.mark.parametrize("last", ["joined", "failed", "leave", "close"])
def test_superseded_join_cannot_resume_after_room_cleanup(last) -> None:
    async def main():
        backend = AsyncMock()
        bot = voice_bot(backend)
        voice = bot.voice

        one, _ = await pause_at(backend.join, voice.join(area="a", channel="c1", rtc_uid=1234))
        two, left = await pause_at(bot.channels.leave_voice_channel, voice.join(area="a", channel="c2", rtc_uid=1234))

        async def enter(*, channel, **kwargs):
            assert two.done()
            return ChannelSign(roomId=channel, supplierSign="token")

        bot.channels.enter_channel.side_effect = enter
        try:
            with pytest.raises(OopzConnectionError, match="during join"):
                await one
            if last == "failed":
                backend.join.side_effect = RuntimeError("cannot connect")
            if last in ("close", "leave"):
                final = asyncio.create_task(getattr(voice, last)())
            else:
                final = asyncio.create_task(voice.join(area="a", channel="c3", rtc_uid=1234))
            await asyncio.sleep(0)
            assert not final.done()
            bot.channels.enter_channel.assert_awaited_once()
            left.set_result(OperationResult(ok=True))
            with pytest.raises(OopzConnectionError, match="during join"):
                await asyncio.wait_for(two, 2)
            if last == "failed":
                with pytest.raises(RuntimeError, match="cannot connect"):
                    await final
                assert [call.kwargs["channel"] for call in bot.channels.leave_voice_channel.await_args_list] == ["c1", "c3"]
            elif last == "joined":
                assert await final is voice.current_sign
                assert voice.current_sign.rtc_channel_name == "c3"
                tasks = set(voice._room_tasks)
                assert len(tasks) == 2
                await voice.leave()
                assert all(t.done() for t in tasks)
            else:
                await final
                bot.channels.leave_voice_channel.assert_awaited_once()
            assert "c2" not in [call.kwargs["channel"] for call in bot.channels.enter_channel.await_args_list]
            assert voice.current_sign is None
        finally:
            left.cancel()
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("code", [19, 20])
def test_switch_room_accepts_presence_before_enter_response(code) -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        lost = AsyncMock()
        bot.on_voice_disconnected(lost)
        entering, release = asyncio.Event(), asyncio.Event()

        async def enter(**kwargs):
            entering.set()
            await release.wait()
            return ChannelSign(roomId="new", supplierSign="token")

        try:
            await bot.voice.join(area="a", channel="old", rtc_uid=1234)
            bot.channels.enter_channel.side_effect = enter
            switch = asyncio.create_task(bot.voice.join(area="a", channel="new", rtc_uid=1234))
            await asyncio.wait_for(entering.wait(), 2)
            body = {"area": "a", "channel": "old", "persons": [bot.config.person_uid]}
            if code == 20:
                body.update(channel="new", fromArea="a", fromChannel="old")
            await bot._handle_ws_message(json.dumps({"event": code, "body": json.dumps(body)}))
            release.set()
            assert await switch is bot.voice.current_sign
            assert bot.voice.backend.join.await_args.kwargs["room_id"] == "new"
            bot.voice.backend.leave.assert_not_awaited()
            lost.assert_not_awaited()
        finally:
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("switch", [False, True])
@pytest.mark.parametrize("action", ["cancel", "leave", "stop", "removed", "moved", "failed"])
def test_cancel_after_voice_enter_before_http_response(switch, action) -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        entering, release = asyncio.Event(), asyncio.Event()
        lost = []
        bot.on_voice_disconnected(lambda ctx, event: lost.append(event.channel))

        async def enter(**kwargs):
            entering.set()
            await release.wait()
            if action == "failed":
                raise OopzApiError("enter failed")
            return ChannelSign(roomId="new", supplierSign="token")

        if switch:
            await bot.voice.join(area="a", channel="old", rtc_uid=1234)
        bot.channels.enter_channel.side_effect = enter
        pending = asyncio.create_task(bot.voice.join(area="a", channel="new", rtc_uid=1234))
        await asyncio.wait_for(entering.wait(), 2)
        body = {"area": "a", "channel": "new", "persons": [bot.config.person_uid]}
        if switch:
            body.update(fromArea="a", fromChannel="old")
        await bot._handle_ws_message(json.dumps({"event": 20, "body": body}))
        error = OopzConnectionError
        if action == "failed":
            error = OopzApiError
            release.set()
        elif action == "cancel":
            error = asyncio.CancelledError
            pending.cancel()
        elif action == "leave":
            await bot.voice.leave()
        elif action == "stop":
            await bot.stop()
        elif action == "moved":
            # 平台又将账号移到其他频道，换房时可能正好移回原频道。
            body.update(fromArea="a", fromChannel="new", channel="old")
            await bot._handle_ws_message(json.dumps({"event": 20, "body": body}))
            release.set()
        else:
            await bot._handle_ws_message(json.dumps({"event": 19, "body": body}))
        with pytest.raises(error):
            await pending
        if action != "stop":
            await bot.stop()
        if action in ("removed", "moved"):
            bot.channels.leave_voice_channel.assert_not_awaited()
            assert bot.voice.backend.join.await_count == int(switch)
            assert lost == ["new"]
        else:
            bot.channels.leave_voice_channel.assert_awaited_once_with(
                area="a", channel="new", target=bot.config.person_uid,
            )
            assert lost == (["old"] if switch and action in ("failed", "cancel") else [])
        assert bot.voice.current_sign is None and not bot.voice._room_tasks

    asyncio.run(main())


@pytest.mark.parametrize("stage, last", [
    ("presence", "same"), ("presence", "enter_failed"), ("presence", "removed"),
    ("connecting", "same"), ("connecting", "other_failed"), ("connecting", "connect_failed"),
])
def test_join_takes_over_pending_switch(stage, last) -> None:
    async def main():
        backend = AsyncMock()
        bot = voice_bot(backend)
        voice = bot.voice
        lost = []
        bot.on_voice_disconnected(lambda ctx, event: lost.append(event.channel))
        try:
            await voice.join(area="a", channel="old", rtc_uid=1234)
            action = bot.channels.enter_channel if stage == "presence" else backend.join
            first, _ = await pause_at(action, voice.join(area="a", channel="new", rtc_uid=1234))
            if stage == "presence":
                await voice_presence(bot, 20, "new", "old")
            if last in ("enter_failed", "other_failed"):
                bot.channels.enter_channel.side_effect = OopzApiError("cannot enter")
            backend.join.return_value = last != "connect_failed"
            target = "other" if last == "other_failed" else "new"
            request = voice.join(area="a", channel=target, rtc_uid=1234)
            if last == "removed":
                second, _ = await pause_at(bot.channels.enter_channel, request)
                await voice_presence(bot, 19, "new")
            else:
                second = asyncio.create_task(request)
            with pytest.raises(OopzConnectionError):
                await asyncio.wait_for(first, 2)
            if last == "same":
                assert await asyncio.wait_for(second, 2) is voice.current_sign
                assert lost == []
                bot.channels.leave_voice_channel.assert_not_awaited()
                await voice.leave()
            elif last == "removed":
                with pytest.raises(OopzConnectionError):
                    await asyncio.wait_for(second, 2)
                assert lost == ["new"]
            else:
                error = RuntimeError if last == "connect_failed" else OopzApiError
                with pytest.raises(error):
                    await asyncio.wait_for(second, 2)
                assert lost == ["old"]
            leave = call(area="a", channel="new", target=bot.config.person_uid)
            assert bot.channels.leave_voice_channel.await_args_list == ([] if last == "removed" else [leave])
            assert voice.current_sign is None and not voice._room_tasks
        finally:
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("succeeds", [True, False])
def test_leave_does_not_remove_same_room_while_reentering(succeeds) -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        voice = bot.voice
        await voice.join(area="a", channel="old", rtc_uid=1234)
        cleanup, left = await pause_at(voice.backend.leave, voice.leave())
        rejoin, entered = await pause_at(bot.channels.enter_channel, voice.join(area="a", channel="old", rtc_uid=1234))
        left.set_result(None)
        await cleanup
        try:
            bot.channels.leave_voice_channel.assert_not_awaited()
            if succeeds:
                entered.set_result(ChannelSign(roomId="new", supplierSign="token"))
                assert await rejoin is bot.voice.current_sign
                bot.channels.leave_voice_channel.assert_not_awaited()
            else:
                entered.set_exception(OopzApiError("cannot enter"))
                with pytest.raises(OopzApiError, match="cannot enter"):
                    await rejoin
                bot.channels.leave_voice_channel.assert_awaited_once_with(
                    area="a", channel="old", target=bot.config.person_uid,
                )
        finally:
            await bot.stop()

    asyncio.run(main())


async def subscribed_voice_bot(area="a"):
    bot = voice_bot(AsyncMock())
    bot.voice.backend.get_state.return_value = "joined"
    bot.ws.transport = AsyncMock(closed=False)
    lost = []
    bot.on_voice_disconnected(lambda ctx, event: lost.append(event.channel))
    await bot._handle_ws_message(json.dumps({"event": 1, "body": {}}))
    await bot.ws.send_subscribe_area_events([area])
    return bot, lost


async def voice_presence(bot, code, channel, source=""):
    body = dict(area="a", channel=channel, fromChannel=source, persons=[bot.config.person_uid])
    await bot._handle_ws_message(json.dumps({"event": code, "body": body}))


@pytest.mark.parametrize("next_action", ["same", "switch", "stop", "cancel"])
def test_platform_leave_finishes_before_reuse_or_stop(next_action) -> None:
    async def main():
        bot, lost = await subscribed_voice_bot()
        voice = bot.voice
        await voice.join(area="a", channel="C", rtc_uid=1234)
        await voice_presence(bot, 20, "C")
        old, response = await pause_at(bot.channels.leave_voice_channel, voice.leave())

        async def close_rest():
            assert old.done()

        async def enter(*, channel, **kwargs):
            assert old.done()
            return ChannelSign(roomId=channel, supplierSign="token")

        bot.channels.enter_channel.side_effect = enter
        bot.rest.close = AsyncMock(side_effect=close_rest)
        try:
            if next_action == "stop":
                pending = asyncio.create_task(bot.stop())
            else:
                if next_action == "cancel":
                    old.cancel()
                target = "B" if next_action == "switch" else "C"
                pending = asyncio.create_task(voice.join(area="a", channel=target, rtc_uid=1234))
            await asyncio.sleep(0)
            assert not pending.done() and not old.done()
            bot.channels.enter_channel.assert_awaited_once()
            bot.rest.close.assert_not_awaited()
            response.set_result(OperationResult(ok=True))
            if next_action == "cancel":
                with pytest.raises(asyncio.CancelledError):
                    await old
            else:
                await old
            if next_action == "stop":
                await pending
                bot.rest.close.assert_awaited_once()
                voice.backend.close.assert_awaited_once()
            else:
                sign = await pending
                await voice_presence(bot, 19, "C")
                await voice_presence(bot, 20, target)
                assert voice.current_sign is sign and not lost
                await voice_presence(bot, 19, target)
                assert lost == [target] and voice.current_sign is None
            bot.channels.leave_voice_channel.assert_awaited_once()
        finally:
            response.cancel()
            await bot.stop()

    asyncio.run(asyncio.wait_for(main(), 5))


@pytest.mark.parametrize("action, actual", [
    ("leave", "C"), ("close", "C"), ("switch", "C"), ("cancel", "C"),
    ("leave", "other"), ("close", None), ("removed", "C"), ("cancel_switch", "A"),
    ("cancel_switch", "C"),
])
def test_interrupted_entry_before_both_confirmations(action, actual) -> None:
    async def main():
        bot, lost = await subscribed_voice_bot()
        voice = bot.voice

        async def lookup(area, uid):
            if action == "removed":
                await voice_presence(bot, 20, "C")
                await voice_presence(bot, 19, "C")
            return actual

        bot.channels.get_voice_channel_for_user.side_effect = lookup
        try:
            if action == "cancel_switch":
                sign = await voice.join(area="a", channel="A", rtc_uid=1234)
                await voice_presence(bot, 20, "A")
            first, _ = await pause_at(bot.channels.enter_channel, voice.join(area="a", channel="C", rtc_uid=1234))
            cancelled = action in ("cancel", "cancel_switch")
            if action == "switch":
                sign = await voice.join(area="a", channel="B", rtc_uid=1234)
            elif cancelled:
                first.cancel()
            elif action == "close":
                await voice.close()
            else:
                await voice.leave()
            with pytest.raises(asyncio.CancelledError if cancelled else OopzConnectionError):
                await first
            bot.channels.get_voice_channel_for_user.assert_awaited_once_with("a", bot.config.person_uid)
            assert voice.backend.join.await_count == int(action in ("switch", "cancel_switch"))
            if actual == "C" and action != "removed":
                bot.channels.leave_voice_channel.assert_awaited_once_with(
                    area="a", channel="C", target=bot.config.person_uid,
                )
                if action == "cancel_switch":
                    await voice_presence(bot, 19, "A")
                await voice_presence(bot, 20, "C")
                await voice_presence(bot, 19, "C")
            else:
                bot.channels.leave_voice_channel.assert_not_awaited()
            assert not voice._pending_leaves
            if action == "switch" or actual == "A":
                assert voice.current_sign is sign and not lost
            else:
                assert voice.current_sign is None and not voice._room_tasks
                assert lost == (["A"] if action == "cancel_switch" else [])
        finally:
            await bot.stop()

    asyncio.run(asyncio.wait_for(main(), 5))


def test_stop_takes_over_cancelled_entry_during_room_lookup() -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        pending, _ = await pause_at(bot.channels.enter_channel, bot.voice.join(area="a", channel="C", rtc_uid=1234))
        checking = asyncio.Event()

        async def lookup(area, uid):
            checking.set()
            await asyncio.Event().wait()

        bot.channels.get_voice_channel_for_user.side_effect = lookup
        pending.cancel()
        await checking.wait()
        bot.channels.get_voice_channel_for_user.side_effect = None
        bot.channels.get_voice_channel_for_user.return_value = "C"
        await bot.stop()
        with pytest.raises(OopzConnectionError):
            await pending
        bot.channels.leave_voice_channel.assert_awaited_once_with(
            area="a", channel="C", target=bot.config.person_uid,
        )
        assert bot.voice._requested_room is None and not bot.voice._room_tasks

    asyncio.run(asyncio.wait_for(main(), 5))


def test_leave_interrupts_same_room_rejoin_waiting_for_backend() -> None:
    async def main():
        bot, lost = await subscribed_voice_bot()
        voice = bot.voice
        await voice.join(area="a", channel="C", rtc_uid=1234)
        old, resume = await pause_at(voice.backend.leave, voice.leave())
        try:
            rejoin = asyncio.create_task(voice.join(area="a", channel="C", rtc_uid=1234))
            await wait_until(lambda: voice._current_channel == "C", timeout=2)
            last = asyncio.create_task(voice.leave())
            with pytest.raises(OopzConnectionError):
                await rejoin
            resume.set_result(None)
            await asyncio.gather(old, last)
            bot.channels.leave_voice_channel.assert_awaited_once_with(
                area="a", channel="C", target=bot.config.person_uid,
            )
            assert voice.current_sign is None and not voice._room_tasks and not lost
        finally:
            resume.cancel()
            await bot.stop()

    asyncio.run(asyncio.wait_for(main(), 5))


@pytest.mark.parametrize("takeover, outcome", [
    ("same", "return"), ("same", "removed"), ("same", "moved"),
    ("other", "return"), ("other", "failed"), ("other", "enter_first"), ("other", "leave_first"),
    ("leave", "idle"), ("close", "idle"),
])
def test_late_entry_during_join_takeover(takeover, outcome) -> None:
    async def main():
        bot, lost = await subscribed_voice_bot()
        voice = bot.voice
        active = outcome in ("enter_first", "leave_first")

        def join(channel):
            return voice.join(area="a", channel=channel, rtc_uid=1234)

        if active:
            await join("B")
            await voice_presence(bot, 20, "B")
        first, _ = await pause_at(bot.channels.enter_channel, join("C"))
        if takeover in ("leave", "close"):
            request = getattr(voice, takeover)()
        else:
            request = join("C" if takeover == "same" else "B")
        release = voice.backend.close if takeover == "close" else voice.backend.leave
        last, resume = await pause_at(release, request)
        try:
            with pytest.raises(OopzConnectionError):
                await first

            # 首次入 C 已在平台生效，确认推送在释放旧连接期间才送达。
            if outcome == "leave_first":
                await voice_presence(bot, 19, "B")
            await voice_presence(bot, 20, "C", "B" if active else "")
            if outcome == "enter_first":
                await voice_presence(bot, 19, "B")
            if takeover == "same":
                second, last = last, asyncio.create_task(join("B"))
                await wait_until(lambda: voice._entering == ("a", "B"), timeout=2)
            if outcome == "removed":
                await voice_presence(bot, 19, "C")
            elif outcome == "moved":
                await voice_presence(bot, 20, "D", "C")
            failed = outcome in ("failed", "removed", "moved")
            if failed:
                bot.channels.enter_channel.side_effect = OopzApiError("cannot enter B")
            resume.set_result(None)
            if takeover == "same":
                with pytest.raises(OopzConnectionError):
                    await second
            if failed:
                with pytest.raises(OopzApiError, match="cannot enter B"):
                    await last
            elif outcome == "idle":
                await last
            else:
                assert await last is voice.current_sign
                assert bot.channels.enter_channel.await_args.kwargs["channel"] == "B"

            leave = call(area="a", channel="C", target=bot.config.person_uid)
            bot.channels.get_voice_channel_for_user.assert_not_awaited()
            assert bot.channels.leave_voice_channel.await_args_list == (
                [] if outcome in ("removed", "moved") else [leave]
            )
            assert not lost
            if outcome == "return" or active:
                sign = await join("C")
                await voice_presence(bot, 19, "C")
                await voice_presence(bot, 20, "B")
                await voice_presence(bot, 19, "B")
                await voice_presence(bot, 20, "C", "B")
                assert voice.current_sign is sign and not lost
                await voice_presence(bot, 19, "C")
                assert lost == ["C"]
            assert voice.current_sign is None and not voice._room_tasks
        finally:
            resume.cancel()
            await bot.stop()

    asyncio.run(asyncio.wait_for(main(), 5))


@pytest.mark.parametrize("action", ["removed", "moved", "offline"])
def test_removal_during_backend_release(action) -> None:
    async def main():
        bot, lost = await subscribed_voice_bot()
        voice = bot.voice

        async def release():
            if action == "offline":
                await bot._mark_offline()
            elif action == "moved":
                await voice_presence(bot, 20, "other", "c")
            else:
                await voice_presence(bot, 19, "c")

        try:
            await voice.join(area="a", channel="c", rtc_uid=1234)
            await voice_presence(bot, 20, "c")
            voice.backend.leave.side_effect = release
            await voice.leave()
            expected = call(area="a", channel="c", target=bot.config.person_uid)
            assert bot.channels.leave_voice_channel.await_args_list == ([expected] if action == "offline" else [])
            assert not lost
            voice.backend.leave.side_effect = None
            await voice.join(area="a", channel="c", rtc_uid=1234)
            await voice_presence(bot, 20, "c")
            await voice_presence(bot, 19, "c")
            assert voice.current_sign is None and lost == ["c"]
        finally:
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("target", ["A", "B"])
def test_presence_while_replacing_unfinished_join(target) -> None:
    async def main():
        bot, lost = await subscribed_voice_bot()
        voice = bot.voice
        await voice.join(area="a", channel="A", rtc_uid=1234)
        await voice_presence(bot, 20, "A")
        first, _ = await pause_at(voice.backend.join, voice.join(area="a", channel="B", rtc_uid=1234))
        if target == "B":
            await voice_presence(bot, 20, "B", "A")
        second, resume = await pause_at(voice.backend.leave, voice.join(area="a", channel=target, rtc_uid=1234))
        try:
            with pytest.raises(OopzConnectionError):
                await first
            if target == "B":
                removal = asyncio.create_task(voice_presence(bot, 19, "B"))
                await wait_until(lambda: voice._entering is None, timeout=2)
                resume.set_result(None)
                await removal
                with pytest.raises(OopzConnectionError):
                    await second
                assert lost == ["B"]
                bot.channels.leave_voice_channel.assert_not_awaited()
            else:
                await asyncio.wait_for(voice_presence(bot, 20, "B", "A"), 2)
                resume.set_result(None)
                sign = await second
                await voice_presence(bot, 19, "A")
                await voice_presence(bot, 19, "B")
                await voice_presence(bot, 20, "A")
                assert voice.current_sign is sign and not lost
                bot.channels.leave_voice_channel.assert_awaited_once_with(
                    area="a", channel="B", target=bot.config.person_uid,
                )
        finally:
            resume.cancel()
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("arrival", ["request", "connecting", "joined", "queued", "leave_first", "early_enter"])
def test_switch_back_ignores_only_previous_move(arrival) -> None:
    async def main():
        bot, lost = await subscribed_voice_bot()
        voice = bot.voice

        async def enter(*, channel, **kwargs):
            if channel == "B" and arrival == "early_enter":
                await voice_presence(bot, 20, "B", "A")
            elif channel == "B" and arrival == "leave_first":
                await voice_presence(bot, 19, "A")
            elif channel == "A" and arrival == "request":
                await voice_presence(bot, 19, "A")
            return ChannelSign(roomId=channel, supplierSign="token")

        async def connect(**kwargs):
            await voice_presence(bot, 19, "A")
            return True

        try:
            await voice.join(area="a", channel="A", rtc_uid=1234)
            await voice_presence(bot, 20, "A")
            bot.channels.enter_channel.side_effect = enter
            await voice.join(area="a", channel="B", rtc_uid=1234)
            if arrival not in ("queued", "early_enter"):
                await voice_presence(bot, 20, "B", "A")
            if arrival == "connecting":
                voice.backend.join.side_effect = connect
            sign = await voice.join(area="a", channel="A", rtc_uid=1234)
            if arrival == "queued":
                await voice_presence(bot, 20, "B", "A")
            if arrival in ("joined", "queued", "early_enter"):
                await voice_presence(bot, 19, "A")
            await voice_presence(bot, 19, "B")
            await voice_presence(bot, 20, "A", "B")
            assert voice.current_sign is sign and not lost
            await voice_presence(bot, 20, "B", "A")
            assert voice.current_sign is None and lost == ["A"]
            bot.channels.leave_voice_channel.assert_not_awaited()
        finally:
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("arrival", [
    "before_join", "entering", "connected", "queued_entering", "queued_connected", "queued_twice",
    "new_entry", "offline", "subscribe_late",
])
def test_explicit_leave_then_rejoin_consumes_only_own_leave(arrival) -> None:
    async def main():
        bot, lost = await subscribed_voice_bot("b" if arrival == "subscribe_late" else "a")
        voice = bot.voice

        async def queued_events():
            for code in (20, 19) * (2 if arrival == "queued_twice" else 1) + (20,):
                await voice_presence(bot, code, "c")

        async def reenter(**kwargs):
            if arrival == "entering":
                await voice_presence(bot, 19, "c")
            elif arrival == "queued_entering":
                await queued_events()
            return ChannelSign(roomId="c", supplierSign="token")

        try:
            await voice.join(area="a", channel="c", rtc_uid=1234)
            if not arrival.startswith("queued") and arrival != "subscribe_late":
                await voice_presence(bot, 20, "c")
            await voice.leave()
            if arrival == "before_join":
                await voice_presence(bot, 19, "c")
            elif arrival == "subscribe_late":
                await bot.ws.send_subscribe_area_events(["a"])
            elif arrival == "offline":
                await bot._mark_offline()
            elif arrival == "queued_twice":
                await voice.join(area="a", channel="c", rtc_uid=1234)
                await voice.leave()
            bot.channels.enter_channel.side_effect = reenter
            sign = await voice.join(area="a", channel="c", rtc_uid=1234)
            if arrival in ("queued_connected", "queued_twice"):
                await queued_events()
            elif arrival == "connected":
                await voice_presence(bot, 19, "c")
            elif arrival in ("new_entry", "subscribe_late"):
                await voice_presence(bot, 20, "c")
            assert voice.current_sign is sign and not lost
            await voice_presence(bot, 19, "c")
            assert voice.current_sign is None and lost == ["c"]
            assert bot.channels.leave_voice_channel.await_count == (2 if arrival == "queued_twice" else 1)
        finally:
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("succeeds", [True, False])
def test_same_room_rejoin_defers_disconnect_until_enter_result(succeeds) -> None:
    async def main():
        backend = AsyncMock()
        bot = voice_bot(backend)
        lost = AsyncMock()
        bot.on_voice_disconnected(lost)

        async def enter(**kwargs):
            backend.get_state.return_value = "idle"
            await wait_until(lambda: bot.voice._platform_room is None, timeout=2)
            lost.assert_not_awaited()
            if not succeeds:
                raise OopzApiError("cannot enter")
            backend.get_state.return_value = "joined"
            return ChannelSign(roomId="new", supplierSign="token")

        try:
            await bot.voice.join(area="a", channel="old", rtc_uid=1234)
            bot.channels.enter_channel.side_effect = enter
            rejoin = bot.voice.join(area="a", channel="old", rtc_uid=1234)
            if succeeds:
                assert await rejoin is bot.voice.current_sign
                lost.assert_not_awaited()
            else:
                with pytest.raises(OopzApiError, match="cannot enter"):
                    await rejoin
                lost.assert_awaited_once()
                assert lost.await_args.args[1] == VoiceDisconnectedEvent(area="a", channel="old")
            bot.channels.leave_voice_channel.assert_not_awaited()
        finally:
            await bot.stop()

    asyncio.run(main())


async def hold_old_room_cleanup(bot, source, release):
    backend = bot.voice.backend
    backend.play_bytes.return_value = {"ok": True, "duration": 1}
    backend.get_state.return_value = "joined"
    waiting, cleaning = asyncio.Event(), asyncio.Event()

    @bot.on_voice_play_end
    async def play_next(ctx, event):
        waiting.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaning.set()
            await release.wait()

    await bot.voice.join(area="a", channel="old", rtc_uid=1234)
    await bot.voice.play_bytes(b"track")
    await asyncio.wait_for(waiting.wait(), 2)
    if source == "presence":
        body = {"area": "a", "channel": "old", "persons": [bot.config.person_uid]}
        removal = asyncio.create_task(bot._handle_ws_message(json.dumps({"event": 19, "body": body})))
    else:
        removal = next(t for t in bot.voice._room_tasks if t.get_name() == "oopz_voice_watch_native")
        backend.get_state.return_value = "idle"
    await asyncio.wait_for(cleaning.wait(), 2)
    backend.get_state.return_value = "joined"
    return removal


@pytest.mark.parametrize("source, destination", [("presence", "new"), ("presence", "old"), ("idle", "old")])
def test_old_room_cleanup_cannot_leave_a_new_connection(source, destination) -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        lost = AsyncMock()
        bot.on_voice_disconnected(lost)
        release = asyncio.Event()
        try:
            removal = await hold_old_room_cleanup(bot, source, release)
            sign = await asyncio.wait_for(bot.voice.join(area="a", channel=destination, rtc_uid=1234), 2)
            release.set()
            await removal
            assert bot.voice.current_sign is sign
            bot.voice.backend.leave.assert_not_awaited()
            lost.assert_not_awaited()
        finally:
            release.set()
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("reconnected, outcome", [
    (False, "joined"), (False, "enter_failed"), (False, "late_cleanup"),
    (True, "joined"), (True, "connecting"), (True, "enter_failed"),
])
def test_old_disconnect_waits_for_superseding_join_cleanup(reconnected, outcome) -> None:
    async def main():
        backend = AsyncMock()
        bot = voice_bot(backend)
        voice = bot.voice
        lost = []
        bot.on_voice_disconnected(lambda ctx, event: lost.append(event.channel))
        release = asyncio.Event()
        watch = await hold_old_room_cleanup(bot, "idle", release)
        if reconnected:
            await voice.join(area="a", channel="old", rtc_uid=1234)
        first, _ = await pause_at(bot.channels.enter_channel, voice.join(area="a", channel="first", rtc_uid=1234))
        if outcome in ("enter_failed", "late_cleanup"):
            bot.channels.enter_channel.side_effect = OopzApiError("cannot enter")
        action = backend.join if outcome == "connecting" else backend.leave
        last, resume = await pause_at(action, voice.join(area="a", channel="last", rtc_uid=1234))
        try:
            if outcome != "late_cleanup":
                release.set()
                await asyncio.wait_for(watch, 2)
            assert lost == []
            resume.set_result(False if outcome == "connecting" else None)
            with pytest.raises(OopzConnectionError):
                await first
            if outcome == "joined":
                assert await last is voice.current_sign
            else:
                error = OopzApiError if outcome in ("enter_failed", "late_cleanup") else RuntimeError
                with pytest.raises(error):
                    await last
            assert lost == ([] if outcome == "joined" else ["old"])
            if outcome == "late_cleanup":
                release.set()
                await asyncio.wait_for(watch, 2)
                assert lost == ["old"]
        finally:
            release.set()
            resume.cancel()
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("departed", [None, "old", "new"])
def test_failed_switch_only_disconnects_when_the_gateway_reports_a_departure(departed) -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        lost = AsyncMock()
        bot.on_voice_disconnected(lost)
        entering, release = asyncio.Event(), asyncio.Event()

        async def enter(**kwargs):
            entering.set()
            await release.wait()
            raise OopzApiError("cannot enter")

        try:
            old = await bot.voice.join(area="a", channel="old", rtc_uid=1234)
            bot.channels.enter_channel.side_effect = enter
            switch = asyncio.create_task(bot.voice.join(area="a", channel="new", rtc_uid=1234))
            await asyncio.wait_for(entering.wait(), 2)
            if departed:
                body = {"area": "a", "channel": departed, "persons": [bot.config.person_uid]}
                await bot._handle_ws_message(json.dumps({"event": 19, "body": body}))
            release.set()
            error = OopzConnectionError if departed == "new" else OopzApiError
            with pytest.raises(error):
                await asyncio.wait_for(switch, 2)
            bot.voice.backend.join.assert_awaited_once()
            bot.channels.leave_voice_channel.assert_not_awaited()
            if departed:
                assert bot.voice.current_sign is None
                bot.voice.backend.leave.assert_awaited_once()
                lost.assert_awaited_once()
                assert lost.await_args.args[1] == VoiceDisconnectedEvent(area="a", channel=departed)
            else:
                assert bot.voice.current_sign is old
                bot.voice.backend.leave.assert_not_awaited()
                lost.assert_not_awaited()
        finally:
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("stage", ["connect", "identity"])
def test_failed_connection_after_room_switch_notifies_original_queue(stage) -> None:
    async def main():
        backend = AsyncMock()
        bot = voice_bot(backend)
        lost = []
        bot.on_voice_disconnected(lambda ctx, event: lost.append(event))

        async def enter(**kwargs):
            body = {
                "area": "a", "channel": "new", "fromArea": "a", "fromChannel": "old",
                "persons": [bot.config.person_uid],
            }
            await bot._handle_ws_message(json.dumps({"event": 20, "body": body}))
            return ChannelSign(roomId="new", supplierSign="token")

        try:
            await bot.voice.join(area="a", channel="old", rtc_uid=1234)
            bot.channels.enter_channel.side_effect = enter
            backend.join.return_value = stage != "connect"
            backend.send_identity.return_value = stage != "identity"
            with pytest.raises(RuntimeError, match="failed to join|identity bridge"):
                await bot.voice.join(area="a", channel="new", rtc_uid=1234)
            assert lost == [VoiceDisconnectedEvent(area="a", channel="old")]
            bot.channels.leave_voice_channel.assert_awaited_once_with(
                area="a", channel="new", target=bot.config.person_uid,
            )
            assert bot.voice.current_sign is None and not bot.voice._room_tasks
        finally:
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("source", ["background", "ready"])
def test_disconnect_auth_error_during_failed_switch_stops_bot(source) -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        bot.config.warmup_self_identity = False
        ready = asyncio.Event()
        error = OopzAuthError("login expired", status_code=401)
        errors = []

        async def switch():
            await bot.voice.join(area="a", channel="old", rtc_uid=1234)
            bot.voice.backend.join.return_value = False
            await bot.voice.join(area="a", channel="new", rtc_uid=1234)

        async def receive():
            if not ready.is_set():
                ready.set()
                return json.dumps({"event": 1, "body": {}})
            await asyncio.Event().wait()

        bot.ws.transport = AsyncMock(closed=False)
        bot.ws.transport.recv.side_effect = receive
        bot.on_error(lambda ctx, exc: errors.append(exc))
        bot.on_voice_disconnected(AsyncMock(side_effect=error))
        if source == "ready":
            bot.on_ready(lambda ctx: switch())
        running = asyncio.create_task(bot.run())
        await asyncio.wait_for(ready.wait(), 2)
        if source == "background":
            with pytest.raises(RuntimeError, match="failed to join"):
                await switch()
        with pytest.raises(OopzAuthError) as raised:
            await asyncio.wait_for(running, 2)
        assert raised.value is error
        assert errors == [error]
        assert bot.ws.transport.recv.await_count == (1 if source == "ready" else 2)
        assert not bot.voice._room_tasks and not bot.is_stopping()
        bot.voice.backend.close.assert_awaited_once()

    asyncio.run(main())


def test_voice_removal_cancels_join_before_forwarding() -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        connecting = asyncio.Event()
        events = []

        async def join(**kwargs):
            connecting.set()
            await asyncio.Event().wait()

        @bot.on_voice_disconnected
        async def disconnected(ctx, event):
            events.append(event)

        async def forward(event):
            assert bot.voice.backend.leave.await_count == 1
            events.append(event.event_name)

        bot.voice.backend.join.side_effect = join
        bot._emit_adapter_event = forward
        task = asyncio.create_task(bot.voice.join(area="a", channel="c", rtc_uid=1234))
        await asyncio.wait_for(connecting.wait(), 2)
        body = {"area": "a", "channel": "c", "persons": [bot.config.person_uid]}
        await bot._handle_ws_message(json.dumps({"event": 19, "body": json.dumps(body)}))
        with pytest.raises(OopzConnectionError, match="during join"):
            await asyncio.wait_for(task, 2)
        await bot.stop()
        assert events == [VoiceDisconnectedEvent(area="a", channel="c"), "voice.leave"]
        assert bot.voice.current_sign is None and not bot.voice._room_tasks
        bot.channels.leave_voice_channel.assert_not_awaited()

    asyncio.run(main())


def test_message_auth_failure_closes_voice_before_rest() -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        bot._warmup_self_identity_cache = AsyncMock()
        bot.voice.backend.play_bytes.return_value = {"ok": True, "duration": 30}
        error = OopzAuthError("relogin rejected", status_code=401)

        @bot.on_message
        async def on_message(message, ctx):
            raise error

        async def receive():
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            await bot.voice.play_bytes(b"audio")
            body = {"type": "TEXT", "data": json.dumps({"person": "peer", "text": "test"})}
            await bot._handle_ws_message(json.dumps({"event": 9, "body": json.dumps(body)}))

        closed = []
        bot.ws.start = receive
        bot.rest.start = AsyncMock()
        bot.voice.backend.close.side_effect = lambda: closed.append("voice")
        bot.rest.close = AsyncMock(side_effect=lambda: closed.append("rest"))
        with pytest.raises(OopzAuthError) as raised:
            await bot.start()
        assert raised.value is error
        assert closed == ["voice", "rest"]
        bot.channels.leave_voice_channel.assert_awaited_once()
        assert bot.voice.current_sign is None and not bot.voice._room_tasks

    asyncio.run(main())


@pytest.mark.parametrize("start_bot", [True, False])
@pytest.mark.parametrize("secondary_error", [None, "on_error", "leave"])
def test_play_end_auth_error_stops_voice(start_bot, secondary_error) -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        bot.voice.backend.play_bytes.return_value = {"ok": True, "duration": 0.1}
        bot.voice.backend.get_state.return_value = "joined"
        bot._warmup_self_identity_cache = AsyncMock()
        stopped = asyncio.Event()
        bot.ws.start = stopped.wait
        bot.ws.stop = AsyncMock(side_effect=stopped.set)
        error = OopzAuthError("relogin rejected", status_code=401)
        errors = []
        callbacks = []
        if secondary_error == "leave":
            bot.channels.leave_voice_channel.side_effect = OopzAuthError("cannot leave", status_code=401)

        @bot.on_error
        async def handle_error(ctx, exc):
            errors.append(exc)
            if secondary_error == "on_error":
                raise OopzAuthError("cannot report", status_code=401)

        @bot.on_voice_play_end
        async def finished(ctx, event):
            callbacks.append(asyncio.current_task())
            raise error

        await bot.voice.join(area="a", channel="c", rtc_uid=1234)
        await bot.voice.play_bytes(b"audio")
        if start_bot:
            with pytest.raises(OopzAuthError) as raised:
                await asyncio.wait_for(bot.start(), 3)
            assert raised.value is error
            bot.ws.stop.assert_awaited_once()
        else:
            await wait_until(lambda: bot.voice.backend.close.await_count, timeout=3)
            bot.ws.stop.assert_not_awaited()
        await callbacks[0]
        assert errors == [error]
        assert bot.voice.current_sign is None and not bot.voice._room_tasks
        bot.voice.backend.close.assert_awaited_once()

    asyncio.run(main())


def test_voice_auth_error_during_startup_prevents_gateway_connection() -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        bot.voice.backend.play_bytes.return_value = {"ok": True, "duration": 0.1}
        bot.voice.backend.get_state.return_value = "joined"
        error = OopzAuthError("relogin rejected", status_code=401)
        stopped = asyncio.Event()

        @bot.on_voice_play_end
        async def finished(ctx, event):
            raise error

        bot._warmup_self_identity_cache = stopped.wait
        bot.ws.stop = AsyncMock(side_effect=stopped.set)
        bot.ws.start = AsyncMock()
        await bot.voice.join(area="a", channel="c", rtc_uid=1234)
        await bot.voice.play_bytes(b"audio")
        with pytest.raises(OopzAuthError) as raised:
            await asyncio.wait_for(bot.start(), 3)
        assert raised.value is error
        bot.ws.start.assert_not_awaited()
        bot.voice.backend.close.assert_awaited_once()

    asyncio.run(main())


def test_disconnect_during_player_cleanup_does_not_report_play_end() -> None:
    async def main():
        backend = AsyncMock(spec=NativeVoiceTransport)
        backend.play_bytes.return_value = {"ok": True, "duration": 15}
        backend.last_finished = None
        # 断线时先移除播放器，等解码器关闭后才清空入房信息。
        backend.get_state.side_effect = ["joined", "idle"]
        bot = voice_bot(backend)
        ended = AsyncMock()
        disconnected = asyncio.Event()
        bot.on_voice_play_end(ended)
        bot.on_voice_disconnected(lambda ctx, event: disconnected.set())
        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            assert (await bot.voice.play_bytes(b"track"))["ok"]
            await asyncio.wait_for(disconnected.wait(), 2)
            ended.assert_not_awaited()
        finally:
            await bot.stop()

    asyncio.run(main())


@needs_network
def test_voice_disconnect_after_replacement_stops_queue(monkeypatch) -> None:
    async def scenario(room: Room) -> None:
        bot = voice_bot(room.backend)
        events = asyncio.Queue()

        @bot.on_voice_play_end
        @bot.on_voice_disconnected
        async def on_voice_event(ctx, event):
            await events.put((ctx.event, event))

        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            assert (await bot.voice.play_bytes(tone(15)))["ok"]
            await room.gateway.sockets[0].close()
            await wait_until(lambda: len(room.gateway.sent("publish")) == 2)
            assert await bot.voice.get_state() == "playing"
            assert events.empty()
            await room.gateway.sockets[-1].send_json({"_type": "on_notification", "_message": {"code": 2003}})
            ctx_event, event = await asyncio.wait_for(events.get(), 5)
            assert ctx_event is event and isinstance(event, VoiceDisconnectedEvent)
            assert (event.area, event.channel) == ("a", "c")
            assert bot.voice.current_sign is None
            assert not bot.voice._room_tasks
        finally:
            await bot.stop()
        bot.channels.leave_voice_channel.assert_not_awaited()
        assert events.empty()

    run_in_room(monkeypatch, scenario)


@pytest.mark.parametrize("action", ["stop", "switch_room", "play_bytes", "cancel"])
def test_browser_pending_file_cannot_publish_after_replacement(tmp_path, monkeypatch, action) -> None:
    async def main():
        backend = AsyncMock()
        bot = voice_bot(backend)
        bot.config.voice_backend = "browser"
        voice = bot.voice
        file = tmp_path / "track.wav"
        file.write_bytes(tone(0.1))
        reading, release = threading.Event(), threading.Event()
        original = type(file).read_bytes

        def read_file(path):
            if path == file:
                reading.set()
                assert release.wait(5)
            return original(path)

        monkeypatch.setattr(type(file), "read_bytes", read_file)
        backend.play_bytes.return_value = {"ok": True}
        try:
            await voice.join(area="a", channel="old", rtc_uid=1234)
            playing = asyncio.create_task(voice.play_file(str(file)))
            await wait_until(reading.is_set, timeout=2)
            if action == "cancel":
                playing.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await playing
                backend.stop_audio.assert_not_awaited()
                backend.play_bytes.assert_not_awaited()
                return
            if action == "stop":
                await voice.stop()
            elif action == "switch_room":
                await voice.join(area="a", channel="new", rtc_uid=1234)
            else:
                assert (await voice.play_bytes(b"new"))["ok"]
            release.set()
            assert await playing == {"ok": False, "error": "superseded"}
            if action == "play_bytes":
                backend.play_bytes.assert_awaited_once_with(b"new", mime_type="audio/mpeg")
            else:
                backend.play_bytes.assert_not_awaited()
        finally:
            release.set()
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("mode", ["direct", "nested", "denied", "leave_first"])
def test_play_end_callback_stays_with_current_room(mode) -> None:
    async def main():
        backend = AsyncMock()
        bot = voice_bot(backend)
        voice = bot.voice
        backend.play_bytes.return_value = {"ok": True, "duration": 1}
        backend.get_state.return_value = "joined"
        waiting, cancelled = asyncio.Event(), asyncio.Event()

        @bot.on_voice_play_end
        async def next_room(ctx, event):
            if mode == "leave_first":
                await voice.leave()
            try:
                joining = voice.join(area="a", channel="new", rtc_uid=1234)
                if mode == "nested":
                    await asyncio.gather(joining)
                else:
                    await joining
            except OopzApiError:
                assert mode == "denied"
            waiting.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        try:
            old = await voice.join(area="a", channel="old", rtc_uid=1234)
            new = ChannelSign(roomId="new", supplierSign="token")
            bot.channels.enter_channel.side_effect = [OopzApiError("denied") if mode == "denied" else new]
            await voice.play_bytes(b"track")
            await asyncio.wait_for(waiting.wait(), 2)
            assert voice.current_sign is (old if mode == "denied" else new)
            if mode == "leave_first":
                bot.channels.enter_channel.side_effect = None
                await voice.join(area="a", channel="third", rtc_uid=1234)
            else:
                await voice.leave()
            assert cancelled.is_set()
        finally:
            await bot.stop()

    asyncio.run(main())


def test_play_end_handler_can_leave_from_a_child_task() -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        voice = bot.voice
        voice.backend.play_bytes.return_value = {"ok": True, "duration": 1}
        voice.backend.get_state.return_value = "joined"
        left = asyncio.Event()

        @bot.on_voice_play_end
        async def leave(ctx, event):
            await asyncio.wait_for(asyncio.create_task(voice.leave()), 2)
            left.set()

        try:
            await voice.join(area="a", channel="old", rtc_uid=1234)
            await voice.play_bytes(b"track")
            await asyncio.wait_for(left.wait(), 3)
            assert voice.current_sign is None and not voice._room_tasks
            bot.channels.leave_voice_channel.assert_awaited_once()
        finally:
            await bot.stop()

    asyncio.run(main())


def test_leave_cancellation_survives_backend_failure() -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        leaving, release = asyncio.Event(), asyncio.Event()

        async def leave():
            leaving.set()
            await release.wait()
            raise OopzConnectionError("unpublish failed")

        bot.voice.backend.leave.side_effect = leave
        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            task = asyncio.create_task(bot.voice.leave())
            await asyncio.wait_for(leaving.wait(), 2)
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            bot.channels.leave_voice_channel.assert_awaited_once()
        finally:
            release.set()
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("replacements", [1, 2])
def test_browser_file_replacement_invalidates_pending_page_audio(monkeypatch, tmp_path, replacements) -> None:
    async def main():
        backend = AsyncMock()
        bot = voice_bot(backend)
        bot.config.voice_backend = "browser"
        track = tmp_path / "next.wav"
        track.write_bytes(tone(0.1))
        requested = asyncio.Event()
        reading, release = threading.Event(), threading.Event()

        async def play(url):
            requested.set()
            await asyncio.Event().wait()

        def read_file(path):
            reading.set()
            assert release.wait(5)
            return b"next"

        monkeypatch.setattr(type(track), "read_bytes", read_file)
        backend.play_url.side_effect = play
        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            first = asyncio.create_task(bot.voice.play_url("https://example.test/first"))
            await asyncio.wait_for(requested.wait(), 2)
            files = [asyncio.create_task(bot.voice.play_file(str(track))) for _ in range(replacements)]
            await wait_until(reading.is_set, timeout=2)
            for old in [first, *files[:-1]]:
                assert await old == {"ok": False, "error": "superseded"}
            files[-1].cancel()
            with pytest.raises(asyncio.CancelledError):
                await files[-1]
            backend.stop_audio.assert_awaited_once()
            backend.play_bytes.assert_not_awaited()
        finally:
            release.set()
            await bot.stop()

    asyncio.run(main())


def test_cancel_browser_url_stops_page_playback() -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        bot.config.voice_backend = "browser"
        requested = asyncio.Event()

        async def play(url):
            requested.set()
            await asyncio.Event().wait()

        bot.voice.backend.play_url.side_effect = play
        try:
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
            playing = asyncio.create_task(bot.voice.play_url("https://example.test/song"))
            await asyncio.wait_for(requested.wait(), 2)
            playing.cancel()
            with pytest.raises(asyncio.CancelledError):
                await playing
            bot.voice.backend.stop_audio.assert_awaited_once()
            assert bot.voice.current_sign is not None
        finally:
            await bot.stop()

    asyncio.run(main())


@pytest.mark.parametrize("backend", ["native", "browser"])
@pytest.mark.parametrize("moved", [False, True])
def test_own_voice_removal_stops_playback_without_kicking_again(backend, moved) -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        bot.config.voice_backend = backend
        bot.voice.backend.play_bytes.return_value = {"ok": True, "duration": 30}
        bot.voice.backend.get_state.return_value = "playing"
        events = []

        @bot.on_voice_disconnected
        @bot.on_voice_play_end
        async def on_voice_event(ctx, event):
            events.append(event)

        async def presence(code, person, channel, **source):
            body = {"area": "a", "channel": channel, "persons": [person], **source}
            await bot._handle_ws_message(json.dumps({"event": code, "body": json.dumps(body)}))

        uid = bot.config.person_uid
        await bot.voice.join(area="a", channel="c", rtc_uid=1234)
        await bot.voice.play_bytes(b"audio")
        await presence(20, uid, "c")
        await presence(19, "other", "c")
        await presence(19, uid, "other")
        assert not events
        bot.voice.backend.leave.assert_not_awaited()
        if moved:
            await presence(20, uid, "next", fromArea="a", fromChannel="c")
        else:
            await presence(19, uid, "c")
        await bot.stop()
        assert events == [VoiceDisconnectedEvent(area="a", channel="c")]
        assert bot.voice.current_sign is None and not bot.voice._room_tasks
        bot.voice.backend.leave.assert_awaited_once()
        bot.channels.leave_voice_channel.assert_not_awaited()

    asyncio.run(main())


def test_cancelled_voice_join_leaves_oopz_channel() -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        bot.voice.backend.join.side_effect = asyncio.CancelledError()
        with pytest.raises(asyncio.CancelledError):
            await bot.voice.join(area="a", channel="c", rtc_uid=1234)
        await bot.stop()
        assert bot.voice.current_sign is None
        bot.voice.backend.leave.assert_awaited_once()
        bot.channels.leave_voice_channel.assert_awaited_once_with(area="a", channel="c", target=bot.config.person_uid)

    asyncio.run(main())


@pytest.mark.parametrize("api_failure", [True, False])
def test_voice_leave_failure_reaches_bot_stop(api_failure) -> None:
    async def main():
        bot = voice_bot(AsyncMock())
        if api_failure:
            bot.channels.leave_voice_channel = AsyncMock(return_value=OperationResult(ok=False, message="leave failed"))
            error = OopzApiError
        else:
            bot.channels.leave_voice_channel = AsyncMock(side_effect=OopzConnectionError("leave failed"))
            error = OopzConnectionError
        await bot.voice.join(area="a", channel="c", rtc_uid=1234)
        with pytest.raises(error, match="leave failed"):
            await bot.stop()
        assert bot.voice.current_sign is None
        bot.voice.backend.leave.assert_not_awaited()
        bot.voice.backend.close.assert_awaited_once()

    asyncio.run(main())


@needs_network
def test_playback_controls(monkeypatch) -> None:
    async def scenario(room: Room) -> None:
        backend, heard = room.backend, room.gateway.heard
        assert not await backend.pause()
        assert not await backend.set_volume(50)
        assert await backend.play_bytes(tone(1)) == {"ok": False, "error": "not joined"}

        await room.join()
        assert (await backend.play_bytes(tone(30)))["ok"]
        await wait_until(lambda: heard and peak(heard[-1]) > 6000)

        assert await backend.pause()
        assert not await backend.pause()
        assert await backend.get_state() == "paused"
        paused_at = await backend.get_current_time()
        await wait_until(lambda: peak(heard[-1]) < 100)
        assert await backend.get_current_time() == paused_at

        assert await backend.seek(20)
        assert await backend.get_current_time() == pytest.approx(20)
        assert await backend.set_volume(10)
        assert await backend.resume()
        await wait_until(lambda: 500 < peak(heard[-1]) < 2500)
        assert 20 < await backend.get_current_time() < 25

        await backend.stop_audio()
        assert await backend.get_state() == "joined"
        assert await backend.get_current_time() == 0
        await backend.leave()
        assert await backend.get_state() == "idle"
        assert room.gateway.messages[-1]["_type"] == "leave"

    run_in_room(monkeypatch, scenario)


@needs_network
def test_new_playback_replaces_the_old_one(monkeypatch) -> None:
    async def scenario(room: Room) -> None:
        await room.join()
        assert (await room.backend.play_bytes(tone(30)))["ok"]
        assert (await room.backend.play_bytes(tone(30, frequency=880)))["ok"]
        assert len(room.gateway.sent("publish")) == 2
        assert len(room.gateway.sent("unpublish")) == 1

        bad = await room.backend.play_bytes(b"not audio" * 100)
        assert not bad["ok"] and "decode" in bad["error"]
        assert await room.backend.get_state() == "playing"  # 解码失败不影响正在播放的内容

    run_in_room(monkeypatch, scenario)


@needs_network
def test_reconnects_and_continues_playback(monkeypatch) -> None:
    async def scenario(room: Room) -> None:
        await room.join()
        assert (await room.backend.play_bytes(tone(30)))["ok"]
        await wait_until(lambda: len(room.gateway.heard) > 25)
        before = await room.backend.get_current_time()

        room.gateway.join_errors = [2001]  # 第一次重连遇到临时故障
        await room.gateway.sockets[0].close()
        await wait_until(lambda: len(room.gateway.sent("publish")) == 2)
        room.gateway.heard.clear()
        await wait_until(lambda: room.gateway.heard and peak(room.gateway.heard[-1]) > 6000)

        assert await room.backend.get_state() == "playing"
        assert await room.backend.get_current_time() >= before
        assert len(room.gateway.sent("join_v3")) == 3
        assert await room.backend.send_identity("oopz-uid")

    run_in_room(monkeypatch, scenario)


@needs_network
def test_does_not_reconnect_after_being_replaced(monkeypatch) -> None:
    async def scenario(room: Room) -> None:
        await room.join()
        assert (await room.backend.play_bytes(tone(30)))["ok"]
        await room.gateway.sockets[0].send_json({"_type": "on_notification", "_message": {"code": 2003}})
        while await room.backend.get_state() != "idle":
            await asyncio.sleep(0.02)
        assert len(room.gateway.sent("join_v3")) == 1
        assert not await room.backend.send_identity("oopz-uid")
        assert await room.join()  # 之后仍可重新加入

    run_in_room(monkeypatch, scenario)


@needs_network
def test_join_failure_reports_the_reason(monkeypatch) -> None:
    async def scenario(room: Room) -> None:
        room.gateway.join_errors = [118]
        with pytest.raises(AgoraError, match="token expired") as caught:
            await room.join()
        assert caught.value.code == 118 and not caught.value.retryable
        assert await room.backend.get_state() == "idle"

    run_in_room(monkeypatch, scenario)


# ---- 不依赖网络的部分 ----


def test_native_play_file_checks_path_before_join(tmp_path) -> None:
    async def main():
        backend = NativeVoiceTransport(make_config())
        try:
            for path in (tmp_path / "missing.wav", tmp_path):
                with pytest.raises(FileNotFoundError):
                    await backend.play_file(str(path))
        finally:
            await backend.close()

    asyncio.run(main())


def test_backend_selection() -> None:
    assert OopzConfig().voice_backend == "native"
    assert isinstance(create_voice_backend(OopzConfig()), NativeVoiceTransport)
    assert isinstance(create_voice_backend(OopzConfig(voice_backend="browser")), BrowserVoiceTransport)
    with pytest.raises(ValueError, match="voice_backend"):
        create_voice_backend(OopzConfig(voice_backend="chrome"))


def test_backends_share_the_same_methods() -> None:
    def methods(cls) -> set[str]:
        return {name for name in vars(cls) if not name.startswith("_")}

    assert methods(BrowserVoiceTransport) - methods(NativeVoiceTransport) == {
        "guess_extension_from_url"
    }


def test_gateway_urls() -> None:
    assert agora.gateway_urls({"ip": "1.2.3.4", "port": 4709}) == (
        ["wss://1-2-3-4.edge.agora.io:4709", "wss://1-2-3-4.edge.sd-rtn.com:4709"],
        ["wss://1-2-3-4.edge.agora.io/ws/?p=4859", "wss://1-2-3-4.edge.sd-rtn.com/ws/?p=4859"],
    )
    assert agora.gateway_urls({"ip": "gw.example.com", "port": 1})[0] == ["wss://gw.example.com:1"]


def choose_server_response(**buffer: Any) -> dict[str, Any]:
    return {
        "enter_ts": 1,
        "opid": 2,
        "detail": {"502": "ap"},
        "response_body": [{"uri": 23, "buffer": {"flag": 4096, "code": 0, **buffer}}],
    }


def test_parse_choose_server() -> None:
    server = agora.parse_choose_server(
        choose_server_response(
            edges_services=[{"ip": "1.2.3.4", "port": 4709}], cert="C", uid=3, cid=4, cname="r",
            detail={"8": "vid"},
        )
    )
    assert server["addresses"] == [{"ip": "1.2.3.4", "port": 4709}]
    assert server["ap_response"] == {
        "code": 0, "server_ts": 1, "uid": 3, "cid": 4, "cname": "r", "flag": 4096, "opid": 2,
        "detail": {"8": "vid", "502": "ap"}, "cert": "C", "ticket": "C",
    }


@pytest.mark.parametrize(
    "code, text, retryable",
    [(2010009, "invalid token", False), (1010203, "request rejected", True)],
)
def test_choose_server_errors(code, text, retryable) -> None:
    with pytest.raises(AgoraError, match=text) as caught:
        agora.parse_choose_server(choose_server_response(code=code))
    assert caught.value.retryable is retryable


def test_first_success_falls_back_and_discards_extra_results() -> None:
    async def main() -> None:
        discarded = []

        async def fail():
            raise AgoraError("x")

        async def value(v):
            return v

        async def never():
            await asyncio.sleep(60)

        async def discard(v):
            discarded.append(v)

        assert await agora.first_success([[fail], [lambda: value(1)]], delay=60) == 1
        assert await agora.first_success([[never], [lambda: value(2)]], delay=0.01) == 2
        winner = await agora.first_success(
            [[lambda: value(3), lambda: value(4)]], delay=1, discard=discard
        )
        assert sorted([winner, *discarded]) == [3, 4]
        with pytest.raises(AgoraError, match="x"):
            await agora.first_success([[fail], [fail]], delay=1)

    asyncio.run(main())


def read_all(player: AudioPlayer):
    async def run() -> bytes:
        out = b""
        while True:
            frame = player.read_frame()
            if player.finished.is_set():
                return out
            if frame is SILENCE:
                await asyncio.sleep(0.001)
            else:
                out += frame

    return run()


def test_player_decodes_resamples_and_seeks(tmp_path) -> None:
    async def main() -> None:
        path = tmp_path / "tone.wav"
        path.write_bytes(tone(3))
        player = await AudioPlayer.open(path)
        pcm = await read_all(player)
        assert len(pcm) / FRAME_BYTES * 0.02 == pytest.approx(3, abs=0.03)
        assert player.position == pytest.approx(3, abs=0.03)
        await player.close()

        player = await AudioPlayer.open(tone(3))
        await player.seek(2)
        assert len(await read_all(player)) / FRAME_BYTES * 0.02 == pytest.approx(1, abs=0.05)
        await player.close()
        path.unlink()  # 文件句柄已释放，Windows 上才能删除

    asyncio.run(main())


def test_untrusted_playlist_cannot_read_local_files(tmp_path) -> None:
    secret = tmp_path / "secret.wav"
    secret.write_bytes(tone(1))
    playlist = f"#EXTM3U\n#EXTINF:1,\n{secret.as_uri()}\n#EXT-X-ENDLIST\n".encode()
    concat = f"ffconcat version 1.0\nfile '{secret.as_posix()}'\n".encode()
    for data in (playlist, concat):
        with pytest.raises(AudioDecodeError):
            asyncio.run(AudioPlayer.open(data))
