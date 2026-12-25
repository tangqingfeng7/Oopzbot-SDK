# TalkRoom Service

`bot.talk_rooms` 用于娱乐派对的语音厅，支持进退厅、接收事件、发送公屏消息，以及查询和管理。进厅不启动浏览器，也不收发音频。域内语音频道请用 [Voice Service](voice-service.md)。

下文表格省略 `bot.talk_rooms.` 前缀，除属性 `room_id` 外都需要 `await`。返回值的字段见[语音厅模型](models.md#语音厅)。

## 进退厅和消息

| 调用 | 行为 |
| --- | --- |
| `join(room_id, password="")` | 进入语音厅并订阅事件，上锁的厅需要密码。可在 `bot.start()` 之前调用，网关连接后自动订阅。 |
| `room_id` | 当前语音厅 ID，未进厅时为 `None`。 |
| `leave()` | 退出语音厅，保留账号订阅。`bot.stop()` 也会退厅。 |
| `unsubscribe(room_id)` | 取消账号对该厅的订阅，并停止接收它的事件。取消当前所在的厅会同时退厅。返回 `OperationResult`。 |
| `send_message(room_id, content)` | 发送公屏文字，返回 `OperationResult`。 |

一个 Bot 同时只能加入一个厅。重复加入当前厅不会重复请求，换厅前先调用 `leave()`。

## 查询已订阅的语音厅

```python
subs = await bot.person.get_subscriptions()

for room in subs.talk_rooms:
    print(room.room_id, room.name)
```

把 `room.room_id` 传给 `join()` 即可进厅。返回的字段见 [`get_subscriptions()`](person-service.md#get_subscriptions)。

列表里是账号订阅的厅，不代表 Bot 在厅里，也不代表能收到事件。进厅时平台会自动订阅，退厅和停机后仍然保留，所以 Bot 重启后可以从列表里找回之前的厅。不再需要的厅，用 `unsubscribe(room_id)` 取消订阅。

## 查询

| 调用 | 返回值 |
| --- | --- |
| `get_room_info(room_id)` | `TalkRoomInfo`，厅名、公告、上麦模式、热度和角色列表等。 |
| `get_room_members(room_id, page=0)` | `TalkRoomMembersPage`，正在厅里的用户。 |
| `get_room_fans(room_id, page=0, online_only=False)` | `TalkRoomMembersPage`，厅粉丝。 |
| `get_role_members(room_id, page=0)` | `TalkRoomMembersPage`，厅主、管理等有角色的成员。 |
| `get_user_state(room_id, uid)` | `TalkRoomUserState`，用户的角色，是否被禁言、禁麦，是否在厅里、在麦上。 |
| `get_user_rooms(uids)` | `dict[str, TalkRoomSummary]`，每个用户当前所在的厅，不在厅里的用户不会出现。 |
| `get_mic_seats(room_id)` | `list[TalkRoomMicSeat]`，所有麦位。 |
| `get_mic_queue(room_id)` | `list[TalkRoomMember]`，排麦队列。 |
| `get_contribution_rank(room_id, cycle="day", page=0)` | `list[TalkRoomRankItem]`，贡献榜。`cycle` 可选 `day`、`week`、`month`。 |
| `get_charm_rank(room_id, cycle="day", page=0)` | `list[TalkRoomRankItem]`，魅力榜，参数同上。 |
| `get_room_blocks(room_id)` | `list[UserInfo]`，封禁名单。 |
| `get_room_password(room_id)` | `str`，进厅密码，没有设置时为空字符串。 |

页码都从 `0` 开始。

## 管理

Bot 账号需要在厅里有相应的权限，没有权限时抛出 `OopzApiError`。以下方法都返回 `OperationResult`。

| 调用 | 行为 |
| --- | --- |
| `edit_room(room_id, name=None, announcement=None)` | 修改厅名和公告，没有传的保持不变。 |
| `set_mic_mode(room_id, mode)` | 切换抢麦 `SNATCH` 或排麦 `QUEUE`。 |
| `set_room_password(room_id, password)` | 设置 1~15 位数字密码，传空字符串取消密码。 |
| `set_user_role(room_id, uid, role_id)` | 设置用户的角色，角色 ID 取自 `get_room_info()` 的 `roles`。 |
| `mute_user(room_id, uid, duration=TextMuteInterval.M5)`、`unmute_user(room_id, uid)` | 禁言和解除禁言。 |
| `mute_mic(room_id, uid, duration=VoiceMuteInterval.M5)`、`unmute_mic(room_id, uid)` | 禁麦和解除禁麦。 |
| `remove_from_room(room_id, uid)` | 移出语音厅。 |
| `block_user_in_room(room_id, uid)`、`unblock_user_in_room(room_id, uid)` | 封禁并移出、解除封禁。 |
| `invite_to_mic(room_id, uid, seat_no)`、`remove_from_mic(room_id, uid, seat_no)` | 抱上麦、抱下麦。 |
| `approve_mic(room_id, uid, seat_no)` | 同意排麦的用户上指定的麦位。 |
| `remove_from_mic_queue(room_id, uid)`、`clear_mic_queue(room_id)` | 移出排麦队列、清空队列。 |
| `clear_mic_seats(room_id)` | 清空麦位，麦上的用户全部下麦。 |
| `reset_charm(room_id, seat_no=None)` | 清零麦位的魅力值，不传 `seat_no` 时清零所有麦位。 |

禁言和禁麦时长与 [Moderation Service](moderation-service.md) 相同，传整数时表示分钟。

## 让 Bot 上麦

除 `apply_mic()` 外都返回 `OperationResult`。

| 调用 | 行为 |
| --- | --- |
| `apply_mic(room_id, seat_no=None, token="")` | 申请上麦，返回 `TalkRoomMicApplyResult`。不传 `seat_no` 时由平台安排麦位。 |
| `cancel_mic_apply(room_id)` | 退出排麦队列。 |
| `reject_mic_invite(room_id, uid)` | 拒绝上麦邀请，`uid` 是邀请人。 |
| `leave_mic(room_id, seat_no)` | 下麦。 |

被邀请上麦或排麦获得同意时，平台会推送 `token`。带上它再调用一次 `apply_mic()` 才会真正上麦：

```python
@bot.on("event_67")  # 被邀请上麦，或被抱下麦
@bot.on("event_70")  # 排麦获得同意
async def on_mic_token(ctx, event):
    data = event.payload
    if data.get("operateType") != "DOWN":
        await ctx.bot.talk_rooms.apply_mic(data["roomId"], data["seatNo"], token=data["token"])
```

`event_67` 的 `operateType` 为 `UP` 时是邀请，`DOWN` 时是抱下麦，`operateUid` 是操作人。SDK 不收发厅内音频，Bot 上麦后只占用麦位。

## 事件订阅

Bot 通过 `248` 订阅语音厅事件，网关重连后自动重新订阅。重新订阅时又断线，会等下一次重连再试，不影响 Bot 运行。此操作独立于域订阅开关 `auto_subscribe_joined_areas`。

想接收账号订阅的所有厅的事件，打开配置 [`auto_subscribe_talk_rooms`](../guide/configuration.md#接收来自语音厅的事件推送)。打开后，`leave()` 只退厅，不取消该厅的事件订阅。

平台可能把某个厅改为通过 CDN 分发消息，SDK 暂不支持，可能收不到该厅的事件。`get_room_info()` 的 `event_cdn_state` 为 `ON` 时就是这种情况。

进退厅事件见 [TalkRoomPresenceEvent](events.md#talkroompresenceevent)，公屏消息见 [TalkRoomMessageEvent](events.md#talkroommessageevent)。完整示例见[监听语音厅进退事件](../recipes/talk-room.md)。

单独使用 `OopzWSClient` 时，调用 `await ws.send_subscribe_talk_room_events([room_id])` 发送 `248`，传入 `subscribe=False` 取消。这个方法只操作当前连接，不会调用进退厅接口。
