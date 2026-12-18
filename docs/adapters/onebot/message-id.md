# 消息与 ID 映射

Oopz 和 OneBot 的 ID 模型不同，不能简单把所有 ID 原样透传。

## 为什么需要映射

Oopz 的频道消息通常需要这些上下文：

```text
area + channel + message_id
```

私聊消息可能需要：

```text
target/channel + message_id
```

但 OneBot 撤回、回复、查询消息时通常只传：

```text
message_id
```

适配器通过消息映射表，从 OneBot 的 `message_id` 找回原消息 ID 和对应的频道或私信会话。

## v11：数字 ID 映射

v11 使用 `IdStore` 维护数字 ID。

```text
Oopz string source -> OneBot int32-like number
```

v11 适配器默认将账号、用户、频道和消息映射保存在 `.oopz_sdk/onebot_v11.sqlite3`。单独构造 `IdStore()` 时，默认文件为 `.oopz_sdk/onebot_v11_id_map.sqlite3`。需要复用适配器的数字 ID 时，请使用 `adapter.ids` 或指定相同的 `db_path`。

### 生成逻辑

如果传入的是数字，直接使用：

```python
ids.createId(123456).number  # 123456
```

对于字符串标识，适配器按以下顺序分配数字 ID。

1. 先查 SQLite 是否已有映射；
2. 如果已有，返回旧数字；
3. 如果没有，随机生成一个 int32 内的数字并保存。

### 常见 source

| source 类型 | 构造函数                                                     | 用途                  |
|-----------|----------------------------------------------------------|---------------------|
| self      | `make_self_source(account)`                              | 当前机器人的数字登录号。自定义标识优先，默认使用 Oopz UID。 |
| user      | `make_user_source(uid)`                                  | 其他成员的 v11 `user_id`。当前账号使用 `self_id`。 |
| group     | `make_group_source(area=area, channel=channel)` | v11 `group_id`。 |
| message   | `make_message_source(area=area, channel=channel, target=target, message_id=message_id)` | v11 `message_id`。 |

在适配器中，`adapter.ids.login_id` 是当前数字登录号。用 `adapter.ids.user_id(uid)` 转换成员 UID，传入本人 UID 会得到登录号，传入空字符串会得到 `0`。空 UID 不会分配用户号。

频道消息的提及在库中使用固定成员号，查询时将当前账号的成员号转成登录号。这样修改 `self_id` 不会改变原消息的作者和提及对象。

单独构造 `IdStore` 时，用 `person_uid` 指定本人 UID。如果适配器配置了自定义标识，还需传入相同的 `self_id`。例如，`IdStore(db_path, person_uid=uid, self_id="music")` 会将 `uid` 映射到 `self:music` 的数字登录号。

直接调用 `to_v11_event()` 时，`self_id` 传入映射前的账号标识，例如 `adapter.self_oopz_id`。传入的整数也按字符串标识映射。只覆盖单次事件的账号标识时，本人提及和私信消息 ID 会随之变化，适配器原来的登录号保持不变。

## Oopz 与 OneBot 模型差异

### v11 group 与 Oopz channel

OneBot v11 是单层 `group_id`，Oopz 是 `area/channel` 双层结构。当前实现把 Oopz 频道消息映射为 v11 group 消息，并且生成映射进行存储：

```text
Oopz area + channel -> OneBot v11 group_id
```

每个 `group_id` 都对应一个域内的具体频道。

### v12 guild/channel 与 Oopz area/channel

OneBot v12 的模型更接近 Oopz：

```text
Oopz area    -> guild_id
Oopz channel -> channel_id
```


### 发送群消息时的上下文

如果某个 `group_id` 是 adapter 从事件中生成的，那么它可以反查到 Oopz `area/channel`。

如果外部客户端自己传了一个全新的 `group_id`，adapter 不知道它对应哪个 Oopz 频道，此时需要额外传：

```json
{
  "group_id": 12345678,
  "oopz_area_id": "OOPZ_AREA_ID",
  "oopz_channel_id": "OOPZ_CHANNEL_ID"
}
```

## v12：字符串 message_id 映射

v12 使用 `MessageStore` 保存消息映射。

内部 `message_id` 形态：

```text
oopz:<sha1 digest 前 24 位>
```

生成 source 包含：

```text
detail_type | oopz_message_id | area | channel | target | user_id
```

这样做可以避免不同频道或私聊中出现相同 Oopz messageId 时发生冲突。

默认数据库：

```text
.oopz_sdk/onebot_v12_message_map.sqlite3
```

## 映射生命周期

适配器收到 Oopz 消息事件或通过 OneBot 成功发送消息时，会把消息上下文写入 `MessageStore`。

本人的消息回显和发送结果可能以任意顺序到达。v11 和 v12 都会保留收到的事件内容，稍后到达的发送结果仍能补上私信收件人。收到编辑事件后，映射中的消息内容会随之更新。

私信的 `target` 在生成 ID 时使用 OneBot 机器人标识，消息记录另存实际收件人的 Oopz UID。v12 还使用原作者 UID。编辑或撤回通知缺少作者时，v12 从同一会话的消息记录中补上。这样，自己发送私信后可以用同一个 OneBot `message_id` 关联回显和撤回通知。

收到撤回通知时，v11 用 `IdStore` 查找或分配数字 ID，v12 根据通知中的消息上下文计算字符串 ID。两者都不会为撤回通知新增 `MessageStore` 记录。仅收到撤回通知时，可以取得 `message_id`，但无法据此还原原消息内容。

两版都会把秒、毫秒或微秒时间戳转换成 Unix 秒。v11 使用整数秒，v12 保留小数部分。

两个版本都可调用 `cleanup_message_mapping` 清理各自的旧消息映射。`older_than_seconds` 为非负整数，默认保留最近 7 天的记录。

两版的 `db_path` 指向同一个 SQLite 文件时，v11 只读取和清理数字 ID 的消息，v12 只读取和清理以 `oopz:` 开头的消息。私信编辑或撤回缺少作者时，v12 也只查本版记录。

直接使用 `MessageStore(path)` 可以保存自定义消息 ID。此时查询和清理作用于整张消息表。两版共用文件时，使用对应的 `adapter.store`，或在构造 `MessageStore` 时指定 `version=11` 或 `version=12`。指定版本后，`save()` 写入其他格式的 ID 会抛出 `ValueError`，已有记录保持不变。

!!! warning "清理全部消息映射"
    数字 `0` 和字符串 `"0"` 都会清理当前协议的所有消息记录。清理后，查询、引用或撤回旧消息可能缺少必要的上下文。此操作不会撤回平台消息，也不会删除 v11 的数字 ID 映射。

按默认期限清理的请求如下。

```json
{
  "action": "cleanup_message_mapping",
  "params": {
    "older_than_seconds": 604800
  }
}
```

## 不要混用 v11 / v12 ID

v11 和 v12 可以同时启用，但它们不是同一套协议 ID。

| 来源                      | 可用于                                      |
|-------------------------|------------------------------------------|
| v11 事件的数字 `message_id`  | v11 `delete_msg`、`get_msg`、`reply` 段的 `id`。 |
| v12 事件的字符串 `message_id` | v12 `delete_message`、v12 `reply`。        |
| Oopz 原始 `messageId`     | Oopz SDK 原生 API。通过 OneBot 撤回频道消息时可补充域和频道 ID，引用时使用对应协议的消息 ID。 |
