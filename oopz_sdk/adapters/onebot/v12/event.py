from __future__ import annotations

import time
from typing import Any
from uuid import uuid4

from oopz_sdk.config.constants import EVENT_PRIVATE_MESSAGE_DELETE
from oopz_sdk.models.event import Event, MessageDeleteEvent, MessageEvent, ChannelCreateEvent, ChannelDeleteEvent

from ..utils import private_recipient
from .message import alt_message, to_onebot_message
from .types import JsonDict, MessageRecord, MessageStore, OneBotSelf, make_ob_message_id, parse_oopz_timestamp


def to_onebot_event(
    event: Any,
    *,
    self_info: OneBotSelf,
    store: MessageStore,
    person_uid: str = "",
) -> JsonDict:
    """
    Oopz Event -> OneBot v12 Event。
    """
    person_uid = person_uid or self_info["user_id"]
    if isinstance(event, MessageEvent):
        return _message_event(event, self_info=self_info, store=store, person_uid=person_uid)

    if isinstance(event, MessageDeleteEvent):
        return _message_delete_event(
            event, self_info=self_info, store=store, person_uid=person_uid,
        )

    if isinstance(event, ChannelCreateEvent):
        return _create_channel_event(event, self_info=self_info)

    if isinstance(event, ChannelDeleteEvent):
        return _delete_channel_event(event, self_info=self_info)

    if isinstance(event, Event):
        return _generic_event(event, self_info=self_info)

    return _unknown_event(event, self_info=self_info)


def _message_event(
    event: MessageEvent,
    *,
    self_info: OneBotSelf,
    store: MessageStore,
    person_uid: str,
) -> JsonDict:
    msg = event.message

    detail_type = "private" if event.is_private else "channel"
    area = "" if event.is_private else msg.area
    author = msg.sender_id or store.get_author(msg.message_id, detail_type, area, msg.channel)

    ob_message_id = make_ob_message_id(
        oopz_message_id=msg.message_id,
        detail_type=detail_type,
        area=area,
        channel=msg.channel,
        # 私信 ID 按机器人和会话生成，收件人另存。
        target=self_info["user_id"] if event.is_private else "",
        user_id=author,
    )

    target = ""
    if event.is_private:
        target = msg.target or private_recipient(store, ob_message_id, author, person_uid)
    timestamp = parse_oopz_timestamp(msg.timestamp)
    store.save(
        MessageRecord(
            ob_message_id=ob_message_id,
            oopz_message_id=msg.message_id,
            detail_type=detail_type,
            area=area,
            channel=msg.channel,
            target=target,
            user_id=author,
            created_at=timestamp,
            raw=event.raw,
        )
    )

    segments = to_onebot_message(msg)
    payload: JsonDict = {
        "id": _event_id(event),
        "self": self_info,
        "time": timestamp,
        "type": "message",
        "detail_type": detail_type,
        "sub_type": "",
        "message_id": ob_message_id,
        "message": segments,
        "alt_message": alt_message(segments),
        "user_id": author,
        "original_message_id": msg.message_id,
        "original_event_name": event.event_name,
        "original_event_type": event.event_type,
    }

    if detail_type == "channel":
        payload["guild_id"] = msg.area
        payload["channel_id"] = msg.channel

    return payload


def _message_delete_event(
    event: MessageDeleteEvent,
    *,
    self_info: OneBotSelf,
    store: MessageStore,
    person_uid: str,
) -> JsonDict:
    private = event.event_type == EVENT_PRIVATE_MESSAGE_DELETE
    detail_type = "private" if private else "channel"
    area = "" if private else event.area
    author = event.person or store.get_author(event.message_id, detail_type, area, event.channel)
    ob_message_id = make_ob_message_id(
        oopz_message_id=event.message_id,
        detail_type=detail_type,
        area=area,
        channel=event.channel,
        target=self_info["user_id"] if private else "",
        user_id=author,
    )
    payload: JsonDict = {
        "id": _event_id(event),
        "self": self_info,
        "time": time.time(),
        "type": "notice",
        "detail_type": f"{detail_type}_message_delete",
        "sub_type": "",
        "message_id": ob_message_id,
        "original_message_id": event.message_id,
        "user_id": author,
        "original_event_name": event.event_name,
        "original_event_type": event.event_type,
        "extra": {
            "oopz_channel_id": event.channel,
            "oopz_user_id": author,
            "oopz_message_id": event.message_id,
        },
    }
    if private:
        payload["extra"]["oopz_target_id"] = private_recipient(store, ob_message_id, author, person_uid)
    else:
        # Oopz 只提供原作者，未提供撤回操作人。
        payload.update(guild_id=area, channel_id=event.channel, operator_id="")
        payload["extra"]["oopz_area_id"] = area
    return payload


