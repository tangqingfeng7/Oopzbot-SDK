from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Iterator, Mapping

from oopz_sdk.models.message import Message
from oopz_sdk.models.segment import Image, Mention, MentionAll, Text

from .types import IdStore
from ..utils import InvalidSegment, image_from_data, image_to_data, segment_fields

CQ_RE = re.compile(r"\[CQ:(?P<type>\w+)(?P<params>(?:,[^\]]*)?)\]")


@dataclass(slots=True)
class V11SendParts:
    parts: list[Any]
    mention_list: list[str]
    is_mention_all: bool = False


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


def from_v11_message(message: str | Mapping[str, Any] | list[Mapping[str, Any]]) -> V11SendParts:
    segments: Iterable[Mapping[str, Any]]
    if isinstance(message, str):
        segments = _cq_segments(message)
    elif isinstance(message, Mapping):
        segments = [message]
    elif isinstance(message, list):
        segments = message
    else:
        raise ValueError("message must be text, a segment or a segment list")

    parts: list[Any] = []
    mentions: list[str] = []
    is_all = False
    for seg in segments:
        seg_type, data = segment_fields(seg)
        if seg_type == "text":
            parts.append(data["text"])
        elif seg_type == "at":
            qq = str(data.get("qq") or "")
            if qq == "all":
                is_all = True
                parts.append(MentionAll())
            elif qq:
                mentions.append(qq)
                parts.append(Mention(qq))
            else:
                raise InvalidSegment("at segment requires qq")
        elif seg_type == "image":
            parts.append(image_from_data(data, "file"))
        else:
            parts.append(f"[{seg_type}:{dict(data)}]")
    return V11SendParts(parts=parts, mention_list=mentions, is_mention_all=is_all)


def _cq_segments(text: str) -> Iterator[Mapping[str, Any]]:
    pos = 0
    for m in CQ_RE.finditer(text):
        if m.start() > pos:
            yield {"type": "text", "data": {"text": text[pos:m.start()]}}
        seg_type = m.group("type")
        if seg_type in ("at", "image"):
            yield {"type": seg_type, "data": _parse_cq_params(m.group("params"))}
        else:
            yield {"type": "text", "data": {"text": m.group(0)}}
        pos = m.end()
    if pos < len(text):
        yield {"type": "text", "data": {"text": text[pos:]}}


def _parse_cq_params(raw: str) -> dict[str, str]:
    result: dict[str, str] = {}
    raw = raw.lstrip(",")
    if not raw:
        return result
    for item in raw.split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            # 先拆分参数，再还原 CQ 码的转义，避免把值中的逗号当作分隔符。
            result[k] = v.replace("&#44;", ",").replace("&#91;", "[").replace("&#93;", "]").replace("&amp;", "&")
    return result
