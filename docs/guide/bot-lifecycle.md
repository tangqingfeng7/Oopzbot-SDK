# Bot 生命周期

`OopzBot` 是推荐的高层入口。它统一管理：

- `OopzRESTClient`
- `OopzWSClient`
- 事件注册与分发
- `EventContext`
- `Voice` 语音服务
- 可选 OneBot v11 / v12 服务、Webhook 和反向 WebSocket

## 基础启动方式

```python
import asyncio
from oopz_sdk import OopzBot, OopzConfig

async def main() -> None:
    bot = OopzBot(await OopzConfig.from_env_async())

    @bot.on_ready
    async def ready(ctx):
        print("bot ready")

    await bot.run()

asyncio.run(main())
```

`bot.run()` 等价于 `bot.start()`，会启动 REST、OneBot 适配器和 WebSocket。同一个 Bot 正在启动或运行时，再次调用这两个方法会抛出 `RuntimeError`，原连接和已启动的服务继续运行。

## 生命周期顺序

1. `bot.start()` 启动 REST 客户端并读取当前用户信息。
2. 启动已启用的适配器服务。OneBot 端口被占用时会释放本次启动的资源，端口可用后可以再次调用 `bot.start()`。
3. 连接 Oopz WebSocket，按配置订阅域事件。
4. 收到首条可解析的网关事件后触发 `ready`，此时 `bot.is_ready()` 返回 `True`。断线和重连等待期间返回 `False`，新连接就绪后再次触发 `ready`。

`await bot.stop()` 将 Bot 标记为离线，然后停止 WebSocket、退出语音频道并关闭语音后端、停止适配器服务，最后关闭 REST 客户端。从其他任务调用 `stop()` 时，`bot.run()` 和 `bot.start()` 会等待清理完成再返回。语音退房失败时，Bot 完成其余清理后会向调用 `stop()` 的一方报告错误。

在启动期间也可以调用 `await bot.stop()`。如果还在读取个人资料或启动适配器，Bot 会停止后续启动步骤。用后台任务启动时，等待该任务结束后再重新启动。

业务回调中调用 `await bot.stop()` 后，Bot 会跳过同一事件尚未执行的业务回调和后续分发阶段。例如，在 `ready` 或 `raw_event` 中停机，当前消息不会再交给 `on_message`。在 `reconnect` 中停机，Bot 会取消本次重连。离线、关闭和错误通知仍会分发。

消息回调里也可以直接调用 `await bot.stop()`。已上线的 OneBot v12 会先发送一次离线状态，再关闭连接和 Webhook。所有离线 Webhook 合计最多等待 2 秒，超时后继续退房和关闭服务。停机期间收到的心跳不会再次触发 `ready`。

调用 `bot.stop()` 或取消 `bot.start()` 任务后，清理期间 `bot.is_stopping()` 返回 `True`。OneBot 服务开始关闭前仍可查询 `get_status`，其他动作返回 `bot is stopping`。服务开始关闭后，在等待 WebSocket 关闭握手期间收到的 HTTP 动作请求返回 503。同一适配器服务在关闭期间重新启动时，会等旧监听端口释放后再启动。

如果程序需要先停收网关消息、等已接收的命令处理完，可以在网关运行期间调用 `await bot.ws.stop()`。网关离线后，REST、语音和适配器仍可使用。此时和网络断线一样，v12 会等待离线 Webhook 响应并处理返回的动作，整体停机的 2 秒时限不适用。等 `bot.run()` 返回并处理完剩余命令后，再调用 `await bot.stop()` 释放资源。

如果用 `asyncio.create_task(bot.start())` 启动 Bot，取消任务后要等待它退出。SDK 会停止凭据续期并释放连接，随后可以再次调用同一个 Bot 的 `start()`。

在 `on_error` 执行期间取消启动任务、在 `offline` 回调里调用 `await bot.ws.stop()` 取消重连，或在离线通知期间发生不可恢复的鉴权错误时，Bot 的 `on_close` 都会收到 `reconnecting=False`。

直接使用 `OopzWSClient` 时，取消后同样要等待任务结束再重启。如果在异步错误回调执行期间取消，底层关闭通知可能仍带有取消前的重连计划。以连接任务是否退出判断最终状态。

`bot.start()` 异常退出时也会停止语音、退出频道并关闭适配器和 REST 客户端。消息回调、语音回调或通过 OneBot 的 `add_event_sink()` 注册的消息接收器抛出 `OopzAuthError` 时，Bot 会调用 `@bot.on_error`，清理完成后由 `bot.start()` 抛出原异常。处理完鉴权错误后，可再次启动同一个 Bot。单独使用 `bot.voice` 时，语音回调鉴权失败也会自动退房并关闭语音后端。

## 事件注册方式

```python
@bot.on_message
async def on_message(message, ctx):
    ...

@bot.on_private_message
async def on_private(message, ctx):
    ...

@bot.on("channel.update")
async def on_channel_update(ctx, event):
    ...
```

> 不同事件的回调签名不同，详见 [事件系统](events.md#事件回调函数)。

也可以在构造时传入函数：

```python
bot = OopzBot(config, on_message=handle_message, on_error=handle_error)
```

## 便捷方法

| 方法 | 说明 |
| --- | --- |
| `await bot.send(text, area, channel, **kwargs)` | 发送频道消息，内部调用 `bot.messages.send_message()`。 |
| `await bot.reply(text, area, channel, reference_message_id, **kwargs)` | 回复指定消息。 |
| `await bot.recall(message_id, area, channel, **kwargs)` | 撤回频道消息。 |

## EventContext

消息事件的回调签名是 `(message, ctx)`：

```python
@bot.on_message
async def on_message(message, ctx):
    await ctx.reply("回复当前消息")
    await ctx.send("发送到当前频道")
    await ctx.recall()
```

| 方法 | 说明 |
| --- | --- |
| `ctx.reply(*text, **kwargs)` | 在当前频道或私信会话中引用回复，自动带上 `reference_message_id`。 |
| `ctx.send(*texts, **kwargs)` | 向当前上下文所在频道或私信发送消息。 |
| `ctx.recall(**kwargs)` | 撤回当前频道消息；私信暂不支持。 |
| `ctx.react(emoji)` | 为当前频道消息或私信添加表情反应，例如 `await ctx.react("👍")`。 |

## 错误处理

```python
@bot.on_error
async def on_error(ctx, error):
    print("handler error:", error)

@bot.on_close
async def on_close(ctx, close_info):
    print(close_info["code"], close_info["reason"])

@bot.on_reconnect
async def on_reconnect(ctx):
    print("reconnecting")
```

建议所有 handler 内部只抛出真正需要中断的异常；普通业务错误可以自行捕获并记录日志。
