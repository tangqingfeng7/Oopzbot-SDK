# Bot 生命周期

用 `await bot.run()` 启动 Bot。它和 `await bot.start()` 等价。

```python
import asyncio
from oopz_sdk import OopzBot, OopzConfig

async def main() -> None:
    bot = OopzBot(await OopzConfig.from_env_async())

    @bot.on_ready
    async def ready(ctx):
        print("Bot 已就绪")

    await bot.run()

asyncio.run(main())
```

## 生命周期顺序

1. Bot 启动 REST 客户端，在控制台打印当前的登录方式，然后启动已启用的 OneBot 服务，再连接网关。
2. 收到首条可解析的网关事件后，触发 `ready`，`bot.is_ready()` 返回 `True`。
3. 连接转为离线时触发 `offline`，`bot.is_ready()` 返回 `False`。重连成功后会再次触发 `ready`。

登录方式显示为“正在使用手机密码登录”或“正在使用凭据登录”。它只在启动时打印一次，输出到标准错误，不需要配置日志。

如果只想启动一次后台任务，请在 `ready` 回调外创建它。同一个 Bot 运行期间重复调用 `start()` 或 `run()` 会抛出 `RuntimeError`。

## 停止和重启

- **结束程序**时调用 `await bot.stop()`。Bot 停收消息、退出语音频道、关闭适配器和 REST 客户端。即使退房失败，也会完成其余清理，再向调用方报告错误。
- **处理完已收到的命令再退出**时，先调用 `await bot.ws.stop()`。此时 REST、语音和适配器仍可用。等命令处理完，再调用 `await bot.stop()`。
- **重启**前等待上一次 `run()` 或 `start()` 任务结束。取消后台启动任务后也要等待它退出。

可以在消息回调中直接调用 `await bot.stop()`。停机后会跳过当前事件剩余的业务回调。`bot.is_stopping()` 在清理期间返回 `True`。

## 错误处理

```python
@bot.on_error
async def on_error(ctx, error):
    print(error)

@bot.on_close
async def on_close(ctx, close_info):
    print(close_info["reason"], close_info["reconnecting"])
```

单条事件解析失败、适配器或回调抛出普通异常时，Bot 记录日志并通知 `on_error`，然后继续接收后续事件。

SDK 日志使用标准 `logging`，logger 名为 `oopz_sdk`。可以用 `logging.basicConfig(level=logging.INFO)` 统一配置，也可以调用 `oopz_sdk.setup_logging("INFO")` 单独输出 SDK 日志。

消息或语音回调抛出 `OopzAuthError` 时，Bot 通知 `on_error`，清理资源后由 `run()` 或 `start()` 抛出异常。恢复凭据后可以重新启动。

## 事件注册方式

用 `@bot.on_message`、`@bot.on_ready` 等装饰器注册回调，也可以在构造时传入 `OopzBot(config, on_message=handle_message, on_error=handle_error)`。各类回调的参数顺序见[事件系统](events.md#事件回调函数)。

## 便捷方法

| 频道操作 | 调用方式 |
| --- | --- |
| 发送 | `await bot.send(text, area, channel, **kwargs)` |
| 引用回复 | `await bot.reply(text, area, channel, reference_message_id, **kwargs)` |
| 撤回 | `await bot.recall(message_id, area, channel, **kwargs)` |

## EventContext

在消息回调中，`ctx` 已带有当前会话信息。用 `await ctx.send("你好")` 发送消息，`await ctx.reply("收到")` 引用回复，`await ctx.react("👍")` 添加表情反应。`await ctx.recall()` 只支持频道消息。详见[消息发送](messaging.md#在事件中进行快捷动作)。
