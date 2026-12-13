"""原生语音后端的音频部分：解码、缓冲和按实时速度取帧。

这里只依赖 PyAV（wheel 自带 ffmpeg，不需要系统安装），与 Agora 协议无关。
"""

from __future__ import annotations

import asyncio
import io
import logging
from array import array
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import BinaryIO

import av
from av.audio.resampler import AudioResampler

logger = logging.getLogger(__name__)

SAMPLE_RATE = 48000
CHANNELS = 2
FRAME_SAMPLES = 960  # 20ms，Opus 的标准帧长
BYTES_PER_SAMPLE = 2 * CHANNELS  # s16 双声道
FRAME_BYTES = FRAME_SAMPLES * BYTES_PER_SAMPLE
SILENCE = bytes(FRAME_BYTES)

BUFFER_BYTES = SAMPLE_RATE * BYTES_PER_SAMPLE * 2  # 预先解码约 2 秒


class AudioDecodeError(RuntimeError):
    """音频无法解码。"""


class PcmDecoder:
    """把任意 ffmpeg 支持的音频解成 48kHz 双声道 s16。所有方法都是阻塞的。"""

    def __init__(self, source: bytes | str | Path):
        self._file: BinaryIO = (
            io.BytesIO(source) if isinstance(source, bytes) else open(source, "rb")
        )
        self._container = None
        try:
            # 播放列表类格式会引用其他文件或网址。音频内容不可信，只允许读传入的数据本身。
            self._container = av.open(
                self._file, mode="r", options={"protocol_whitelist": "pipe"}
            )
            if not self._container.streams.audio:
                raise AudioDecodeError("no audio stream found")
            self._stream = self._container.streams.audio[0]
            self._start_seek(None)
        except AudioDecodeError:
            self.close()
            raise
        except Exception as exc:
            self.close()
            raise AudioDecodeError(f"cannot decode audio: {exc}") from exc

    @property
    def duration(self) -> float:
        """总时长（秒），未知时为 0。"""
        stream = self._stream
        if stream.duration and stream.time_base:
            return float(stream.duration * stream.time_base)
        if self._container is not None and self._container.duration:
            return self._container.duration / av.time_base
        return 0.0

    def _start_seek(self, target: float | None) -> None:
        self._resampler = AudioResampler(format="s16", layout="stereo", rate=SAMPLE_RATE)
        self._packets = self._container.demux(self._stream)
        self._skip_until = target
        self._skip_bytes = 0

    def seek(self, seconds: float) -> None:
        stream = self._stream
        offset = int(seconds / stream.time_base) + (stream.start_time or 0)
        self._container.seek(offset, stream=stream, backward=True)
        self._start_seek(seconds)

    def read(self) -> bytes | None:
        """返回下一段 PCM；返回 ``None`` 表示已到结尾。"""
        for packet in self._packets:
            try:
                frames = packet.decode()
            except av.error.InvalidDataError:
                continue  # 个别损坏的包直接跳过，和播放器行为一致
            pcm = b"".join(self._convert(frame) for frame in frames)
            if pcm:
                return pcm
        return None

    def _convert(self, frame: av.AudioFrame) -> bytes:
        if self._skip_until is not None:
            # 容器只能跳到目标之前最近的包，多出来的部分在这里丢掉。
            if frame.time is not None:
                start = float((self._stream.start_time or 0) * self._stream.time_base)
                ahead = self._skip_until - (frame.time - start)
                self._skip_bytes = max(0, int(ahead * SAMPLE_RATE)) * BYTES_PER_SAMPLE
            self._skip_until = None
        # 时间戳不连续的文件会让重采样器报错，这里只关心采样顺序。
        frame.pts = None
        pcm = b"".join(
            bytes(out.planes[0])[: out.samples * BYTES_PER_SAMPLE]
            for out in self._resampler.resample(frame)
        )
        if self._skip_bytes:
            skipped = min(self._skip_bytes, len(pcm))
            self._skip_bytes -= skipped
            pcm = pcm[skipped:]
        return pcm

    def close(self) -> None:
        if self._container is not None:
            self._container.close()
            self._container = None
        self._file.close()


class AudioPlayer:
    """一次播放。解码放在专用线程里，其余方法都在所属事件循环内调用。"""

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(1, thread_name_prefix="oopz-voice-decode")
        self._decoder: PcmDecoder | None = None
        self._buffer = bytearray()
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._fill_task: asyncio.Task | None = None
        self._eof = False
        self._position = 0  # 已播放的采样数
        self._volume = 1.0
        self.duration = 0.0
        self.paused = False
        self.finished = asyncio.Event()

    @classmethod
    async def open(cls, source: bytes | str | Path) -> "AudioPlayer":
        """打开音频并预先解码一段，失败时抛 :class:`AudioDecodeError`。"""
        player = cls()
        try:
            player._decoder = await player._run(PcmDecoder, source)
            player.duration = player._decoder.duration
            await player._decode_once()
            if player._eof:
                raise AudioDecodeError("audio contains no samples")
        except BaseException:
            await player.close()
            raise
        player._fill_task = asyncio.create_task(player._fill(), name="oopz_voice_decode")
        return player

    async def _run(self, func, *args):
        return await asyncio.get_running_loop().run_in_executor(self._executor, func, *args)

    async def _decode_once(self) -> None:
        async with self._lock:
            pcm = await self._run(self._decoder.read)
            if pcm is None:
                self._eof = True
            else:
                self._buffer += pcm

    async def _fill(self) -> None:
        while True:
            self._wake.clear()
            try:
                while not self._eof and len(self._buffer) < BUFFER_BYTES:
                    await self._decode_once()
            except Exception:
                logger.warning("audio decoding stopped early", exc_info=True)
                self._eof = True
            await self._wake.wait()

    @property
    def position(self) -> float:
        return self._position / SAMPLE_RATE

    def set_volume(self, percent: int) -> None:
        self._volume = max(0, min(100, int(percent))) / 100

    async def seek(self, seconds: float) -> None:
        seconds = max(0.0, float(seconds))
        if self.duration:
            seconds = min(seconds, self.duration)
        async with self._lock:
            await self._run(self._decoder.seek, seconds)
            self._buffer.clear()
            self._eof = False
            self._position = int(seconds * SAMPLE_RATE)
        self._wake.set()

    def read_frame(self) -> bytes:
        """取 20ms 的 PCM。暂停或解码跟不上时返回静音，且不推进播放位置。"""
        if self.paused or self.finished.is_set():
            return SILENCE
        if not self._buffer:
            if self._eof:
                self.finished.set()
            return SILENCE
        if len(self._buffer) < FRAME_BYTES and not self._eof:
            return SILENCE

        pcm = bytes(self._buffer[:FRAME_BYTES])
        del self._buffer[:FRAME_BYTES]
        if len(self._buffer) < BUFFER_BYTES // 2:
            self._wake.set()
        self._position += len(pcm) // BYTES_PER_SAMPLE
        if self._volume < 1.0:
            volume = self._volume
            pcm = array("h", [int(sample * volume) for sample in array("h", pcm)]).tobytes()
        return pcm.ljust(FRAME_BYTES, b"\0")

    async def close(self) -> None:
        task, self._fill_task = self._fill_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        decoder, self._decoder = self._decoder, None
        if decoder is not None:
            # 取消不会中断正在线程里执行的解码，排在它后面关闭才安全。
            await self._run(decoder.close)
        self._executor.shutdown(wait=False)
