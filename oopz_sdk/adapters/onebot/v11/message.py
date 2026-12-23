from __future__ import annotations

import re
from typing import Any, Iterator, Mapping, NamedTuple

from oopz_sdk.models.message import Message
from oopz_sdk.models.segment import Image, Mention, MentionAll, Text

from .types import IdStore, require_int
from ..utils import InvalidSegment, id_text, image_from_data, image_to_data, segment_fields

CQ_RE = re.compile(r"\[CQ:(?P<type>\w+)(?P<params>(?:,[^\]]*)?)\]")


class Reply(NamedTuple):
    message_id: int


def to_v11_message(message: Message, *, ids: IdStore | None = None) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for seg in message.segments:
        if isinstance(seg, Text):
            result.append({"type": "text", "data": {"text": seg.text}})
        elif isinstance(seg, Mention):
            qq: str | int = seg.person
            if ids is not None:
                qq = ids.user_id(seg.person)
            result.append({"type": "at", "data": {"qq": qq}})
        elif isinstance(seg, MentionAll):
            result.append({"type": "at", "data": {"qq": "all"}})
        elif isinstance(seg, Image):
            result.append({"type": "image", "data": image_to_data(seg, "file")})
    if not result:
        result.append({"type": "text", "data": {"text": ""}})
    return result


def remap_mentions(segments: list[dict[str, Any]], source: int, target: int) -> list[dict[str, Any]]:
    """消息库使用固定成员号，OneBot 接口使用当前登录号。"""
    old = str(source)
    return [
        {**seg, "data": {**seg["data"], "qq": target}}
        if seg["type"] == "at" and str(seg["data"]["qq"]) == old else seg
        for seg in segments
    ]


def message_segments(message: Any, *, auto_escape: bool = False) -> list[dict[str, Any]]:
    """发送、快速回复和消息存储共用同一种消息段格式。"""
    if isinstance(message, str):
        if auto_escape:
            return [{"type": "text", "data": {"text": message}}]
        return list(_cq_segments(message))
    if isinstance(message, Mapping):
        return [dict(message)]
    if isinstance(message, list):
        return message
    raise ValueError("message must be text, a segment or a segment list")


def from_v11_segment(segment: Mapping[str, Any]) -> str | Reply | Mention | MentionAll | Image:
    kind, data = segment_fields(segment)
    if kind == "text":
        return data["text"]
    if kind == "reply":
        return Reply(require_int(data, "id"))
    if kind == "at":
        qq = id_text(data.get("qq"))
        if not qq:
            raise InvalidSegment("at segment requires qq")
        return MentionAll() if qq == "all" else Mention(qq)
    if kind == "image":
        return image_from_data(data, "file")
    return f"[{kind}:{dict(data)}]"


def from_v11_message(message: str | Mapping[str, Any] | list[Mapping[str, Any]]) -> list[Any]:
    return [from_v11_segment(seg) for seg in message_segments(message)]


def _unescape(value: str) -> str:
    return value.replace("&#44;", ",").replace("&#91;", "[").replace("&#93;", "]").replace("&amp;", "&")


def _cq_segments(text: str) -> Iterator[dict[str, Any]]:
    # 先识别消息段，再还原每段文字，避免把转义后的字面文本当成提及。
    pos = 0
    for m in CQ_RE.finditer(text):
        if m.start() > pos:
            yield {"type": "text", "data": {"text": _unescape(text[pos:m.start()])}}
        seg_type = m.group("type")
        if seg_type in ("at", "image", "reply"):
            yield {"type": seg_type, "data": _parse_cq_params(m.group("params"))}
        else:
            yield {"type": "text", "data": {"text": m.group(0)}}
        pos = m.end()
    if pos < len(text):
        yield {"type": "text", "data": {"text": _unescape(text[pos:])}}


def _parse_cq_params(raw: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in raw.split(","):
        key, sep, value = item.partition("=")
        if sep:
            result[key] = _unescape(value)
    return result
