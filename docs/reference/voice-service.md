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
| `join(*, area, channel, from_area="", from_channel="", rtc_uid=None)` | 进入 Oopz 语音频道并加入 Agora 房间。 |
| `leave()` | 离开 Agora 和 Oopz 语音频道。 |
| `play_url(url)` | 播放网络音频 URL。 |
| `play_file(file_path, *, mime_type=None)` | 播放本地音频文件。 |
| `play_bytes(data, *, mime_type="audio/mpeg")` | 播放内存中的音频 bytes。 |
| `stop()` | 停止当前播放。 |
| `pause()` | 暂停。 |
| `resume()` | 恢复。 |
| `seek(seconds)` | 跳转播放位置。 |
| `set_volume(volume)` | 设置当前播放的音量，范围 0 到 100；下一次播放恢复为 100。 |
| `get_state()` | 获取播放状态。 |
| `get_current_time()` | 获取当前播放时间。 |
| `close()` | 已入房时先退出语音频道，再关闭后端。 |

## 并发入房

同一个 `bot.voice` 只保留最后一次入房请求。前一次 `join()` 还在连接或等待旧频道退出时，再次调用 `join()` 会中断前一次请求。被中断的调用抛出 `OopzConnectionError`。调用方主动取消自己的任务时，收到的是 `asyncio.CancelledError`。

例如，第一次正在连接，第二次开始退房，第三次在退房期间发起。只有第三次会继续入房。如果第三次已进入 Oopz 频道但连接 Agora 失败，SDK 会退出该频道，第二次请求也不会恢复。

### 从消息命令入房

网关按顺序分发事件。在 `on_message` 或 `on_ready` 里直接等待 `join()`，后续入房通知要等回调返回才能处理。如果这时接口超时，平台可能已经完成入房，SDK 却还没收到确认。建议让回调唤醒独立播放任务，入房、超时和退出都由该任务处理。

`examples/voice_join_and_play.py` 使用 `asyncio.Event` 通知播放队列。运行前设置登录环境变量、域 ID `OOPZ_AREA_ID`、文字频道 ID `OOPZ_CHANNEL_ID` 和语音频道 ID `OOPZ_VOICE_CHANNEL_ID`。

```bash
python examples/voice_join_and_play.py --on-command song1.mp3 song2.mp3
```

在指定文字频道发送「加入语音」，示例会播放一次队列，播完后退房并退出。命令模式也接受登录账号自己发出的指令。省略 `--on-command` 则在网关就绪后直接入房。

## 播放结束事件

原生后端每自然播完一首音频，触发一次 `voice.play_end`。在开始播放前注册 `@bot.on_voice_play_end`，回调收到 `ctx` 和 `VoicePlayEndEvent`。事件的 `area`、`channel` 标识所在的域和语音频道，`duration` 为音频总时长，单位为秒。

```python
import asyncio
from contextlib import suppress

from oopz_sdk.models import VoiceDisconnectedEvent, VoicePlayEndEvent

events: asyncio.Queue[VoicePlayEndEvent | VoiceDisconnectedEvent] = asyncio.Queue()

@bot.on_ready
async def on_ready(ctx):
    await bot.ws.send_subscribe_area_events([area])

@bot.on_voice_play_end
@bot.on_voice_disconnected
async def on_voice_event(ctx, event):
    events.put_nowait(event)

async def play_queue(sources):
    sign = await asyncio.wait_for(bot.voice.join(area=area, channel=channel), timeout=30)
    try:
        for source in sources:
            if source.startswith(("http://", "https://")):
                result = await bot.voice.play_url(source)
            else:
                result = await bot.voice.play_file(source)
            if not result["ok"]:
                if result["error"] in ("superseded", "not joined"):
                    return
                raise RuntimeError(result["error"])
            event = await events.get()
            if isinstance(event, VoiceDisconnectedEvent):
                print("语音连接已断开，停止播放队列")
                return
            print(f"{event.channel} 播放结束，时长 {event.duration:.1f} 秒")
    finally:
        if bot.voice.current_sign is sign:
            await bot.voice.leave()

async def stop_queue(player):
    player.cancel()
    with suppress(asyncio.CancelledError):
        await player
```

在 Bot 就绪后用 `player = asyncio.create_task(play_queue(sources))` 启动队列。换队列前先调用 `await stop_queue(player)`，等原队列结束再启动下一条。直接调用 `voice.stop()` 或 `voice.leave()` 不会唤醒正在等待的 `events.get()`。队列退出时只会关闭自己建立的连接。

暂停、恢复和跳转保留当前音频的结束通知。手动停止、切歌或退房会取消该音频的通知。切歌过程中调用 `stop()`，尚未完成的播放请求返回 `{"ok": False, "error": "superseded"}`，队列不会自动播放下一首。浏览器后端不发送此事件。

原生后端下载下一首时，上一首仍可自然播完并触发通知。两种后端的 `play_url()` 在停播、切歌或离房中止下载时返回 `{"ok": False, "error": "superseded"}`。直接取消调用任务时，`play_url()` 会抛出 `asyncio.CancelledError`。浏览器后端也会中止这次播放，下载完成后不会自动出声。

原生后端发布音轨后还要广播语音状态。切歌时取消等待，若下一首还在解码，原音轨继续播放。若下一首已经发布，新音轨继续播放。自然结束时，`voice.play_end` 报告实际播放的音轨时长。即使音轨已经播完、状态广播仍在等待，此时取消播放请求也能收到一次播完通知。若要立即停播，调用 `await bot.voice.stop()`。

