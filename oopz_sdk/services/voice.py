from __future__ import annotations

import asyncio
import logging
import mimetypes
from collections import Counter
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
        # 接管期间，新目标、已发出的入房请求和平台确认的房间可能各不相同。
        self._entering: tuple[str, str] | None = None
        self._requested_room: tuple[str, str] | None = None
        self._platform_room: tuple[str, str] | None = None
        self._releasing: asyncio.Event | None = None
        self._gateway_room: tuple[str, str] | None = None
        self._pending_leaves: Counter[tuple[str, str]] = Counter()
        # 换房期间保留要通知的播放队列，直到新连接成功或断线通知发出。
        self._disconnect_room: tuple[str, str] | None = None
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
        self._disconnect_room = None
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
        room = (area, channel)
        interrupted = self._cancel_join(room)
        generation = self._join_generation
        try:
            if interrupted:
                await self._leave_room()
            # 仅在退房请求发出前，才可接管已确认的同一频道。
            elif self._releasing is not None and (self._requested_room or self._platform_room != room):
                await self._releasing.wait()
            if generation != self._join_generation:
                raise OopzConnectionError("left voice channel during join")
            self._joining = asyncio.create_task(
                self._join(room, from_area, from_channel, rtc_uid)
            )
            sign = await self._joining
        except BaseException as exc:
            if generation != self._join_generation:
                # 新请求已接管房间，旧请求只转换由退房或换房触发的取消。
                if isinstance(exc, asyncio.CancelledError):
                    raise OopzConnectionError("left voice channel during join") from exc
                raise
            self._joining = None
            self._entering = None
            try:
                if (self._current_channel or self._platform_room) and not self._connected_to_platform():
                    await self._disconnect()
                else:
                    # 接管前一次换房时可能已经退房。
                    await self._notify_disconnected()
            except OopzAuthError as auth_error:
                # 后台换房失败时，断线回调的鉴权错误也要交给 Bot 处理。
                await self._bot._handle_voice_auth_error(auth_error)
            except Exception:
                logger.warning("leave after failed Voice.join", exc_info=True)
            raise
        if generation == self._join_generation:
            self._joining = None
        return sign

    async def _join(
        self, room: tuple[str, str], from_area: str, from_channel: str, rtc_uid: str | int | None,
    ) -> models.ChannelSign:
        if rtc_uid is None:
            rtc_uid = (await self._bot.person.get_self_detail()).pid
        rtc_uid = str(rtc_uid)
        area, channel = room
        self._requested_room = room
        try:
            sign = await self._bot.channels.enter_channel(
                channel=channel,
                area=area,
                channel_type="VOICE",
                from_channel=from_channel,
                from_area=from_area,
                pid=rtc_uid,
            )
        except asyncio.CancelledError:
            # 调用方直接取消换房时，先确认是否仍在原频道。接管请求自行核对。
            if self._joining is asyncio.current_task():
                await self._resolve_entry()
            raise
        except Exception:
            self._requested_room = None
            raise
        self._track_switch(room)
        self._requested_room = None
        self._entering = None
        await self._set_room(area, channel)
        # 新房间的心跳和监听任务独立于换房回调。
        _play_end_task.set(None)
        # 后端关闭会终止语音线程，新房间要等旧线程退出后才能连接。
        async with self._backend_lock:
            await self._connect(sign, rtc_uid)
        self._current_sign = sign
        self._disconnect_room = room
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

    def _cancel_join(self, target: tuple[str, str] | None = None) -> bool:
        """中断旧请求，保留尚未确认的入房目标供退房时核对。"""
        self._join_generation += 1
        self._entering = target
        if self._joining is None:
            return False
        self._joining.cancel()
        self._joining = None
        return True

    async def _set_room(self, area: str | None = None, channel: str | None = None) -> None:
        self._reset_playback()
        # 等待旧回调退出前先切换频道，期间收到的移出通知仍能中断新连接。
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
        self._disconnect_room = None
        await self._leave_room()

    def _connected_to_platform(self) -> bool:
        return self._current_sign is not None and self._platform_room == (self._current_area, self._current_channel)

    async def _leave_room(self, *, close: bool = False) -> None:
        if self._releasing is not None:
            generation = self._join_generation
            await self._finish_cleanup(self._releasing.wait())
            # 同房重进可能已经拿到签名，仍需释放这次被打断的连接。
            if generation != self._join_generation or not (close or self._current_channel or self._platform_room):
                return
        # 在下一次轮询前停机时，已断开的连接也可能被其他设备接管。
        if self._connected_to_platform() and self._config.voice_backend == "native":
            if await self.backend.get_state() == "idle":
                self._platform_room = None
        steps = [self._set_room(), self._finish_cleanup(self._release_backend(close))]
        releasing = None
        if self._platform_room or self._requested_room:
            releasing = self._releasing = asyncio.Event()
            steps.append(self._finish_cleanup(self._leave_platform()))

        first_error = None
        for step in steps:
            try:
                await step
            except BaseException as exc:
                if first_error is None:
                    first_error = exc
                else:
                    logger.exception("清理语音房间失败")
        if releasing is not None:
            self._releasing = None
            releasing.set()
        if first_error is not None:
            raise first_error

    async def _resolve_entry(self) -> None:
        """仅在入房请求被取消且网关尚未确认时，核对本账号所在的频道。"""
        requested = self._requested_room
        if requested is None:
            return
        owner = self._joining
        try:
            if requested == self._platform_room:
                return
            area, channel = requested
            actual = await self._bot.channels.get_voice_channel_for_user(area, self._config.person_uid)
            # 查询期间收到的进出房推送优先于成员列表。
            if self._requested_room is None or self._platform_room == requested:
                return
            if actual == channel:
                self._track_switch(requested)
            elif self._platform_room and self._platform_room[0] == area and self._platform_room[1] != actual:
                self._platform_room = None
        finally:
            # 核对期间被退房或停机中断时，请求仍由接管方处理。
            if self._joining is owner:
                self._requested_room = None

    async def _leave_platform(self) -> None:
        if self._joining is not None or self._current_channel is not None:
            return
        await self._resolve_entry()
        room = self._platform_room
        if room is not None and room != self._entering:
            self._platform_room = None
            self._expect_leave(room)
            try:
                result = await self._bot.channels.leave_voice_channel(
                    area=room[0], channel=room[1], target=self._config.person_uid,
                )
                if not result.ok:
                    raise OopzApiError(result.message or "failed to leave voice channel")
            except (Exception, asyncio.CancelledError):
                self._consume_leave(room)
                raise

    async def _release_backend(self, close: bool) -> None:
        async with self._backend_lock:
            if self._current_channel is not None:
                return
            if close:
                await self.backend.close()
            else:
                await self.backend.leave()

    async def _finish_cleanup(self, step: Coroutine[Any, Any, Any]) -> None:
        # 调用方取消等待时，先完成退房再把取消传回去。
        cleanup = asyncio.create_task(step)
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            try:
                await cleanup
            except Exception:
                logger.exception("取消退房后清理语音房间失败")
            raise

    def _reset_presence(self) -> None:
        self._gateway_room = None
        self._pending_leaves.clear()

    def _track_switch(self, room: tuple[str, str]) -> None:
        # 入房响应和网关推送中先到的一方记录换房，已收到的离房事件无需再等。
        if self._platform_room is not None and self._platform_room != room:
            self._expect_leave(self._platform_room)
        self._platform_room = room

    def _expect_leave(self, room: tuple[str, str]) -> None:
        # 未订阅时平台不会补发本次退房。
        if self._bot.is_ready() and room[0] in self._bot.ws._subscribed_areas:
            self._pending_leaves[room] += 1

    def _consume_leave(self, room: tuple[str, str]) -> bool:
        """主动退房和换房各对应一次离房推送。"""
        count = self._pending_leaves.pop(room, 0)
        if count > 1:
            self._pending_leaves[room] = count - 1
        return count > 0

    async def _handle_presence(self, event: VoiceChannelPresenceEvent) -> None:
        if self._config.person_uid not in event.persons:
            return
        room = (event.area, event.channel)
        if event.event_name == "voice.enter":
            # 快速切回时，中间房间的入房推送也可能还在网关队列里。
            previous, self._gateway_room = self._gateway_room, room
            if room in self._pending_leaves and previous != room:
                return
            self._pending_leaves.pop(room, None)
            if room == self._requested_room:
                self._track_switch(room)
                return
            if room == self._platform_room:
                return
            # 入房响应返回前，平台可能已将账号从目标频道移回原频道。
            room = (event.from_area or event.area, event.from_channel)
        else:
            if self._gateway_room == room:
                self._gateway_room = None
            if self._consume_leave(room):
                return
        if room == self._requested_room:
            self._requested_room = None
        elif room != self._platform_room:
            return
        self._platform_room = None
        if room == self._entering and self._requested_room is None:
            # 已从目标频道移出，即使入房响应还在路上也不能开始推流。
            self._cancel_join()
        elif self._current_channel is None or (self._entering and event.event_name == "voice.leave"):
            return
        elif self._current_sign is None:
            self._cancel_join()
        # Oopz 已将本账号移出频道，Agora 的连接可能仍在推流。
        self._disconnect_room = room
        await self._disconnect()

    async def _disconnect(self) -> None:
        try:
            await self._leave_room()
        finally:
            await self._notify_disconnected()

    async def _notify_disconnected(self) -> None:
        # 旧回调退出与后续换房失败都可能走到这里，等最后一次入房结束再通知一次。
        if self._current_sign is not None or self._entering is not None or self._joining is not None:
            return
        if self._disconnect_room is None:
            return
        area, channel = self._disconnect_room
        self._disconnect_room = None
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
                    if self._platform_room == (area, channel):
                        self._platform_room = None
                    if self._entering:
                        return
                    await self._set_room()
                    await self._notify_disconnected()
                    return
                if state == "joined" and self._playing_duration is not None:
                    # 断线清理播放器时也会短暂回到 joined，只有自然播完才有结束记录。
                    finished = backend.last_finished
                    if finished is None or any(not play.observed for play in self._pending_plays):
                        continue
                    ended = models.VoicePlayEndEvent(
                        area=area, channel=channel, duration=self._playing_duration,
                    )
                    self._reported_finish = finished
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
