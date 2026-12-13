# Voice Service

入口：`bot.voice`。语音服务依赖 `bot.channels` 进入语音频道，再加入 Agora 房间推流。

```python
await bot.voice.join(area="域 ID", channel="语音频道 ID")
await bot.voice.play_file("demo.mp3")
```

`play_file()` 开始播放后就会返回，不会自动离开频道；需要离开时调用 `await bot.voice.leave()`。

## 后端

用 `OopzConfig.voice_backend` 选择，两种后端的方法相同。

| 后端 | 说明 |
| --- | --- |
| `native`（默认） | 用 aiortc 直接接入 Agora，依赖随 SDK 安装，不需要浏览器。断线后自动重连，并从当前位置继续播放。 |
| `browser` | 用 Playwright 打开网页，驱动 Agora 官方 Web SDK。需要[额外安装](../guide/installation.md#可选浏览器功能)。 |

`native` 的限制：

- 音频只能通过 UDP 发送。`config.proxy` 只作用于信令连接和音频下载；网络不允许出站 UDP 时，`join()` 会报错并提示 UDP 可能被拦截，此时请改用 `browser`。
- 只负责播放，不接收频道里其他人的声音。
- `play_url()` 会先下载完整的音频再播放，不支持没有结尾的直播流。

`play_*` 返回字典：成功时为 `{"ok": True, "duration": 秒数, "agoraUid": ...}`，音频无法解码、尚未加入频道或被新的播放取代时为 `{"ok": False, "error": 原因}`。

## 方法列表

| 方法 | 说明 |
| --- | --- |
| `start()` | 提前启动语音后端，可省略，`join()` 会自动启动。 |
| `join(area, channel, from_area="", from_channel="", rtc_uid=None)` | 进入 Oopz 语音频道并加入 Agora 房间。 |
| `leave()` | 离开 Agora 和 Oopz 语音频道。 |
| `play_url(url)` | 播放网络音频 URL。 |
| `play_file(file_path, mime_type=None)` | 播放本地音频文件。 |
| `play_bytes(data, mime_type="audio/mpeg")` | 播放内存中的音频 bytes。 |
| `stop()` | 停止当前播放。 |
| `pause()` | 暂停。 |
| `resume()` | 恢复。 |
| `seek(seconds)` | 跳转播放位置。 |
| `set_volume(volume)` | 设置当前播放的音量，范围 0 到 100；下一次播放恢复为 100。 |
| `get_state()` | 获取播放状态。 |
| `get_current_time()` | 获取当前播放时间。 |
| `close()` | 关闭语音后端。 |

待完善

[//]: # (## 加入并播放本地文件)

[//]: # ()
[//]: # (```python)

[//]: # (await bot.voice.start&#40;&#41;)

[//]: # (await bot.voice.join&#40;area="域 ID", channel="语音频道 ID"&#41;)

[//]: # (await bot.voice.play_file&#40;"./demo.mp3"&#41;)

[//]: # (```)

[//]: # ()
[//]: # (播放完成后如果希望机器人离开频道：)

[//]: # ()
[//]: # (```python)

[//]: # (await bot.voice.leave&#40;&#41;)

[//]: # (```)

[//]: # ()
[//]: # (`play_file&#40;&#41;` 只负责播放音频，不会自动离开语音频道。是否保持在频道内由业务决定。)

[//]: # ()
[//]: # (## RTC UID)

[//]: # ()
[//]: # (`join&#40;..., rtc_uid=...&#41;` 的 `rtc_uid` 必须是整数或可转换为整数的字符串。SDK 会在进入服务端频道前校验，避免服务端已记录进入语音频道后浏览器侧才失败，造成残留状态。)

[//]: # ()
[//]: # (## 失败清理)

[//]: # ()
[//]: # (`join&#40;&#41;` 在以下情况会尝试回滚：)

[//]: # ()
[//]: # (- `enter_channel&#40;&#41;` 返回缺失 `rtc_token` 或 `rtc_channel_name`。)

[//]: # (- 浏览器后端加入 Agora 失败。)

[//]: # (- 身份绑定桥接首次发送失败。)

[//]: # ()
[//]: # (回滚包括：)

[//]: # ()
[//]: # (1. `backend.leave&#40;&#41;`)

[//]: # (2. `channels.leave_voice_channel&#40;&#41;`)

[//]: # ()
[//]: # (## 属性)

[//]: # ()
[//]: # (| 属性 | 说明 |)

[//]: # (| --- | --- |)

[//]: # (| `agora_uid` | 浏览器后端生成或使用的 Agora UID。 |)

[//]: # (| `current_sign` | 当前语音频道的 `ChannelSign`，未加入时为 `None`。 |)
