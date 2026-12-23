# TalkRoom Service

`bot.talk_rooms` 用于娱乐派对中通过 WebSocket 推送事件的公开语音厅。进厅不启动浏览器，也不收发音频。域内语音频道请用 [Voice Service](voice-service.md)。

## 方法和属性

| 调用 | 行为 |
| --- | --- |
| `await bot.talk_rooms.join(room_id)` | 进入语音厅并订阅事件。可在 `bot.start()` 之前调用，网关连接后自动订阅。 |
| `bot.talk_rooms.room_id` | 当前语音厅 ID，未进厅时为 `None`。 |
| `await bot.talk_rooms.leave()` | 退出语音厅，只取消本次进厅新增的账号订阅。`bot.stop()` 也会退厅。 |
| `await bot.talk_rooms.send_message(room_id, content)` | 发送公屏文字，返回 `OperationResult`。 |

一个 Bot 同时只能加入一个厅。重复加入当前厅不会重复请求，换厅前先调用 `leave()`。

## 事件订阅

Bot 通过 `248` 订阅语音厅事件，网关重连后自动重新订阅。此操作独立于域订阅开关 `auto_subscribe_joined_areas`。

进退厅事件见 [TalkRoomPresenceEvent](events.md#talkroompresenceevent)，公屏消息见 [TalkRoomMessageEvent](events.md#talkroommessageevent)。完整示例见[监听语音厅进退事件](../recipes/talk-room.md)。

单独使用 `OopzWSClient` 时，调用 `await ws.send_subscribe_talk_room_events([room_id])` 发送 `248`，传入 `subscribe=False` 取消。这个方法只操作当前连接，不会调用进退厅接口。
