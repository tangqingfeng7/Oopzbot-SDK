from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ConfigDict, Field, field_validator, model_validator

from .base import BaseModel
from oopz_sdk.exceptions import OopzApiError
from oopz_sdk.utils.payload import coerce_bool

if TYPE_CHECKING:
    from .message import Message


class Event(BaseModel):
    """
    所有事件的公共基类。

    注意：
    - 这里不用 `name`，而是用 `event_name`
    - 因为很多事件 body 里本身也有 `name` 字段（例如频道名）
    """
    event_name: str
    event_type: int
    raw: dict[str, Any] = Field(default_factory=dict)

    @staticmethod
    def normalize_common_fields(data: Any, *, model_name: str = "Event") -> dict[str, Any]:
        if not isinstance(data, dict):
            raise OopzApiError(f"invalid {model_name} payload: expected dict", payload=data)

        normalized = dict(data)
        normalized["event_name"] = str(normalized.get("event_name") or "")

        try:
            normalized["event_type"] = int(normalized.get("event_type") or 0)
        except (TypeError, ValueError):
            normalized["event_type"] = 0

        raw = normalized.get("raw", {})
        normalized["raw"] = dict(raw) if isinstance(raw, dict) else {}

        return normalized

    @model_validator(mode="before")
    @classmethod
    def validate_common_fields(cls, data: Any) -> Any:
        return cls.normalize_common_fields(data, model_name=cls.__name__)


def _merge_accessible_roles_keys(normalized: dict[str, Any]) -> list[Any]:
    """
    部分协议用 `accessibleRoles`，部分与编辑 body 一致用 `accessible` 表示同一组可见角色 ID。
    与 `ChannelSetting` 的合并规则一致，避免只带 `accessible` 时读成空列表。
    """
    ar_named = normalized.get("accessibleRoles")
    ac_short = normalized.get("accessible")
    if isinstance(ar_named, list) and ar_named:
        return list(ar_named)
    if isinstance(ac_short, list) and ac_short:
        return list(ac_short)
    if isinstance(ar_named, list):
        return list(ar_named)
    if isinstance(ac_short, list):
        return list(ac_short)
    return []


class UnknownEvent(Event):
    """
    未建模事件的兜底类型。
    """
    payload: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)
        payload = normalized.get("payload", {})
        normalized["payload"] = dict(payload) if isinstance(payload, dict) else {}
        return normalized


class MessageEvent(Event):
    message: "Message"
    is_private: bool = False


class ServerIdEvent(Event):
    server_id: str = Field(default="", alias="serverId")

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)
        normalized["serverId"] = str(normalized.get("serverId") or "")
        return normalized


class HeartbeatEvent(Event):
    """网关心跳。"""


class FriendRequestEvent(Event):
    person: str = ""
    type: str = ""
    name: str = ""
    avatar: str = ""
    friend_request_id: int = Field(default=0, alias="friendRequestId")
    create_time: str = Field(default="", alias="createTime")

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)
        normalized["person"] = str(normalized.get("person") or "")
        normalized["type"] = str(normalized.get("type") or "")
        normalized["name"] = str(normalized.get("name") or "")
        normalized["avatar"] = str(normalized.get("avatar") or "")
        normalized["create_time"] = str(normalized.get("create_time") or "")
        try:
            normalized["friend_request_id"] = int(normalized.get("friendRequestId") or 0)
        except (TypeError, ValueError):
            normalized["friend_request_id"] = 0
        return normalized


class FriendDeleteEvent(Event):
    person: str = ""

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)
        normalized["person"] = str(normalized.get("person") or "")
        return normalized


class AuthEvent(Event):
    code: int = 0
    message: str = ""

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)
        try:
            normalized["code"] = int(normalized.get("code") or 0)
        except (TypeError, ValueError):
            normalized["code"] = 0
        normalized["message"] = str(normalized.get("message") or "")
        return normalized


