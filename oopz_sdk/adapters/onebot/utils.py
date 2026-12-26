import base64
import time
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any, Mapping, TypedDict
from urllib.parse import urlsplit
from urllib.request import url2pathname

from oopz_sdk import models
from oopz_sdk.exceptions import OopzApiError
from oopz_sdk.models.segment import Image

if TYPE_CHECKING:
    from oopz_sdk import OopzBot
    from .v12.types import MessageRecord, MessageStore


class ActionResponse(TypedDict, total=False):
    status: str
    retcode: int
    data: Any
    message: str
    echo: Any


def ok(data: Any = None, *, echo: Any = None) -> ActionResponse:
    resp: ActionResponse = {
        "status": "ok",
        "retcode": 0,
        "data": data,
        "message": "",
    }
    if echo is not None:
        resp["echo"] = echo
    return resp


def failed(retcode: int, message: str, *, echo: Any = None) -> ActionResponse:
    resp: ActionResponse = {
        "status": "failed",
        "retcode": retcode,
        "data": None,
        "message": message,
    }
    if echo is not None:
        resp["echo"] = echo
    return resp


def id_text(value: Any) -> str:
    """只接受字符串或整数标识，避免将数组和对象拼入消息。"""
    if isinstance(value, str):
        return value.strip()
    return str(value) if type(value) is int and value else ""


def require_str(data: Mapping[str, Any], key: str) -> str:
    value = id_text(data.get(key))
    if not value:
        raise ValueError(f"{key} is required")
    return value


def require_int(data: Mapping[str, Any], key: str) -> int:
    value = data.get(key)
    if value is None or value == "":
        raise ValueError(f"{key} is required")
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(f"{key} must be an integer")
    try:
        return int(value)
    except ValueError:
        raise ValueError(f"{key} must be an integer") from None


def require_bool(data: Mapping[str, Any], key: str) -> bool:
    value = data.get(key)
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        value = value.strip().lower()
        if value in ("true", "1", "yes", "y", "on"):
            return True
        if value in ("false", "0", "no", "n", "off"):
            return False
    raise ValueError(f"{key} must be a boolean")


def parse_oopz_timestamp(value: str | int | float | None) -> float:
    """将秒、毫秒或微秒时间戳转换为 Unix 秒。"""
    if value is None or value == "":
        return time.time()
    timestamp = float(value)
    if timestamp >= 10_000_000_000_000:
        return timestamp / 1_000_000
    if timestamp >= 10_000_000_000:
        return timestamp / 1_000
    return timestamp


class InvalidSegment(ValueError):
    """消息段的结构或参数不正确。"""


def segment_fields(segment: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]]:
    if not isinstance(segment, Mapping):
        raise InvalidSegment("message segment must be an object")
    kind = segment.get("type")
    if not isinstance(kind, str) or not kind:
        raise InvalidSegment("message segment requires a type")
    data = segment.get("data", {})
    if not isinstance(data, Mapping):
        raise InvalidSegment("segment data must be an object")
    if kind == "text" and not isinstance(data.get("text"), str):
        raise InvalidSegment("text segment requires a string")
    return kind, data


def require_success(result: models.OperationResult, fallback: str) -> None:
    """将 Oopz 返回的操作失败传给 OneBot 动作调用方。"""
    if not result.ok:
        raise OopzApiError(result.message or fallback)


def private_recipient(store: "MessageStore", message_id: str | int, author: str, person_uid: str) -> str:
    """私信回显或撤回通知缺少收件人时，根据作者和发送记录补上。"""
    if author and author != person_uid:
        return person_uid
    record = store.get(str(message_id))
    return record.target if record else ""


async def private_channel(bot: "OopzBot", target: str, reply: "MessageRecord | None") -> str:
    if reply is None:
        return (await bot.messages.open_private_session(target)).session_id
    if not reply.channel:
        raise ValueError("missing private session ID for reply")

    # 同一数据库可能保存多个登录账号与同一成员的私信。
    if reply.user_id and reply.target:
        same = {reply.user_id, reply.target} == {bot.config.person_uid, target}
    else:
        same = reply.channel == (await bot.messages.open_private_session(target)).session_id
    if not same:
        raise ValueError("reply must be in the same conversation")
    return reply.channel


