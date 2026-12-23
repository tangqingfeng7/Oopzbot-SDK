from __future__ import annotations

import logging
import time
from typing import Any

from oopz_sdk import OopzBot
from oopz_sdk.config.constants import EVENT_PRIVATE_MESSAGE_DELETE
from oopz_sdk.exceptions import OopzApiError, OopzConnectionError
from oopz_sdk.models.event import Event, MessageDeleteEvent, MessageEvent, FriendRequestEvent
from oopz_sdk.models.message import Message

from ..utils import private_recipient
from ..v12.types import MessageRecord, MessageStore
from .message import remap_mentions, to_v11_message
from .types import IdStore, JsonDict, make_group_source, parse_oopz_timestamp

logger = logging.getLogger(__name__)


async def to_v11_event(
    event: Any, *, self_id: str | int, ids: IdStore, bot: OopzBot, store: MessageStore,
) -> JsonDict:
    ids = ids.for_account(bot.config.person_uid, str(self_id))
    if isinstance(event, MessageEvent):
        payload = await _message_event(event, ids=ids, bot=bot, store=store)
    elif isinstance(event, MessageDeleteEvent):
        payload = _delete_event(event, ids=ids, store=store)
    elif isinstance(event, FriendRequestEvent):
        payload = _friend_request_event(event, ids=ids)
    else:
        payload = {"time": int(time.time()), "post_type": "meta_event", "meta_event_type": "oopz"}
        if isinstance(event, Event):
            payload.update(
                sub_type=event.event_name, oopz_event_name=event.event_name,
                oopz_event_type=event.event_type, payload=event.model_dump(),
            )
    payload["self_id"] = ids.login_id
    return payload


async def _message_event(
    event: MessageEvent, *, ids: IdStore, bot: OopzBot, store: MessageStore,
) -> JsonDict:
    msg = event.message

    user_ob_id = ids.user_id(msg.sender_id)
    message_ob_id = ids.message_id(
        area=msg.area, channel=msg.channel, message_id=msg.message_id, private=event.is_private,
    )
    nickname = ""
    if msg.sender_id:
        try:
            nickname = (await bot.person.get_person_info(msg.sender_id)).name
        except (OopzApiError, OopzConnectionError):
            logger.debug("无法读取消息发送者昵称", exc_info=True)
    payload: JsonDict = {
        "time": parse_oopz_timestamp(msg.timestamp),
        "post_type": "message",
        "message_type": "private" if event.is_private else "group",
        "sub_type": "friend" if event.is_private else "normal",
        "message_id": message_ob_id,
        "user_id": user_ob_id,
        "message": to_v11_message(msg, ids=ids),
        "raw_message": msg.plain_text or msg.text or msg.content,
        "font": 0,
        "sender": {"user_id": user_ob_id, "nickname": nickname},
        "extra": {
            "oopz_channel_id": msg.channel,
            "oopz_user_id": msg.sender_id,
            "oopz_message_id": msg.message_id,
        },
    }
    if event.is_private:
        payload["extra"]["oopz_target_id"] = msg.target or private_recipient(
            store, message_ob_id, msg.sender_id, ids.person_uid,
        )
    else:
        payload["extra"]["oopz_area_id"] = msg.area
        payload["group_id"] = ids.create_id(make_group_source(area=msg.area, channel=msg.channel or msg.area)).number
    if msg.reference_message_id:
        ref_id = _reference_id(event, ids, store)
        if ref_id is not None:
            payload["message"].insert(0, {"type": "reply", "data": {"id": ref_id}})
    return payload


def _reference_id(event: MessageEvent, ids: IdStore, store: MessageStore) -> str | None:
    """NoneBot 收到 reply 后会调用 get_msg，只上报有可读原文的引用。"""
    msg = event.message
    ref_id = str(ids.message_id(
        area=msg.area, channel=msg.channel, message_id=msg.reference_message_id, private=event.is_private,
    ))
    original = store.get(ref_id)
    has_content = False
    if original is not None:
        has_content = isinstance(original.raw.get("message"), list)
        if has_content and original.user_id and (not event.is_private or original.target):
            return ref_id
    if not msg.reference_message:
        return ref_id if has_content else None

    ref = Message.from_api(msg.reference_message)
    if original is None:
        original = MessageRecord(
            ob_message_id=ref_id, oopz_message_id=msg.reference_message_id,
            detail_type="private" if event.is_private else "group", area="" if event.is_private else msg.area,
            channel=msg.channel, created_at=parse_oopz_timestamp(ref.timestamp),
        )
    # 编辑通知可能先到。引用快照只补缺失的信息，保留已编辑的正文。
    author = original.user_id or ref.sender_id
    target = original.target
    if event.is_private and not target:
        target = ref.target or (ids.person_uid if author and author != ids.person_uid else "")
    if has_content and (author, target) == (original.user_id, original.target):
        return ref_id
    original.user_id, original.target = author, target
    if not has_content:
        original.raw["message"] = remap_mentions(to_v11_message(ref, ids=ids), ids.login_id, ids.member_id)
    store.save(original)
    return ref_id


def _delete_event(event: MessageDeleteEvent, *, ids: IdStore, store: MessageStore) -> JsonDict:
    user_ob_id = ids.user_id(event.person)
    private = event.event_type == EVENT_PRIVATE_MESSAGE_DELETE
    message_ob_id = ids.message_id(
        area=event.area, channel=event.channel, message_id=event.message_id, private=private,
    )

    if private:
        return {
            "time": int(time.time()),
            "post_type": "notice",
            "notice_type": "friend_recall",
            "user_id": user_ob_id,
            "message_id": message_ob_id,
            "extra": {
                "oopz_user_id": event.person,
                "oopz_target_id": private_recipient(store, message_ob_id, event.person, ids.person_uid),
                "oopz_message_id": event.message_id,
                "oopz_channel_id": event.channel,
            },
        }

    group_ob_id = ids.create_id(
        make_group_source(area=event.area, channel=event.channel or event.area)
    ).number

    return {
        "time": int(time.time()),
        "post_type": "notice",
        "notice_type": "group_recall",
        "group_id": group_ob_id,
        "user_id": user_ob_id,
        "operator_id": 0,  # Oopz 只提供原作者，未提供撤回操作人。
        "message_id": message_ob_id,
        "extra": {
            "oopz_area_id": event.area,
            "oopz_channel_id": event.channel,
            "oopz_user_id": event.person,
            "oopz_message_id": event.message_id,
        },
    }


def _friend_request_event(event: FriendRequestEvent, *, ids: IdStore) -> JsonDict:
    return {
        "time": int(time.time()),
        "post_type": "request",
        "request_type": "friend",
        "user_id": ids.user_id(event.person),
        "comment": event.name or "",
        "flag": f"oopz_friend_request:{event.friend_request_id}:{event.person}",
        "extra": {
            "oopz_friend_request_id": event.friend_request_id,
            "oopz_user_id": event.person,
            "oopz_name": event.name,
            "oopz_type": event.type,
            "oopz_avatar": event.avatar,
        },
    }
