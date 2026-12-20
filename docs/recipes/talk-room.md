# 监听语音厅进退事件

设置[登录环境变量](../guide/configuration.md#账号密码登录)后运行下方代码，输入娱乐派对公开语音厅的 `roomId`。程序会打印进退厅记录，跳过重连和自己的进厅通知。按 Ctrl+C 退出语音厅。

```python
import asyncio

from oopz_sdk import OopzBot, OopzConfig


async def main():
    room_id = input("语音厅 roomId ").strip()
    bot = OopzBot(await OopzConfig.from_env_async())

    @bot.on("talk_room.enter")
    async def on_enter(ctx, event):
        if event.method == "NORMAL" and event.uid != ctx.config.person_uid:
            print(event.uid, "进入了", event.room_id)

    @bot.on("talk_room.leave")
    async def on_leave(ctx, event):
        print(event.uid, "离开了", event.room_id)

    try:
        await bot.talk_rooms.join(room_id)
        await bot.start()
    finally:
        await bot.stop()


asyncio.run(main())
```

需要发欢迎语时，在 `on_enter` 的 `if` 内调用 `await ctx.bot.talk_rooms.send_message(event.room_id, "欢迎进厅")`。这样用户重连时就不会重复收到欢迎语。详见[语音厅接口](../reference/talk-room-service.md)。
