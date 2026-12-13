"""Agora Web 网关的纯 Python 客户端，只实现“加入频道并发布一路音频”。

Agora Web SDK 走的是标准 WebRTC，只是信令是私有的：

1. HTTP ``POST /api/v2/transpond/webrtc`` 用 token 换取网关地址和票据（choose server）；
2. WebSocket 连网关，发 ``join_v3``，直接交换 ICE/DTLS/RTP 参数，没有 SDP；
3. 按参数建立 ICE 和 DTLS，网关固定作为 DTLS 客户端；
4. ``publish`` 通知网关音频的 SSRC，随后发送 Opus RTP；
5. ``data_stream`` 广播自定义数据，Oopz 用它关联用户 ID 和 Agora UID。

字段与网页端抓包一致。WebRTC 部分由 aiortc 提供。
"""

from __future__ import annotations

import asyncio
import base64
import fractions
import ipaddress
import json
import logging
import random
import secrets
import time
import uuid
from typing import Any, Awaitable, Callable, Sequence, TypeVar

import aiohttp
from aiortc import (
    MediaStreamTrack,
    RTCCertificate,
    RTCDtlsFingerprint,
    RTCDtlsParameters,
    RTCDtlsTransport,
    RTCIceCandidate,
    RTCIceGatherer,
    RTCIceParameters,
    RTCIceTransport,
    RTCRtpSender,
)
from aiortc.mediastreams import MediaStreamError
from aiortc.rtcrtpparameters import (
    RTCRtcpParameters,
    RTCRtpCodecParameters,
    RTCRtpHeaderExtensionParameters,
    RTCRtpSendParameters,
)
from av import AudioFrame

from oopz_sdk.config.settings import ProxyConfig
from oopz_sdk.exceptions import OopzConnectionError
from oopz_sdk.transport.proxy import build_aiohttp_proxy, build_websocket_proxy
from oopz_sdk.transport.voice_audio import FRAME_SAMPLES, SAMPLE_RATE, AudioPlayer

logger = logging.getLogger(__name__)

# aioice 每次建立连接都会用 INFO 输出全部候选线路；默认只留警告和错误，用户自己设过级别则不动。
if logging.getLogger("aioice").level == logging.NOTSET:
    logging.getLogger("aioice").setLevel(logging.WARNING)

T = TypeVar("T")

SDK_VERSION = "4.23.2"  # join_v3 的字段按这个版本的 Web SDK 抓包而来
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
)
AREA_CODE = "CN,GLOBAL"

AP_HOSTS = ("webrtc2-ap-web-1.agora.io", "webrtc2-2.ap.sd-rtn.com")
AP_BACKUP_HOSTS = ("webrtc2-ap-web-3.agora.io", "webrtc2-4.ap.sd-rtn.com")
GATEWAY_DOMAINS = ("edge.agora.io", "edge.sd-rtn.com")

CHOOSE_SERVER_URI = 22
CHOOSE_SERVER_SERVICE = 11
CHOOSE_SERVER_FLAG = 4096

AP_TIMEOUT = 8.0
AP_BACKUP_DELAY = 1.0
WS_TIMEOUT = 5.0
WS_443_DELAY = 2.0
REQUEST_TIMEOUT = 10.0
MEDIA_TIMEOUT = 15.0
PING_INTERVAL = 3.0
SILENT_TIMEOUT = 15.0

# 网关错误码。换一台网关或重新连接可以恢复的：
RETRYABLE_CODES = frozenset(
    {9, 10, 28, 30, 104, 106, 111, 114, 115, 2000, 2001, 2002, 2004, 2016, 2033, 9000, 9001, 9002}
)
# 服务端要求客户端退出的（同一 UID 重复加入、许可证问题等）：
QUIT_CODES = frozenset(
    {14, 15, 27, 2003, 2012, 2027, 32769, 32771, 32773, 32774, 32778, 32783}
)
CODE_HINTS = {
    14: "uid banned",
    15: "ip banned",
    109: "token timeout",
    110: "token not authorized",
    118: "token expired",
    2003: "same uid joined from another client",
    2031: "too many broadcasters",
}
AP_CODE_HINTS = {
    2010005: "unknown app id",
    2010007: "invalid channel name",
    2010009: "invalid token",
    2010010: "token timeout",
    2010013: "token expired",
    2010018: "region forbidden",
}

