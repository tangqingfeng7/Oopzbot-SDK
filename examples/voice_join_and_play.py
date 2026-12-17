import argparse
import asyncio
import os

from oopz_sdk import OopzBot, OopzConfig
from oopz_sdk.models import VoiceDisconnectedEvent, VoicePlayEndEvent


async def main(sources: list[str]) -> None:
    area = os.environ["OOPZ_AREA_ID"]
    channel = os.environ["OOPZ_VOICE_CHANNEL_ID"]
    bot = OopzBot(await OopzConfig.from_env_async())
    ready = asyncio.Event()
    events: asyncio.Queue[VoicePlayEndEvent | VoiceDisconnectedEvent] = asyncio.Queue()

    @bot.on_ready
    async def on_ready(ctx):
        await bot.ws.send_subscribe_area_events([area])
        ready.set()

    @bot.on_voice_play_end
    @bot.on_voice_disconnected
    async def on_voice_event(ctx, event):
        events.put_nowait(event)

    async def play_queue():
        await ready.wait()
        try:
            await asyncio.wait_for(bot.voice.join(area=area, channel=channel), timeout=30)
        except asyncio.TimeoutError:
            print("语音入房超时，停止播放队列")
            return
        for source in sources:
            if source.startswith(("http://", "https://")):
                result = await bot.voice.play_url(source)
            else:
                result = await bot.voice.play_file(source)
            if not result["ok"]:
                if result["error"] in ("not joined", "superseded"):
                    print("语音连接已断开或播放已取消，停止播放队列")
                    return
                raise RuntimeError(result["error"])
            print("正在播放", source)
            event = await events.get()
            if isinstance(event, VoiceDisconnectedEvent):
                print("语音连接已断开，停止播放队列")
                return
            print(f"播放结束，时长 {event.duration:.1f} 秒")

    gateway = asyncio.create_task(bot.start())
    player = asyncio.create_task(play_queue())
    try:
        await asyncio.wait((gateway, player), return_when=asyncio.FIRST_COMPLETED)
        if player.done():
            await player
    finally:
        # 主动停播或退房不会产生播放结束事件，先退出队列再关闭 Bot。
        player.cancel()
        await asyncio.gather(player, return_exceptions=True)
        await bot.stop()
        await gateway


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="加入语音频道并顺序播放音频，按 Ctrl+C 停止并退房")
    parser.add_argument("sources", nargs="+", help="本地音频路径或音频 URL")
    try:
        asyncio.run(main(parser.parse_args().sources))
    except KeyboardInterrupt:
        pass
