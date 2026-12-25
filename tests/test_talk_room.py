import asyncio
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, call

from oopz_sdk import OopzApiError, OopzBot, TalkRoomMessageEvent, TalkRoomMicEvent, TalkRoomPresenceEvent
from oopz_sdk.client.ws import CloseInfo
from oopz_sdk.models import TalkRoomMicMode, TextMuteInterval, VoiceMuteInterval
from oopz_sdk.testing.factories import make_config
from oopz_sdk.transport.ws import WebSocketClosedError


class DroppingTransport:
    """第 1 次连接收消息时断线，第 2 次连接在订阅语音厅时断线，第 3 次保持连接。"""

    def __init__(self):
        self.connections = 0
        self.subscribed = []
        self.stable = asyncio.Event()
        self.closing = asyncio.Event()

    @property
    def closed(self):
        return self.closing.is_set()

    async def connect(self):
        self.connections += 1
        self.closing.clear()

    async def close(self):
        self.closing.set()

    async def send_json(self, packet):
        if packet["event"] != 248:
            return
        if self.connections == 2:
            raise ConnectionResetError("Cannot write to closing transport")
        self.subscribed.append(self.connections)

    async def recv(self):
        if self.connections == 3:
            self.stable.set()
            await self.closing.wait()
        raise WebSocketClosedError(code=1006, reason="连接断开")


class TalkRoomTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = OopzBot(make_config())
        self.rooms = self.bot.talk_rooms
        self.profile_request = AsyncMock(return_value={"uid": "person", "pid": "123"})
        self.bot.person._request_data = self.profile_request
        self.request = AsyncMock(return_value={"status": True})
        self.bot.rest.transport.request_json = self.request
        self.send = AsyncMock()
        self.bot.ws.transport = SimpleNamespace(closed=False, send_json=self.send)

    def subscriptions(self):
        frames = [c.args[0] for c in self.send.await_args_list]
        for frame in frames:
            self.assertEqual(frame["event"], 248)
            self.assertTrue(frame["time"].isdigit())
        return [json.loads(frame["body"]) for frame in frames]

    async def test_start_reuses_profile_fetched_when_joining_before_start(self):
        self.bot.ws.start = AsyncMock()
        self.addAsyncCleanup(self.bot.stop)
        await self.rooms.join("room")
        await self.bot.start()
        self.profile_request.assert_awaited_once()

    async def test_start_without_talk_room_still_refreshes_cached_profile(self):
        self.bot.ws.start = AsyncMock()
        self.addAsyncCleanup(self.bot.stop)
        await self.bot.person.get_self_detail()
        await self.bot.start()
        self.assertEqual(self.profile_request.await_count, 2)

    async def test_reconnect_subscribes_again_without_entering_twice(self):
        await self.rooms.join("room")
        self.send.assert_not_awaited()
        await self.bot.ws.on_open()
        await self.bot.ws.on_close(CloseInfo(reconnecting=True))
        await self.bot.ws.on_open()
        await self.rooms.join("room")
        self.assertEqual(self.rooms.room_id, "room")
        self.assertEqual(self.subscriptions(), [
            {"roomIds": ["room"], "type": 1, "uid": "person"},
            {"roomIds": ["room"], "type": 1, "uid": "person"},
        ])
        await self.bot.ws.on_close(CloseInfo())
        await self.bot.stop()
        self.assertIsNone(self.rooms.room_id)
        self.assertEqual(self.request.await_args_list, [
            call("POST", "/trs/room/v1/enter", body={
                "roomId": "room", "pid": "123", "password": "", "needSign": True, "followType": "normal",
            }),
            call("POST", "/trs/room/v1/exit", body={"roomId": "room"}),
        ])

    async def test_connection_lost_while_resubscribing_keeps_bot_running(self):
        gateway = self.bot.ws.transport = DroppingTransport()
        self.bot.config.heartbeat.reconnect_interval = 0.01
        await self.rooms.join("room")
        with self.assertLogs("oopz_sdk.services.talk_room", "WARNING"):
            running = asyncio.create_task(self.bot.start())
            await asyncio.wait_for(gateway.stable.wait(), 2)
        self.assertEqual(gateway.subscribed, [1, 3])
        self.assertEqual(self.rooms.room_id, "room")
        await self.bot.stop()
        await running

    async def test_leave_keeps_account_subscription(self):
        await self.bot.ws.on_open()
        await asyncio.gather(self.rooms.join("room"), self.rooms.join("room"))
        with self.assertRaisesRegex(RuntimeError, "leave"):
            await self.rooms.join("another")
        await self.rooms.leave()
        await self.rooms.leave()
        self.assertEqual(self.subscriptions(), [
            {"roomIds": ["room"], "type": 1, "uid": "person"},
            {"roomIds": ["room"], "type": 0, "uid": "person"},
        ])
        self.assertEqual([c.args[1] for c in self.request.await_args_list], [
            "/trs/room/v1/enter", "/trs/room/v1/exit",
        ])

    async def test_auto_subscribe_switches_are_independent_and_share_one_query(self):
        self.profile_request.return_value = [
            {"id": "area", "name": "域", "owner": "u", "itemType": "AREA"},
            {"id": "r1", "itemType": "TALKROOM"},
            {"id": "r2", "itemType": "TALKROOM"},
        ]
        areas = (249, {"areas": ["area"], "type": 1, "uid": "person"})
        rooms = (248, {"roomIds": ["r1", "r2"], "type": 1, "uid": "person"})
        config = self.bot.config
        self.assertFalse(config.auto_subscribe_joined_areas or config.auto_subscribe_talk_rooms)
        for area_switch, room_switch, expected in [
            (False, False, []), (True, False, [areas]), (False, True, [rooms]), (True, True, [areas, rooms]),
        ]:
            with self.subTest(areas=area_switch, talk_rooms=room_switch):
                self.send.reset_mock()
                self.profile_request.reset_mock()
                config.auto_subscribe_joined_areas = area_switch
                config.auto_subscribe_talk_rooms = room_switch
                await self.bot.ws.on_open()
                packets = [c.args[0] for c in self.send.await_args_list]
                self.assertEqual([(p["event"], json.loads(p["body"])) for p in packets], expected)
                self.assertEqual(self.profile_request.await_count, 1 if expected else 0)

    async def test_auto_subscribed_room_keeps_receiving_events_after_leave(self):
        self.bot.config.auto_subscribe_talk_rooms = True
        await self.rooms.join("room")
        self.profile_request.return_value = [
            {"id": "room", "itemType": "TALKROOM"}, {"id": "other", "itemType": "TALKROOM"},
        ]
        await self.bot.ws.on_open()
        await self.rooms.leave()
        self.assertIsNone(self.rooms.room_id)
        self.assertEqual(self.request.await_args.args[1], "/trs/room/v1/exit")
        self.assertEqual(self.subscriptions(), [
            {"roomIds": ["room"], "type": 1, "uid": "person"},
            {"roomIds": ["other"], "type": 1, "uid": "person"},
        ])

    async def test_failed_auto_subscribe_query_does_not_stop_gateway(self):
        self.bot.config.auto_subscribe_talk_rooms = True
        await self.rooms.join("room")
        self.profile_request.side_effect = OopzApiError("查询失败")
        with self.assertLogs("oopz_sdk.client.bot", "ERROR"):
            await self.bot.ws.on_open()
        self.assertEqual(self.subscriptions(), [{"roomIds": ["room"], "type": 1, "uid": "person"}])

    async def test_rejected_entry_does_not_subscribe_or_exit(self):
        await self.bot.ws.on_open()
        self.request.side_effect = OopzApiError("进厅失败")
        with self.assertRaises(OopzApiError):
            await self.rooms.join("room")
        await self.rooms.leave()
        self.assertIsNone(self.rooms.room_id)
        self.send.assert_not_awaited()
        self.request.assert_awaited_once()

    async def test_failed_subscription_rolls_back_entry(self):
        await self.bot.ws.on_open()
        self.send.side_effect = ConnectionError("连接已断开")
        with self.assertRaises(ConnectionError):
            await self.rooms.join("room")
        self.assertIsNone(self.rooms.room_id)
        self.assertEqual(self.request.await_args.args[1], "/trs/room/v1/exit")

    async def test_failed_exit_keeps_room_and_can_be_retried(self):
        await self.bot.ws.on_open()
        await self.rooms.join("room")
        self.request.side_effect = [OopzApiError("退厅失败"), {"status": True}]
        with self.assertRaises(OopzApiError):
            await self.rooms.leave()
        self.assertEqual(self.rooms.room_id, "room")
        self.assertEqual([body["type"] for body in self.subscriptions()], [1])
        await self.rooms.leave()
        self.assertIsNone(self.rooms.room_id)
        self.assertEqual([body["type"] for body in self.subscriptions()], [1, 0])

    async def test_presence_and_chat_dispatch(self):
        events = []

        @self.bot.on("talk_room.enter")
        @self.bot.on("talk_room.leave")
        @self.bot.on("talk_room.message")
        async def receive(ctx, event):
            events.append(event)
            if event.event_name == "talk_room.enter" and event.method == "NORMAL":
                await ctx.bot.talk_rooms.send_message(event.room_id, "欢迎")

        enter = {
            "roomId": "room", "uid": "visitor", "roleId": 14004, "timestamp": 1000000000000000,
            "wealthLevel": 0, "method": "NORMAL", "followee": "", "followType": "",
        }
        chat = {"roomId": "room", "msgType": "CHAT", "sender": "speaker", "content": "你好"}
        frames = [
            {"event": 83, "body": json.dumps(enter)},
            {"event": 83, "body": {**enter, "method": "RECONNECT"}},
            {"event": 84, "body": {"roomId": "room", "uid": "visitor", "timestamp": 0, "roleId": 14004}},
            {"event": 86, "body": json.dumps(chat)},
            {"event": 86, "body": {**chat, "sender": "person"}},
        ]
        for frame in frames:
            await self.bot.ws.on_message(json.dumps(frame))

        self.assertEqual([e.event_name for e in events], [
            "talk_room.enter", "talk_room.enter", "talk_room.leave", "talk_room.message",
        ])
        normal, reconnect, leave, message = events
        self.assertIsInstance(normal, TalkRoomPresenceEvent)
        self.assertEqual(normal.raw, frames[0])
        self.assertEqual((normal.uid, normal.role_id, normal.timestamp), ("visitor", 14004, 1000000000000000))
        self.assertEqual(reconnect.method, "RECONNECT")
        self.assertEqual((leave.uid, leave.timestamp), ("visitor", 0))
        self.assertIsInstance(message, TalkRoomMessageEvent)
        self.assertEqual((message.sender, message.msg_type, message.content), ("speaker", "CHAT", "你好"))
        self.request.assert_awaited_once_with(
            "POST", "/trs/chat/v1/sendMessage", body={"roomId": "room", "content": "欢迎"}
        )

    async def test_mic_events_carry_token_for_apply_mic(self):
        events = []

        @self.bot.on("talk_room.mic_operate")
        @self.bot.on("talk_room.mic_approve")
        async def receive(ctx, event):
            events.append(event)

        operate = {"roomId": "room", "operateUid": "manager", "uid": "person", "seatNo": 3}
        for code, body in (
            (67, {**operate, "operateType": "UP", "token": "invite"}),
            (67, {**operate, "operateType": "DOWN"}),
            (70, {"roomId": "room", "token": "approve", "seatNo": 5}),
        ):
            await self.bot.ws.on_message(json.dumps({"event": code, "body": json.dumps(body)}))

        self.assertTrue(all(isinstance(event, TalkRoomMicEvent) for event in events))
        self.assertEqual(
            [(e.event_name, e.room_id, e.seat_no, e.token, e.operate_type, e.operate_uid) for e in events],
            [
                ("talk_room.mic_operate", "room", 3, "invite", "UP", "manager"),
                ("talk_room.mic_operate", "room", 3, "", "DOWN", "manager"),
                ("talk_room.mic_approve", "room", 5, "approve", "", ""),
            ],
        )

    def reply(self, data):
        self.request.reset_mock()
        self.request.return_value = {"status": True, "data": data}

    async def test_join_sends_encoded_password(self):
        await self.rooms.join("room", "123456")
        self.assertEqual(self.request.await_args.kwargs["body"]["password"], "MTIzNDU2")

    async def test_unsubscribing_current_room_also_leaves_it(self):
        await self.bot.ws.on_open()
        await self.rooms.join("room")
        self.request.side_effect = OopzApiError("取消失败")
        with self.assertRaises(OopzApiError):
            await self.rooms.unsubscribe("room")
        self.assertEqual(self.rooms.room_id, "room")

        self.request.side_effect = None
        self.assertTrue((await self.rooms.unsubscribe("room")).ok)
        self.assertIsNone(self.rooms.room_id)
        self.assertEqual([body["type"] for body in self.subscriptions()], [1, 0])
        await self.rooms.leave()
        self.assertEqual(self.request.await_args_list[-1], call(
            "POST", "/trs/subscribe/v1/cancel", body={"roomId": "room"}
        ))

    async def test_unsubscribing_another_room_keeps_current_room(self):
        await self.rooms.join("room")
        await self.rooms.unsubscribe("other")
        self.send.assert_not_awaited()

        await self.bot.ws.on_open()
        await self.rooms.unsubscribe("other")
        self.assertEqual(self.rooms.room_id, "room")
        self.assertEqual(self.subscriptions()[-1], {"roomIds": ["other"], "type": 0, "uid": "person"})

        self.send.side_effect = ConnectionResetError("连接已断开")
        with self.assertLogs("oopz_sdk.services.talk_room", "WARNING"):
            self.assertTrue((await self.rooms.unsubscribe("other")).ok)

    async def test_operations_send_the_same_requests_as_web_client(self):
        rooms = self.rooms
        target, member, seat = {"target": "u"}, {"targetId": "u"}, {"targetId": "u", "seatNo": 3}
        for operation, path, body in [
            (rooms.edit_room("room", name=" 新名 ", announcement=""), "room/v1/edit",
             {"name": "新名", "announcement": ""}),
            (rooms.set_mic_mode("room", TalkRoomMicMode.SNATCH), "room/v1/micMode", {"micMode": "SNATCH"}),
            (rooms.set_mic_mode("room", "QUEUE"), "room/v1/micMode", {"micMode": "QUEUE"}),
            (rooms.set_room_password("room", "123456"), "room/v1/password", {"password": "MTIzNDU2"}),
            (rooms.set_room_password("room", ""), "room/v1/password", {"password": ""}),
            (rooms.set_user_role("room", "u", 14003), "role/v1/bind", {**target, "roleId": 14003}),
            (rooms.mute_user("room", "u"), "text/v1/disable", {**target, "duration": 300}),
            (rooms.mute_user("room", "u", TextMuteInterval.D7), "text/v1/disable", {**target, "duration": 604800}),
            (rooms.unmute_user("room", "u"), "text/v1/able", target),
            (rooms.mute_mic("room", "u", VoiceMuteInterval.S60), "micphone/v1/disable", {**target, "duration": 60}),
            (rooms.mute_mic("room", "u", 30), "micphone/v1/disable", {**target, "duration": 3600}),
            (rooms.mute_mic("room", "u", None), "micphone/v1/disable", {**target, "duration": 300}),
            (rooms.unmute_mic("room", "u"), "micphone/v1/able", target),
            (rooms.remove_from_room("room", "u"), "room/v1/remove", target),
            (rooms.block_user_in_room("room", "u"), "room/v1/ban", target),
            (rooms.unblock_user_in_room("room", "u"), "room/v1/unblock", target),
            (rooms.invite_to_mic("room", "u", 3), "mic/v1/invite", seat),
            (rooms.remove_from_mic("room", "u", 3), "mic/v1/kick", seat),
            (rooms.clear_mic_seats("room"), "mic/v1/clear", {}),
            (rooms.reset_charm("room"), "room/v1/resetAttractive", {}),
            (rooms.reset_charm("room", 3), "room/v1/resetAttractive", {"seatNo": 3}),
            (rooms.approve_mic("room", "u", 3), "mic/v1/approve", seat),
            (rooms.remove_from_mic_queue("room", "u"), "micQueue/v1/remove", member),
            (rooms.clear_mic_queue("room"), "micQueue/v1/clear", {}),
            (rooms.cancel_mic_apply("room"), "micQueue/v1/cancel", {}),
            (rooms.reject_mic_invite("room", "u"), "mic/v1/reject", member),
            (rooms.leave_mic("room", 3), "mic/v1/down", {"seatNo": 3}),
        ]:
            with self.subTest(path=path, body=body):
                self.request.reset_mock()
                self.assertTrue((await operation).ok)
                self.request.assert_awaited_once_with(
                    "POST", f"/trs/{path}", body={"roomId": "room", **body}
                )

    async def test_edit_room_keeps_fields_that_are_not_passed(self):
        for changes, expected in [
            ({"name": "新名"}, {"name": "新名", "announcement": "旧公告"}),
            ({"announcement": ""}, {"name": "旧名", "announcement": ""}),
        ]:
            with self.subTest(changes=changes):
                self.reply({"roomId": "room", "name": "旧名", "announcement": "旧公告"})
                await self.rooms.edit_room("room", **changes)
                self.assertEqual(self.request.await_args, call(
                    "POST", "/trs/room/v1/edit", body={"roomId": "room", **expected}
                ))

    async def test_invalid_arguments_do_not_send_requests(self):
        rooms = self.rooms
        for operation in [
            rooms.unsubscribe(" "), rooms.get_room_info(""), rooms.edit_room("room"),
            rooms.edit_room("room", name=" "), rooms.set_mic_mode("room", "FREE"),
            rooms.set_room_password("room", "abc"), rooms.set_room_password("room", "1" * 16),
            rooms.set_room_password("room", "１２３"), rooms.get_room_members("room", -1),
            rooms.get_charm_rank("room", "year"), rooms.mute_user("room", ""), rooms.invite_to_mic("room", "u", 0),
            rooms.apply_mic("room", 0),
        ]:
            with self.subTest(operation=operation.__qualname__), self.assertRaises(ValueError):
                await operation
        self.request.assert_not_awaited()

    async def test_room_info_and_password(self):
        self.reply({
            "roomId": "room", "name": "厅", "code": "123", "bgImg": "bg", "micMode": "QUEUE", "isLock": True,
            "hotNum": 321, "hourlyRank": {"rank": 2, "lastHourRank": 5, "distanceHeat": 90}, "eventCdnState": "ON",
            "roleList": [{"roleId": 14001, "roleName": "厅主", "level": 9, "privilegesIds": ["USER_BLOCK"]}],
        })
        info = await self.rooms.get_room_info("room")
        self.request.assert_awaited_once_with("GET", "/trs/room/v1/info", params={"roomId": "room"}, body=None)
        self.assertEqual((info.room_id, info.background, info.mic_mode, info.is_locked, info.hot_num),
                         ("room", "bg", "QUEUE", True, "321"))
        self.assertEqual((info.hourly_rank.rank, info.hourly_rank.distance_heat, info.event_cdn_state), (2, 90, "ON"))
        self.assertEqual((info.roles[0].role_id, info.roles[0].name, info.roles[0].privilege_ids),
                         (14001, "厅主", ["USER_BLOCK"]))

        self.reply({"roomId": "room", "hourlyRank": None, "roleList": None})
        info = await self.rooms.get_room_info("room")
        self.assertEqual((info.hourly_rank.rank, info.roles, info.event_cdn_state), (0, [], ""))

        for data, password in [("MTIzNDU2", "123456"), ("", ""), (None, "")]:
            self.reply(data)
            self.assertEqual(await self.rooms.get_room_password("room"), password)

    async def test_member_pages(self):
        for query, method, path, sent, data, expected in [
            (lambda: self.rooms.get_room_members("room"), "POST", "/trs/room/v1/livingList", {"page": 0},
             {"livingList": [{"uid": "u", "roleId": 1, "wealthLevel": 2, "contribution": 30, "tags": ["t"]}],
              "count": 9, "pageSize": 50}, (1, 2, "30", ["t"], 9, None)),
            (lambda: self.rooms.get_room_fans("room", 1), "POST", "/trs/room/v1/getFansList", {"page": 1, "type": 2},
             {"fansList": [{"uid": "u"}], "allCount": 8, "onlineCount": 3}, (None, None, None, [], 8, 3)),
            (lambda: self.rooms.get_room_fans("room", online_only=True), "POST", "/trs/room/v1/getFansList",
             {"page": 0, "type": 1}, {"fansList": [{"uid": "u"}]}, (None, None, None, [], 0, None)),
            (lambda: self.rooms.get_role_members("room"), "GET", "/trs/role/v1/nonAudience/users",
             {"page": 0, "hasDefaultRole": "false"}, {"roleList": [{"uid": "u", "roleId": 1}], "total": 1},
             (1, None, None, [], 1, None)),
        ]:
            with self.subTest(path=path, sent=sent):
                self.reply(data)
                page = await query()
                key, other = ("params", "body") if method == "GET" else ("body", "params")
                self.request.assert_awaited_once_with(
                    method, path, **{key: {"roomId": "room", **sent}, other: None}
                )
                member = page.members[0]
                self.assertEqual(member.uid, "u")
                self.assertEqual((member.role_id, member.wealth_level, member.contribution, member.tags,
                                  page.total_count, page.online_count), expected)

    async def test_user_rooms_are_queried_in_batches(self):
        self.request.side_effect = [
            {"status": True, "data": {"userRooms": {"u0": {"roomId": "room", "name": "厅"}, "u1": {"roomId": ""}, "u2": None}}},
            {"status": True, "data": {"userRooms": None}},
        ]
        uids = [f"u{i}" for i in range(41)]
        rooms = await self.rooms.get_user_rooms(uids)
        self.assertEqual({uid: room.name for uid, room in rooms.items()}, {"u0": "厅"})
        self.assertEqual([c.kwargs["body"]["uids"] for c in self.request.await_args_list], [uids[:40], uids[40:]])
        self.assertEqual(await self.rooms.get_user_rooms([]), {})

    async def test_user_state_blocks_and_ranks(self):
        self.reply({"roleId": 1, "isHigher": True, "isMuted": True, "mutedToLeft": 1700000000, "isLiving": True})
        state = await self.rooms.get_user_state("room", "u")
        self.request.assert_awaited_once_with(
            "POST", "/trs/role/v1/compare", params=None, body={"roomId": "room", "target": "u"}
        )
        self.assertEqual((state.is_higher, state.mic_muted, state.mic_muted_until, state.text_muted, state.in_room),
                         (True, True, 1700000000, False, True))

        self.reply([{"uid": "u", "name": "用户"}])
        self.assertEqual([(u.uid, u.name) for u in await self.rooms.get_room_blocks("room")], [("u", "用户")])

        for query, path in [(self.rooms.get_contribution_rank, "contribution"), (self.rooms.get_charm_rank, "charm")]:
            self.reply({"ranks": [{"uid": "u", "rank": 1, "val": 12000, "valFormat": "1.2万"}], "pageSize": 50})
            item, = await query("room", "week", 1)
            self.request.assert_awaited_once_with("GET", f"/trs/rank/v1/{path}", params={
                "roomId": "room", "page": 1, "cycleType": "week",
            }, body=None)
            self.assertEqual((item.uid, item.rank, item.value, item.value_text), ("u", 1, 12000, "1.2万"))

    async def test_mic_seats_queue_and_apply(self):
        self.reply([{"seatNo": 1, "uid": "u", "charm": 5, "disableVoiceTo": 1700000000}, {"seatNo": 2}])
        first, second = await self.rooms.get_mic_seats("room")
        self.assertEqual((first.seat_no, first.uid, first.charm, first.mic_muted_until), (1, "u", "5", 1700000000))
        self.assertEqual((second.seat_no, second.uid), (2, ""))

        self.reply([{"uid": "u", "wealthLevel": 4}])
        self.assertEqual([(m.uid, m.wealth_level) for m in await self.rooms.get_mic_queue("room")], [("u", 4)])
        self.reply(None)
        self.assertEqual(await self.rooms.get_mic_queue("room"), [])
        self.reply({})
        with self.assertRaises(OopzApiError):
            await self.rooms.get_mic_queue("room")

        for args, kwargs, body, data, expected in [
            ((), {}, {"specifiedSeat": False}, {"mod": 1}, (True, 0)),
            ((3,), {"token": "t"}, {"specifiedSeat": True, "seatNo": 3, "token": "t"}, {"mod": 0, "seatNo": 3}, (False, 3)),
        ]:
            self.reply(data)
            result = await self.rooms.apply_mic("room", *args, **kwargs)
            self.request.assert_awaited_once_with(
                "POST", "/trs/mic/v1/up/apply", params=None, body={"roomId": "room", **body}
            )
            self.assertEqual((result.in_queue, result.seat_no), expected)
