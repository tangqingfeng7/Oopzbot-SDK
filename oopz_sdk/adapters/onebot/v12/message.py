from __future__ import annotations

from typing import Any, Iterator, Mapping

from oopz_sdk.models.message import MentionInfo, Message
from oopz_sdk.models.segment import Image, Mention, MentionAll, Text

from .types import SendParts
from ..utils import InvalidSegment, id_text, image_from_data, image_to_data, segment_fields


def to_onebot_message(
    oopz_message: Message, *, self_alias: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """将 Oopz 消息段转换为 OneBot v12 消息段。"""
    segments: list[dict[str, Any]] = []
    for seg in oopz_message.segments:
        if isinstance(seg, Text):
            if seg.text:
                segments.append({"type": "text", "data": {"text": seg.text}})
        elif isinstance(seg, Mention):
            uid = self_alias.get(seg.person, seg.person) if self_alias else seg.person
            segments.append({"type": "mention", "data": {"user_id": uid}})
        elif isinstance(seg, MentionAll):
            segments.append({"type": "mention_all", "data": {}})
        elif isinstance(seg, Image):
            segments.append({"type": "image", "data": image_to_data(seg, "file_id")})
        else:
            segments.append({"type": "text", "data": {"text": str(seg)}})
    return segments


def _segments(message: list[Mapping[str, Any]]) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """发送和纯文本预览使用相同的提及别名。"""
    if not isinstance(message, list):
        raise ValueError("message must be text or a segment list")
    for seg in message:
        kind, data = segment_fields(seg)
        if kind == "at_all" or (kind == "at" and data.get("qq") == "all"):
            kind = "mention_all"
        elif kind in ("mention", "at"):
            key = "user_id" if kind == "mention" else "qq"
            uid = id_text(data.get(key))
            if not uid:
                raise InvalidSegment(f"{kind} requires {key}")
            kind, data = "mention", {"user_id": uid}
        yield kind, data


def from_onebot_message(
    message: str | list[Mapping[str, Any]], *, self_alias: Mapping[str, str] | None = None,
) -> SendParts:
    """
    OneBot v12 message -> Oopz send_message(*parts) 参数。
    """
    if isinstance(message, str):
        return SendParts(
            parts=[message],
            mention_list=[],
            is_mention_all=False,
            reference_message_id=None,
        )

    parts: list[Any] = []
    mentions: list[str] = []
    is_mention_all = False
    reference_message_id: str | None = None

    for seg_type, data in _segments(message):
        if seg_type == "text":
            text = data["text"]
            if text:
                parts.append(text)
            continue

        if seg_type == "mention_all":
            is_mention_all = True
            parts.append(MentionAll().to_message_text())
            continue

        if seg_type == "mention":
            user_id = data["user_id"]
            if self_alias:
                user_id = self_alias.get(user_id, user_id)
            parts.append(Mention(user_id).to_message_text())
            mentions.append(user_id)
            continue

        if seg_type == "reply":
            if reference_message_id is not None:
                raise InvalidSegment("message can only contain one reply")
            reference_message_id = id_text(data.get("message_id"))
            if not reference_message_id:
                raise InvalidSegment("reply requires message_id")
            continue

        if seg_type == "image":
            parts.append(image_from_data(data, "file_id"))
            continue

        # 未支持的 segment 不丢弃，降级成文本
        parts.append(f"[{seg_type}:{dict(data)}]")

    return SendParts(
        parts=parts,
        mention_list=[MentionInfo(person=uid) for uid in dict.fromkeys(mentions)],
        is_mention_all=is_mention_all,
        reference_message_id=reference_message_id,
    )


def alt_message(message: str | list[Mapping[str, Any]]) -> str:
    if isinstance(message, str):
        return message

    result: list[str] = []

    for seg_type, data in _segments(message):
        if seg_type == "text":
            result.append(data["text"])
        elif seg_type == "mention_all":
            result.append("@全体成员")
        elif seg_type == "mention":
            result.append(f"@{data['user_id']}")
        elif seg_type == "image":
            result.append("[图片]")
        elif seg_type == "reply":
            continue
        else:
            result.append(f"[{seg_type}]")

    return "".join(result)
