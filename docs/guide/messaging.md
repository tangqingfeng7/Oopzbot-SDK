# 消息发送

本页适合你已经跑通 [5 分钟上手](quickstart.md)，并且想发送文本、图片、私信、回复或撤回消息。

消息能力由 `bot.messages` 或者根据会话由 `context` 提供。频道消息、私信、撤回、置顶、历史消息拉取都在 Message Service
`oopz_sdk.services.message` 中。

## 发送频道消息

bot实例中已经暴露所有service对象，我们可以使用 `bot.messages.send_message()` 发送频道消息：

`area` 和 `channel` 必填；为空会抛出 `ValueError`。

```python
import asyncio

from oopz_sdk import OopzBot, OopzConfig
from oopz_sdk.events import EventContext
from oopz_sdk.models import Message

bot = OopzBot(OopzConfig.from_env())


@bot.on_message
async def handle_message(message: Message, ctx: EventContext):
    area = message.area  # 域 ID
    channel = message.channel  # 频道 ID
    text = message.text  # 消息文本
    await bot.messages.send_message(text, area=area, channel=channel)


async def main() -> None:
    try:
        await bot.run()
    finally:
        await bot.stop()


asyncio.run(main())
```

## 富文本和图文混排

用 `RichText` 按阅读顺序写消息。下面的例子把标题、横幅和活动时间放在同一条频道消息里。运行前准备好本地图片 `banner.png`。

```python
from oopz_sdk import RichText

notice = (
    RichText().bold("周末活动")
    .image("banner.png")
    .text("集合时间 ").strikethrough("19:00").text(" ").underline("20:00")
    .newline().italic("提前十分钟进语音频道")
)
await bot.messages.send_message(*notice, area=area, channel=channel)
```

`.image()` 将图片放在单独一行，紧接着写的文字从下一行开始。SDK 在发送时上传本地文件。已有 `ImageAttachment` 时可以直接传给 `.image()` 复用。图片输入类型见 [Media Service](../reference/media-service.md)。

发送时在变量前加 `*`，Python 会把编辑好的内容按顺序展开成 `Text`、`Image`、`Mention` 等消息段。也可以在同一次调用里加入普通字符串或其他消息段。

| 场景 | 调用方式 |
| --- | --- |
| 频道 | `await bot.messages.send_message(*notice, area=area, channel=channel)` |
| 私信 | `await bot.messages.send_private_message(*notice, target=uid)` |
| 当前会话 | `await ctx.send(*notice)` |
| 引用回复 | `await ctx.reply(*notice)` |

```python
@bot.on_message
async def on_rules(message, ctx):
    if message.plain_text.strip() == "规则":
        reply = RichText().mention(message.sender_id).bold("频道规则")
        reply.newline().text("请先阅读").underline("入域须知")
        await ctx.reply(*reply)
```