class MessageDeleteEvent(Event):
    area: str = ""
    channel: str = ""
    message_id: str = Field(default="", alias="messageId")
    person: str = ""
    is_mention_all: bool = Field(default=False, alias="isMentionAll")
    mention_list: list[Any] = Field(default_factory=list, alias="mentionList")

    @field_validator("area", "channel", "message_id", "person", mode="before")
    @classmethod
    def normalize_id(cls, value: Any) -> str:
        return str(value or "")

    @field_validator("is_mention_all", mode="before")
    @classmethod
    def normalize_mention_all(cls, value: Any) -> bool:
        return coerce_bool(value)


class MessageReactionEvent(Event):
    message_id: str = Field(default="", alias="messageId")
    area: str = ""
    area_page: str = Field(default="", alias="areaPage")
    channel: str = ""
    person: str = ""
    emoji: str = ""
    type: str = ""

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)
        normalized["message_id"] = normalized.get("messageId", "")
        normalized["area"] = normalized.get("area", "")
        normalized["area_page"] = normalized.get("areaPage", "")
        normalized["channel"] = normalized.get("channel", "")
        normalized["person"] = normalized.get("person", "")
        normalized["emoji"] = normalized.get("emoji", "")
        normalized["type"] = normalized.get("type", "")
        return normalized

class MessageTopEvent(Event):
    """频道消息置顶状态变化。``type`` 为 ``TOP`` 或 ``CANCEL_TOP``。"""
    area: str = ""
    area_page: str = Field(default="", alias="areaPage")
    channel: str = ""
    message_id: str = Field(default="", alias="messageId")
    type: str = ""
    # 置顶时是完整的消息内容，取消置顶时服务端下发 null
    message: dict[str, Any] | None = None

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)
        for key in ("area", "areaPage", "channel", "messageId", "type"):
            normalized[key] = str(normalized.get(key) or "")
        message = normalized.get("message")
        normalized["message"] = dict(message) if isinstance(message, dict) else None
        return normalized


class ScreenShareEvent(Event):
    """语音频道成员开始或停止屏幕分享。``state`` 为 ``OPEN`` 或 ``CLOSE``。"""
    area: str = ""
    channel: str = ""
    uid: str = ""
    state: str = ""
    # 停止分享时服务端下发空字符串
    dimensions: str = ""
    framerate: str = ""
    people_limit: int = Field(default=0, alias="peopleLimit")
    screen_type: str = Field(default="", alias="screenType")


class ArticleStatusEvent(Event):
    """帖子审核结果或状态变化。``title`` 只有审核事件会下发。"""
    area: str = Field(default="", alias="areaId")
    channel: str = Field(default="", alias="channelId")
    article_id: str = Field(default="", alias="articleId")
    title: str = ""
    state: str = ""


class ArticleInteractionEvent(Event):
    """其他用户对帖子或评论的互动。

    ``action``：1 点赞帖子，2 点赞评论，3 评论帖子，4 回复评论，5 在帖子中艾特，6 在评论中艾特。
    """
    model_config = ConfigDict(coerce_numbers_to_str=True)

    interaction_id: str = Field(default="", alias="interactionId")
    actor_uid: str = Field(default="", alias="actorUid")
    action: int = 0
    area: str = Field(default="", alias="areaId")
    channel: str = Field(default="", alias="channelId")
    article_id: str = Field(default="", alias="articleId")
    article_title: str = Field(default="", alias="articleTitle")
    article_cover: str = Field(default="", alias="articleCover")
    comment_id: str = Field(default="", alias="commentId")
    comment_content: str = Field(default="", alias="commentContent")
    created_at: str = Field(default="", alias="createdAt")


class AreaDisableEvent(Event):
    ack_id: str = Field(default="", alias="ackId")
    type: str = ""
    area: str = ""
    disable_to: str = Field(default="", alias="disableTo")

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)
        normalized["ackId"] = str(normalized.get("ackId") or "")
        normalized["type"] = str(normalized.get("type") or "")
        normalized["area"] = str(normalized.get("area") or "")
        normalized["disableTo"] = "" if normalized.get("disableTo") is None else str(normalized.get("disableTo"))
        return normalized