def _create_channel_event(
    event: ChannelCreateEvent,
    *,
    self_info: OneBotSelf
) -> JsonDict:
    """
    Oopz ChannelCreateEvent -> OneBot v12 notice event。

    Oopz:
        area    -> guild_id
        channel -> channel_id

    OneBot:
        type        = notice
        detail_type = channel_create

    额外字段保留 Oopz 频道配置，方便上层框架使用。
    """
    return {
        "id": _event_id(event),
        "self": self_info,
        "time": time.time(),
        "type": "notice",
        "detail_type": "channel_create",
        "sub_type": "",
        "operator_id": "",
        "guild_id": event.area,
        "channel_id": event.channel,
        "channel_name": event.name,
        "channel_type": event.channel_type,
        # event.group_id 在 Oopz 侧是一个频道分组的概念，OneBot 侧没有对应概念，所以重命名为category
        "channel_category_id": event.group_id,
        "is_temp": event.is_temp,
        "secret": event.secret,
        "member_public": event.member_public,
        "voice_control_enabled": event.voice_control_enabled,
        "text_control_enabled": event.text_control_enabled,
        "voice_roles": event.voice_roles,
        "text_roles": event.text_roles,
        "accessible_roles": event.accessible_roles,
        "accessible_members": event.accessible_members,
        "access_control_enabled": event.access_control_enabled,
        "has_password": event.has_password,
        "max_member": event.max_member,
        "text_gap_second": event.text_gap_second,
        "voice_quality": event.voice_quality,
        "voice_delay": event.voice_delay,
        "original_event_name": event.event_name,
        "original_event_type": event.event_type
    }


def _delete_channel_event(
    event: ChannelDeleteEvent,
    *,
    self_info: OneBotSelf
) -> JsonDict:
    """
    Oopz ChannelDeleteEvent -> OneBot v12 notice event。

    Oopz:
        area    -> guild_id
        channel -> channel_id
        ack_id  -> 原始删除确认/事件 ID
    """
    return {
        "id": _event_id(event),
        "self": self_info,
        "time": time.time(),
        "type": "notice",
        "detail_type": "channel_delete",
        "sub_type": "",
        "operator_id": "",
        "guild_id": event.area,
        "channel_id": event.channel,
        "ack_id": event.ack_id,
        "original_event_name": event.event_name,
        "original_event_type": event.event_type
    }


def _generic_event(event: Event, *, self_info: OneBotSelf) -> JsonDict:
    return {
        "id": _event_id(event),
        "self": self_info,
        "time": time.time(),
        "type": "meta",
        "detail_type": f"oopz.{event.event_name}",
        "sub_type": "",
        "original_event_name": event.event_name,
        "original_event_type": event.event_type,
        "payload": event.model_dump(),
    }


def _unknown_event(payload: Any, *, self_info: OneBotSelf) -> JsonDict:
    return {
        "id": f"oopz.event.{uuid4().hex}",
        "self": self_info,
        "time": time.time(),
        "type": "meta",
        "detail_type": "oopz.unknown",
        "sub_type": "",
        "payload": payload,
    }


def _event_id(event: Event) -> str:
    for key in ("eventId", "event_id", "ackId", "id"):
        if value := event.raw.get(key):
            return f"oopz.event.{value}"
    # 同一条消息可以多次编辑，每次上报都要有独立的事件 ID。
    return f"oopz.event.{uuid4().hex}"
