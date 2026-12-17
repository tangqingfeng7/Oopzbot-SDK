# 发送图片

## 把图片放在两段文字之间

准备好 `cover.png`，在消息回调里创建一条带封面的点歌回复。

```python
from oopz_sdk import RichText

@bot.on_message
async def on_song(message, ctx):
    if message.plain_text.strip() == "当前曲目":
        reply = RichText("正在播放 ").bold("晴天")
        reply.image("cover.png").italic("周杰伦").text(" · 04:29")
        await ctx.reply(*reply)
```

再次发送已上传的图片时，直接把带有宽高的 `ImageAttachment` 传给 `.image()`。同一客户端近期上传或读取过的图片，也可以用 `Image(file_key=...)` 复用。更多示例见[富文本和图文混排](../guide/messaging.md#富文本和图文混排)。

## 使用图片消息段

在当前目录准备 `demo.png`，设置[登录环境变量](../guide/configuration.md#账号密码登录)、`OOPZ_AREA_ID` 和 `OOPZ_CHANNEL_ID`。使用 `Image.from_file()` 时，SDK 会读取图片尺寸、上传图片并构造消息内容。

```python
import asyncio
import os

from oopz_sdk import OopzConfig, OopzRESTClient
from oopz_sdk.models.segment import Image


async def main() -> None:
    config = await OopzConfig.from_env_async()
    async with OopzRESTClient(config) as client:
        await client.messages.send_message(
            "这是一张图：\n",
            Image.from_file("./demo.png"),
            area=os.environ["OOPZ_AREA_ID"],
            channel=os.environ["OOPZ_CHANNEL_ID"],
        )


asyncio.run(main())
```

如果图片路径不存在或图片格式无法识别，发送前会抛出异常。
