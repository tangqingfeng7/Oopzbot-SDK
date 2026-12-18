# Message Service

`client.messages` 和 `bot.messages` 都支持收发频道消息和私信、读取会话和未读数、翻阅历史、撤回和置顶。

---

## `open_private_session(target)`

打开或创建与指定用户的私信会话。如果接口没有返回会话 ID，方法会抛出 `OopzApiError`。

```python
session = await client.messages.open_private_session(target="用户 UID")
print(session.session_id)
```

=== "参数"

    | 参数 | 类型 | 必填 | 说明 |
    | --- | --- | --- | --- |
    | `target` | `str` | 是 | 目标用户 UID，不能为空。 |

=== "返回值"

    返回：`PrivateSession`。

    对应模型：`oopz_sdk.models.PrivateSession`

    | 字段 | 类型 | 默认值 | API 字段 | 说明 |
    | --- | --- | --- | --- | --- |
    | `uid` | `str` | `""` | `uid` | 对方用户 UID。 |
    | `last_time` | `str` | `""` | `lastTime` | 会话最后更新时间。 |
    | `mute` | `bool` | `False` | `mute` | 当前私信会话是否静音。 |
    | `session_id` | `str` | `""` | `sessionId` | 私信会话 ID。读取历史、发送或撤回私信时用作 `channel`。 |
    | `unread_count` | `int` | `0` | `unReadCount` | 会话未读数。 |
    | `message` | `Message \| None` | `None` | `message` | 服务端返回的会话预览。 |

---

## `list_sessions(last_time="0")`

返回最近的私信会话 `list[PrivateSession]`。`last_time` 对应接口的 `lastTime`，默认为 `"0"`。传入上次的时间仍可能返回相同会话。要翻阅某个会话的历史消息，使用 `get_private_messages()` 的 `before_message_id`。

```python
sessions = await client.messages.list_sessions()
for session in sessions:
    print(session.uid, session.unread_count, session.last_time)
```

