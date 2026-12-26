# 事件系统

事件系统由三部分组成：

1. `OopzWSClient` 接收原始 WebSocket 消息。
2. `EventParser` 将原始 JSON 转换为结构化事件模型。
3. `EventDispatcher` 根据 SDK 事件名（`event_name`）调用注册的 handler。

## 事件回调函数

事件回调函数是用于注册事件处理逻辑的异步函数。当特定事件发生时，SDK 会调用对应的回调函数，并传入事件数据和上下文。

不同事件的回调签名**不一样**，按下表区分：

| 事件 | 回调签名 | 说明 |
| --- | --- | --- |
| `message` / `message.private` / `message.edit` / `message.private.edit` | `handler(message, ctx)` | 第一个参数是解析后的 `Message`。 |
| `ready` / `reconnect` | `handler(ctx)` | 只有一个参数，多写参数会 `TypeError`。 |
| `offline` | `handler(ctx, event)` | 已就绪的连接转为离线时触发一次，`event` 为 `None`。用 `@bot.on("offline")` 注册。 |
| `error` / `close` / `raw_event` / 其他自定义事件 | `handler(ctx, event)` | `ctx` 在前，`event` 在后。`error` 时第二个参数是异常对象，`close` 时是包含 `code`/`reason`/`error`/`reconnecting` 的 `dict`。 |

`ctx` 是 `EventContext`，包含 `ctx.bot`、`ctx.config`、`ctx.event`。在消息事件中可以通过 `ctx.event` 拿到原始的 `MessageEvent`，从而获取 `is_private` 等额外信息。

## 注册事件

```python
from oopz_sdk.events import EventContext
from oopz_sdk.models import Message

# 当接收到频道消息时调用
@bot.on_message
async def on_message(message: Message, ctx: EventContext):
    ...


# 当接收到私信消息时调用
@bot.on_private_message
async def on_private_message(message: Message, ctx: EventContext):
    ...


# 当频道消息被撤回时调用（非消息事件，签名是 (ctx, event)）
@bot.on_recall
async def on_recall(ctx, event):
    ...


# 当用户身份组发生变化时调用
@bot.on("role.change")
async def on_role_change(ctx, event):
    ...
```

## 内置快捷装饰器

| 装饰器                            | 事件名                    | 说明                                |
|--------------------------------|------------------------|-----------------------------------|
| `@bot.on_ready`                | `ready`                | 当前连接收到首条可解析的网关事件。重连后会再次触发。 |
| `@bot.on_voice_disconnected`   | `voice.disconnected`   | 原生语音连接终止或本账号被移出当前语音频道。 |
| `@bot.on_voice_play_end`       | `voice.play_end`       | 原生语音自然播放结束。                |
| `@bot.on_message`              | `message`              | 频道消息。                             |
| `@bot.on_message_edit`         | `message.edit`         | 频道消息编辑。                           |
| `@bot.on_private_message`      | `message.private`      | 私信消息。                             |
| `@bot.on_private_message_edit` | `message.private.edit` | 私信消息编辑。                           |
| `@bot.on_recall`               | `recall`               | 频道消息撤回。                           |
| `@bot.on_private_recall`       | `recall.private`       | 私信消息撤回。                           |
| `@bot.on_error`                | `error`                | handler、事件解析、适配器或底层连接错误。        |
| `@bot.on_close`                | `close`                | WebSocket 关闭。                     |
| `@bot.on_reconnect`            | `reconnect`            | WebSocket 重连。                     |
| `@bot.on_raw_event`            | `raw_event`            | 经过 SDK 过滤后的事件分发。                   |

其他事件使用 `@bot.on("事件名")` 注册。

`raw_event` 拿到的是 `EventParser` 解析后的结构化事件对象，不是原始 JSON 字符串。默认 `ignore_self_messages=True` 时，自己发出的消息事件会在 `raw_event` 之前被过滤。

## Oopz 原生 event code 到 SDK event name 映射


