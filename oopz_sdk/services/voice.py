from __future__ import annotations

import asyncio
import logging
import mimetypes
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Coroutine, cast

from oopz_sdk import models
from oopz_sdk.exceptions import OopzApiError, OopzAuthError, OopzConnectionError
from oopz_sdk.models.event import VoiceChannelPresenceEvent
from oopz_sdk.services import BaseService
from oopz_sdk.transport.voice_browser import BrowserVoiceTransport, download_audio
from oopz_sdk.transport.voice_native import NativeVoiceTransport

logger = logging.getLogger(__name__)

# wait_for 和 gather 可能用子任务执行换房，保留发起操作的播完回调。
_play_end_task: ContextVar[asyncio.Task | None] = ContextVar("oopz_play_end_task", default=None)


def create_voice_backend(config) -> NativeVoiceTransport | BrowserVoiceTransport:
    """按 ``config.voice_backend`` 创建语音后端。"""
    if config.voice_backend == "native":
        return NativeVoiceTransport(config)
    if config.voice_backend == "browser":
        return BrowserVoiceTransport(config)
    raise ValueError(
        f"voice_backend must be 'native' or 'browser', got {config.voice_backend!r}"
    )


class _PendingPlay:
    # 后续切歌取消时，已确认的音轨不再等待旧广播。
    observed = False