# 网页端上报的能力里只保留会用到的 Opus，以及建频道时声明的 VP8。
RTP_CAPABILITIES: dict[str, Any] = {
    "send": {"audioCodecs": [], "audioExtensions": [], "videoCodecs": [], "videoExtensions": []},
    "recv": {"audioCodecs": [], "audioExtensions": [], "videoCodecs": [], "videoExtensions": []},
    "sendrecv": {
        "audioCodecs": [
            {
                "payloadType": 111,
                "rtpMap": {"encodingName": "opus", "clockRate": 48000, "encodingParameters": 2},
                "rtcpFeedbacks": [{"type": "transport-cc"}, {"type": "rrtr"}],
                "fmtp": {"parameters": {"minptime": "10", "useinbandfec": "1"}},
            }
        ],
        "audioExtensions": [
            {"entry": 14, "extensionName": "urn:ietf:params:rtp-hdrext:ssrc-audio-level"},
            {
                "entry": 2,
                "extensionName": "http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time",
            },
        ],
        "videoCodecs": [
            {
                "payloadType": 96,
                "rtpMap": {"encodingName": "VP8", "clockRate": 90000},
                "rtcpFeedbacks": [
                    {"type": "goog-remb"},
                    {"type": "ccm", "parameter": "fir"},
                    {"type": "nack"},
                    {"type": "nack", "parameter": "pli"},
                ],
            }
        ],
        "videoExtensions": [],
    },
}

USER_ATTRIBUTES: dict[str, Any] = {
    "enableAudioMetadata": False,
    "enableAudioPts": False,
    "enablePublishedUserList": True,
    "maxSubscription": 50,
    "enableUserLicenseCheck": True,
    "enableRTX": True,
    "enableDataStream2": False,
    "enableUserAutoRebalanceCheck": True,
    "enableXR": True,
    "enableLossbasedBwe": True,
    "enablePreallocPC": False,
    "enablePubTWCC": False,
    "enableSubTWCC": True,
    "enablePubRTX": True,
    "enableSubRTX": True,
}


class AgoraError(OopzConnectionError):
    """Agora 连接或信令失败。``retryable`` 表示重新连接可能成功。"""

    def __init__(self, message: str, *, code: int | None = None, retryable: bool = True):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class PlayerTrack(MediaStreamTrack):
    """把 :class:`AudioPlayer` 的 PCM 按实时速度交给 aiortc 编码发送。"""

    kind = "audio"

    def __init__(self, player: AudioPlayer):
        super().__init__()
        self._player = player
        self._start: float | None = None
        self._pts = 0

    async def recv(self) -> AudioFrame:
        if self.readyState != "live":
            raise MediaStreamError
        now = asyncio.get_running_loop().time()
        if self._start is None:
            self._start = now
        else:
            self._pts += FRAME_SAMPLES
            wait = self._start + self._pts / SAMPLE_RATE - now
            if wait > 0:
                await asyncio.sleep(wait)
            elif wait < -0.2:
                # 事件循环卡顿过久时顺延，避免一次性补发大量积压的帧。
                self._start -= wait

        frame = AudioFrame(format="s16", layout="stereo", samples=FRAME_SAMPLES)
        frame.planes[0].update(self._player.read_frame())
        frame.sample_rate = SAMPLE_RATE
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, SAMPLE_RATE)
        return frame