!!! warning "注意"
    默认情况下, SDK是不会收到来自域的事件 (例如域的设置更改, 用户进入退出房间等) 推送的, 需要进行手动注册。
    请查看[接受来自域的事件推送](configuration.md#接受来自域的事件推送)了解如何订阅域事件。

还在不断完善中，欢迎提交 PR 进行补充：

| Oopz event code | SDK event name         | 模型                          | 说明          |
|-----------------|------------------------|-----------------------------|-------------|
| `1`             | `server_id`            | `ServerIdEvent`             | 服务端连接流程     |
| `2`             | `friend.request`       | `FriendRequestEvent`        | 收到好友申请      |
| `4`             | `friend.delete`        | `FriendDeleteEvent`         | 被好友删除        |
| `6`             | `recall.private`       | `MessageDeleteEvent`        | 私信消息撤回      |
| `7`             | `message.private`      | `MessageEvent`              | 私信消息        |
| `8`             | `recall`               | `MessageDeleteEvent`        | 频道消息撤回      |
| `9`             | `message`              | `MessageEvent`              | 频道消息        |
| `11`            | `moderation.voice_ban` | `AreaDisableEvent`          | 频道禁麦/语音限制事件 |
| `12`            | `moderation.text_ban`  | `AreaDisableEvent`          | 频道禁言/文字限制事件 |
| `13`            | `voice.move`           | `VoiceChannelMoveEvent`     | 本账号被移到其他语音频道 |
| `15`            | `channel.delete`       | `ChannelDeleteEvent`        | 删除频道        |
| `18`            | `channel.update`       | `ChannelUpdateEvent`        | 频道设置变化      |
| `19`            | `voice.leave`          | `VoiceChannelPresenceEvent` | 用户离开语音频道    |
| `20`            | `voice.enter`          | `VoiceChannelPresenceEvent` | 用户进入语音频道    |
| `25`            | `channel.create`       | `ChannelCreateEvent`        | 创建频道（旧版事件） |
| `26`            | `user.update`          | `UserUpdateEvent`           | 用户资料变化      |
| `27`            | `user.login_state`     | `UserLoginStateEvent`       | 用户登录/登出状态变化 |
| `28`            | `area.update`          | `AreaUpdateEvent`           | 域信息变化       |
| `30`            | `message.top`          | `MessageTopEvent`           | 置顶或取消置顶频道消息 |
| `32`            | `message.reaction`     | `MessageReactionEvent`      | 添加或移除消息表情反应 |
| `33`            | `voice.screen_share`   | `ScreenShareEvent`          | 语音频道内开始或停止屏幕分享 |
| `52`            | `role.change`          | `RoleChangedEvent`          | 身份组变化       |
| `56`            | `message.private.edit` | `MessageEvent`              | 私信消息编辑      |
| `57`            | `message.edit`         | `MessageEvent`              | 频道消息编辑      |
| `64`            | `channel.create`       | `ChannelCreateEvent`        | 创建频道        |
| `67`            | `talk_room.mic_operate` | `TalkRoomMicEvent`         | Bot 被邀请上麦或被抱下麦 |
| `70`            | `talk_room.mic_approve` | `TalkRoomMicEvent`         | Bot 的排麦申请获得同意 |
| `83`            | `talk_room.enter`      | `TalkRoomPresenceEvent`     | 进入语音厅或重连 |
| `84`            | `talk_room.leave`      | `TalkRoomPresenceEvent`     | 退出语音厅 |
| `86`            | `talk_room.message`    | `TalkRoomMessageEvent`      | 语音厅公屏消息 |
| `103`           | `article.audit`        | `ArticleStatusEvent`        | 自己的帖子审核结果 |
| `104`           | `article.interaction`  | `ArticleInteractionEvent`   | 帖子或评论收到点赞、评论、回复或艾特 |
| `105`           | `article.status`       | `ArticleStatusEvent`        | 帖子状态变化 |
| `253`           | `auth`                 | `AuthEvent`                 | 鉴权响应        |
| `254`           | `heartbeat`            | `HeartbeatEvent`            | 心跳事件        |
| 其他              | `event_{code}`         | `UnknownEvent`              | 未建模事件兜底     |

## 未知事件

未知事件不会直接丢弃，而是转换为 `UnknownEvent`。各编号的含义见 `oopz_sdk/config/constants.py` 中的 `EVENT_*` 常量。

```python
from oopz_sdk.models.event import UnknownEvent

@bot.on_raw_event
async def raw(ctx, event):
    if isinstance(event, UnknownEvent):
        print(event.event_type, event.payload)
```

这可以帮助后续补充新的事件模型。