def image_to_data(image: Image, file_field: str) -> dict[str, Any]:
    """v11 使用 file，v12 使用 file_id，其余图片属性相同。"""
    data = {file_field: image.file_key or image.url}
    for key in ("url", "width", "height", "file_size", "animated", "display_name", "preview_file_key", "hash"):
        value = getattr(image, key)
        if value:
            data[key] = value
    return data


def require_image_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.port == 0:
        raise ValueError("image requires an HTTP or HTTPS URL")
    return url


def image_from_data(data: Mapping[str, Any], file_field: str) -> Image:
    """将 OneBot 图片段中的本地 URI、上传文件 key 或下载地址转成图片。"""
    alias = "file_id" if file_field == "file" else "file"
    file = data.get(file_field, data.get(alias, ""))
    url = data.get("url", "")
    if not isinstance(file, str) or not isinstance(url, str):
        raise InvalidSegment(f"{file_field} and url must be strings")
    file = file.strip()
    url = url.strip()
    if not file and not url:
        raise InvalidSegment(f"image requires {file_field} or url")
    source = None
    if file.startswith("file://"):
        uri = urlsplit(file)
        path = uri.path if uri.netloc.lower() in ("", "localhost") else f"//{uri.netloc}{uri.path}"
        source = url2pathname(path)
    elif file.startswith(("http://", "https://")):
        url, file = file, ""
    elif file.startswith("base64://"):
        try:
            source = base64.b64decode(file.removeprefix("base64://"), validate=True)
        except ValueError as exc:
            raise InvalidSegment("invalid base64 image") from exc
        if not source:
            raise InvalidSegment("empty base64 image")
    elif file and not file.startswith("/im/") and (
        file.startswith(("/", "./", ".\\", "../", "..\\")) or PureWindowsPath(file).is_absolute()
        or Path(file).is_file()
    ):
        source = file
    if source is not None:
        file = url = ""

    # 转发的图片段可能省略元数据，或把未提供的字段写成 null。
    metadata: dict[str, Any] = {}
    for key in ("display_name", "preview_file_key", "hash"):
        value = data.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            raise InvalidSegment(f"image {key} must be a string")
        metadata[key] = value
    try:
        if url:
            require_image_url(url)
        for key in ("width", "height", "file_size"):
            if data.get(key) is None:
                continue
            number = require_int(data, key)
            if number < 0:
                raise ValueError(f"{key} must be non-negative")
            metadata[key] = number
        if data.get("animated") is not None:
            metadata["animated"] = require_bool(data, "animated")
    except ValueError as exc:
        raise InvalidSegment(str(exc)) from exc
    return Image(file=source, file_key=file, url=url, **metadata)


def model_to_userinfo_extra(model: models.UserInfo) -> dict[str, Any]:
    extra = model.model_dump(exclude={"name", "is_robot"})
    extra["member_level"] = extra.pop("memberLevel")
    return extra


def model_to_profile_extra(profile: models.Profile) -> dict[str, Any]:
    return profile.model_dump(include={
        "area_avatar", "area_max_num", "area_name", "avatar", "avatar_frame",
        "avatar_frame_animation", "avatar_frame_expire_time", "badges", "banner",
        "card_decoration", "card_decoration_expire_time", "community_personal_rec",
        "default_avatar", "default_name", "disabled_end_time", "disabled_start_time",
        "display_playing_state", "display_type", "fans_count", "fixed_private_message",
        "follow_count", "follow_private", "greeting", "introduction", "ip_address", "is_abroad",
        "like_count", "mark", "mark_expire_time", "mark_name", "mobile_banner", "music_state",
        "mute", "mutual_follow_count", "name", "online", "person_role", "person_type",
        "person_vip_end_time", "person_vip_start_time", "phone", "pid", "pid_level_name",
        "pid_tag_black", "pid_tag_white", "playing_game_image", "playing_state", "playing_time",
        "pwd_set_time", "recommend_area", "song_state", "status", "stealth", "uid", "use_booster",
        "user_common_id", "user_level", "vip_id", "voice_disable", "wx_nickname", "wx_union_id",
    })
