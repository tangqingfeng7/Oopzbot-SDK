# OneBot 适配概览

Oopz SDK 内置 OneBot 适配层，用于把 Oopz 的事件、消息和 API 调用转换为 OneBot v11 或 OneBot v12 生态可以理解的格式。

| 版本 | 默认地址 | 频道标识 | 示例 |
| --- | --- | --- | --- |
| [OneBot v11](v11.md) | `127.0.0.1:6700` | 用 `get_group_list` 返回的数字 `group_id` | [用 NoneBot 查询本人群名片](v11.md#用-nonebot-查询当前账号的群名片) · [通过 HTTP 发图](v11.md#cq-码和消息段支持) |
| [OneBot v12](v12.md) | `127.0.0.1:6727/onebot/v12` | `guild_id` 对应域，`channel_id` 对应频道 | [用 NoneBot 接收撤回通知](v12.md#用-nonebot-接收撤回通知) |

在同一个 Bot 上可以同时启用两个版本。它们共用 Oopz 连接和图片缓存，各自保存[消息和 ID 映射](message-id.md)。发送、回复和撤回消息时使用对应版本返回的 ID。