`open_private_session()` 和 `list_sessions()` 返回的预览消息如果缺少 `channel`，SDK 会填入会话 ID。预览、历史和引用原文中的图片可以在同一客户端内通过 [`file_key` 复用](media-service.md#复用图片)。

!!! note "会话预览"
    撤回后，`session.message` 仍可能保留原消息预览。要确认消息是否仍在会话中，请用 `get_private_messages()` 读取对应时间段的历史。

---

## `get_private_messages(channel, size=50, *, before_message_id="")`

用 `PrivateSession.session_id` 读取私信历史，返回从新到旧排列的 `list[Message]`。`size` 必须是正整数。传入上一页最后一条消息的 ID 可继续读取更早的消息。省略 `before_message_id` 或传空字符串时从最新一页开始，只含空白字符的 ID 会抛出 `ValueError`。

```python
sessions = await client.messages.list_sessions()
if sessions:
    channel = sessions[0].session_id
    page = await client.messages.get_private_messages(channel, size=20)
    if page:
        older = await client.messages.get_private_messages(
            channel, size=20, before_message_id=page[-1].message_id,
        )
```

---

## `send_message(*texts, area, channel, ...)`

发送频道消息。

```python
result = await client.messages.send_message(
    "hello",
    area="域 ID",
    channel="频道 ID",
)

print(result.message_id)
```

=== "参数"

    | 参数 | 类型 | 必填 | 默认值 | 说明 |
    | --- | --- | --- | --- | --- |
    | `*texts` | `str \| Segment` | 是 | - | 按顺序合并为一条消息。用 `*msg` 展开 [RichText](../guide/messaging.md#富文本和图文混排) |
    | `area` | `str` | 是 | - | 域 ID，不能为空 |
    | `channel` | `str` | 是 | - | 频道 ID，不能为空 |
    | `attachments` | `list[Attachment] \| None` | 否 | `None` | 仅在正文全部使用字符串时手动传入 |
    | `mention_list` | `list[MentionInfo] \| None` | 否 | `None` | 与 `Mention` 片段按用户 ID 合并，重复时保留第一条手动提醒的属性。 |
    | `is_mention_all` | `bool` | 否 | `False` | 是否at全体，使用 `MentionAll` 片段时自动为 `True` |
    | `style_tags` | `list \| None` | 否 | `None` | 样式标签，例如 `IMPORTANT` |
    | `reference_message_id` | `str \| None` | 否 | `None` | 被回复消息 ID |
    | `animated` | `bool` | 否 | `False` | 消息的动画标记。动图附件使用 `Image(..., animated=True)`。 |
    | `display_name` | `str` | 否 | `""` | 展示名 |
    | `duration` | `int` | 否 | `0` | 媒体时长 |
    | `version` | `"v1" \| "v2"` | 否 | `"v2"` | 发送接口版本 |

=== "返回值"

    返回：`MessageSendResult`。

    对应模型：`oopz_sdk.models.MessageSendResult`

    | 字段 | 类型 | 默认值 | API 字段 | 说明 |
    | --- | --- | --- | --- | --- |
    | `message_id` | `str` | 无 | `messageId` | Oopz 消息 ID。撤回、置顶、回复时通常会用到。 |
    | `timestamp` | `str` | `""` | `timestamp` | 消息时间戳。 |

=== "Segment 示例"

    ```python
    from oopz_sdk.models.segment import Text, Image

    result = await bot.messages.send_message(
        Text("图片：\n"),
        Image("./a.png"),
        area=area,
        channel=channel,
    )

    print(result.message_id)
    ```

=== "说明"

    `send_message()` 会把字符串和消息段合并成一条消息，自动收集图片附件和提醒对象。文字样式写入正文，`style_tags` 控制整条消息的公告样式。

    如果传入的是普通字符串：

    ```python
    await bot.messages.send_message(
        "hello",
        area=area,
        channel=channel,
    )
    ```

    SDK 会直接发送文本消息。

    `Image` 支持本地路径、bytes、base64、data URL 和文件对象。SDK 会先上传本地图片，再生成占位文本和附件。已有上传结果时，可用 `Image(file_key=...)` [复用图片](media-service.md#复用图片)。

---

## `send_private_message(*texts, target, channel=None, ...)`

发送私信。

如果没有传入 `channel`，SDK 会先调用 `open_private_session(target)` 打开或创建私信会话，然后再发送消息。

```python
result = await client.messages.send_private_message(
    "你好",
    target="用户 UID",
)

print(result.message_id)
```

=== "参数"

    | 参数 | 类型 | 必填 | 默认值 | 说明 |
    | --- | --- | --- | --- | --- |
    | `*texts` | `str \| Segment` | 是 | - | 按顺序合并为一条私信。用 `*msg` 展开 [RichText](../guide/messaging.md#富文本和图文混排) |
    | `target` | `str` | 是 | - | 目标用户 UID，不能为空。 |
    | `channel` | `str \| None` | 否 | `None` | 私信会话 ID；不传时自动调用 `open_private_session()`。 |
    | `attachments` | `list[Attachment] \| None` | 否 | `None` | 仅在正文全部使用字符串时手动传入 |
    | `mention_list` | `list[MentionInfo] \| None` | 否 | `None` | 与 `Mention` 片段按用户 ID 合并，重复时保留第一条手动提醒的属性。 |
    | `is_mention_all` | `bool` | 否 | `False` | 是否at全体。 |
    | `style_tags` | `list \| None` | 否 | `None` | 样式标签。 |
    | `reference_message_id` | `str \| None` | 否 | `None` | 被回复消息 ID。 |
    | `animated` | `bool` | 否 | `False` | 附件动画标记。 |
    | `display_name` | `str` | 否 | `""` | 展示名。 |
    | `duration` | `int` | 否 | `0` | 媒体时长。 |
    | `version` | `"v1" \| "v2"` | 否 | `"v2"` | 发送接口版本。 |

=== "返回值"

    返回：`MessageSendResult`。

    对应模型：`oopz_sdk.models.MessageSendResult`

    | 字段 | 类型 | 默认值 | API 字段 | 说明 |
    | --- | --- | --- | --- | --- |
    | `message_id` | `str` | 无 | `messageId` | Oopz 消息 ID。 |
    | `timestamp` | `str` | `""` | `timestamp` | 消息时间戳。 |

=== "指定私信会话"

    如果你已经通过 `open_private_session()` 获取过私信会话 ID，可以直接传入 `channel`。

    ```python
    session = await client.messages.open_private_session(target="用户 UID")

    result = await client.messages.send_private_message(
        "你好",
        target="用户 UID",
        channel=session.session_id,
    )
    ```

---

## `recall_message(message_id, area, channel, timestamp=None, target="")`

撤回频道消息。

```python
result = await client.messages.recall_message(
    message_id,
    area=area,
    channel=channel,
)

print(result.ok)
```

=== "参数"

    | 参数 | 类型 | 必填 | 默认值 | 说明 |
    | --- | --- | --- | --- | --- |
    | `message_id` | `str` | 是 | - | Oopz 消息 ID，不能为空。 |
    | `area` | `str` | 是 | - | 域 ID，不能为空。 |
    | `channel` | `str` | 是 | - | 频道 ID，不能为空。 |
    | `timestamp` | `str \| int \| float \| None` | 否 | `None` | 可选时间戳；不传时 SDK 自动生成当前微秒时间戳。 |
    | `target` | `str` | 否 | `""` | 可选目标。频道消息此处应留空。 |

=== "返回值"

    返回：`OperationResult`。

    对应模型：`oopz_sdk.models.OperationResult`

    | 字段 | 类型 | 默认值 | 说明 |
    | --- | --- | --- | --- |
    | `ok` | `bool` | `True` | 操作是否成功。 |
    | `message` | `str` | `""` | 操作消息或错误信息。 |

=== "说明"

    频道消息撤回需要同时知道：

    - `message_id`
    - `area`
    - `channel`

---

## `recall_private_message(message_id, channel, target, area=None, timestamp=None)`

撤回私信消息。

私信撤回需要私信会话 `channel` 与目标用户 `target`。

```python
result = await client.messages.recall_private_message(
    message_id,
    channel="私信会话 ID",
    target="用户 UID",
)

print(result.ok)
```

=== "参数"

    | 参数 | 类型 | 必填 | 默认值 | 说明 |
    | --- | --- | --- | --- | --- |
    | `message_id` | `str` | 是 | - | Oopz 消息 ID，不能为空。 |
    | `channel` | `str` | 是 | - | 私信会话 ID。传 `""` 时 SDK 会调用 `open_private_session(target)` 获取会话 ID。 |
    | `target` | `str` | 是 | - | 目标用户 UID，不能为空。(See `open_private_session()`) |
    | `area` | `str \| None` | 否 | `None` | 私信目标所属域 ID。一般可不传。 |
    | `timestamp` | `str \| int \| float \| None` | 否 | `None` | 可选时间戳；不传时 SDK 自动生成当前微秒时间戳。 |

=== "返回值"

    返回：`OperationResult`。

    对应模型：`oopz_sdk.models.OperationResult`

    | 字段 | 类型 | 默认值 | 说明 |
    | --- | --- | --- | --- |
    | `ok` | `bool` | `True` | 操作是否成功。 |
    | `message` | `str` | `""` | 操作消息或错误信息。 |

---

## `get_channel_messages(area, channel, size=50, *, before_message_id="")`

按从新到旧的顺序返回频道历史。首次请求省略 `before_message_id`，读到空列表时结束翻页。

```python
messages = await client.messages.get_channel_messages(area, channel, size=20)
if messages:
    older = await client.messages.get_channel_messages(
        area, channel, size=20, before_message_id=messages[-1].message_id,
    )
```

=== "参数"

    | 参数 | 类型 | 必填 | 默认值 | 说明 |
    | --- | --- | --- | --- | --- |
    | `area` | `str` | 是 | - | 域 ID，不能为空。 |
    | `channel` | `str` | 是 | - | 频道 ID，不能为空。 |
    | `size` | `int` | 否 | `50` | 拉取条数，必须为正整数。 |
    | `before_message_id` | `str` | 否 | `""` | 只读取这条消息之前的消息，不包含该条。 |

=== "返回值"

    返回：`list[Message]`。

    对应模型：`oopz_sdk.models.Message`

    | 字段 | 类型 | 默认值 | API 字段 | 说明 |
    | --- | --- | --- | --- | --- |
    | `target` | `str` | `""` | `target` | 目标用户或目标对象。 |
    | `area` | `str` | `""` | `area` | 域 ID。 |
    | `area_page` | `str` | `""` | `areaPage` | 域分页或页面信息。 |
    | `area_count` | `int` | `0` | `areaCount` | 域相关计数。 |
    | `channel` | `str` | `""` | `channel` | 频道 ID。 |
    | `message_type` | `str` | `""` | `type` | 消息类型，例如文本、图片等。 |
    | `client_message_id` | `str` | `""` | `clientMessageId` | 客户端消息 ID。 |
    | `message_id` | `str` | `""` | `messageId` | Oopz 消息 ID。 |
    | `timestamp` | `str` | `""` | `timestamp` | 消息时间戳。 |
    | `sender_id` | `str` | `""` | `person` | 发送者 UID。 |
    | `content` | `str` | `""` | `content` | 原始消息内容。 |
    | `text` | `str` | `""` | `text` | 文本内容。 |
    | `edit_time` | `int` | `0` | `editTime` | 编辑时间。 |
    | `top_time` | `str` | `""` | `topTime` | 置顶时间。 |
    | `duration` | `int` | `0` | `duration` | 媒体时长。 |
    | `display_name` | `str` | `""` | `displayName` | 展示名。 |
    | `preview_image` | `MediaInfo \| None` | `None` | `previewImage` | 预览图信息。 |
    | `raw_video` | `MediaInfo \| None` | `None` | `rawVideo` | 原始视频信息。 |
    | `cards` | `Any` | `None` | `cards` | 卡片数据。 |
    | `mention_list` | `list[MentionInfo]` | `[]` | `mentionList` | at列表。 |
    | `is_mention_all` | `bool` | `False` | `isMentionAll` | 是否at全体。 |
    | `sender_is_bot` | `bool` | `False` | `senderIsBot` | 发送者是否为机器人。 |
    | `sender_bot_type` | `str` | `""` | `senderBotType` | 发送者机器人类型。 |
    | `platform` | `str` | `""` | `platform` | 发送平台。 |
    | `version_limit` | `int` | `0` | `versionLimit` | 消息版本限制。 |
    | `fraud_warning` | `bool` | `False` | `fraudWarning` | 是否带有风险提醒。 |
    | `style_tags` | `list[Any]` | `[]` | `styleTags` | 样式标签。 |
    | `reference_message` | `Any` | `None` | `referenceMessage` | 被引用消息对象。 |
    | `reference_message_id` | `str` | `""` | `referenceMessageId` | 被引用消息 ID。 |
    | `attachments` | `list[Attachment]` | `[]` | `attachments` | 附件列表。 |

=== "说明"

    频道历史和置顶消息缺少 `area` 或 `channel` 时，SDK 使用查询时传入的域和频道 ID。私信历史缺少 `channel` 时使用会话 ID。

    频道历史、私信历史和置顶列表共用引用解析规则。`reference_message` 优先保留消息自带的原文，缺失时按 `reference_message_id` 从同一响应的 `referenceMessages` 中补上。服务端未返回原文时为 `None`。

    ```python
    for message in messages:
        if message.reference_message:
            print("引用", message.reference_message.get("text", ""))
        print(message.text)
    ```

    如果你只是想监听实时消息，通常不需要主动调用这个方法。监听消息可以使用：

    ```python
    @bot.on_message
    async def handle_message(message, ctx):
        print(message.text)
    ```

---

## `get_top_messages(area, channel)`

读取频道当前置顶的消息，返回 `list[Message]`。没有置顶消息时返回空列表。

```python
for message in await client.messages.get_top_messages(area, channel):
    print(message.message_id, message.top_time, message.text)
```

---

## 查询未读数

| 方法 | 返回值 | 说明 |
| --- | --- | --- |
| `get_areas_unread(areas)` | `dict[str, list[ChannelUnread]]` | 各域内的频道未读数，`message_id` 对应接口返回的消息 ID。 |
| `get_areas_mention_unread(areas)` | `dict[str, list[ChannelUnread]]` | 各域内未读的 @ 提醒，`has_read_time` 为上次阅读时间。 |
| `get_system_message_unread_count()` | `int` | 当前账号的系统消息未读总数。 |

`areas` 是域 ID 列表。只查一个域时传 `[area]`，直接传字符串会抛出 `TypeError`。传入空列表时返回 `{}`，不发请求。结果按域 ID 分组，每条 `ChannelUnread` 含频道 ID `channel` 和未读条数 `count`。数字形式的 ID 和阅读时间会转成字符串。

```python
unread = await client.messages.get_areas_unread([area])
mentions = await client.messages.get_areas_mention_unread([area])
for row in unread.get(area, []):
    print(row.channel, row.count)
print("未读提及", sum(row.count for row in mentions.get(area, [])))
print("系统消息", await client.messages.get_system_message_unread_count())
```

---

## `top_message(message_id, area, channel, top_message=True)`

置顶或取消置顶频道消息。

```python
await client.messages.top_message(
    message_id,
    channel=channel,
    area=area,
    top_message=True,
)

await client.messages.top_message(
    message_id,
    channel=channel,
    area=area,
    top_message=False,
)
```

=== "参数"

    | 参数 | 类型 | 必填 | 默认值 | 说明 |
    | --- | --- | --- | --- | --- |
    | `message_id` | `str` | 是 | - | Oopz 消息 ID，不能为空。 |
    | `area` | `str` | 是 | - | 域 ID，不能为空。 |
    | `channel` | `str` | 是 | - | 频道 ID，不能为空。 |
    | `top_message` | `bool` | 否 | `True` | `True` 表示置顶，`False` 表示取消置顶。 |

=== "返回值"

    返回：`OperationResult`。

    对应模型：`oopz_sdk.models.OperationResult`

    | 字段 | 类型 | 默认值 | 说明 |
    | --- | --- | --- | --- |
    | `ok` | `bool` | `True` | 操作是否成功。 |
    | `message` | `str` | `""` | 操作消息或错误信息。 |

---

## Segment 发送建议

本地图片会在发送时上传。用 [`Image(file_key=...)` 复用图片](media-service.md#复用图片)时，已有的上传结果可直接用于生成消息。

发送本地图片时，SDK 会完成这些步骤。

1. 读取图片输入、宽高和文件大小。
2. 上传图片数据。
3. 生成 Oopz 图片占位文本 `![IMAGEw{width}h{height}]({file_key})`。
4. 生成附件列表。
5. 与 `send_message()` 的其他文本参数合并成完整消息内容。

=== "示例"

    ```python
    from oopz_sdk.models.segment import Text, Image

    await bot.messages.send_message(
        Text("图片：\n"),
        Image("./a.png"),
        area=area,
        channel=channel,
    )
    ```

=== "为什么推荐 Segment"

    Segment 方式更适合 SDK 用户，因为它可以隐藏底层 Oopz 消息格式。

    例如图片消息底层需要同时处理：

    - 图片占位文本
    - 附件列表
    - 图片宽高
    - 文件上传结果

    使用 `Image` 时，这些步骤会由 SDK 自动完成。

=== "注意事项"

    同时使用Segment 和手动 `attachments`是不被允许的，因为这会导致消息内容和附件列表不一致，SDK 无法正确处理。

    例如下面这种写法应该避免：

    ```python
    await bot.messages.send_message(
        Image.from_file("./a.png"),
        attachments=[...],
        area=area,
        channel=channel,
    )
    ```

    因为 SDK 无法明确判断附件应该来自 Segment 还是手动参数。

---

## `get_channel_message_reactions(message_id)`

获取单条频道消息的全部表情回应汇总。

```python
item = await client.messages.get_channel_message_reactions(
    message_id="消息 ID",
)

print(item.message_id)

for emoji in item.emojis:
    print(emoji.emoji, emoji.person_count, emoji.me)
```

=== "参数"

    | 参数 | 类型 | 必填 | 说明 |
    | --- | --- | --- | --- |
    | `message_id` | `str` | 是 | Oopz 消息 ID，不能为空。 |

=== "返回值"

    返回：`MessageEmojiItem`。

    对应模型：`oopz_sdk.models.MessageEmojiItem`

    | 字段 | 类型 | 默认值 | API 字段 | 说明 |
    | --- | --- | --- | --- | --- |
    | `message_id` | `str` | `""` | `messageId` | Oopz 消息 ID。 |
    | `emojis` | `list[MessageEmoji]` | `[]` | `emojis` | 该消息上的表情回应列表。 |

    `MessageEmoji` 字段：

    | 字段 | 类型 | 默认值 | API 字段 | 说明 |
    | --- | --- | --- | --- | --- |
    | `emoji` | `str` | `""` | `emoji` | 表情内容。 |
    | `person_count` | `int` | `0` | `personCount` | 回应该表情的人数。 |
    | `me` | `bool` | `False` | `me` | 当前账号是否回应了该表情。 |
    | `created_at` | `str` | `""` | `createdAt` | 表情回应创建时间。通常是微秒时间戳字符串。 |

=== "说明"

    该方法会调用频道消息 reaction 汇总接口，并将返回项转换为 `MessageEmojiItem`。

    如果接口返回的列表数量不是 `1`，SDK 会抛出异常，因为单条消息查询预期只返回一条消息的 reaction 汇总。

---

## `get_channel_message_reactions_batch(message_ids)`

批量获取频道消息的表情回应汇总。

```python
items = await client.messages.get_channel_message_reactions_batch(
    [
        "消息 ID 1",
        "消息 ID 2",
    ]
)

for item in items:
    print(item.message_id, item.emojis)
```

=== "参数"

    | 参数 | 类型 | 必填 | 说明 |
    | --- | --- | --- | --- |
    | `message_ids` | `list[str]` | 是 | 非空的 Oopz 消息 ID 列表，每个 ID 都必须是非空字符串。 |

=== "返回值"

    返回：`list[MessageEmojiItem]`。

    对应模型：`oopz_sdk.models.MessageEmojiItem`

    | 字段 | 类型 | 默认值 | API 字段 | 说明 |
    | --- | --- | --- | --- | --- |
    | `message_id` | `str` | `""` | `messageId` | Oopz 消息 ID。 |
    | `emojis` | `list[MessageEmoji]` | `[]` | `emojis` | 该消息上的表情回应列表。 |

---

## `get_private_message_reactions(message_id)`

获取单条私信消息的全部表情回应汇总。

```python
item = await client.messages.get_private_message_reactions(
    message_id="消息 ID",
)

print(item.message_id)

for emoji in item.emojis:
    print(emoji.emoji, emoji.person_count, emoji.me)
```

=== "参数"

    | 参数 | 类型 | 必填 | 说明 |
    | --- | --- | --- | --- |
    | `message_id` | `str` | 是 | Oopz 消息 ID，不能为空。 |

=== "返回值"

    返回：`MessageEmojiItem`。

    对应模型：`oopz_sdk.models.MessageEmojiItem`

    | 字段 | 类型 | 默认值 | API 字段 | 说明 |
    | --- | --- | --- | --- | --- |
    | `message_id` | `str` | `""` | `messageId` | Oopz 消息 ID。 |
    | `emojis` | `list[MessageEmoji]` | `[]` | `emojis` | 该消息上的表情回应列表。 |

    `MessageEmoji` 字段：

    | 字段 | 类型 | 默认值 | API 字段 | 说明 |
    | --- | --- | --- | --- | --- |
    | `emoji` | `str` | `""` | `emoji` | 表情内容。 |
    | `person_count` | `int` | `0` | `personCount` | 回应该表情的人数。 |
    | `me` | `bool` | `False` | `me` | 当前账号是否回应了该表情。 |
    | `created_at` | `str` | `""` | `createdAt` | 表情回应创建时间。通常是微秒时间戳字符串。 |

=== "说明"

    该方法会调用私信消息 reaction 汇总接口，并将返回项转换为 `MessageEmojiItem`。

    如果接口返回的列表数量不是 `1`，SDK 会抛出异常，因为单条消息查询预期只返回一条消息的 reaction 汇总。

---

## `get_private_message_reactions_batch(message_ids)`

批量获取私信消息的表情回应汇总。

```python
items = await client.messages.get_private_message_reactions_batch(
    [
        "消息 ID 1",
        "消息 ID 2",
    ]
)

for item in items:
    print(item.message_id, item.emojis)
```

=== "参数"

    | 参数 | 类型 | 必填 | 说明 |
    | --- | --- | --- | --- |
    | `message_ids` | `list[str]` | 是 | Oopz 消息 ID 列表。数量必须大于 `0`，且不能超过 `50`。 |

=== "返回值"

    返回：`list[MessageEmojiItem]`。

    对应模型：`oopz_sdk.models.MessageEmojiItem`

    | 字段 | 类型 | 默认值 | API 字段 | 说明 |
    | --- | --- | --- | --- | --- |
    | `message_id` | `str` | `""` | `messageId` | Oopz 消息 ID。 |
    | `emojis` | `list[MessageEmoji]` | `[]` | `emojis` | 该消息上的表情回应列表。 |

=== "注意"

    单次批量查询最多支持 `50` 条消息。

---

## `add_channel_reaction(message_id, area, channel, emoji, anchor="")`

给频道消息添加表情回应。

```python
result = await client.messages.add_channel_reaction(
    message_id="消息 ID",
    area="域 ID",
    channel="频道 ID",
    emoji="❤️",
)

print(result.ok)
```

=== "参数"

    | 参数 | 类型 | 必填 | 说明 |
    | --- | --- | --- | --- |
    | `message_id` | `str` | 是 | Oopz 消息 ID，不能为空。 |
    | `area` | `str` | 是 | 域 ID，不能为空。 |
    | `channel` | `str` | 是 | 频道 ID，不能为空。 |
    | `emoji` | `str` | 是 | 表情回应，支持真实 emoji、十进制 Unicode 或十六进制 Unicode。 |
    | `anchor` | `str` | 否 | 消息作者的 UID。网页端会传，默认为空。 |

=== "返回值"

    返回：`OperationResult`。

    对应模型：`oopz_sdk.models.OperationResult`

    | 字段 | 类型 | 默认值 | 说明 |
    | --- | --- | --- | --- |
    | `ok` | `bool` | `True` | 操作是否成功。 |
    | `message` | `str` | `""` | 操作消息或错误信息。 |

=== "说明"

    表情参数 `emoji` 支持：

    - 真实 emoji，例如 `❤️`
    - 十进制 Unicode，例如 `10084`
    - 十六进制 Unicode，例如 `0x2764`

    ```python
    await client.messages.add_channel_reaction(message_id, area=area, channel=channel, emoji="❤️")
    await client.messages.add_channel_reaction(message_id, area=area, channel=channel, emoji="10084")
    await client.messages.add_channel_reaction(message_id, area=area, channel=channel, emoji="0x2764")
    ```

    支持列表见下文 [reaction-emoji-支持列表](#reaction-emoji-支持列表)。 使用了不支持的表情会导致sdk返回ValueError异常。

---

## `add_private_reaction(message_id, channel, target, emoji, area="")`

给私信消息添加表情回应。

```python
result = await client.messages.add_private_reaction(
    message_id="消息 ID",
    channel="私信会话 ID",
    target="用户 UID",
    emoji="❤️",
)

print(result.ok)
```

=== "参数"

    | 参数 | 类型 | 必填 | 默认值 | 说明 |
    | --- | --- | --- | --- | --- |
    | `message_id` | `str` | 是 | - | Oopz 消息 ID，不能为空。 |
    | `channel` | `str` | 是 | - | 私信会话 ID，不能为空。 |
    | `target` | `str` | 是 | - | 目标用户 UID，不能为空。 |
    | `emoji` | `str` | 是 | - | 表情回应，支持真实 emoji、十进制 Unicode 或十六进制 Unicode。 |
    | `area` | `str` | 否 | `""` | 私信目标所属域 ID。一般可不传。 |

=== "返回值"

    返回：`OperationResult`。

    对应模型：`oopz_sdk.models.OperationResult`

    | 字段 | 类型 | 默认值 | 说明 |
    | --- | --- | --- | --- |
    | `ok` | `bool` | `True` | 操作是否成功。 |
    | `message` | `str` | `""` | 操作消息或错误信息。 |

=== "说明"

    表情参数 `emoji` 支持：

    - 真实 emoji，例如 `❤️`
    - 十进制 Unicode，例如 `10084`
    - 十六进制 Unicode，例如 `0x2764`

    支持列表见下文 [reaction-emoji-支持列表](#reaction-emoji-支持列表) 。使用了不支持的表情会导致sdk返回ValueError异常。

---

## `withdraw_channel_reaction(message_id, area, channel, emoji, anchor="")`

撤回本人对频道消息添加的表情反应。`anchor` 是消息作者 UID，可以省略。返回 `OperationResult`。

```python
result = await client.messages.withdraw_channel_reaction(message_id, area, channel, "👍")
print(result.ok)
```

## `withdraw_private_reaction(message_id, channel, target, emoji, area="")`

撤回本人对私信添加的表情反应。`channel` 是私信会话 ID，`target` 是对方 UID。返回 `OperationResult`。

```python
result = await client.messages.withdraw_private_reaction(message_id, session.session_id, session.uid, "👍")
print(result.ok)
```

## `send_voice_channel_interaction(area, channel, target, interaction_sticker_ids)`

向语音频道里的指定用户发送互动贴纸。`target` 是用户 UID，贴纸可传 `VoiceInteractionSticker`、贴纸 ID 字符串，或由两者组成的非空列表。返回 `OperationResult`。

```python
from oopz_sdk.models import VoiceInteractionSticker

result = await bot.messages.send_voice_channel_interaction(area, channel, uid, VoiceInteractionSticker.CAKE)
print(result.ok)
```

---

## `get_channel_reaction_persons(message_id, channel, emoji, page=1, page_size=4)`

获取频道消息中回应了指定表情的用户列表。

```python
uids = await client.messages.get_channel_reaction_persons(
    message_id="消息 ID",
    channel="频道 ID",
    emoji="❤️",
)

for uid in uids:
    print(uid)
```

=== "参数"

    | 参数 | 类型 | 必填 | 默认值 | 说明 |
    | --- | --- | --- | --- | --- |
    | `message_id` | `str` | 是 | - | Oopz 消息 ID，不能为空。 |
    | `channel` | `str` | 是 | - | 频道 ID，不能为空。 |
    | `emoji` | `str` | 是 | - | 要查询的[表情](#reaction-emoji-支持列表)，支持真实 emoji、十进制 Unicode 或十六进制 Unicode。 |
    | `page` | `int` | 否 | `1` | 页码。 |
    | `page_size` | `int` | 否 | `4` | 每页数量。 |

=== "返回值"

    返回：`list[str]`。

    列表中的每一项是回应了该表情的用户 UID。

=== "说明"

    这个方法只查询某一个指定表情的回应用户。

    如果想先获取某条消息包含哪些表情回应，可以使用 `get_channel_message_reactions()`。

---

## `get_private_reaction_persons(message_id, channel, emoji, page=1, page_size=4)`

获取私信消息中回应了指定表情的用户列表。

```python
uids = await client.messages.get_private_reaction_persons(
    message_id="消息 ID",
    channel="私信会话 ID",
    emoji="❤️",
)

for uid in uids:
    print(uid)
```

=== "参数"

    | 参数 | 类型 | 必填 | 默认值 | 说明 |
    | --- | --- | --- | --- | --- |
    | `message_id` | `str` | 是 | - | Oopz 消息 ID，不能为空。 |
    | `channel` | `str` | 是 | - | 私信会话 ID，不能为空。 |
    | `emoji` | `str` | 是 | - | 要查询的[表情](#reaction-emoji-支持列表)，支持真实 emoji、十进制 Unicode 或十六进制 Unicode。 |
    | `page` | `int` | 否 | `1` | 页码。 |
    | `page_size` | `int` | 否 | `4` | 每页数量。 |

=== "返回值"

    返回：`list[str]`。

    列表中的每一项是回应了该表情的用户 UID。

---

## Reaction Emoji 支持列表

| Emoji | Unicode   | 中文      | Emoji | Unicode  | 中文           |
|------:|-----------|:--------|------:|----------|:-------------|
|       | `1061376` | 无语      |    😰 | `128560` | 冷汗           |
|       | `1061377` | 皱眉看手机   |    😥 | `128549` | 失望但如释重负      |
|       | `1061378` | 黑人问号    |    😓 | `128531` | 汗            |
|       | `1061379` | 爱心脸     |    🤗 | `129303` | 抱抱           |
|       | `1061380` | 捂嘴哭     |    🤔 | `129300` | 想一想          |
|       | `1061381` | 捂脸哭     |    🤭 | `129325` | 不说           |
|       | `1061382` | 苦笑      |    🥱 | `129393` | 打呵欠          |
|       | `1061383` | 笑喷      |    🤫 | `129323` | 安静的脸         |
|       | `1061384` | 捂嘴笑     |    🤥 | `129317` | 说谎           |
|       | `1061386` | 叹气      |    😐 | `128528` | 冷漠           |
|       | `1061387` | 无语流汗    |    😑 | `128529` | 无语           |
|       | `1061388` | 疑问      |    😬 | `128556` | 龇牙咧嘴         |
|       | `1061389` | 暗中观察    |    🙄 | `128580` | 翻白眼          |
|       | `1061390` | 捂脸      |    😯 | `128559` | 缄默           |
|       | `1061391` | 狗头      |    😦 | `128550` | 啊            |
|    😀 | `128512`  | 嘿嘿      |    😧 | `128551` | 极度痛苦         |
|    😃 | `128515`  | 哈哈      |    😲 | `128562` | 震惊           |
|    😄 | `128516`  | 大笑      |    😴 | `128564` | 睡着了          |
|    😁 | `128513`  | 嘻嘻      |    🤤 | `129316` | 流口水          |
|    😆 | `128518`  | 斜眼笑     |    😪 | `128554` | 困            |
|    😅 | `128517`  | 苦笑      |    😵 | `128565` | 晕头转向         |
|    😂 | `128514`  | 笑哭了     |    🤐 | `129296` | 闭嘴           |
|    🤣 | `129315`  | 笑得满地打滚  |    🥴 | `129396` | 头昏眼花         |
|    😊 | `128522`  | 羞涩微笑    |    🤢 | `129314` | 恶心           |
|     ☺ | `9786`    | 微笑      |    🤮 | `129326` | 呕吐           |
|    😇 | `128519`  | 微笑天使    |    🤧 | `129319` | 打喷嚏          |
|    🙂 | `128578`  | 呵呵      |    😷 | `128567` | 感冒           |
|    🙃 | `128579`  | 倒脸      |    🤒 | `129298` | 发烧           |
|    😉 | `128521`  | 眨眼      |    🤕 | `129301` | 受伤           |
|    😌 | `128524`  | 松了口气    |    🤑 | `129297` | 发财           |
|    🥲 | `129394`  | 含泪的笑脸   |    🤠 | `129312` | 牛仔帽脸         |
|    😍 | `128525`  | 花痴      |    🥸 | `129400` | 伪装的脸         |
|    🥰 | `129392`  | 喜笑颜开    |    😈 | `128520` | 恶魔微笑         |
|    😘 | `128536`  | 飞吻      |    👿 | `128127` | 生气的恶魔        |
|    😗 | `128535`  | 亲亲      |    👹 | `128121` | 食人魔          |
|    😙 | `128537`  | 微笑亲亲    |    👺 | `128122` | 小妖精          |
|    😚 | `128538`  | 羞涩亲亲    |    🤡 | `129313` | 小丑脸          |
|    😋 | `128523`  | 好吃      |    🫣 | `129763` | 偷看表情         |
|    😛 | `128539`  | 吐舌      |    🫢 | `129762` | 睁着眼睛、手捂住嘴的表情 |
|    😝 | `128541`  | 眯眼吐舌    |    🫡 | `129761` | 敬礼表情         |
|    😜 | `128540`  | 单眼吐舌    |    🫥 | `129765` | 虚线表情         |
|    🤪 | `129322`  | 滑稽      |    🥹 | `129401` | 强忍泪水表情       |
|    🤨 | `129320`  | 挑眉      |    🫤 | `129764` | 歪嘴表情         |
|    🧐 | `129488`  | 带单片眼镜的脸 |    🫠 | `129760` | 融化表情         |
|    🤓 | `129299`  | 书呆子脸    |    💩 | `128169` | 大便           |
|    😎 | `128526`  | 墨镜笑脸    |    💤 | `128164` | 睡着           |
|    🤩 | `129321`  | 好崇拜哦    |    💣 | `128163` | 炸弹           |
|    🥳 | `129395`  | 聚会笑脸    |    💢 | `128162` | 怒            |
|    😏 | `128527`  | 得意      |    💋 | `128139` | 唇印           |
|    😒 | `128530`  | 不高兴     |    🌹 | `127801` | 玫瑰           |
|    😞 | `128542`  | 失望      |    🥀 | `129344` | 枯萎的花         |
|    😔 | `128532`  | 沉思      |     ❤ | `10084`  | 红心           |
|    😟 | `128543`  | 担心      |    💔 | `128148` | 心碎           |
|    😕 | `128533`  | 困扰      |    👌 | `128076` | Ok           |
|    🙁 | `128577`  | 微微不满    |    🖐 | `128400` | 手掌           |
|     ☹ | `9785`    | 不满      |    🤌 | `129292` | 捏手指          |
|    😣 | `128547`  | 痛苦      |    🤏 | `129295` | 捏合的手势        |
|    😖 | `128534`  | 困惑      |     ✌ | `9996`   | 胜利手势         |
|    😫 | `128555`  | 累       |    🤞 | `129310` | 交叉的手指        |
|    😩 | `128553`  | 累死了     |    🫰 | `129776` | 食指和拇指交叉的手    |
|    🥺 | `129402`  | 恳求的脸    |    🤙 | `129305` | 给我打电话        |
|    😢 | `128546`  | 哭       |    👉 | `128073` | 反手食指向右指      |
|    😭 | `128557`  | 放声大哭    |    👈 | `128072` | 反手食指向左指      |
|    😤 | `128548`  | 傲慢      |    🫶 | `129782` | 心形手          |
|    😮 | `128558`  | 呼气      |    👆 | `128070` | 反手食指向上指      |
|    😠 | `128544`  | 生气      |    👇 | `128071` | 反手食指向下指      |
|    😡 | `128545`  | 怒火中烧    |    🫵 | `129781` | 食指指向观众       |
|    🤬 | `129324`  | 嘴上有符号的脸 |    👍 | `128077` | 拇指向上         |
|    🤯 | `129327`  | 爆炸头     |    👎 | `128078` | 拇指向下         |
|    😳 | `128563`  | 脸红      |     ✊ | `9994`   | 举起拳头         |
|    😶 | `128566`  | 迷茫      |    👏 | `128079` | 鼓掌           |
|    🥵 | `129397`  | 脸发烧     |    🤝 | `129309` | 握手           |
|    🥶 | `129398`  | 冷脸      |    🙏 | `128591` | 双手合十         |
|    😱 | `128561`  | 吓死了     |    💪 | `128170` | 肌肉           |
|    😨 | `128552`  | 害怕      |       |          |              |