class ChannelUpdateEvent(Event):
    area: str = ""
    channel: str = ""
    secret: bool = False
    member_public: bool = Field(default=False, alias="memberPublic")
    text_gap_second: int = Field(default=0, alias="textGapSecond")
    article_gap_second: int = Field(default=0, alias="articleGapSecond")
    comment_gap_second: int = Field(default=0, alias="commentGapSecond")
    voice_control_enabled: bool = Field(default=False, alias="voiceControlEnabled")
    text_control_enabled: bool = Field(default=False, alias="textControlEnabled")
    article_control_enabled: bool = Field(default=False, alias="articleControlEnabled")
    voice_roles: list[Any] = Field(default_factory=list, alias="voiceRoles")
    text_roles: list[Any] = Field(default_factory=list, alias="textRoles")
    article_roles: list[Any] = Field(default_factory=list, alias="articleRoles")
    accessible_roles: list[Any] = Field(default_factory=list, alias="accessibleRoles")
    accessible: list[Any] = Field(default_factory=list)
    disable_voice: list[Any] = Field(default_factory=list, alias="disableVoice")
    disable_text: list[Any] = Field(default_factory=list, alias="disableText")
    name: str = ""
    channel_type: str = Field(default="", alias="type")
    max_member: int = Field(default=30000, alias="maxMember")
    access_control_enabled: bool = Field(default=False, alias="accessControlEnabled")
    has_password: bool = Field(default=False, alias="hasPassword")

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)
        normalized["area"] = str(normalized.get("area") or "")
        normalized["channel"] = str(normalized.get("channel") or "")
        normalized["name"] = str(normalized.get("name") or "")
        normalized["type"] = str(normalized.get("type") or "")

        for key in (
                "voiceRoles",
                "textRoles",
                "articleRoles",
                "accessibleRoles",
                "accessible",
                "disableVoice",
                "disableText",
        ):
            value = normalized.get(key, [])
            normalized[key] = value if isinstance(value, list) else []

        for key in (
                "secret",
                "memberPublic",
                "voiceControlEnabled",
                "textControlEnabled",
                "articleControlEnabled",
                "accessControlEnabled",
                "hasPassword",
        ):
            normalized[key] = coerce_bool(normalized.get(key), default=False)

        for key, default in (
                ("textGapSecond", 0),
                ("articleGapSecond", 0),
                ("commentGapSecond", 0),
                ("maxMember", 30000),
        ):
            try:
                normalized[key] = int(normalized.get(key) or default)
            except (TypeError, ValueError):
                normalized[key] = default

        return normalized


class VoiceDisconnectedEvent(BaseModel):
    """本账号已被移出频道或原生语音连接已终止。"""

    area: str
    channel: str


class VoicePlayEndEvent(BaseModel):
    """原生语音播放自然结束，duration 单位为秒。"""

    area: str
    channel: str
    duration: float


class TalkRoomPresenceEvent(Event):
    """语音厅进退事件。进厅时 method 可区分正常进入和重连。"""

    room_id: str = Field(alias="roomId")
    uid: str
    timestamp: int = 0
    role_id: int = Field(default=0, alias="roleId")
    method: str = ""
    wealth_level: int = Field(default=0, alias="wealthLevel")
    followee: str = ""
    follow_type: str = Field(default="", alias="followType")


class TalkRoomMessageEvent(Event):
    """语音厅公屏消息。"""

    room_id: str = Field(alias="roomId")
    sender: str
    msg_type: str = Field(default="", alias="msgType")
    content: str = ""
    timestamp: int = 0
    role_id: int = Field(default=0, alias="roleId")
    wealth_level: int = Field(default=0, alias="wealthLevel")


