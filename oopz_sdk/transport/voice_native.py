"""原生语音后端：不需要浏览器，用 aiortc 直接接入 Agora。

对外方法与 :class:`BrowserVoiceTransport` 一致，可以互换。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Coroutine, TypeVar

from oopz_sdk.config.settings import OopzConfig
from oopz_sdk.transport.voice_browser import download_audio, normalize_agora_app_id

if TYPE_CHECKING:
    from oopz_sdk.transport.agora import AgoraError, AgoraSession
    from oopz_sdk.transport.voice_audio import AudioPlayer

logger = logging.getLogger(__name__)

T = TypeVar("T")

RECONNECT_DELAYS = (0, 1, 2, 4, 8, 15, 30, 30, 30, 30)
RECONNECT_WAIT = 20.0  # 重连期间调用播放等操作时最多等待的秒数


class NativeVoiceTransport:
    """在独立线程的事件循环里维护 Agora 会话，业务代码短暂阻塞时播放不会卡顿。

    公开方法可在任意事件循环调用；名字以 ``_do_`` 开头的方法只在语音线程里执行。
    """

    def __init__(self, config: OopzConfig):
        self.config = config
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

        # 以下状态只在语音线程里修改
        self._lock: asyncio.Lock | None = None
        self._connected: asyncio.Event | None = None
        self._join_args: dict[str, Any] | None = None
        self._session: AgoraSession | None = None
        self._watch_task: asyncio.Task | None = None
        self._player: AudioPlayer | None = None
        self._finish_task: asyncio.Task | None = None
        self._play_generation = 0
        self.last_finished: tuple[int, float] | None = None

        self._oopz_uid: str | None = None
        self._mic_muted = False
        self._speaker_muted = False

    # ---- 线程 ----

    @property
    def available(self) -> bool:
        return self._loop is not None

    async def start(self) -> None:
        if self._loop is not None:
            return
        try:
            # 首次导入要加载编解码库，放到线程里避免卡住调用方的事件循环。
            await asyncio.to_thread(__import__, "oopz_sdk.transport.agora")
        except ImportError as exc:
            raise RuntimeError(
                "native voice backend requires aiortc and av. Install with: pip install aiortc av"
            ) from exc
        if self._loop is not None:  # 等待导入期间可能已被另一个任务启动
            return

        loop = asyncio.new_event_loop()
        self._lock = asyncio.Lock()
        self._connected = asyncio.Event()
        self._loop = loop
        self._thread = threading.Thread(
            target=self._thread_main, args=(loop,), name="oopz-voice", daemon=True
        )
        self._thread.start()

    @staticmethod
    def _thread_main(loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_default_executor())
            loop.close()

    async def _call(self, coro: Coroutine[Any, Any, T]) -> T:
        if self._loop is None:
            coro.close()
            raise RuntimeError("voice backend is not started")
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, self._loop))

    async def close(self) -> None:
        if self._loop is None:
            return
        try:
            await self._call(self._do_leave())
        except Exception:
            logger.debug("voice leave failed during close", exc_info=True)
        loop, thread = self._loop, self._thread
        self._loop = self._thread = None
        if loop is not None and thread is not None:
            loop.call_soon_threadsafe(loop.stop)
            await asyncio.to_thread(thread.join, 5)

    # ---- 加入和离开 ----

    async def join(
        self,
        *,
        app_id: str | int | None,
        token: str,
        room_id: str,
        uid: str | int,
        oopz_uid: str | None = None,
    ) -> bool:
        """加入 Agora 房间，失败时抛 :class:`AgoraError`，信息里带有具体原因。"""
        if not token:
            raise ValueError("token / supplierSign is required for voice join")
        if not room_id:
            raise ValueError("room_id / roomId is required for voice join")
        if not uid:
            raise ValueError("agora uid (oopz pid) is required for voice join")
        join_args = {
            "app_id": normalize_agora_app_id(app_id),
            "token": token,
            "channel": room_id,
            "uid": int(uid),
            "proxy": self.config.proxy,
        }
        await self.start()
        await self._call(self._do_join(join_args, str(oopz_uid or self.config.person_uid or "")))
        return True

    async def _do_join(self, join_args: dict[str, Any], oopz_uid: str) -> None:
        async with self._lock:
            await self._teardown()
            session = await self._open_session(join_args)
            self._join_args = join_args
            self._oopz_uid = oopz_uid or None
            self._mic_muted = self._speaker_muted = False
            self._attach(session)
        await self._broadcast_state()

    @staticmethod
    async def _open_session(join_args: dict[str, Any]) -> AgoraSession:
        from oopz_sdk.transport.agora import AgoraSession

        session = AgoraSession(**join_args)
        await session.open()
        return session

    def _attach(self, session: AgoraSession) -> None:
        self._session = session
        self._connected.set()
        self._watch_task = asyncio.create_task(self._watch(session), name="oopz_voice_watch")

    async def leave(self) -> None:
        if self._loop is not None:
            await self._call(self._do_leave())

    async def _do_leave(self) -> None:
        async with self._lock:
            await self._teardown()

    async def _teardown(self) -> None:
        """停止重连、播放并关闭会话。调用方须持有锁。"""
        watch, self._watch_task = self._watch_task, None
        if watch is not None:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
        self._play_generation += 1
        await self._drop_player()
        self.last_finished = None
        session, self._session = self._session, None
        self._connected.clear()
        self._join_args = None
        if session is not None:
            await session.close()

    # ---- 断线重连 ----

    async def _watch(self, session: AgoraSession) -> None:
        # 取消等待中的任务会连带取消 future，shield 避免 leave() 把会话误标成已断开。
        error = await asyncio.shield(session.lost)
        logger.warning("voice connection lost: %s", error)
        self._connected.clear()
        async with self._lock:
            self._session = None
            await session.close()
        if error.retryable:
            error = await self._reconnect(error)
            if error is None:
                return
        logger.error("voice disconnected: %s", error)
        async with self._lock:
            await self._drop_player()
            self._join_args = None

    async def _reconnect(self, error: AgoraError) -> AgoraError | None:
        """用原来的 token 重新加入，并接着当前位置继续播放。成功时返回 ``None``。"""
        from oopz_sdk.transport.agora import AgoraError

        for delay in RECONNECT_DELAYS:
            await asyncio.sleep(delay)
            try:
                session = await self._open_session(self._join_args)
            except AgoraError as exc:
                logger.warning("voice reconnect failed: %s", exc)
                error = exc
                if not exc.retryable:
                    break
                continue
            try:
                async with self._lock:
                    if self._player is not None:
                        await session.publish(self._player)
                    self._attach(session)
            except AgoraError as exc:
                error = exc
                await session.close()
                continue
            except BaseException:
                await session.close()
                raise
            logger.info("voice reconnected")
            await self._broadcast_state()
            return None
        return error

    async def _require_session(self) -> AgoraSession:
        """取当前会话，正在重连时等待。必须在持有锁之前调用。"""
        if self._join_args is None:
            raise RuntimeError("not joined")
        try:
            await asyncio.wait_for(self._connected.wait(), RECONNECT_WAIT)
        except asyncio.TimeoutError:
            raise RuntimeError("voice is reconnecting") from None
        if self._session is None:
            raise RuntimeError("not joined")
        return self._session

    # ---- 播放 ----

    async def play_url(self, url: str) -> dict[str, Any]:
        # 交给 SDK 下载而不是 ffmpeg，这样代理配置对音频同样生效。
        data, _ = await download_audio(url, self.config.proxy)
        return await self._play(data)

    async def play_file(self, file_path: str, *, mime_type: str | None = None) -> dict[str, Any]:
        if not Path(file_path).is_file():
            raise FileNotFoundError(file_path)
        return await self._play(Path(file_path))

    async def play_bytes(self, data: bytes, *, mime_type: str | None = None) -> dict[str, Any]:
        return await self._play(bytes(data))

    async def _play(self, source: bytes | Path) -> dict[str, Any]:
        """``mime_type`` 参数仅为兼容保留，实际格式由 ffmpeg 识别。"""
        await self.start()
        return await self._call(self._do_play(source))

    async def _do_play(self, source: bytes | Path) -> dict[str, Any]:
        from oopz_sdk.transport.agora import AgoraError
        from oopz_sdk.transport.voice_audio import AudioDecodeError, AudioPlayer

        self._play_generation += 1
        generation = self._play_generation
        player: AudioPlayer | None = None
        try:
            await self._require_session()
            player = await AudioPlayer.open(source)
            async with self._lock:
                if generation != self._play_generation:
                    return {"ok": False, "error": "superseded"}
                if self._session is None:
                    return {"ok": False, "error": "voice is reconnecting"}
                await self._drop_player()
                await self._session.publish(player)
                current, self._player, player = player, player, None
                self.last_finished = None
                self._finish_task = asyncio.create_task(
                    self._watch_finish(current, generation), name="oopz_voice_finish"
                )
                uid = self._session.uid
        except (AgoraError, AudioDecodeError, RuntimeError) as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            if player is not None:
                await player.close()
        # 与网页端一致，发布音频后再广播一次身份和麦克风状态。
        await self._broadcast_state()
        if self._player is not current and not current.finished.is_set():
            return {"ok": False, "error": "superseded"}
        return {"ok": True, "duration": current.duration, "agoraUid": uid}

    async def _watch_finish(self, player: AudioPlayer, generation: int) -> None:
        await player.finished.wait()
        async with self._lock:
            if self._player is player:
                # 短音轨可能在状态广播返回前就已播完。只保留播放序号和时长。
                self.last_finished = (generation, player.duration)
                self._finish_task = None
                await self._drop_player()

    async def _drop_player(self) -> None:
        """停止当前播放。调用方须持有锁。"""
        finish, self._finish_task = self._finish_task, None
        if finish is not None:
            finish.cancel()
        player, self._player = self._player, None
        if player is None:
            return
        try:
            if self._session is not None:
                await self._session.unpublish()
        finally:
            await player.close()

    async def stop_audio(self) -> None:
        if self._loop is not None:
            await self._call(self._do_stop())

    async def _do_stop(self) -> None:
        self._play_generation += 1
        async with self._lock:
            await self._drop_player()
            self.last_finished = None

    async def pause(self) -> bool:
        return await self._control(self._do_pause(True))

    async def resume(self) -> bool:
        return await self._control(self._do_pause(False))

    async def seek(self, seconds: float) -> bool:
        return await self._control(self._do_seek(float(seconds)))

    async def set_volume(self, volume: int) -> bool:
        return await self._control(self._do_volume(int(volume)))

    async def _control(self, coro: Coroutine[Any, Any, bool]) -> bool:
        if self._loop is None:
            coro.close()
            return False
        return await self._call(coro)

    async def _do_pause(self, paused: bool) -> bool:
        if self._player is None or self._player.paused == paused:
            return False
        self._player.paused = paused
        return True

    async def _do_seek(self, seconds: float) -> bool:
        player = self._player
        if player is None:
            return False
        try:
            await player.seek(seconds)
        except Exception:
            logger.debug("[VOICE] seek failed", exc_info=True)
            return False
        return True

    async def _do_volume(self, volume: int) -> bool:
        if self._player is None:
            return False
        self._player.set_volume(volume)
        return True

    # ---- 身份和状态 ----

    async def send_identity(self, oopz_uid: str, agora_uid: str | int | None = None) -> bool:
        """广播 Oopz 用户 ID 与 Agora UID 的对应关系，其他客户端据此显示说话的人。"""
        self._oopz_uid = str(oopz_uid)
        return self._loop is not None and await self._call(self._broadcast_state())

    async def set_voice_state(self, *, mic_muted: bool, speaker_muted: bool = False) -> bool:
        self._mic_muted = bool(mic_muted)
        self._speaker_muted = bool(speaker_muted)
        return self._loop is not None and await self._call(self._broadcast_state())

    async def _broadcast_state(self) -> bool:
        from oopz_sdk.transport.agora import AgoraError

        session = self._session
        if session is None or not self._oopz_uid:
            return False
        payload = {
            "m": int(self._mic_muted),
            "uid": self._oopz_uid,
            "cid": session.uid,
            "hm": int(self._speaker_muted),
        }
        try:
            # data_stream 不保证送达，网页端同样连发两次。
            for _ in range(2):
                await session.send_data_stream(payload)
        except AgoraError as exc:
            logger.debug("[VOICE] send voice state failed: %s", exc)
            return False
        return True

    async def get_state(self) -> str:
        player = self._player
        if player is not None:
            return "paused" if player.paused else "playing"
        return "joined" if self._join_args is not None else "idle"

    async def get_current_time(self) -> float:
        player = self._player
        return player.position if player is not None else 0.0

    async def get_status(self) -> dict[str, Any]:
        player, session = self._player, self._session
        return {
            "state": await self.get_state(),
            "hasClient": self._join_args is not None,
            "connected": session is not None and session.connected,
            "currentOopzUid": self._oopz_uid,
            "currentAgoraUid": session.uid if session is not None else None,
            "currentMicMuted": self._mic_muted,
            "currentSpeakerMuted": self._speaker_muted,
            "hasTrack": player is not None,
            "currentTime": player.position if player is not None else 0.0,
            "duration": player.duration if player is not None else 0.0,
        }