也可以在 `@bot.on_voice_play_end` 回调里直接调用 `await bot.voice.play_url(url)`。退房、换房或连接终止时，SDK 会取消原频道仍在等待下一首的回调。下载期间连接终止也会触发 `voice.disconnected`。

播完回调可直接调用 `join()` 换房，也可先 `leave()` 再 `join()`。两种写法都可以用 `asyncio.wait_for()` 设置超时。换房成功后，从外部离开新房间会取消仍在执行的回调。若平台拒绝换房且原房间仍在线，离开原房间时会取消该回调。

浏览器后端读取本地文件或准备音轨期间，停播、换房或播放另一首会让旧请求返回 `{"ok": False, "error": "superseded"}`。网络歌曲还在加载时切到本地文件，即使连续切换文件再取消读取，旧网络歌曲也不会开始播放。若切歌前已有正常播放的音轨，只取消下一首的文件读取会保留当前音轨。

本地文件不存在时，`play_file()` 会抛出 `FileNotFoundError`，不影响正在下载或播放的音频。原生后端解码新音频失败时，上一首继续播放。如果上一首在切歌前或解码期间自然播完，即使状态广播延迟返回，也会收到它的结束通知。若切歌已主动移除旧音轨，发布新音轨失败或切歌任务被取消都不会触发旧音轨的播放结束事件。

## 语音连接中断

原生后端会尝试恢复临时断开的连接，恢复后继续播放。Agora 通知旧连接被接管或重连最终失败时，SDK 停止身份心跳，清空本地房间信息，触发一次 `@bot.on_voice_disconnected`。回调收到 `ctx` 和 `VoiceDisconnectedEvent`，可通过 `event.area` 和 `event.channel` 找到对应的队列。

订阅所在域后，两种后端都会处理本账号被移出当前频道的 `voice.leave` 和被移到其他频道的 `voice.enter`，停止原频道的播放和身份心跳，并触发一次 `voice.disconnected`。

主动换房或重进同一频道时，旧连接在入房请求期间断开，SDK 会等待请求结果。入房成功后继续使用新连接。若平台已确认换房，但获取签名、建立语音连接或绑定身份失败，SDK 会退出新频道，并向原频道的播放队列报告一次断线。旧回调尚在清理时重新入房成功，也不会再收到旧连接的断线通知。

换房失败后，如果断线回调抛出 `OopzAuthError`，Bot 会通知 `on_error` 并停机。后台任务中的 `join()` 仍向调用方报告换房失败的原因，`bot.run()` 抛出鉴权异常。

示例在每次 `ready` 时订阅当前域，已启用 `auto_subscribe_joined_areas` 时可省略这一步。两首歌之间断线时，下一次播放可能先返回 `not joined`，队列会直接退出。

SDK 先停止原频道的推流并通知播放队列，再把域事件转发给 OneBot。若 Oopz 已确认入房，但在 `join()` 完成前又将账号移出目标频道，`join()` 会抛出 `OopzConnectionError`。即使账号被移回原频道，SDK 也不会使用迟到的签名重新连接目标频道。

中断的音频没有 `voice.play_end` 通知。上面的示例将两种事件送入同一队列，自然播完时播放下一首，连接中断时退出循环。异常离房后 SDK 不再按 UID 发起退房请求，避免把接管语音的设备踢出频道。

### 注意

同一账号在另一台设备加入同一频道时，Agora 可能允许两条连接同时在线。只有收到原连接终止或账号离开当前频道的通知，SDK 才会报告中断。

## 退出语音频道

`bot.voice.current_sign` 在语音连接建立后为 `ChannelSign`，离开后为 `None`。订阅域事件后，本账号的 `voice.enter` 可能先于入房接口响应到达。此时即使还没拿到签名，取消、超时或停机也会退出已确认的目标频道。已收到移出通知时，SDK 不会重复退房。

入房接口成功后，如果连接 Agora 或绑定身份失败、超时或被取消，SDK 会请求退出该频道，并将原异常传给调用方。

`await bot.voice.stop()` 停止播放和下载，保留语音连接。`await bot.voice.leave()` 会退出频道。入房期间调用 `leave()` 或 `close()` 会中断正在进行的 `join()`，调用方收到 `OopzConnectionError`。

退房清理期间重新加入同一频道，原来的 `leave()` 会把频道交给新的 `join()`。如果重进请求失败，SDK 会退出原频道。语音后端正在关闭时，新房间会等旧后端释放连接后再连接。Bot 整体停机期间调用 `join()` 会抛出 `OopzConnectionError`。

结束机器人程序时调用 `await bot.stop()`。Bot 异常退出时也会停止推流、退出当前语音频道并关闭语音后端。

主动退房时，若 Oopz 返回操作失败，`leave()`、`close()` 或 `bot.stop()` 会抛出 `OopzApiError`。入房遇到鉴权失败时，即使同时退房或换房，调用方仍会收到原来的 `OopzAuthError`。清理后端和退出频道都失败时，SDK 抛出先发生的异常，后续错误写入日志。本地房间信息仍会清空，`current_sign` 只表示本地状态。

设置登录环境变量、`OOPZ_AREA_ID` 和 `OOPZ_VOICE_CHANNEL_ID` 后，可在仓库根目录运行 `examples/voice_join_and_play.py`。参数可以混用本地音频路径和音频 URL。示例给入房设置了 30 秒超时。播放期间按 Ctrl+C 会取消队列并退出语音频道。

```bash
python examples/voice_join_and_play.py song1.mp3 song2.mp3
```