class TalkRoomMicEvent(Event):
    """发给本账号的麦位通知。收到邀请或排麦获得同意时，把 token 传给 apply_mic() 才会上麦。"""

    room_id: str = Field(alias="roomId")
    seat_no: int = Field(default=0, alias="seatNo")
    token: str = ""
    operate_uid: str = Field(default="", alias="operateUid")
    operate_type: str = Field(default="", alias="operateType")


class VoiceChannelPresenceEvent(Event):
    model_config = ConfigDict(coerce_numbers_to_str=True)

    area: str = ""
    channel: str = ""
    persons: list[str] = Field(default_factory=list)
    active_num: int = Field(default=0, alias="activeNum")
    sound: str = ""
    from_channel: str = Field(default="", alias="fromChannel")
    from_area: str = Field(default="", alias="fromArea")
    sort: int = 0

    @field_validator("persons", mode="before")
    @classmethod
    def normalize_persons(cls, value: Any) -> list[str]:
        return [str(uid) for uid in value] if isinstance(value, list) else []

    @field_validator("active_num", "sort", mode="before")
    @classmethod
    def normalize_number(cls, value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0


class VoiceChannelMoveEvent(Event):
    """本账号被移到同一个域的其他语音频道。"""

    area: str = ""
    from_channel: str = Field(default="", alias="from")
    to_channel: str = Field(default="", alias="to")
    type: str = ""


class ChannelCreateEvent(Event):
    area: str = ""
    channel: str = ""
    type: str = ""
    name: str = ""
    member_public: bool = Field(default=False, alias="memberPublic")
    voice_control_enabled: bool = Field(default=False, alias="voiceControlEnabled")
    text_control_enabled: bool = Field(default=False, alias="textControlEnabled")
    article_control_enabled: bool = Field(default=False, alias="articleControlEnabled")
    voice_roles: list[Any] = Field(default_factory=list, alias="voiceRoles")
    text_roles: list[Any] = Field(default_factory=list, alias="textRoles")
    article_roles: list[Any] = Field(default_factory=list, alias="articleRoles")
    text_gap_second: int = Field(default=0, alias="textGapSecond")
    article_gap_second: int = Field(default=0, alias="articleGapSecond")
    comment_gap_second: int = Field(default=0, alias="commentGapSecond")
    channel_type: str = Field(default="", alias="channelType")
    password: str = ""
    voice_quality: str = Field(default="64k", alias="voiceQuality")
    voice_delay: str = Field(default="LOW", alias="voiceDelay")
    max_member: int = Field(default=0, alias="maxMember")
    group_id: str = Field(default="", alias="groupId")
    secret: bool = False
    accessible_roles: list[Any] = Field(default_factory=list, alias="accessibleRoles")
    accessible_members: list[str] = Field(default_factory=list, alias="accessibleMembers")
    has_password: bool = Field(default=False, alias="hasPassword")
    access_control_enabled: bool = Field(default=False, alias="accessControlEnabled")
    is_temp: bool = Field(default=False, alias="isTemp")

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)

        for key in (
                "area",
                "channel",
                "type",
                "name",
                "channelType",
                "password",
                "voiceQuality",
                "voiceDelay",
                "groupId",
        ):
            normalized[key] = str(normalized.get(key) or "")

        # 与 `ChannelUpdateEvent` 一致：更新事件用 `type` 表示频道类型；创建事件
        # 可能只发 `type` 或只发 `channelType`。模型上 `type` 与 `channel_type`（channelType）
        # 在业务里同义，合并避免只带 `type` 时 `channel_type` 读成空。
        t_val = str(normalized.get("type") or "").strip()
        ct_val = str(normalized.get("channelType") or "").strip()
        merged_kind = ct_val or t_val
        normalized["channelType"] = merged_kind
        normalized["type"] = merged_kind

        for key in (
                "memberPublic",
                "voiceControlEnabled",
                "textControlEnabled",
                "articleControlEnabled",
                "secret",
                "hasPassword",
                "accessControlEnabled",
                "isTemp",
        ):
            normalized[key] = coerce_bool(normalized.get(key), default=False)

        for key, default in (
                ("textGapSecond", 0),
                ("articleGapSecond", 0),
                ("commentGapSecond", 0),
                ("maxMember", 0),
        ):
            try:
                normalized[key] = int(normalized.get(key) or default)
            except (TypeError, ValueError):
                normalized[key] = default

        vr = normalized.get("voiceRoles", [])
        tr = normalized.get("textRoles", [])
        ar = normalized.get("articleRoles", [])
        am = normalized.get("accessibleMembers", [])

        normalized["voiceRoles"] = vr if isinstance(vr, list) else []
        normalized["textRoles"] = tr if isinstance(tr, list) else []
        normalized["articleRoles"] = ar if isinstance(ar, list) else []
        normalized["accessibleRoles"] = _merge_accessible_roles_keys(normalized)
        normalized["accessibleMembers"] = [str(x) for x in am] if isinstance(am, list) else []

        return normalized


