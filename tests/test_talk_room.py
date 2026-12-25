import asyncio
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, call

from oopz_sdk import OopzApiError, OopzBot, TalkRoomMessageEvent, TalkRoomPresenceEvent
from oopz_sdk.client.ws import CloseInfo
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
