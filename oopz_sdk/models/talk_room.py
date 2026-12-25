from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, Annotated, Any, Mapping

from pydantic import AliasChoices, BeforeValidator, ConfigDict, Field

from oopz_sdk.exceptions import OopzApiError
from .base import BaseModel

if TYPE_CHECKING:
    from typing_extensions import Self


class TalkRoomMicMode(Enum):
    """语音厅的上麦模式。

    - ``SNATCH``：抢麦，有空麦位就能上
    - ``QUEUE``：排麦，由管理员同意后上麦
    """

    SNATCH = "SNATCH"
    QUEUE = "QUEUE"


class _TalkRoomModel(BaseModel):
    # 热度、魅力值等字段既像数字又按字符串下发，类型变化时不应让整个查询失败
    model_config = ConfigDict(coerce_numbers_to_str=True)

    @classmethod
    def from_api(cls, data: Any) -> Self:
        if not isinstance(data, Mapping):
            raise OopzApiError(f"invalid {cls.__name__} payload: expected dict", payload=data)
        return cls.model_validate(data)


class TalkRoomRole(_TalkRoomModel):
    """厅内的一种角色。"""

    role_id: int = Field(default=0, alias="roleId")
    name: str = Field(default="", alias="roleName")
    level: int = 0
    privilege_ids: list[str] = Field(default_factory=list, alias="privilegesIds")


class TalkRoomHourlyRank(_TalkRoomModel):
    """厅在小时榜上的名次。"""

    rank: int = 0
    last_hour_rank: int = Field(default=0, alias="lastHourRank")
    distance_heat: int = Field(default=0, alias="distanceHeat")


class TalkRoomSummary(_TalkRoomModel):
    """语音厅的基本信息。"""

    room_id: str = Field(alias="roomId")
    name: str = ""
    code: str = ""
    avatar: str = ""
    category: str = ""


class TalkRoomInfo(TalkRoomSummary):
    """语音厅详情。"""

    background: str = Field(default="", alias="bgImg")
    announcement: str = ""
    mic_mode: str = Field(default="", alias="micMode")
    is_locked: bool = Field(default=False, alias="isLock")
    hot_num: str = Field(default="0", alias="hotNum")
    hourly_rank: TalkRoomHourlyRank = Field(default_factory=TalkRoomHourlyRank, alias="hourlyRank")
    roles: list[TalkRoomRole] = Field(default_factory=list, alias="roleList")
    event_cdn_state: str = Field(default="", alias="eventCdnState")


class TalkRoomMember(_TalkRoomModel):
    """厅内列表中的用户。各列表返回的内容不同，没有返回的字段为 ``None``。"""

    uid: str = ""
    role_id: int | None = Field(default=None, alias="roleId")
    wealth_level: int | None = Field(default=None, alias="wealthLevel")
    contribution: str | None = None
    tags: list[str] = Field(default_factory=list)


class TalkRoomMembersPage(_TalkRoomModel):
    """在线观众、厅粉丝和有角色的成员共用的分页结果。"""

    members: list[TalkRoomMember] = Field(
        default_factory=list, validation_alias=AliasChoices("livingList", "fansList", "roleList")
    )
    total_count: int = Field(default=0, validation_alias=AliasChoices("count", "allCount", "total"))
    online_count: int | None = Field(default=None, alias="onlineCount")
    page_size: int = Field(default=50, alias="pageSize")


class TalkRoomUserState(_TalkRoomModel):
    """用户在厅内的角色和禁言、上麦状态。到期时间是秒级时间戳。"""

    role_id: int = Field(default=0, alias="roleId")
    is_higher: bool = Field(default=False, alias="isHigher")
    text_muted: bool = Field(default=False, alias="isDisableText")
    text_muted_until: int = Field(default=0, alias="disableTextLeft")
    mic_muted: bool = Field(default=False, alias="isMuted")
    mic_muted_until: int = Field(default=0, alias="mutedToLeft")
    in_room: bool = Field(default=False, alias="isLiving")
    on_mic: bool = Field(default=False, alias="isOnMicSeat")


class TalkRoomMicSeat(_TalkRoomModel):
    """一个麦位，没人时 ``uid`` 为空。到期时间是秒级时间戳。"""

    seat_no: int = Field(default=0, alias="seatNo")
    uid: str = ""
    charm: str = "0"
    mic_muted_until: int = Field(default=0, alias="disableVoiceTo")


class TalkRoomMicApplyResult(_TalkRoomModel):
    """申请上麦的结果。``in_queue`` 为假时已经上到 ``seat_no`` 号麦。"""

    in_queue: Annotated[bool, BeforeValidator(lambda value: value == 1)] = Field(
        default=False, alias="mod"
    )
    seat_no: int = Field(default=0, alias="seatNo")


class TalkRoomRankItem(_TalkRoomModel):
    """贡献榜或魅力榜上的一名用户。"""

    uid: str = ""
    rank: int = 0
    value: int = Field(default=0, alias="val")
    value_text: str = Field(default="", alias="valFormat")
