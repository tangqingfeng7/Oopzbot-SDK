# Event 类型

网关事件继承自 `Event`。Oopz 原始编号与 SDK 事件名的对应关系见[事件系统](../guide/events.md#oopz-原生-event-code-到-sdk-event-name-映射)。

## `VoicePlayEndEvent`

原生语音自然播完时触发 `voice.play_end`。回调 `handler(ctx, event)` 中，`event.area` 和 `event.channel` 是域和语音频道 ID，`event.duration` 是音频时长（秒，`float`）。

## `VoiceDisconnectedEvent`

[订阅域事件](../guide/configuration.md#接受来自域的事件推送)后，本账号被移出或移到其他频道时会触发 `voice.disconnected`。原生后端还会报告连接终止和重连失败。主动退房或短暂重连不会触发。`area` 和 `channel` 是断开前的域和语音频道 ID。

两个事件的回调示例见[播放结束事件](voice-service.md#播放结束事件)。

## 公共字段

网关事件包含这些基础字段。

| 字段           | 类型               | 说明                            |
|--------------|------------------|-------------------------------|
| `event_name` | `str`            | SDK 内部事件名，例如 `message`、`recall`。 |
| `event_type` | `int`            | Oopz 原始事件编号。                  |
| `raw`        | `dict[str, Any]` | 原始 WebSocket payload（含 `event` / `time` / `body` 等键）。 |

> 历史上 `Event` 上字段叫 `name`，但很多事件 body 里也带 `name`（频道名、身份组名等），冲突，所以 SDK 使用 `event_name`。

## `MessageEvent`

用于：`message`、`message.private`、`message.edit`、`message.private.edit`。

| 字段           | 类型                | 说明                          |
|--------------|-------------------|-----------------------------|
| `message`    | `Message`         | 解析后的消息模型。详见 [数据模型 - Message](models.md)。 |
| `is_private` | `bool`            | 是否私信事件（即 `event_type` 为 7 或 56）。 |

消息事件的 handler 拿到的第一个参数就是 `Message`，不是 `MessageEvent`。如果需要 `is_private` 可以从 `ctx.event` 拿。

??? example "示例 payload (event 7 / 私信)"

    ```json
    {
      "event": 7,
      "time": "1776587501102",
      "body": "{\"type\":\"TEXT\",\"data\":\"{\\\"target\\\":\\\"6ad...\\\",\\\"area\\\":\\\"\\\",\\\"channel\\\":\\\"01KP...\\\",\\\"type\\\":\\\"TEXT\\\",\\\"messageId\\\":\\\"142832326542360675\\\",\\\"timestamp\\\":\\\"1776587501099998\\\",\\\"person\\\":\\\"2ce1...\\\",\\\"content\\\":\\\"hi\\\",\\\"text\\\":\\\"hi\\\",\\\"mentionList\\\":[],\\\"isMentionAll\\\":false,\\\"styleTags\\\":[],\\\"referenceMessageId\\\":null,\\\"referenceMessage\\\":null}\"}"
    }
    ```

## `FriendRequestEvent`

收到 `friend.request` 时，将申请人 UID `person` 和申请编号 `friend_request_id` 传给 `bot.person.post_friendship_response()`。事件还包含 `name`、`avatar`、`type` 和 `create_time`。

## `FriendDeleteEvent`

好友删除当前账号时触发 `friend.delete`，`person` 为对方 UID。

## `MessageReactionEvent`

添加或撤回表情时触发 `message.reaction`。`area`、`channel` 和 `message_id` 定位消息，`person` 是操作人 UID，`emoji` 和 `type` 分别表示表情和操作类型。

```python
@bot.on("message.reaction")
async def on_reaction(ctx, event):
    print(event.message_id, event.person, event.emoji, event.type)
```

## `MessageDeleteEvent`

用于：`recall`、`recall.private`。

| 字段                | 类型              | 说明                  |
|-------------------|-----------------|---------------------|
| `area`            | `str`           | 域 ID。私信撤回时通常为空。     |
| `channel`         | `str`           | 频道 ID 或私信会话 ID。     |
| `message_id`      | `str`           | 被撤回消息 ID。           |
| `person`          | `str`           | 被撤回消息的作者 UID。域主撤回他人消息时，也是原作者而不是操作人。 |
| `is_mention_all`  | `bool`          | 被撤回消息是否曾艾特全体。       |
| `mention_list`    | `list[Any]`     | 被撤回消息上的 mention 列表。 |

## `AreaDisableEvent`

用于：`moderation.voice_ban`（11，禁麦）、`moderation.text_ban`（12，禁言）。

| 字段           | 类型    | 说明                                                |
|--------------|-------|---------------------------------------------------|
| `ack_id`     | `str` | ACK ID。                                           |
| `type`       | `str` | 禁用类型。多数情况下为空字符串。                                  |
| `area`       | `str` | 域 ID。                                             |
| `disable_to` | `str` | 禁用截止时间戳（毫秒）；解禁事件时通常下发 `null`，模型里规范化为 `""`。 |

??? example "示例 payload (event 11)"

    ```json
    {
      "event": 11,
      "time": "1776590769525",
      "body": "{\"ackId\":\"0\",\"type\":\"\",\"area\":\"01KP88YR5BYKKGW3QD1G7JMVVA\",\"disableTo\":\"1776590829522\"}"
    }
    ```

## `ChannelUpdateEvent`

用于：`channel.update`（18，频道设置变化）。

| 字段                       | 类型          | 说明                            |
|--------------------------|-------------|-------------------------------|
| `area`                   | `str`       | 域 ID。                         |
| `channel`                | `str`       | 频道 ID。                        |
| `name`                   | `str`       | 频道名称。                         |
| `channel_type`           | `str`       | 频道类型，例如 `TEXT` / `VOICE` / `ARTICLE`。对应 body 里的 `type`。 |
| `secret`                 | `bool`      | 是否私密频道。                       |
| `member_public`          | `bool`      | 成员列表是否公开。                     |
| `text_gap_second`        | `int`       | 发言间隔秒数。                       |
| `article_gap_second`     | `int`       | 帖子频道发帖间隔秒数。                   |
| `comment_gap_second`     | `int`       | 帖子频道评论间隔秒数。                   |
| `voice_control_enabled`  | `bool`      | 是否启用语音权限控制。                   |
| `text_control_enabled`   | `bool`      | 是否启用文字权限控制。                   |
| `article_control_enabled`| `bool`      | 是否启用帖子频道发帖权限控制。               |
| `voice_roles`            | `list[Any]` | 可语音身份组 ID 列表。                 |
| `text_roles`             | `list[Any]` | 可发言身份组 ID 列表。                 |
| `article_roles`          | `list[Any]` | 可在帖子频道发帖的身份组 ID 列表。           |
| `accessible_roles`       | `list[Any]` | 可访问该频道的身份组 ID 列表。             |
| `accessible`             | `list[Any]` | 可访问该频道的身份组 ID 列表的另一种 payload 键名。当前模型会分别保留 `accessible_roles` 与 `accessible`，不会自动合并；读取时请兼顾两个字段。 |
| `disable_voice`          | `list[Any]` | 禁麦列表。                         |
| `disable_text`           | `list[Any]` | 禁言列表。                         |
| `max_member`             | `int`       | 最大成员数，默认 `30000`。             |
| `access_control_enabled` | `bool`      | 是否启用访问控制。                     |
| `has_password`           | `bool`      | 是否有密码。                        |

## `ChannelCreateEvent`

用于：`channel.create`（64；旧版事件为 25）。

| 字段                       | 类型           | 说明                              |
|--------------------------|--------------|---------------------------------|
| `area`                   | `str`        | 域 ID。                           |
| `channel`                | `str`        | 新频道 ID。                         |
| `type`                   | `str`        | 频道类型归一值。SDK 会优先使用 body 里的 `channelType`，没有时回退到 `type`。 |
| `channel_type`           | `str`        | 同 `type`，通常为 `TEXT` / `VOICE` / `ARTICLE`。当前模型不会单独保留原始操作类型。 |
| `name`                   | `str`        | 频道名称。                           |
| `member_public`          | `bool`       | 成员列表是否公开。                       |
| `voice_control_enabled`  | `bool`       | 是否启用语音权限控制。                     |
| `text_control_enabled`   | `bool`       | 是否启用文字权限控制。                     |
| `article_control_enabled`| `bool`       | 是否启用帖子频道发帖权限控制。                 |
| `voice_roles`            | `list[Any]`  | 可语音身份组列表，可能为 `null` → 空 list。   |
| `text_roles`             | `list[Any]`  | 可发言身份组列表，可能为 `null` → 空 list。   |
| `article_roles`          | `list[Any]`  | 可发帖身份组列表，可能为 `null` → 空 list。   |
| `text_gap_second`        | `int`        | 发言间隔秒数。                         |
| `article_gap_second`     | `int`        | 帖子频道发帖间隔秒数。                     |
| `comment_gap_second`     | `int`        | 帖子频道评论间隔秒数。                     |
| `password`               | `str`        | 频道密码。                           |
| `voice_quality`          | `str`        | 语音质量，默认 `64k`。                  |
| `voice_delay`            | `str`        | 语音延迟模式，默认 `LOW`。                |
| `max_member`             | `int`        | 最大成员数。                          |
| `group_id`               | `str`        | 所属频道分组 ID。                      |
| `secret`                 | `bool`       | 是否私密频道。                         |
| `accessible_roles`       | `list[Any]`  | 可访问该频道的身份组列表。                   |
| `accessible_members`     | `list[str]` | 可访问该频道的成员 UID 列表。               |
| `has_password`           | `bool`       | 是否设置了密码。                        |
| `access_control_enabled` | `bool`       | 是否启用访问控制。                       |
| `is_temp`                | `bool`       | 是否为临时频道。                        |

## `ChannelDeleteEvent`

用于：`channel.delete`（15）。

| 字段        | 类型    | 说明           |
|-----------|-------|--------------|
| `area`    | `str` | 域 ID。        |
| `channel` | `str` | 被删除频道 ID。    |
| `type`    | `str` | 服务端下发的类型，目前观察到的是空字符串。 |
| `is_no_people` | `bool` | 对应 `isNoPeople`，含义尚未确认。 |

## `MessageTopEvent`

用于：`message.top`（30，置顶或取消置顶频道消息）。

| 字段 | 类型 | 说明 |
|---|---|---|
| `area` | `str` | 域 ID。 |
| `area_page` | `str` | 对应 `areaPage`。 |
| `channel` | `str` | 频道 ID。 |
| `message_id` | `str` | 消息 ID。 |
| `type` | `str` | `TOP` 置顶，`CANCEL_TOP` 取消置顶。 |
| `message` | `dict \| None` | 置顶时是原始消息内容，取消置顶时为 `None`。 |

## `ArticleStatusEvent`

用于：`article.audit`（103，帖子审核结果）、`article.status`（105，帖子状态变化）。自己发布或编辑帖子后两个事件都会收到，先后顺序不固定；其他成员发帖时只收到 `article.status`。删除帖子时未观察到事件。

| 字段 | 类型 | 说明 |
|---|---|---|
| `area` | `str` | 域 ID，对应 `areaId`。 |
| `channel` | `str` | 帖子频道 ID，对应 `channelId`。 |
| `article_id` | `str` | 帖子 ID。 |
| `title` | `str` | 帖子标题，仅 `article.audit` 下发。 |
| `state` | `str` | 帖子状态，审核通过为 `PUBLISHED`。 |

## `ArticleInteractionEvent`

用于：`article.interaction`（104，其他用户对帖子或评论的互动）。

| 字段 | 类型 | 说明 |
|---|---|---|
| `interaction_id` | `str` | 互动记录 ID。 |
| `actor_uid` | `str` | 操作者 UID。 |
| `action` | `int` | 互动类型，见下表。 |
| `area` | `str` | 域 ID，对应 `areaId`。 |
| `channel` | `str` | 帖子频道 ID，对应 `channelId`。 |
| `article_id` | `str` | 帖子 ID。 |
| `article_title` | `str` | 帖子标题。 |
| `article_cover` | `str` | 帖子封面的资源路径。 |
| `comment_id` | `str` | 评论 ID，点赞帖子和在帖子中艾特时为空。点赞评论时是被点赞的评论。 |
| `comment_content` | `str` | 评论正文，点赞帖子和在帖子中艾特时为空。 |
| `created_at` | `str` | 互动时间，毫秒时间戳。 |

| `action` | 含义 |
|---|---|
| `1` | 点赞帖子 |
| `2` | 点赞评论 |
| `3` | 评论帖子 |
| `4` | 回复评论 |
| `5` | 在帖子中艾特 |
| `6` | 在评论中艾特；评论里艾特了当前账号时只下发 `6`，不再下发 `3` |

```python
@bot.on("article.interaction")
async def on_interaction(ctx, event):
    if event.action in (3, 4):
        print(event.actor_uid, event.comment_content)
```

## `TalkRoomPresenceEvent`

`talk_room.enter`（83）和 `talk_room.leave`（84）使用 `handler(ctx, event)` 回调。示例见[监听语音厅进退事件](../recipes/talk-room.md)。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `room_id` / `uid` | `str` | 语音厅 ID 和进退厅用户 ID。 |
| `method` | `str` | 进厅时 `NORMAL` 表示正常进入，`RECONNECT` 表示重连。退厅时通常为空。 |
| `timestamp` | `int` | 网关原始时间戳，退厅时可能为 `0`。 |
| `role_id` / `wealth_level` | `int` | 厅内角色 ID 和财富等级。 |
| `followee` / `follow_type` | `str` | 跟随对象和跟随类型。 |

## `TalkRoomMessageEvent`

`talk_room.message`（86）的回调签名是 `handler(ctx, event)`。用 `event.room_id` 和 `event.sender` 读取语音厅和发送人 ID。`event.msg_type` 为 `CHAT` 时，`event.content` 是公屏文字。其余字段有 `timestamp`、`role_id`、`wealth_level`。默认忽略本人发送的公屏消息，可用 `config.ignore_self_messages` 调整。

## `TalkRoomMicEvent`

Bot 被邀请上麦或被抱下麦时触发 `talk_room.mic_operate`（67），排麦获得同意时触发 `talk_room.mic_approve`（70），使用 `handler(ctx, event)` 回调。示例见[让 Bot 上麦](talk-room-service.md#让-bot-上麦)。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `room_id` / `seat_no` | `str` / `int` | 语音厅 ID 和麦位号。 |
| `token` | `str` | 上麦凭证，传给 `apply_mic()`。 |
| `operate_type` / `operate_uid` | `str` | 操作类型和操作人 ID，仅 `talk_room.mic_operate` 有值。`UP` 为邀请上麦，`DOWN` 为抱下麦。 |

## `VoiceChannelPresenceEvent`

用于：`voice.enter`（20，进入语音频道）、`voice.leave`（19，离开语音频道）。

| 字段             | 类型         | 说明                                     |
|----------------|------------|----------------------------------------|
| `area`         | `str`      | 域 ID。                                  |
| `channel`      | `str`      | 语音频道 ID。                               |
| `persons`      | `list[str]` | 当前事件涉及的用户 UID 列表。                      |
| `active_num`   | `int`      | 频道当前活跃人数。                              |
| `sound`        | `str`      | 声音状态。                                  |
| `from_channel` | `str`      | 来源频道（语音切换 / `voice.enter`）。`voice.leave` 时通常为空。 |
| `from_area`    | `str`      | 来源域（语音切换 / `voice.enter`）。`voice.leave` 时通常为空。 |
| `sort`         | `int`      | 排序值，仅 `voice.enter` 下发；`voice.leave` 时为 `0`。 |

??? example "示例 payload (event 20，进入语音)"

    ```json
    {
      "event": 20,
      "time": "1776588082276",
      "body": "{\"area\":\"01KP...\",\"channel\":\"01KP...\",\"persons\":[\"2ce1...\"],\"sound\":\"\",\"fromChannel\":\"\",\"fromArea\":\"\",\"activeNum\":1,\"sort\":99999}"
    }
    ```

## `VoiceChannelMoveEvent`

本账号被移到同一个域的其他语音频道时触发 `voice.move`（13）。SDK 不会自动进入新频道，需要跟过去时调用 `await bot.voice.join(area=event.area, channel=event.to_channel)`。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `area` | `str` | 域 ID。 |
| `from_channel` / `to_channel` | `str` | 原频道和目标频道 ID。 |
| `type` | `str` | `MOVE_USER` 为只移动本账号，`MOVE_ALL_USERS` 为移动频道内的所有人。 |

## `ScreenShareEvent`

用于：`voice.screen_share`（33，语音频道成员开始或停止屏幕分享）。需要先[订阅域事件](../guide/configuration.md#接受来自域的事件推送)。

| 字段 | 类型 | 说明 |
|---|---|---|
| `area` | `str` | 域 ID。 |
| `channel` | `str` | 语音频道 ID。 |
| `uid` | `str` | 分享者 UID。 |
| `state` | `str` | `OPEN` 开始分享，`CLOSE` 停止分享。 |
| `dimensions` | `str` | 分辨率，例如 `1080p`。停止分享时为空。 |
| `framerate` | `str` | 帧率，例如 `60帧`。停止分享时为空。 |
| `people_limit` | `int` | 观看人数上限。 |
| `screen_type` | `str` | 分享者的档位，例如 `PRO`。 |

```python
@bot.on("voice.screen_share")
async def on_screen_share(ctx, event):
    if event.state == "OPEN":
        print(event.uid, "开始分享", event.dimensions, event.framerate)
```

事件只在状态变化时下发。要查询当前谁在分享，用 `get_voice_channel_members()` 返回的 `screen_sharing_state`。

## `UserUpdateEvent`

用于：`user.update`（26，用户资料变化）。

| 字段        | 类型               | 说明                                |
|-----------|------------------|-----------------------------------|
| `person`  | `str`            | 用户 UID。                           |
| `updates` | `dict[str, Any]` | 本次变更的字段，例如 `{"avatar": "https://..."}`。 |

## `UserLoginStateEvent`

用于：`user.login_state`（27，用户登录/登出状态变化）。

| 字段       | 类型    | 说明                                          |
|----------|-------|---------------------------------------------|
| `person` | `str` | 用户 UID。                                     |
| `type`   | `str` | 登录状态变化类型，例如 `PERSON_LOGIN` / `PERSON_LOGOUT`。 |

## `AreaUpdateEvent`

用于：`area.update`（28，域信息变化）。

| 字段       | 类型    | 说明           |
|----------|-------|--------------|
| `area`   | `str` | 域 ID。        |
| `code`   | `str` | 域 code（数字 ID）。 |
| `name`   | `str` | 域名称。         |
| `avatar` | `str` | 头像 URL。      |
| `owner`  | `str` | 域主 UID。      |
| `desc`   | `str` | 域描述。         |

## `RoleChangedEvent`

用于：`role.change`（52，身份组变化）。

| 字段                | 类型          | 说明                          |
|-------------------|-------------|-----------------------------|
| `ack_id`          | `str`       | ACK ID。                     |
| `area`            | `str`       | 域 ID。                       |
| `role_id`         | `int`       | 身份组 ID（对应 body 里的 `roleID`）。 |
| `type`            | `str`       | 变化类型，例如 `CREATE` / `DELETE`。 |
| `name`            | `str`       | 身份组名称。                      |
| `description`    | `str`       | 描述。                         |
| `privilege_keys`  | `list[Any]` | 权限 key 列表。                  |
| `is_display`      | `bool`      | 是否展示。                       |
| `sort`            | `int`       | 排序值。                        |
| `role_type`       | `int`       | 身份组类型。                      |
| `category_keys`   | `list[Any]` | 分类 key 列表。                  |

## `ServerIdEvent`

用于：`server_id`（1，连接握手时下发）。

| 字段          | 类型    | 说明                      |
|-------------|-------|-------------------------|
| `server_id` | `str` | 服务端为本次连接分配的 ID。 |

## `AuthEvent`

用于：`auth`（253，鉴权响应）。

| 字段        | 类型    | 说明              |
|-----------|-------|-----------------|
| `code`    | `int` | 鉴权状态码。          |
| `message` | `str` | 鉴权信息。           |

## `HeartbeatEvent`

用于：`heartbeat`（254）。除公共字段外没有额外字段。心跳由 SDK 内部消费，不建议在业务层注册 handler。

## `UnknownEvent`

用于尚未建模的事件，事件名形如 `event_{code}`。

| 字段        | 类型               | 说明              |
|-----------|------------------|-----------------|
| `payload` | `dict[str, Any]` | 原始事件 body 反序列化后的 dict。 |

建议在 `on_raw_event` 中记录未知事件，后续再补充 `EventSpec` 和模型：

```python
from oopz_sdk.models.event import UnknownEvent

@bot.on_raw_event
async def raw(ctx, event):
    if isinstance(event, UnknownEvent):
        print(event.event_type, event.payload)
```
