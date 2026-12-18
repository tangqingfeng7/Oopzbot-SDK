# OneBot 适配概览

接入 NoneBot 等框架时，先按插件使用的协议选择版本。

| 版本 | 默认地址 | 频道标识 | 示例 |
| --- | --- | --- | --- |
| [OneBot v11](v11.md) | `127.0.0.1:6700` | 用 `get_group_list` 返回的数字 `group_id` | [用 NoneBot 查询本人群名片](v11.md#用-nonebot-查询当前账号的群名片) · [通过 HTTP 发图](v11.md#cq-码和消息段支持) |
| [OneBot v12](v12.md) | `127.0.0.1:6727/onebot/v12` | `guild_id` 对应域，`channel_id` 对应频道 | [用 NoneBot 接收撤回通知](v12.md#用-nonebot-接收撤回通知) |

在同一个 Bot 上可以同时启用两个版本。它们共用 Oopz 连接和图片缓存，各自保存[消息和 ID 映射](message-id.md)。发送、回复和撤回消息时使用对应版本返回的 ID。

## 发送和转发图片

v11 的图片段使用 `file`，v12 使用 `file_id`。两者都接受本地路径、图片 URL、以 `base64://` 开头的 Base64 数据或 Oopz 图片键。文件字段为空或只有空白时，SDK 读取 `url`。

| 场景 | 用法 |
| --- | --- |
| 本地图片 | 路径要能被 SDK 进程读取。相对路径从它的工作目录算起。用 `Path(path).resolve().as_uri()` 可处理空格。路径和 `url` 同时提供时优先读文件。 |
| 网络图片 | 使用完整的 HTTP 或 HTTPS 地址。 |
| 转发图片 | 直接复用事件中的图片段。同一客户端命中[图片缓存](../../reference/media-service.md#复用图片)时只需图片键。跨进程或缓存过期后，还要保留有效的签名 `url`。 |
| 动图 | SDK 按文件内容识别 GIF。转发时保留 `animated`、`display_name` 和 `preview_file_key`。 |

HTTP 请求体和正反向 WebSocket 单条动作的上限均为 **16 MiB**，包括 Base64 编码后的数据和其他参数。大图建议用路径或 URL。

手动填写图片信息时，`width`、`height`、`file_size` 用非负整数，`animated` 用布尔值，`display_name`、`preview_file_key`、`hash` 用字符串。缺少尺寸时 SDK 会下载图片读取宽高。

## 停机期间调用动作

调用 `bot.stop()` 后，适配器只接受 `get_status` 查询，其他动作返回 `bot is stopping`。服务开始关闭后，新的 HTTP 动作请求返回 503。需要先处理完剩余命令时，见[停止和重启](../../guide/bot-lifecycle.md#停止和重启)。