文字格式写在正文里，无需添加公告标签。使用 `RichText` 或 `Segment` 时，SDK 会根据内容组装附件，请省略 `attachments=`。查看 [RichText 方法表](../reference/models.md#richtext)。

## 发送私信


```python
await bot.messages.send_private_message(
    "这是私信",
    target="目标 UID",
    channel="私信会话 ID",
)
```

如果不传 `channel`，SDK 会先调用 `open_private_session(target)` 打开或创建私信会话，再发送到该会话。

## 查询消息

用 `bot.messages.list_sessions()` 找到私信会话。读取私信时传 `session_id`，读取频道消息时传域和频道 ID。两者都可以用 `before_message_id` 读取更早的消息。

```python
page = await bot.messages.get_channel_messages(area, channel, size=20)
if page:
    older = await bot.messages.get_channel_messages(
        area, channel, size=20, before_message_id=page[-1].message_id,
    )
```

更多查询示例见 [Message Service](../reference/message-service.md)，包括置顶列表、频道未读数、未读 @ 和系统消息未读数。

设置登录环境变量、`OOPZ_AREA_ID` 和 `OOPZ_CHANNEL_ID` 后，在仓库根目录运行查询示例。

```bash
python examples/message_queries.py
```

## 在事件中进行快捷动作

!!! tip
    在事件回调里，`ctx` 还提供了几个快捷方法，可以直接对当前消息进行回复、撤回、添加反应等操作，无需再传 `area` 和 `channel`。

### 发送消息 send

可以直接调用 `ctx.send()` 快捷发送消息：

```python
@bot.on_message
async def handle_message(message: Message, ctx: EventContext):
    if message.text.strip() == "ping":
        await ctx.send("pong")
```

`ctx.send()` 自动使用当前域和频道。需要引用原消息时用 `ctx.reply()`。

私信中也可以使用 `ctx.send()`：

```python
@bot.on_private_message
async def handle_message(message: Message, ctx: EventContext):
    await ctx.send("这是私信")
```

### 回复消息 reply

可以在频道和私信中通过 `ctx.reply()` 快捷回复当前消息：

```python
@bot.on_message
async def handle_message(message: Message, ctx: EventContext):
    if message.text.strip() == "ping":
        await ctx.reply("pong")
```

### 撤回消息 recall

频道消息中可以通过 `ctx.recall()` 快捷撤回当前消息：

```python
@bot.on_message
async def handle_message(message: Message, ctx: EventContext):
    if message.text.strip() == "ping":
        await ctx.recall()
```

在私信回调中调用 `ctx.recall()` 会抛出 `RuntimeError`。撤回自己发出的私信请用 `bot.messages.recall_private_message()`。

### 给消息一个反应 reaction

可以在频道和私信中使用 `ctx.react()` 快捷给当前消息添加一个反应：

```python
@bot.on_private_message
async def handle_message(message: Message, ctx: EventContext):
    await ctx.react("👍")
```


## Segment 消息

SDK 支持用 `Segment` 组合消息内容。常用类型：

| Segment             | 用途            |
|---------------------|---------------|
| `Text("文本")`        | 普通文本          |
| `Mention("用户 UID")` | at指定用户        |
| `MentionAll()`      | at全体          |
| `Image("a.png")`    | 图片输入，发送前会自动上传 |
| `Image(file_key=key)` | 复用同一客户端最近上传、收到或查询过的图片 |
| `Image(url=url)` | 下载外部图片并上传到 Oopz |

示例：

```python
from oopz_sdk.models.segment import Text, Mention, Image

await bot.messages.send_message(
    Text("你好 "),
    Mention("2ce12121207111ef9d5dc6b17a3481f1"),
    Text(" 这是一张图：\n"),
    Image("./demo.png"),
    area="域 ID",
    channel="频道 ID",
)
```

`Image` 的输入类型与 [Media Service](../reference/media-service.md) 的 `ImageInput` 一致，支持本地路径、bytes、base64 / data URL 和 file-like 对象。

当传入 Segment 时，不要同时传 `attachments=`，否则会抛出 `ValueError`。这是为了避免文本中的图片占位和附件列表不一致。

## 手动附件方式

Oopz的图片发送需要先上传图片获取 `file_key`，然后在消息文本中用 `![IMAGEw{width}h{height}]({file_key})` 占位，最后把附件信息放到 `attachments` 参数里。

Segment 的 `Image` 已经封装了这个流程，如果你不想用 Segment，也可以手动拼装信息：

详细请查看 [Media Service 上传文件](../reference/media-service.md) 的文档。

```python
from oopz_sdk import ImageAttachment
from oopz_sdk.utils.image import get_image_info

uploaded = await client.media.upload_file("./demo.png", file_type="IMAGE", ext="png")
width, height, file_size = get_image_info("./demo.png")

await client.messages.send_message(
    f"图片：![IMAGEw{width}h{height}]({uploaded.file_key})\n",
    area="域 ID",
    channel="频道 ID",
    attachments=[ImageAttachment.from_manually(
        file_key=uploaded.file_key, url=uploaded.url, width=width, height=height,
        display_name="demo.png", file_size=file_size, animated=uploaded.animated,
    )],
)
```

## 撤回频道消息

如果在事件回调里，直接调用 `ctx.recall()` 就能撤回当前消息：

```python
await asyncio.sleep(5)  # 等 5 秒
await ctx.recall()
```


```python
await bot.messages.recall_message(
    message_id="消息 ID",
    area="域 ID",
    channel="频道 ID",
)
```

## 撤回私信

```python
await bot.messages.recall_private_message(
    message_id="消息 ID",
    channel="私信会话 ID",
    target="目标 UID",
)
```
