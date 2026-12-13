"""
原生语音后端实测：python -m smoke.voice_check [音频文件]

登录后选择一个语音频道，机器人进入频道播放音频，请在 Oopz 客户端里听效果。
- 账号密码在终端中输入，不写入文件，也不打印；
- 密码登录会让同一账号的网页端下线，听的人需要用另一个账号；
- 不指定音频文件时播放一段自动生成的音阶。
"""

from __future__ import annotations

import asyncio
import getpass
import io
import logging
import math
import sys
import wave
from array import array
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from oopz_sdk import OopzBot, OopzConfig  # noqa: E402

READY_TIMEOUT = 30


def make_scale() -> bytes:
    """生成 24 秒、每秒一个音的音阶，便于听出跳转和断续。"""
    rate = 48000
    notes = [261.6, 293.7, 329.6, 349.2, 392.0, 440.0, 493.9, 523.3]
    samples = array("h")
    for second in range(24):
        step = 2 * math.pi * notes[second % len(notes)] / rate
        samples.extend(
            int(9000 * math.sin(step * i) * min(1, i / 480, (rate - i) / 480)) for i in range(rate)
        )
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(samples.tobytes())
    return out.getvalue()


async def ask(prompt: str) -> str:
    return (await asyncio.to_thread(input, prompt)).strip()


async def choose(title: str, items: list[tuple[str, str]]) -> str:
    print(f"\n{title}：")
    for index, (name, _) in enumerate(items, 1):
        print(f"  {index}. {name}")
    while True:
        answer = await ask("输入序号：")
        if answer.isdigit() and 1 <= int(answer) <= len(items):
            return items[int(answer) - 1][1]


async def check(bot: OopzBot, audio: Path | None) -> None:
    areas = await bot.areas.get_joined_areas()
    area = await choose("选择域", [(a.name, a.area_id) for a in areas])
    groups = await bot.areas.get_area_channels(area)
    channels = [
        (c.name, c.channel_id) for g in groups for c in g.channels if c.channel_type in ("VOICE", "AUDIO")
    ]
    if not channels:
        raise RuntimeError("这个域里没有可见的语音频道")
    channel = await choose("选择语音频道", channels)

    voice = bot.voice
    await voice.join(area=area, channel=channel)
    try:
        print("[PASS] 已加入语音频道")
        await ask("请确认客户端里能看到机器人，然后按回车开始播放…")
        result = await (voice.play_file(str(audio)) if audio else voice.play_bytes(make_scale()))
        if not result.get("ok"):
            raise RuntimeError(f"播放失败：{result.get('error')}")
        print(f"[PASS] 正在播放，时长 {result['duration']:.1f} 秒")
        await asyncio.sleep(6)
        print("暂停 2 秒：", await voice.pause())
        await asyncio.sleep(2)
        print("音量降到 30 并继续：", await voice.set_volume(30), await voice.resume())
        await asyncio.sleep(4)
        print("跳到第 2 秒，音量恢复：", await voice.seek(2), await voice.set_volume(100))
        await asyncio.sleep(4)
        print("状态：", await voice.backend.get_status())
        await ask("按回车停止播放并离开…")
    finally:
        await voice.leave()
        print("[PASS] 已离开语音频道")


async def main() -> int:
    audio = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if audio is not None and not audio.is_file():
        print("找不到音频文件：", audio)
        return 1
    logging.basicConfig(level=logging.INFO)

    config = OopzConfig()
    await config.login_async(phone=await ask("手机号："), password=getpass.getpass("密码（输入时不显示）："))
    bot = OopzBot(config)
    ready = asyncio.Event()

    @bot.on_ready
    async def _on_ready(_ctx) -> None:
        ready.set()

    task = asyncio.create_task(bot.start())
    try:
        await asyncio.wait_for(ready.wait(), READY_TIMEOUT)
        await check(bot, audio)
        return 0
    except Exception as exc:
        print(f"[FAIL] {type(exc).__name__}: {exc}")
        return 1
    finally:
        await bot.stop()
        await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
