"""消息动作的离线回归测试，期望值来自 Oopz 网页端实际发出的请求和收到的事件。"""

import json
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from oopz_sdk import OopzBot
from oopz_sdk.adapters.onebot.v11.adapter import OneBotV11Adapter
from oopz_sdk.adapters.onebot.v11.types import make_user_source
from oopz_sdk.adapters.onebot.v12.adapter import OneBotV12Adapter
from oopz_sdk.events.parser import EventParser
from oopz_sdk.models import Message, UserInfo
from oopz_sdk.models.message import MentionInfo
from oopz_sdk.models.segment import Mention, MentionAll
from oopz_sdk.testing.factories import make_config
from oopz_sdk.transport.http import HttpResponse

MENTION_U1 = [{"person": "u1", "isBot": False, "botType": "", "offset": -1}]


def _response(data) -> HttpResponse:
    text = json.dumps({"status": True, "data": data})
    return HttpResponse(status_code=200, headers={}, content=text.encode(), text=text)


class MessageActionsTest(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        # Windows 下 sqlite 连接未关闭时删不掉文件，忽略清理错误
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db_path = Path(tmp.name) / "onebot.sqlite3"
        self.bot = OopzBot(make_config())
        self.bot.messages.transport.request = AsyncMock(
            return_value=_response({"messageId": "m1", "timestamp": "1"})
        )

    def last_body(self) -> dict:
        return self.bot.messages.transport.request.await_args.kwargs["body"]

    async def test_mention_segments_fill_mention_fields(self) -> None:
        await self.bot.messages.send_message(Mention("u1"), "hi", Mention("u1"), area="a", channel="c")
        message = self.last_body()["message"]
        assert message["mentionList"] == MENTION_U1
        assert message["isMentionAll"] is False

        await self.bot.messages.send_message(MentionAll(), "all", area="a", channel="c")
        message = self.last_body()["message"]
        assert message["mentionList"] == []
        assert message["isMentionAll"] is True

    async def test_explicit_mention_is_kept_and_not_duplicated(self) -> None:
        given = [MentionInfo.from_api({"person": "u1", "isBot": True, "botType": "X"})]
        await self.bot.messages.send_message(Mention("u1"), area="a", channel="c", mention_list=given)
        assert self.last_body()["message"]["mentionList"] == [
            {"person": "u1", "isBot": True, "botType": "X", "offset": -1}
        ]
        assert len(given) == 1

    async def test_channel_reaction_types_and_anchor(self) -> None:
        self.bot.messages.transport.request.return_value = _response(True)
        await self.bot.messages.add_channel_reaction("m1", "a", "c", "😙", anchor="author")
        body = self.last_body()
        assert (body["type"], body["anchor"], body["target"]) == ("REPLY", "author", "")

        await self.bot.messages.withdraw_channel_reaction("m1", "a", "c", "😙")
        body = self.last_body()
        assert (body["type"], body["anchor"]) == ("WITHDRAWN", "")

    async def test_onebot_v12_sends_mentions(self) -> None:
        adapter = OneBotV12Adapter(self.bot, self_id="self", db_path=self.db_path)
        await adapter.send_message({
            "detail_type": "channel", "guild_id": "a", "channel_id": "c",
            "message": [{"type": "mention", "data": {"user_id": "u1"}}, {"type": "text", "data": {"text": "hi"}}],
        })
        assert self.last_body()["message"]["mentionList"] == MENTION_U1

    async def test_onebot_v11_sends_mentions(self) -> None:
        adapter = OneBotV11Adapter(self.bot, "self", db_path=self.db_path)
        qq = adapter.ids.createId(make_user_source("u1")).number
        message = [{"type": "at", "data": {"qq": str(qq)}}, {"type": "text", "data": {"text": "hi"}}]

        await adapter.send_group_msg({
            "group_id": 1, "oopz_area_id": "a", "oopz_channel_id": "c", "message": message,
        })
        assert self.last_body()["message"]["mentionList"] == MENTION_U1

        self.bot.messages.open_private_session = AsyncMock(return_value=type("S", (), {"session_id": "s"})())
        await adapter.send_private_msg({"user_id": qq, "message": message})
        assert self.last_body()["message"]["mentionList"] == MENTION_U1

    async def test_update_introduction_clears_own_profile_cache(self) -> None:
        uid = self.bot.config.person_uid
        responses = iter([{"uid": uid, "introduction": "old"}, None, {"uid": uid, "introduction": "new"}])
        self.bot.person.transport.request = AsyncMock(side_effect=lambda *a, **k: _response(next(responses)))

        assert (await self.bot.person.get_self_detail()).introduction == "old"
        assert (await self.bot.person.update_self_introduction("new")).ok
        assert (await self.bot.person.get_self_detail()).introduction == "new"

    async def test_onebot_private_recall_matches_message_id(self) -> None:
        data = {"target": "me", "channel": "session", "messageId": "1", "person": "friend", "text": "hi"}
        message = EventParser().parse(
            {"event": 7, "body": json.dumps({"type": "TEXT", "data": json.dumps(data)})}
        )
        recall = EventParser().parse(
            {"event": 6, "body": json.dumps({"person": "friend", "channel": "session", "messageId": "1"})}
        )
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo.from_api({"uid": "friend"}))

        for adapter in (
            OneBotV11Adapter(self.bot, "me", db_path=self.db_path),
            OneBotV12Adapter(self.bot, self_id="me", db_path=self.db_path.with_name("v12.sqlite3")),
        ):
            with self.subTest(adapter=type(adapter).__name__):
                sent = await adapter.emit_event(message)
                recalled = await adapter.emit_event(recall)
                self.assertEqual(sent["message_id"], recalled["message_id"])


