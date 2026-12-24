from __future__ import annotations

from pydantic import Field

from .area import JoinedAreaInfo
from .base import BaseModel


class SubscribedTalkRoom(BaseModel):
    """账号订阅的语音厅。"""

    room_id: str = Field(alias="id")
    name: str = ""
    code: str = ""
    avatar: str = ""
    owner: str = ""


class Subscriptions(BaseModel):
    """账号订阅的域和语音厅。"""

    areas: list[JoinedAreaInfo] = Field(default_factory=list)
    talk_rooms: list[SubscribedTalkRoom] = Field(default_factory=list)