class Voice(BaseService):
    """管理语音频道、播放和当前房间的后台任务。"""

    def __init__(self, owner, config, transport, signer, cache):
        super().__init__(owner, config, transport, signer, cache)
        self.backend = create_voice_backend(config)
        self._backend_lock = asyncio.Lock()
        self._current_sign: models.ChannelSign | None = None
        self._current_area: str | None = None
        self._current_channel: str | None = None
        self._joining: asyncio.Task[models.ChannelSign] | None = None
        self._join_generation = 0
        self._entering: tuple[str, str] | None = None
        self._confirmed_entry: tuple[str, str] | None = None
        self._departed: tuple[str, str] | None = None
        self._preparing: asyncio.Task | None = None
        self._page_pending = False
        self._room_tasks: set[asyncio.Task] = set()
        self._playing_duration: float | None = None
        self._reported_finish: tuple[int, float] | None = None
        self._pending_plays: list[_PendingPlay] = []

    @property
    def current_sign(self) -> models.ChannelSign | None:
        return self._current_sign

    async def start(self) -> None:
        await self.backend.start()

    async def close(self) -> None:
        self._cancel_join()
        await self._leave_room(close=True)

    async def join(
        self,
        *,
        area: str,
        channel: str,
        from_area: str = "",
        from_channel: str = "",
        rtc_uid: str | int | None = None,
    ) -> models.ChannelSign:
        if self._bot.is_stopping():
            raise OopzConnectionError("bot is stopping")
        if self._cancel_join():
            generation = self._join_generation
            await self._leave_room()
            # 清理期间可能又入房或退房，即使新任务已经结束也不能恢复旧请求。
            if generation != self._join_generation:
                raise OopzConnectionError("left voice channel during join")
        previous = (self._current_area, self._current_channel) if self._current_sign is not None else None
        joining = self._joining = asyncio.create_task(
            self._join(area, channel, from_area, from_channel, rtc_uid)
        )
        try:
            return await joining
        except BaseException as exc:
            if self._joining is not joining:
                # 新请求已接管房间，旧请求只转换由退房或换房触发的取消。
                if isinstance(exc, asyncio.CancelledError):
                    raise OopzConnectionError("left voice channel during join") from exc
                raise
            self._joining = None
            self._entering = None
            try:
                if self._departed or self._confirmed_entry or (self._current_channel and self._current_sign is None):
                    # 签名返回后本地已切到新频道，连接失败时仍需通知原频道的播放队列。
                    await self._disconnect(self._departed or previous)
            except OopzAuthError as auth_error:
                # 后台换房失败时，断线回调的鉴权错误也要交给 Bot 处理。
                await self._bot._handle_voice_auth_error(auth_error)
            except Exception:
                logger.warning("leave after failed Voice.join", exc_info=True)
            raise
        finally:
            if self._joining is joining:
                self._joining = None

    async def _join(
        self, area: str, channel: str, from_area: str, from_channel: str, rtc_uid: str | int | None,
    ) -> models.ChannelSign:
        if rtc_uid is None:
            rtc_uid = (await self._bot.person.get_self_detail()).pid
        rtc_uid = str(rtc_uid)
        self._entering = (area, channel)
        sign = await self._bot.channels.enter_channel(
            channel=channel,
            area=area,
            channel_type="VOICE",
            from_channel=from_channel,
            from_area=from_area,
            pid=rtc_uid,
        )
        self._entering = None
        await self._set_room(area, channel)
        # 新房间的心跳和监听任务独立于换房回调。
        _play_end_task.set(None)
        # 后端关闭会终止语音线程，新房间要等旧线程退出后才能连接。
        async with self._backend_lock:
            await self._connect(sign, rtc_uid)
        self._current_sign = sign
        heartbeat = asyncio.create_task(self._identity_heartbeat(rtc_uid), name="oopz_voice_identity_heartbeat")
        self._room_tasks.add(heartbeat)
        if self._config.voice_backend == "native":
            watch = asyncio.create_task(self._watch_native(area, channel), name="oopz_voice_watch_native")
            self._room_tasks.add(watch)
        return sign

    async def _connect(self, sign: models.ChannelSign, rtc_uid: str) -> None:
        if not sign.rtc_token or not sign.rtc_channel_name:
            raise RuntimeError("enter_channel returned no supplierSign/roomId")
        ok = await self.backend.join(
            app_id=self._config.agora_app_id,
            token=sign.rtc_token,
            room_id=sign.rtc_channel_name,
            uid=rtc_uid,
            oopz_uid=self._config.person_uid,
        )
        if not ok:
            raise RuntimeError("failed to join Agora room")
        if not await self.backend.send_identity(self._config.person_uid, rtc_uid):
            raise RuntimeError("voice identity bridge not ready: Agora signaling is not connected")

    def _cancel_join(self) -> bool:
        """使等待退房的请求失效，返回是否取消了正在执行的入房任务。"""
        self._join_generation += 1
        if self._joining is None:
            return False
        self._joining.cancel()
        self._joining = None
        self._entering = None
        return True

    async def _set_room(self, area: str | None = None, channel: str | None = None) -> None:
        self._reset_playback()
        # 等待旧回调退出前先切换频道，期间收到的移出通知仍能中断新连接。
        self._confirmed_entry = None
        self._departed = None
        self._current_sign = None
        self._current_area, self._current_channel = area, channel
        tasks, self._room_tasks = self._room_tasks, set()
        caller = _play_end_task.get()
        if caller is not None and caller in tasks:
            # 回调可以先退房再入房，直到回调返回前，外部切换仍应能取消它。
            tasks.remove(caller)
            self._room_tasks.add(caller)
        tasks.discard(asyncio.current_task())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def leave(self) -> None:
        self._cancel_join()
        await self._leave_room()

    async def _leave_room(self, *, close: bool = False) -> None:
        area, channel = self._current_area, self._current_channel
        must_leave = area and channel and not self._departed
        if self._confirmed_entry:
            # 换房期间平台可能已进入新频道，语音后端仍连着旧频道。
            area, channel = self._confirmed_entry
            must_leave = True
        elif must_leave and self._current_sign is not None and self._config.voice_backend == "native":
            # 在下一次轮询前停机时，已断开的连接也可能被其他设备接管。
            must_leave = await self.backend.get_state() != "idle"
        first_error = None
        for step in (self._set_room(), self._release_backend(close)):
            try:
                await step
            except BaseException as exc:
                if first_error is None:
                    first_error = exc
                else:
                    logger.exception("释放语音后端失败")

        if must_leave and (area, channel) == self._entering:
            # 沿用原有的 Oopz 入房状态，重进失败时由 join() 退房。
            if self._current_channel is None:
                self._current_area, self._current_channel = area, channel
        elif must_leave and (area, channel) != (self._current_area, self._current_channel):
            try:
                result = await self._bot.channels.leave_voice_channel(
                    channel=channel, area=area, target=self._config.person_uid,
                )
                if not result.ok:
                    raise OopzApiError(result.message or "failed to leave voice channel")
            except Exception:
                if first_error is None:
                    raise
                logger.exception("退出 Oopz 语音频道失败")
        if first_error is not None:
            raise first_error

    async def _release_backend(self, close: bool) -> None:
        async with self._backend_lock:
            if self._current_channel is not None:
                return
            # 取消调用方时仍要等后端释放音轨和连接，再让下一次入房使用后端。
            cleanup = asyncio.create_task(self.backend.close() if close else self.backend.leave())
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                try:
                    await cleanup
                except Exception:
                    logger.exception("取消退房后释放语音后端失败")
                raise

    async def _handle_presence(self, event: VoiceChannelPresenceEvent) -> None:
        if self._config.person_uid not in event.persons:
            return
        area, channel = event.area, event.channel
        # 入房响应返回前，平台可能已将账号从目标频道移回原频道。
        current = self._confirmed_entry or (self._current_area, self._current_channel)
        if event.event_name == "voice.enter":
            if (area, channel) == self._entering:
                self._confirmed_entry = self._entering
                if self._current_channel and current != self._entering:
                    self._departed = current
                return
            if (area, channel) == current:
                return
            area, channel = event.from_area or event.area, event.from_channel
        if (area, channel) == self._entering:
            # 已从目标频道移出，即使入房响应还在路上也不能开始推流。
            self._confirmed_entry = None
            self._cancel_join()
        elif (area, channel) != current:
            return
        elif self._entering and event.event_name == "voice.leave":
            # 主动换房时，离开旧频道的推送可能先于 enter_channel 的响应。
            self._departed = (area, channel)
            return
        elif self._current_sign is None:
            self._cancel_join()
        # Oopz 已将本账号移出频道，Agora 的连接可能仍在推流。
        self._departed = (area, channel)
        await self._disconnect(self._departed)

    async def _disconnect(self, room: tuple[str, str] | None) -> None:
        try:
            await self._leave_room()
        finally:
            if room is not None:
                await self._notify_disconnected(*room)

    async def _notify_disconnected(self, area: str, channel: str) -> None:
        # 等旧回调退出时可能已经重新入房，旧连接的通知不能打断新连接。
        if self._current_channel is not None:
            return
        if self._joining is not None:
            self._departed = (area, channel)
            return
        event = models.VoiceDisconnectedEvent(area=area, channel=channel)
        await self._bot.dispatcher.dispatch(
            "voice.disconnected", event, self._bot._make_context(event=event),
        )

    def _cancel_preparation(self) -> None:
        if self._preparing is not None:
            if not self._preparing.cancel():
                # 播放请求已完成，读取下一首时保留正在播放的音轨。
                self._page_pending = False
            self._preparing = None

    def _reset_playback(self) -> None:
        self._cancel_preparation()
        self._page_pending = False
        self._pending_plays.clear()
        self._playing_duration = None

    async def play_url(self, url: str) -> dict[str, Any]:
        if not url.strip():
            raise ValueError("url cannot be empty")
        if self._config.voice_backend == "browser":
            return await self._prepare_play(self.backend.play_url(url), in_browser=True)
        return await self._prepare_play(download_audio(url, self._config.proxy))

    async def _prepare_play(
        self, request: Coroutine[Any, Any, tuple[bytes, str] | dict[str, Any]], *, in_browser: bool = False,
    ) -> dict[str, Any]:
        # 原生下载和浏览器读文件、绑定身份期间都可能停播或换房。
        self._cancel_preparation()
        pending = self._preparing = asyncio.create_task(request)
        if in_browser:
            self._page_pending = True
        try:
            await asyncio.gather(pending, return_exceptions=True)
            if self._preparing is not pending:
                return {"ok": False, "error": "superseded"}
            result = pending.result()
        except asyncio.CancelledError:
            # 取消等待不会终止网页里已经发起的播放。换歌后由新请求接管。
            if self._page_pending and self._preparing is pending:
                await self.backend.stop_audio()
            raise
        finally:
            if self._preparing is pending:
                self._preparing = None
                self._page_pending = False
        if isinstance(result, dict):
            return result
        data, mime_type = result
        return await self.play_bytes(data, mime_type=mime_type)

    async def play_file(self, file_path: str, *, mime_type: str | None = None) -> dict[str, Any]:
        if not file_path.strip():
            raise ValueError("file_path cannot be empty")
        path = Path(file_path)
        if not path.is_file():
            raise FileNotFoundError(file_path)
        if self._config.voice_backend == "browser":
            async def read_file() -> tuple[bytes, str]:
                # 连续切歌时，由实际开始读文件的请求中止网页里尚未加载完的音轨。
                if self._page_pending:
                    await self.backend.stop_audio()
                    self._page_pending = False
                data = await asyncio.to_thread(path.read_bytes)
                return data, mime_type or mimetypes.guess_type(file_path)[0] or "audio/mpeg"

            return await self._prepare_play(read_file())
        return await self._play(self.backend.play_file(file_path, mime_type=mime_type))

    async def play_bytes(self, data: bytes, *, mime_type: str = "audio/mpeg") -> dict[str, Any]:
        if not data:
            raise ValueError("data cannot be empty")
        return await self._play(self.backend.play_bytes(data, mime_type=mime_type))

    async def _play(self, request: Coroutine[Any, Any, dict[str, Any]]) -> dict[str, Any]:
        if self._config.voice_backend == "browser":
            return await self._prepare_play(request, in_browser=True)
        self._cancel_preparation()
        # 后端发布音轨后还要广播状态，播放结果可能乱序返回。
        pending = _PendingPlay()
        self._pending_plays.append(pending)
        result = None
        try:
            result = await request
        finally:
            if pending not in self._pending_plays:
                result = {"ok": False, "error": "superseded"}
            elif pending.observed:
                self._pending_plays.remove(pending)
            elif result is not None and result["ok"]:
                del self._pending_plays[:self._pending_plays.index(pending) + 1]
                self._playing_duration = result["duration"]
            else:
                index = self._pending_plays.index(pending)
                self._pending_plays.pop(index)
                backend = cast(NativeVoiceTransport, self.backend)
                status = await backend.get_status()
                finished = backend.last_finished
                if not status["hasTrack"] and finished is None:
                    # 主动撤下旧音轨后，迟到的广播不能恢复它的播完通知。
                    del self._pending_plays[:index]
                    self._playing_duration = None
                elif result is None:
                    if finished is None:
                        self._playing_duration = status["duration"]
                    elif finished != self._reported_finish:
                        _, self._playing_duration = finished
                    for earlier in self._pending_plays[:index]:
                        earlier.observed = True
        return result

    async def _notify_play_end(self, event: models.VoicePlayEndEvent) -> None:
        task = asyncio.current_task()
        token = _play_end_task.set(task)
        try:
            await self._bot.dispatcher.dispatch(
                "voice.play_end", event, self._bot._make_context(event=event),
            )
        except OopzAuthError as exc:
            await self._bot._handle_voice_auth_error(exc)
        finally:
            self._room_tasks.discard(task)
            _play_end_task.reset(token)

    async def _watch_native(self, area: str, channel: str) -> None:
        backend = cast(NativeVoiceTransport, self.backend)
        try:
            # get_state 只读内存。重连期间保留原播放状态，连接终止后才回到 idle。
            while True:
                await asyncio.sleep(0.2)
                state = await backend.get_state()
                if state == "idle":
                    # 同账号可能已在另一台设备接管语音，不能再按 UID 踢出。
                    if self._entering:
                        self._departed = (area, channel)
                        return
                    await self._set_room()
                    await self._notify_disconnected(area, channel)
                    return
                if state == "joined" and self._playing_duration is not None:
                    if any(not play.observed for play in self._pending_plays):
                        continue
                    ended = models.VoicePlayEndEvent(
                        area=area, channel=channel, duration=self._playing_duration,
                    )
                    self._reported_finish = backend.last_finished
                    self._playing_duration = None
                    # 回调可能正在下载下一首，仍需及时检测 Agora 断开。
                    task = asyncio.create_task(self._notify_play_end(ended))
                    self._room_tasks.add(task)
        except OopzAuthError as exc:
            await self._bot._handle_voice_auth_error(exc)

    async def stop(self) -> None:
        self._reset_playback()
        await self.backend.stop_audio()

    async def pause(self) -> bool:
        return await self.backend.pause()

    async def resume(self) -> bool:
        return await self.backend.resume()

    async def seek(self, seconds: float) -> bool:
        return await self.backend.seek(seconds)

    async def set_volume(self, volume: int) -> bool:
        return await self.backend.set_volume(volume)

    async def get_state(self) -> str:
        return await self.backend.get_state()

    async def get_current_time(self) -> float:
        return await self.backend.get_current_time()

    async def _identity_heartbeat(self, rtc_uid: str) -> None:
        while True:
            await asyncio.sleep(10)
            try:
                await self.backend.send_identity(self._config.person_uid, rtc_uid)
            except Exception:
                logger.debug("语音身份心跳发送失败", exc_info=True)
