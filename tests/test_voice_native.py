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

from oopz_sdk import OopzConfig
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
                if kind == "join_v3":
                    if self.join_errors:
                        code = self.join_errors.pop(0)
                        await ws.send_json(
                            {"_id": data["_id"], "_result": "failed", "_message": {"error_code": code}}
                        )
                        continue
                    reply = self._join_reply(ice, dtls)
                    tasks.append(asyncio.create_task(self._connect(ice, dtls, body["ortc"])))
                elif kind == "publish":
                    ssrc = body["ortc"][0]["ssrcs"][0]["ssrcId"]
                    receivers[ssrc] = receiver = RTCRtpReceiver("audio", dtls)
                    tasks.append(asyncio.create_task(self._listen(receiver, ssrc)))
                elif kind == "unpublish":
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
