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

v11 适配器默认使用 `.oopz_sdk/onebot_v11.sqlite3`。用 `adapter.ids` 可复用已有映射。单独创建 `IdStore()` 时，默认文件为 `.oopz_sdk/onebot_v11_id_map.sqlite3`。要与适配器共用映射，传入相同的 `db_path`、`person_uid` 和 `self_id`。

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

`adapter.ids.login_id` 是当前登录号。`adapter.ids.user_id(uid)` 把成员 UID 转成数字，本人 UID 对应登录号。修改 `self_id` 后，旧频道消息中对本人的提及仍能识别。

直接调用 `to_v11_event()` 时，`self_id` 填映射前的账号标识，如 `adapter.self_oopz_id`。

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

适配器收到消息或发送成功后，将会话和消息内容保存到 `MessageStore`。收到编辑事件后更新原记录。

发送私信后，可用同一个 OneBot `message_id` 关联发送结果、消息回显和撤回通知。只有撤回通知时，无法还原原文。

事件时间统一为 Unix 秒，v11 取整数，v12 保留小数。

### 清理消息记录

`cleanup_message_mapping` 只清理当前协议的消息记录。`older_than_seconds` 为非负整数，单位为秒，默认保留最近 7 天。

```json
{
  "action": "cleanup_message_mapping",
  "params": {"older_than_seconds": 604800}
}
```

**传 `0` 或 `"0"` 会清空当前协议的消息记录**，旧消息可能无法查询、引用或撤回。清理不会撤回平台消息，也不会删除 v11 数字 ID 映射。

两版共用数据库时，使用 `adapter.store` 或指定 `MessageStore(path, version=11)`、`MessageStore(path, version=12)`。直接使用 `MessageStore(path)` 会查询和清理整张消息表。

## 不要混用 v11 / v12 ID

v11 和 v12 可以同时启用，但它们不是同一套协议 ID。

| 来源                      | 可用于                                      |
|-------------------------|------------------------------------------|
| v11 事件的数字 `message_id`  | v11 `delete_msg`、`get_msg`、`reply` 段的 `id`。 |
| v12 事件的字符串 `message_id` | v12 `delete_message`、v12 `reply`。        |
| Oopz 原始 `messageId`     | Oopz SDK 原生 API。通过 OneBot 撤回频道消息时可补充域和频道 ID，引用时使用对应协议的消息 ID。 |
