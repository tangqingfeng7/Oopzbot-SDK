"""按 Oopz 网页端（app version 91628）实际返回的结构做的离线回归测试。"""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from oopz_sdk import models
from oopz_sdk.events.parser import EventParser
from oopz_sdk.models.event import (
    ArticleInteractionEvent,
    ArticleStatusEvent,
    ChannelCreateEvent,
    ChannelDeleteEvent,
    MessageTopEvent,
    ScreenShareEvent,
    VoiceChannelMoveEvent,
)
from oopz_sdk.services.channel import Channel
from oopz_sdk.services.person import Person
from oopz_sdk.state.cache import CacheStore


class _Recorder:
    def __init__(self, response):
        self.response = response
        self.calls = []

    async def __call__(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        return self.response


def _service(cls, response):
    service = object.__new__(cls)
    service._request_data = _Recorder(response)
    service.cache = CacheStore(None)
    return service


def _event(event: int, body: dict):
    return EventParser().parse({"time": "1", "event": event, "body": json.dumps(body)})


def test_subscriptions_split_areas_and_talk_rooms() -> None:
    area = {
        "id": "a1", "code": "1", "name": "域", "avatar": "", "owner": "u1",
        "groupID": "", "groupName": "", "itemType": "AREA", "areaLevel": 2,
    }
    room = {
        "id": "r1", "code": "1234", "name": "语音厅", "avatar": "https://example.com/a.png", "owner": "u2",
        "groupID": "", "groupName": "", "itemType": "TALKROOM", "areaLevel": 0,
    }
    service = _service(Person, [room, area, {"id": "x1", "name": "其它", "itemType": "ROOM"}])

    result = asyncio.run(service.get_subscriptions())

    assert [call[:2] for call in service._request_data.calls] == [("GET", "/trs/subscribe/v1/list")]
    assert result.areas == [models.JoinedAreaInfo(area_id="a1", code="1", name="域", owner="u1", level=2)]
    assert result.talk_rooms == [models.SubscribedTalkRoom(
        room_id="r1", code="1234", name="语音厅", avatar="https://example.com/a.png", owner="u2",
    )]


def test_unreadable_talk_room_does_not_hide_areas(caplog) -> None:
    service = _service(Person, [
        {"id": None, "name": "缺少 ID", "itemType": "TALKROOM"},
        {"id": "r1", "name": "短号类型不对", "code": 1234, "itemType": "TALKROOM"},
        {"id": "r2", "name": "语音厅", "itemType": "TALKROOM"},
        {"id": "a1", "name": "域", "owner": "u1", "itemType": "AREA"},
    ])

    with caplog.at_level(logging.WARNING, logger="oopz_sdk.services.person"):
        result = asyncio.run(service.get_subscriptions())

    assert [area.area_id for area in result.areas] == ["a1"]
    assert [room.room_id for room in result.talk_rooms] == ["r2"]
    assert len(caplog.records) == 2
    assert "r1" in caplog.text


@pytest.mark.parametrize("channel_type, max_member", [("TEXT", None), ("VOICE", 100), ("ARTICLE", None)])
def test_create_channel_body_matches_web_client(channel_type, max_member) -> None:
    service = _service(Channel, {"id": "c1", "type": channel_type, "areaId": "a1", "groupId": "g1"})

    asyncio.run(service.create_channel("a1", "name", "g1", channel_type))

    body = service._request_data.calls[0][2]["body"]
    assert body["vender"] == "TR"
    assert body.get("maxMember") == max_member


@pytest.mark.parametrize("code", [25, 64])
def test_channel_create_events(code) -> None:
    event = _event(code, {"area": "a1", "channel": "c1", "name": "n", "type": "TEXT", "textRoles": None})
    assert isinstance(event, ChannelCreateEvent)
    assert (event.event_name, event.area, event.channel, event.channel_type) == (
        "channel.create", "a1", "c1", "TEXT",
    )


def test_channel_delete_event() -> None:
    event = _event(15, {"type": "", "area": "a1", "isNoPeople": False, "channel": "c1"})
    assert isinstance(event, ChannelDeleteEvent)
    assert (event.event_name, event.area, event.channel) == ("channel.delete", "a1", "c1")


def test_voice_move_event() -> None:
    event = _event(13, {"area": "a1", "from": "c1", "to": "c2", "type": "MOVE_USER"})
    assert isinstance(event, VoiceChannelMoveEvent)
    assert (event.event_name, event.area, event.from_channel, event.to_channel, event.type) == (
        "voice.move", "a1", "c1", "c2", "MOVE_USER",
    )


def test_message_top_events() -> None:
    body = {"area": "a1", "areaPage": "", "channel": "c1", "messageId": "m1"}
    top = _event(30, {**body, "type": "TOP", "message": {"messageId": "m1", "text": "hi"}})
    cancel = _event(30, {**body, "type": "CANCEL_TOP", "message": None})

    assert isinstance(top, MessageTopEvent)
    assert (top.event_name, top.type, top.message["text"]) == ("message.top", "TOP", "hi")
    assert (cancel.type, cancel.message_id, cancel.message) == ("CANCEL_TOP", "m1", None)


def test_screen_share_events() -> None:
    body = {"area": "a1", "channel": "c1", "uid": "u1", "peopleLimit": 20, "screenType": "PRO"}
    opened = _event(33, {**body, "state": "OPEN", "framerate": "60帧", "dimensions": "1080p"})
    closed = _event(33, {**body, "state": "CLOSE", "framerate": "", "dimensions": ""})

    for event in (opened, closed):
        assert isinstance(event, ScreenShareEvent)
        assert event.event_name == "voice.screen_share"
        assert (event.area, event.channel, event.uid) == ("a1", "c1", "u1")
        assert (event.people_limit, event.screen_type) == (20, "PRO")
    assert (opened.state, opened.dimensions, opened.framerate) == ("OPEN", "1080p", "60帧")
    assert (closed.state, closed.dimensions, closed.framerate) == ("CLOSE", "", "")


def test_article_status_events() -> None:
    body = {"areaId": "a1", "channelId": "c1", "articleId": "p1", "state": "PUBLISHED"}
    audit = _event(103, {**body, "title": "标题"})
    status = _event(105, body)

    assert isinstance(audit, ArticleStatusEvent) and isinstance(status, ArticleStatusEvent)
    assert (audit.event_name, audit.title) == ("article.audit", "标题")
    assert (status.event_name, status.title) == ("article.status", "")
    for event in (audit, status):
        assert (event.area, event.channel, event.article_id, event.state) == ("a1", "c1", "p1", "PUBLISHED")


def test_article_interaction_event() -> None:
    event = _event(104, {
        "interactionId": "6081", "actorUid": "u2", "action": 3, "areaId": "a1", "channelId": "c1",
        "articleId": "p1", "articleTitle": "标题", "articleCover": "/cover.webp",
        "commentId": "m1", "commentContent": "hello", "createdAt": "1797152033507",
    })

    assert isinstance(event, ArticleInteractionEvent)
    assert event.event_name == "article.interaction"
    assert (event.actor_uid, event.action, event.area, event.channel) == ("u2", 3, "a1", "c1")
    assert (event.interaction_id, event.article_id, event.article_title, event.article_cover) == (
        "6081", "p1", "标题", "/cover.webp",
    )
    assert (event.comment_id, event.comment_content, event.created_at) == ("m1", "hello", "1797152033507")

    numeric = _event(104, {"interactionId": 6081, "action": 1, "createdAt": 1797152033507})
    assert (numeric.interaction_id, numeric.created_at) == ("6081", "1797152033507")


def test_new_response_fields() -> None:
    profile = models.Profile.from_api({"uid": "u", "memberLevel": 1, "isRobot": True, "gender": None})
    assert (profile.member_level, profile.is_robot, profile.gender) == (1, True, 0)
    assert models.UserInfo.from_api({"uid": "u", "isRobot": True}).is_robot is True
    info = models.AreaInfo.from_api({"id": "a", "areaLevel": 2, "playmateAreaInfo": None})
    assert (info.area_level, info.playmate_area_info) == (2, None)
    assert models.AreaMembersPage.from_api({"members": [], "syncMode": "poll"}).sync_mode == "poll"
    assert models.Message.from_api({"platform": "web", "fraudWarning": True}).fraud_warning is True


@pytest.mark.parametrize("model", [models.AreaInfo, models.AreaUserDetail])
def test_mute_expiry_accepts_integer_timestamp(model) -> None:
    muted = model.from_api({"disableTextTo": 1797151117000, "disableVoiceTo": "1797151126000"})
    assert (muted.disable_text_to, muted.disable_voice_to) == ("1797151117000", "1797151126000")
    normal = model.from_api({"disableTextTo": None, "disableVoiceTo": None})
    assert (normal.disable_text_to, normal.disable_voice_to) == (None, None)