def test_custom_sticker_message_keeps_image() -> None:
    message = Message.from_api({
        "type": "STICKER", "messageId": "m", "text": "", "attachments": None, "areaCount": 2,
        "animated": False, "id": "s1", "fileKey": "/im/x.webp", "url": "https://example.test/x.webp",
    })
    assert (message.sticker_id, message.file_key, message.url) == (
        "s1", "/im/x.webp", "https://example.test/x.webp",
    )


def test_history_sticker_is_read_from_attachment(caplog) -> None:
    message = Message.from_api({
        "type": "STICKER", "messageId": "m", "text": "", "attachments": [{
            "attachmentType": "STICKER", "fileKey": "/im/x.webp", "fileSize": 0, "hash": "",
            "url": "https://example.test/x.webp", "width": 0, "height": 0, "displayName": "",
            "animated": True, "stickerId": "s1", "previewFileKey": "",
        }],
    })
    assert (message.sticker_id, message.file_key, message.url, message.animated) == (
        "s1", "/im/x.webp", "https://example.test/x.webp", True,
    )
    assert message.attachments == []
    assert not caplog.records


def test_recall_event_person_is_message_author() -> None:
    body = {"area": "a", "channel": "c", "messageId": "m", "person": "author",
            "isMentionAll": False, "mentionList": None}
    event = EventParser().parse({"time": "1", "event": 8, "body": json.dumps(body)})
    assert (event.event_name, event.person, event.mention_list) == ("recall", "author", [])


def test_private_message_and_recall_events() -> None:
    data = {
        "target": "me", "area": "", "areaPage": "", "channel": "session", "type": "TEXT",
        "clientMessageId": "2", "messageId": "1", "timestamp": "1797142258897362", "person": "friend",
        "platform": "", "content": "hello", "text": "hello", "versionLimit": 0, "editTime": 0,
        "topTime": "0", "cards": None, "mentionList": [], "isMentionAll": False, "senderIsBot": False,
        "senderBotType": "", "styleTags": [], "referenceMessageId": None, "referenceMessage": None,
        "fraudWarning": False,
    }
    body = {"type": "TEXT", "data": json.dumps(data)}
    sent = EventParser().parse({"time": "1", "event": 7, "body": json.dumps(body)})
    assert (sent.event_name, sent.is_private) == ("message.private", True)
    message = sent.message
    assert (message.sender_id, message.target, message.channel, message.area, message.text) == (
        "friend", "me", "session", "", "hello",
    )

    # 私信编辑的 body 只有 data，没有 type
    data.update(content="edited", text="edited", editTime=1797142279171954)
    edited = EventParser().parse({"time": "1", "event": 56, "body": json.dumps({"data": json.dumps(data)})})
    assert (edited.event_name, edited.is_private) == ("message.private.edit", True)
    assert (edited.message.text, edited.message.edit_time) == ("edited", 1797142279171954)

    # 私信撤回只下发这三个字段
    body = {"person": "friend", "channel": "session", "messageId": "1"}
    recall = EventParser().parse({"time": "1", "event": 6, "body": json.dumps(body)})
    assert (recall.event_name, recall.person, recall.channel, recall.message_id, recall.area) == (
        "recall.private", "friend", "session", "1", "",
    )


def test_history_mentions_recover_person_from_text() -> None:
    first, second = "a" * 32, "b" * 32
    blank = {"person": "", "isBot": False, "botType": "", "offset": 0}
    text = f"(met)All(met) (met){first}(met) (met){first}(met) (met){second}(met)"
    message = Message.from_api({"messageId": "1", "text": text, "mentionList": [blank, blank, blank]})
    assert [m.person for m in message.mention_list] == [first, second, ""]
    assert [s.person for s in message.segments if isinstance(s, Mention)] == [first, first, second]

    # 服务端没有声明艾特时，正文里的标记仍按普通文字处理
    plain = Message.from_api({"messageId": "1", "text": f"(met){first}(met)", "mentionList": []})
    assert not any(isinstance(s, Mention) for s in plain.segments)
