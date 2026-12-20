# 常见任务

在仓库根目录运行 `python -m pip install -e .`。直接连接 Oopz 的示例需要设置[登录环境变量](../guide/configuration.md#账号密码登录)。

| 任务 | 文档 |
| --- | --- |
| 收到 `ping` 回复 `pong` | [回复机器人](reply-ping.md) |
| 账号密码登录提取凭据 | [账号密码登录提取凭据](password-login.md) |
| 发送图片 | [发送图片](send-image.md) |
| 查询历史、置顶和未读数 | [消息查询示例](../guide/messaging.md#查询消息) |
| 连续播放多首音频 | [原生语音播放队列](../reference/voice-service.md#播放结束事件) |
| 监听娱乐派对语音厅 | [监听语音厅进退事件](talk-room.md) |
| 通过 OneBot 发图或接收撤回通知 | [v11 发图](../adapters/onebot/v11.md#cq-码和消息段支持) · [v12 撤回通知](../adapters/onebot/v12.md#用-nonebot-接收撤回通知) |
| 撤回消息 | [撤回消息](recall-message.md) |
| 查询已加入域和频道 ID | [列出 area 和 channel](list-areas-and-channels.md) |
| 发送私信 | [发送私信](private-message.md) |
| 展示游戏或听歌动态 | [设置和读取当前动态](playing-state.md) |

## 运行示例

| 命令 | 运行效果 |
| --- | --- |
| `python examples/reply_bot.py` | 收到频道消息 `ping` 后，引用原消息回复 `pong`。 |
| `python examples/send_message.py` | 收到频道消息 `ping` 后，向同一频道发送一条新消息。 |
| `python examples/upload_private_image.py` | 读取当前目录的 `demo.png`，向 `OOPZ_TARGET_UID` 指定的用户发送图片私信。 |
| `python examples/message_queries.py` | 用 `OOPZ_AREA_ID` 和 `OOPZ_CHANNEL_ID` 查询历史、置顶、私信会话和未读数。 |
| `python examples/voice_join_and_play.py song1.mp3 song2.mp3` | 用 `OOPZ_AREA_ID` 和 `OOPZ_VOICE_CHANNEL_ID` 加入语音频道，顺序播放后退房。 |
| `python examples/voice_join_and_play.py --on-command song.mp3` | 另设 `OOPZ_CHANNEL_ID`，在该频道收到「加入语音」后[开始播放](../reference/voice-service.md#从消息命令入房)。 |
| `python examples/onebot_send_image.py 12345678 "cover art.png"` | 连接已启动的 v11 服务发送图片。群号用 `get_group_list` 返回的 `group_id`。 |
| `python examples/onebot_v12_recall.py` | 由 [NoneBot 接收 v12 反向连接](../adapters/onebot/v12.md#用-nonebot-接收撤回通知)，打印提及机器人的消息和撤回通知。 |
