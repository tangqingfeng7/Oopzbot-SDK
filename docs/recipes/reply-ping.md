# 回复机器人

设置[登录环境变量](../guide/configuration.md#账号密码登录)后，运行 `python examples/reply_bot.py`。机器人在频道中收到 `ping` 时会引用回复 `pong`。

```python
import asyncio

from oopz_sdk import OopzBot, OopzConfig


bot = OopzBot(OopzConfig.from_env())


@bot.on_message
async def on_message(message, ctx):
    if message.text.strip() == "ping":
        await ctx.reply("pong")


asyncio.run(bot.run())
```

`ctx.reply()` 会自动读取当前事件中的 `area`、`channel` 和 `message_id`。