async def first_success(
    stages: Sequence[Sequence[Callable[[], Awaitable[T]]]],
    *,
    delay: float,
    discard: Callable[[T], Awaitable[Any]] | None = None,
) -> T:
    """依次启动各组尝试并返回最先成功的结果。

    上一组全部失败或超过 ``delay`` 秒仍无结果时启动下一组。``retryable`` 为假的
    :class:`AgoraError` 换个地址也不会成功，直接抛出。多余的成功结果交给 ``discard``。
    """
    pending: set[asyncio.Task[T]] = set()
    remaining = list(stages)
    last_error: BaseException | None = None
    try:
        while pending or remaining:
            if remaining:
                pending |= {asyncio.ensure_future(attempt()) for attempt in remaining.pop(0)}
            while pending:
                done, pending = await asyncio.wait(
                    pending,
                    timeout=delay if remaining else None,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                winners = [task for task in done if not task.exception()]
                if winners:
                    pending |= set(winners[1:])
                    return winners[0].result()
                for task in done:
                    last_error = task.exception()
                    if isinstance(last_error, AgoraError) and not last_error.retryable:
                        raise last_error
                if not done:
                    break
        raise last_error or AgoraError("no address to connect")
    finally:
        for task in pending:
            task.cancel()
        for result in await asyncio.gather(*pending, return_exceptions=True):
            if discard is not None and not isinstance(result, BaseException):
                await discard(result)


def gateway_urls(address: dict[str, Any]) -> tuple[list[str], list[str]]:
    """返回某台网关的常规端口地址和 443 备用地址。"""
    host, port = str(address.get("ip") or ""), int(address["port"])
    prefix = address.get("domain_prefix")
    if not prefix:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            hosts = [host]
        else:
            prefix = host.replace(".", "-").replace(":", "-")
    if prefix:
        hosts = [f"{prefix}.{domain}" for domain in GATEWAY_DOMAINS]
    return (
        [f"wss://{h}:{port}" for h in hosts],
        [f"wss://{h}/ws/?p={port + 150}" for h in hosts],
    )


def parse_choose_server(data: dict[str, Any]) -> dict[str, Any]:
    """从 AP 响应里取出网关地址和 ``join_v3`` 需要回传的 ``ap_response``。"""
    buffer = next(
        (
            body["buffer"]
            for body in data.get("response_body") or []
            if (body.get("buffer") or {}).get("flag") == CHOOSE_SERVER_FLAG
        ),
        None,
    )
    if buffer is None:
        raise AgoraError("unexpected Agora access point response")
    code = int(buffer.get("code") or 0)
    if code:
        raise AgoraError(
            f"Agora access point refused to join: {AP_CODE_HINTS.get(code, 'request rejected')} (code {code})",
            code=code,
            retryable=1010200 <= code < 1010300,  # 这一段是服务端暂无可用节点
        )
    addresses = buffer.get("edges_services") or []
    if not addresses:
        raise AgoraError("Agora access point returned no gateway")
    cert = buffer.get("cert")
    return {
        "addresses": addresses,
        "ap_response": {
            "code": code,
            "server_ts": data.get("enter_ts"),
            "uid": buffer.get("uid"),
            "cid": buffer.get("cid"),
            "cname": buffer.get("cname"),
            "detail": {**(buffer.get("detail") or {}), **(data.get("detail") or {})},
            "flag": buffer.get("flag"),
            "opid": data.get("opid"),
            "cert": cert,
            "ticket": cert,
        },
    }


class AgoraSession:
    """一次网关会话。断开后不复用，由上层新建会话重连。"""

    def __init__(self, *, app_id: str, token: str, channel: str, uid: int, proxy: ProxyConfig):
        self._app_id = app_id
        self._token = token
        self._channel = channel
        self._uid = uid
        self._proxy = proxy
        self._sid = uuid.uuid4().hex.upper()
        self._process_id = f"process-{uuid.uuid4()}"
        self._started_at = time.monotonic()

        self._http: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._ice: RTCIceTransport | None = None
        self._dtls: RTCDtlsTransport | None = None
        self._tasks: list[asyncio.Task] = []
        self._requests: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._last_message = 0.0

        self._codec: RTCRtpCodecParameters | None = None
        self._extensions: list[RTCRtpHeaderExtensionParameters] = []
        self._cname = ""
        self._sender: RTCRtpSender | None = None
        self._mid = 1
        self._closing = False

        self.uid = uid
        # 会话意外断开时得到原因；主动 close() 不会触发。
        self.lost: asyncio.Future[AgoraError] = asyncio.get_running_loop().create_future()

    @property
    def connected(self) -> bool:
        return self._ws is not None and not self._closing and not self.lost.done()

    # ---- 建立连接 ----

    async def open(self) -> None:
        self._http = aiohttp.ClientSession()
        try:
            server = await self._choose_server()
            error: AgoraError | None = None
            for address in server["addresses"]:
                try:
                    await self._join_gateway(address, server["ap_response"])
                    if self.lost.done():
                        raise self.lost.result()
                    return
                except AgoraError as exc:
                    if not exc.retryable:
                        raise
                    logger.debug("[VOICE] gateway failed, try next: %s", exc)
                    error = exc
                    await self._reset()
            raise error or AgoraError("no Agora gateway available")
        except BaseException:
            await self.close()
            raise

    async def _choose_server(self) -> dict[str, Any]:
        payload = {
            "appid": self._app_id,
            "client_ts": int(time.time() * 1000),
            "opid": random.randrange(10**12),
            "sid": self._sid,
            "request_bodies": [
                {
                    "uri": CHOOSE_SERVER_URI,
                    "buffer": {
                        "cname": self._channel,
                        "detail": {"11": AREA_CODE, "17": "1", "22": AREA_CODE},
                        "key": self._token,
                        "service_ids": [CHOOSE_SERVER_SERVICE],
                        "uid": self._uid,
                    },
                }
            ],
        }
        body = json.dumps(payload)

        def attempt(host: str) -> Callable[[], Awaitable[dict[str, Any]]]:
            async def run() -> dict[str, Any]:
                url = f"https://{host}/api/v2/transpond/webrtc?v=2"
                # FormData 只有在带文件或显式指定时才会用 multipart，服务端只认 multipart。
                form = aiohttp.FormData(default_to_multipart=True)
                form.add_field("request", body)
                try:
                    async with self._http.post(
                        url,
                        data=form,
                        proxy=build_aiohttp_proxy(url, self._proxy),
                        timeout=aiohttp.ClientTimeout(total=AP_TIMEOUT),
                    ) as resp:
                        if resp.status != 200:
                            raise AgoraError(f"Agora access point HTTP {resp.status}")
                        data = await resp.json(content_type=None)
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                    raise AgoraError(f"Agora access point unreachable: {exc!r}") from exc
                return parse_choose_server(data)

            return run

        return await first_success(
            [[attempt(h) for h in AP_HOSTS], [attempt(h) for h in AP_BACKUP_HOSTS]],
            delay=AP_BACKUP_DELAY,
        )

    async def _connect_ws(self, address: dict[str, Any]) -> aiohttp.ClientWebSocketResponse:
        def attempt(url: str) -> Callable[[], Awaitable[aiohttp.ClientWebSocketResponse]]:
            async def run() -> aiohttp.ClientWebSocketResponse:
                try:
                    return await asyncio.wait_for(
                        self._http.ws_connect(
                            url, proxy=build_websocket_proxy(self._proxy) or None, max_msg_size=0
                        ),
                        WS_TIMEOUT,
                    )
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                    raise AgoraError(f"Agora gateway unreachable: {exc!r}") from exc

            return run

        normal, fallback = gateway_urls(address)
        return await first_success(
            [[attempt(u) for u in normal], [attempt(u) for u in fallback]],
            delay=WS_443_DELAY,
            discard=lambda ws: ws.close(),
        )

    async def _join_gateway(self, address: dict[str, Any], ap_response: dict[str, Any]) -> None:
        self._ws = await self._connect_ws(address)
        self._last_message = time.monotonic()
        self._tasks.append(asyncio.create_task(self._read_loop(self._ws), name="oopz_agora_read"))

        # 网关有公网地址，本机候选足够，不需要 STUN（默认的 Google STUN 在国内会超时）。
        gatherer = RTCIceGatherer(iceServers=[])
        await gatherer.gather()
        self._ice = RTCIceTransport(gatherer)
        self._ice._connection.ice_controlling = True
        self._dtls = RTCDtlsTransport(self._ice, [RTCCertificate.generateCertificate()])

        response = await self._request("join_v3", self._join_message(ap_response))
        uid = response.get("uid")
        if uid is not None:
            self.uid = int(uid)
        ortc = response.get("ortc") or {}
        try:
            self._load_rtp_parameters(ortc)
            await asyncio.wait_for(self._connect_media(ortc), MEDIA_TIMEOUT)
        except asyncio.TimeoutError as exc:
            raise AgoraError("Agora media connection timeout, UDP may be blocked") from exc
        except (KeyError, TypeError, ValueError, AssertionError) as exc:
            raise AgoraError(f"unexpected Agora join response: {exc!r}") from exc

        self._ice.on("statechange", self._on_media_state)
        self._dtls.on("statechange", self._on_media_state)
        self._tasks.append(asyncio.create_task(self._ping_loop(), name="oopz_agora_ping"))
        self._on_media_state()

    def _join_message(self, ap_response: dict[str, Any]) -> dict[str, Any]:
        ice = self._ice.iceGatherer.getLocalParameters()
        fingerprint = next(
            f for f in self._dtls.getLocalParameters().fingerprints if f.algorithm == "sha-256"
        )
        return {
            "p2p_id": 1,
            "session_id": self._sid,
            "app_id": self._app_id,
            "channel_key": self._token,
            "channel_name": self._channel,
            "sdk_version": SDK_VERSION,
            "browser": USER_AGENT,
            "process_id": self._process_id,
            "mode": "live",
            "codec": "vp8",
            "role": "host",
            "has_changed_gateway": False,
            "ap_response": ap_response,
            "extend": "",
            "details": {},
            "features": {"rejoin": True},
            "attributes": {"userAttributes": USER_ATTRIBUTES},
            "join_ts": int(time.time() * 1000),
            "ortc": {
                "iceParameters": {"iceUfrag": ice.usernameFragment, "icePwd": ice.password},
                "dtlsParameters": {
                    "fingerprints": [
                        {"hashFunction": fingerprint.algorithm, "fingerprint": fingerprint.value}
                    ]
                },
                "rtpCapabilities": RTP_CAPABILITIES,
                "version": "2",
            },
        }

    def _load_rtp_parameters(self, ortc: dict[str, Any]) -> None:
        self._cname = str(ortc.get("cname") or "")
        capabilities = ortc["rtpCapabilities"]
        groups = [capabilities.get("sendrecv") or {}, capabilities.get("recv") or {}]
        opus = next(
            (
                codec
                for group in groups
                for codec in group.get("audioCodecs") or []
                if codec["rtpMap"]["encodingName"].lower() == "opus"
            ),
            None,
        )
        if opus is None:
            raise AgoraError("Agora gateway does not accept Opus", retryable=False)
        self._codec = RTCRtpCodecParameters(
            mimeType="audio/opus",
            clockRate=SAMPLE_RATE,
            channels=2,
            payloadType=int(opus["payloadType"]),
        )
        self._extensions = [
            RTCRtpHeaderExtensionParameters(id=int(ext["entry"]), uri=ext["extensionName"])
            for group in groups
            for ext in group.get("audioExtensions") or []
        ]

    async def _connect_media(self, ortc: dict[str, Any]) -> None:
        ice, dtls = ortc["iceParameters"], ortc["dtlsParameters"]
        for item in ice["candidates"]:
            await self._ice.addRemoteCandidate(
                RTCIceCandidate(
                    component=1,
                    foundation=str(item["foundation"]),
                    ip=item["ip"],
                    port=int(item["port"]),
                    priority=int(item["priority"]),
                    protocol=item["protocol"],
                    type=item["type"],
                )
            )
        await self._ice.addRemoteCandidate(None)
        # 按 lite 端处理会采用常规提名，只选定一条线路；对完整 ICE 端同样有效。
        await self._ice.start(
            RTCIceParameters(
                usernameFragment=ice["iceUfrag"], password=ice["icePwd"], iceLite=True
            )
        )
        if self._ice.state != "completed":
            raise AgoraError("Agora media connection failed, UDP may be blocked")

        self._dtls._set_role("client" if dtls.get("role") == "server" else "server")
        await self._dtls.start(
            RTCDtlsParameters(
                fingerprints=[
                    RTCDtlsFingerprint(
                        algorithm=item.get("algorithm") or item["hashFunction"],
                        value=item["fingerprint"],
                    )
                    for item in dtls["fingerprints"]
                ]
            )
        )
        if self._dtls.state != "connected":
            raise AgoraError("Agora DTLS handshake failed")

    # ---- 信令 ----

    async def _request(self, kind: str, message: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._ws is None or self._ws.closed:
            raise AgoraError("Agora gateway is not connected")
        request_id = secrets.token_hex(3)
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._requests[request_id] = future
        body: dict[str, Any] = {"_id": request_id, "_type": kind}
        if message is not None:
            body["_message"] = message
        try:
            await self._ws.send_json(body)
            response = await asyncio.wait_for(future, REQUEST_TIMEOUT)
        except asyncio.TimeoutError as exc:
            raise AgoraError(f"Agora gateway did not answer {kind}") from exc
        except (aiohttp.ClientError, ConnectionError) as exc:
            raise AgoraError(f"Agora gateway connection lost: {exc!r}") from exc
        finally:
            self._requests.pop(request_id, None)

        result = response.get("_message")
        result = result if isinstance(result, dict) else {}
        if response.get("_result") == "success":
            return result
        code = int(result.get("error_code") or result.get("code") or 0)
        detail = result.get("error_str") or CODE_HINTS.get(code) or response.get("_result")
        raise AgoraError(
            f"Agora gateway rejected {kind}: {detail} (code {code})",
            code=code,
            retryable=code in RETRYABLE_CODES,
        )

    async def _read_loop(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        try:
            async for msg in ws:
                self._last_message = time.monotonic()
                if msg.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                    continue
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    continue
                if isinstance(data, dict):
                    self._handle_message(data)
        finally:
            error = AgoraError(f"Agora gateway closed the connection (code {ws.close_code})")
            for future in self._requests.values():
                if not future.done():
                    future.set_exception(error)
            self._set_lost(error)

    def _handle_message(self, data: dict[str, Any]) -> None:
        future = self._requests.get(str(data.get("_id") or ""))
        if future is not None:
            if not future.done():
                future.set_result(data)
            return
        kind = data.get("_type")
        message = data.get("_message")
        message = message if isinstance(message, dict) else {}
        if kind in ("on_notification", "on_user_banned", "on_user_license_banned"):
            code = int(message.get("code") or message.get("error_code") or 0)
            logger.debug("[VOICE] gateway notification %s: %s", kind, message)
            if kind != "on_notification" or code in QUIT_CODES:
                hint = CODE_HINTS.get(code, "server asked to quit")
                self._set_lost(
                    AgoraError(f"removed from Agora room: {hint} (code {code})", code=code, retryable=False)
                )
            elif code in RETRYABLE_CODES:
                self._set_lost(AgoraError(f"Agora asked to reconnect (code {code})", code=code))

    async def _ping_loop(self) -> None:
        while True:
            await asyncio.sleep(PING_INTERVAL)
            if time.monotonic() - self._last_message > SILENT_TIMEOUT:
                self._set_lost(AgoraError("Agora gateway stopped responding"))
                return
            try:
                await self._request("ping")
            except AgoraError as exc:
                logger.debug("[VOICE] ping failed: %s", exc)

    def _on_media_state(self) -> None:
        if self._ice.state in ("failed", "closed") or self._dtls.state in ("failed", "closed"):
            self._set_lost(AgoraError("Agora media connection lost"))

    def _set_lost(self, error: AgoraError) -> None:
        if not self._closing and not self.lost.done():
            self.lost.set_result(error)

    # ---- 对外操作 ----

    async def publish(self, player: AudioPlayer) -> None:
        await self.unpublish()
        sender = RTCRtpSender(PlayerTrack(player), self._dtls)
        await self._request(
            "publish",
            {
                "state": "offer",
                "p2p_id": 1,
                "ortc": [
                    {
                        "stream_type": "audio",
                        "attributes": {"hq": False, "lq": False, "stereo": False, "speech": False},
                        "ssrcs": [{"ssrcId": sender._ssrc}],
                    }
                ],
                "mode": "live",
                "extend": "",
                "twcc": False,
                "rtx": True,
            },
        )
        self._mid += 1
        self._sender = sender
        await sender.send(
            RTCRtpSendParameters(
                codecs=[self._codec],
                headerExtensions=self._extensions,
                rtcp=RTCRtcpParameters(cname=self._cname, mux=True, ssrc=sender._ssrc),
            )
        )

    async def unpublish(self) -> None:
        sender, self._sender = self._sender, None
        if sender is None:
            return
        await sender.stop()
        try:
            await self._request(
                "unpublish",
                {
                    "stream_id": self.uid,
                    "ortc": [
                        {
                            "stream_type": "audio",
                            "ssrcs": [{"ssrcId": sender._ssrc}],
                            "mid": str(self._mid),
                        }
                    ],
                },
            )
        except AgoraError as exc:
            logger.debug("[VOICE] unpublish failed: %s", exc)

    async def send_data_stream(self, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, separators=(",", ":")).encode()
        await self._request(
            "data_stream",
            {
                "payload": base64.b64encode(raw).decode(),
                "syncWithAudio": False,
                "sendTs": int((time.monotonic() - self._started_at) * 1000),
            },
        )

    async def _reset(self) -> None:
        """释放当前网关的资源，保留 HTTP 会话以便换下一台网关。"""
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._sender is not None:
            await self._sender.stop()
            self._sender = None
        if self._dtls is not None:
            self._dtls.remove_all_listeners()
            await self._dtls.stop()
            self._dtls = None
        if self._ice is not None:
            self._ice.remove_all_listeners()
            await self._ice.stop()
            self._ice = None
        if self._ws is not None:
            await self._ws.close()
            self._ws = None
        if not self._closing and self.lost.done():
            self.lost = asyncio.get_running_loop().create_future()

    async def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._ws is not None and not self._ws.closed and not self.lost.done():
            try:
                await asyncio.wait_for(self._request("leave"), 3)
            except (AgoraError, asyncio.TimeoutError):
                logger.debug("[VOICE] leave request failed", exc_info=True)
        await self._reset()
        if self._http is not None:
            await self._http.close()
            self._http = None
