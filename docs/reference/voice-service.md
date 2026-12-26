# Voice Service

在已启动的 Bot 中，用 `bot.voice` 进入语音频道并播放音频。

```python
await bot.voice.join(area="域 ID", channel="语音频道 ID")
result = await bot.voice.play_file("demo.mp3")
if not result["ok"]:
    print(result["error"])
```

**播放开始后方法就会返回。** 要播完再退房，请等[播放结束事件](#播放结束事件)。紧接着调用 `leave()` 会打断播放。

## 方法列表

| 操作 | 方法 |
| --- | --- |
| 入房 | `join(*, area, channel, from_area="", from_channel="", rtc_uid=None)` 返回 `ChannelSign`。它会自动启动后端，也可以提前调用 `start()`。 |
| 播放 | `play_file(file_path, *, mime_type=None)`、`play_url(url)`、`play_bytes(data, *, mime_type="audio/mpeg")` |
| 控制 | `pause()` 暂停，`resume()` 继续，`seek(seconds)` 跳转到指定秒数。 |
| 音量 | `set_volume(volume)` 设置当前音轨的音量，范围为 0 到 100。下一首恢复为 100。 |
| 状态 | `get_state()` 常见返回值为 `playing`（播放）、`paused`（暂停）、`joined`（已入房，未播放）和 `idle`（未连接）。`get_current_time()` 返回当前进度，单位为秒。 |
| 停播 | `stop()` 停止播放和下载，留在当前频道。 |
| 退房 | `leave()` 退出频道，`close()` 还会关闭语音后端。 |

播放成功时，`result["ok"]` 为 `True`，`duration` 为音频时长（秒）。失败时查看 `result["error"]`。本地文件不存在会直接抛出 `FileNotFoundError`。

## 播放结束事件

原生后端自然播完一首歌时触发 `voice.play_end`。播放队列可以据此切到下一首。手动停播、切歌或退房不会触发这个事件。

```python
@bot.on_voice_play_end
async def on_finished(ctx, event):
    print(f"{event.channel} 播放结束，时长 {event.duration:.1f} 秒")

@bot.on_voice_disconnected
async def on_disconnected(ctx, event):
    print(f"{event.channel} 语音连接中断")
```

收到 `voice.disconnected` 时退出队列。主动停播时先取消正在等事件的队列任务，再调用 `await bot.voice.stop()`。切歌或停播中断下载时，原播放请求会返回 `{"ok": False, "error": "superseded"}`。

### 从消息命令入房

设置[登录环境变量](../guide/configuration.md#账号密码登录)、`OOPZ_AREA_ID` 和 `OOPZ_VOICE_CHANNEL_ID` 后，在仓库根目录运行播放队列示例。音频可以是本地文件或 URL。

```bash
python examples/voice_join_and_play.py song1.mp3 song2.mp3
```

要用聊天指令启动，再设置文字频道 `OOPZ_CHANNEL_ID`，运行下方命令后在该频道发送「加入语音」。示例也接受登录账号自己发出的指令。

```bash
python examples/voice_join_and_play.py --on-command song1.mp3 song2.mp3
```

示例用消息回调唤醒独立的播放任务，播完自动退房。网关按顺序分发消息，在回调中等待整个播放队列会阻塞后续事件。

## 语音连接中断

原生后端会尝试重连并继续播放。重连失败或连接被其他设备接管时，会触发 `voice.disconnected`。要让两个后端都能检测到本账号被移出或移到其他频道，请[订阅域事件](../guide/configuration.md#接受来自域的事件推送)。

## 并发入房

同时调用多次 `join()` 时，只有最后一次请求会继续。新的入房、退房或关闭操作中断了旧请求时，旧请求抛出 `OopzConnectionError`。调用方自己取消任务时收到 `asyncio.CancelledError`。

## 退出语音频道

结束程序时调用 `await bot.stop()`，SDK 会自动退房。退房请求一旦发出，重新入房和停机都会等它完成。用 `asyncio.wait_for()` 给退房设置超时时，实际等待可能更长。

平台拒绝退房时会抛出 `OopzApiError`。`bot.voice.current_sign` 只反映本地连接状态，不能用它确认平台退房成功。

## 后端

默认的 `native` 使用 aiortc 推流，只播放音频。音频需要出站 UDP，代理只用于信令和下载。`play_url()` 会先下载整个文件，不能播放持续直播流。

需要浏览器后端时，[安装 Playwright](../guide/installation.md#可选浏览器功能) 并设置 `voice_backend="browser"`。浏览器后端不发送 `voice.play_end`，请用 `get_state()` 查询播放状态。
