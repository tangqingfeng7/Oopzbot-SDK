import asyncio
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, call

from oopz_sdk import OopzApiError, OopzBot, TalkRoomMessageEvent, TalkRoomPresenceEvent
from oopz_sdk.client.ws import CloseInfo
from oopz_sdk.testing.factories import make_config


class TalkRoomTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = OopzBot(make_config())
        self.rooms = self.bot.talk_rooms
        self.profile_request = AsyncMock(return_value={"uid": "person", "pid": "123"})
        self.bot.person._request_data = self.profile_request
        self.items = [{"itemType": "AREA", "id": "area"}]
        self.request = AsyncMock(return_value={"status": True, "data": self.items})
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
            call("GET", "/trs/subscribe/v1/list", params=None, body=None),
            call("POST", "/trs/room/v1/enter", body={
                "roomId": "room", "pid": "123", "password": "", "needSign": True, "followType": "normal",
            }),
            call("POST", "/trs/room/v1/exit", body={"roomId": "room"}),
            call("POST", "/trs/subscribe/v1/cancel", body={"roomId": "room"}),
        ])

    async def test_leave_preserves_existing_account_subscription(self):
        self.items.append({"itemType": "TALKROOM", "id": "room"})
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
            "/trs/subscribe/v1/list", "/trs/room/v1/enter", "/trs/room/v1/exit",
        ])

    async def test_talk_room_and_area_subscriptions_are_independent(self):
        self.bot.config.auto_subscribe_joined_areas = True
        self.bot.areas.get_joined_areas = AsyncMock(return_value=[SimpleNamespace(area_id="area")])
        await self.rooms.join("room")
        await self.bot.ws.on_open()
        packets = [c.args[0] for c in self.send.await_args_list]
        self.assertEqual({p["event"]: json.loads(p["body"]) for p in packets}, {
            248: {"roomIds": ["room"], "type": 1, "uid": "person"},
            249: {"areas": ["area"], "type": 1, "uid": "person"},
        })

    async def test_rejected_entry_does_not_subscribe_or_exit(self):
        await self.bot.ws.on_open()
        self.request.side_effect = [{"status": True, "data": []}, OopzApiError("进厅失败")]
        with self.assertRaises(OopzApiError):
            await self.rooms.join("room")
        await self.rooms.leave()
        self.assertIsNone(self.rooms.room_id)
        self.send.assert_not_awaited()
        self.assertEqual(self.request.await_count, 2)

    async def test_failed_subscription_rolls_back_entry(self):
        await self.bot.ws.on_open()
        self.send.side_effect = ConnectionError("连接已断开")
        with self.assertRaises(ConnectionError):
            await self.rooms.join("room")
        self.assertIsNone(self.rooms.room_id)
        self.assertEqual([c.args[1] for c in self.request.await_args_list[-2:]], [
            "/trs/room/v1/exit", "/trs/subscribe/v1/cancel",
        ])

    async def test_failed_cancel_can_be_retried_without_second_exit(self):
        await self.bot.ws.on_open()
        await self.rooms.join("room")
        self.request.side_effect = [{"status": True}, OopzApiError("取消失败"), {"status": True}]
        with self.assertRaises(OopzApiError):
            await self.rooms.leave()
        self.assertIsNone(self.rooms.room_id)
        await self.rooms.leave()
        self.assertEqual([body["type"] for body in self.subscriptions()], [1, 0])
        self.assertEqual([c.args[1] for c in self.request.await_args_list[-3:]], [
            "/trs/room/v1/exit", "/trs/subscribe/v1/cancel", "/trs/subscribe/v1/cancel",
        ])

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
