from __future__ import annotations

from pydantic import Field

from .base import BaseModel


class SubscribedTalkRoom(BaseModel):
    """账号订阅的语音厅。"""

    room_id: str = Field(alias="id")
    name: str = ""
    code: str = ""
    avatar: str = ""
    owner: str = ""