class ChannelDeleteEvent(Event):
    """频道删除事件（EVENT_AREA_CHANNEL_DELETE = 15）。

    body 里常见字段：`area`、`channel`；其它字段按实际协议逐步加。
    """
    area: str = ""
    channel: str = ""
    type: str = ""
    is_no_people: bool = Field(default=False, alias="isNoPeople")

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)
        normalized["area"] = str(normalized.get("area") or "")
        normalized["channel"] = str(normalized.get("channel") or "")
        normalized["type"] = str(normalized.get("type") or "")
        normalized["isNoPeople"] = coerce_bool(normalized.get("isNoPeople"), default=False)
        return normalized


class UserUpdateEvent(Event):
    person: str = ""
    updates: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)
        normalized["person"] = str(normalized.get("person") or "")
        updates = normalized.get("updates", {})
        normalized["updates"] = dict(updates) if isinstance(updates, dict) else {}
        return normalized


class UserLoginStateEvent(Event):
    person: str = ""
    type: str = ""

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)
        normalized["person"] = str(normalized.get("person") or "")
        normalized["type"] = str(normalized.get("type") or "")
        return normalized


class AreaUpdateEvent(Event):
    area: str = ""
    code: str = ""
    name: str = ""
    avatar: str = ""
    owner: str = ""
    desc: str = ""

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)
        for key in ("area", "code", "name", "avatar", "owner", "desc"):
            normalized[key] = str(normalized.get(key) or "")
        return normalized


class RoleChangedEvent(Event):
    ack_id: str = Field(default="", alias="ackId")
    area: str = ""
    role_id: int = Field(default=0, alias="roleID")
    type: str = ""
    name: str = ""
    description: str = ""
    privilege_keys: list[Any] = Field(default_factory=list, alias="privilegeKeys")
    is_display: bool = Field(default=False, alias="isDisplay")
    sort: int = 0
    role_type: int = Field(default=0, alias="roleType")
    category_keys: list[Any] = Field(default_factory=list, alias="categoryKeys")

    @model_validator(mode="before")
    @classmethod
    def validate_and_normalize(cls, data: Any) -> Any:
        normalized = Event.normalize_common_fields(data, model_name=cls.__name__)

        for key in ("ackId", "area", "type", "name", "description"):
            normalized[key] = str(normalized.get(key) or "")

        for key, default in (
                ("roleID", 0),
                ("sort", 0),
                ("roleType", 0),
        ):
            try:
                normalized[key] = int(normalized.get(key) or default)
            except (TypeError, ValueError):
                normalized[key] = default

        normalized["isDisplay"] = coerce_bool(normalized.get("isDisplay"), default=False)

        pk = normalized.get("privilegeKeys", [])
        ck = normalized.get("categoryKeys", [])
        normalized["privilegeKeys"] = pk if isinstance(pk, list) else []
        normalized["categoryKeys"] = ck if isinstance(ck, list) else []

        return normalized


from .message import Message as _Message

MessageEvent.model_rebuild(_types_namespace={"Message": _Message})
