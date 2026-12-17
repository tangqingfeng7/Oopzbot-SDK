# 发送私信

私信发送需要目标用户 UID。通常不需要你手动创建私信会话，SDK 会自动调用 `open_private_session(target)`。


```python
import asyncio

from oopz_sdk import OopzBot, OopzConfig


bot = OopzBot(OopzConfig.from_env())

@bot.on_message
async def on_message(message, ctx):
    if message.text.strip() == "ping":
        await bot.messages.send_private_message(
            "pong",
            target=message.sender_id,
        )

@bot.on_private_message
async def on_private_message(message, ctx):
    if message.text.strip() == "ping":
        await ctx.reply("pong")


asyncio.run(bot.run())
```
