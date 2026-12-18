from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TypedDict

from oopz_sdk.models.message import MentionInfo

from ..utils import ActionResponse, failed, ok, parse_oopz_timestamp, require_str

JsonDict = dict[str, Any]
DetailType = Literal["private", "channel", "group"]


class OneBotSelf(TypedDict):
    platform: str
    user_id: str


@dataclass(slots=True)
class SendParts:
    parts: list[Any]
    mention_list: list[MentionInfo]
    is_mention_all: bool
    reference_message_id: str | None


@dataclass(slots=True)
class MessageRecord:
    """
    OneBot 内部 message_id -> Oopz 原始消息定位信息。

    Oopz 撤回需要：
    - 频道：area + channel + message_id
    - 私聊：target/channel + message_id

    所以 OneBot 侧不要直接暴露 Oopz messageId，
    而是暴露一个内部 ID，再通过 SQLite 找回上下文。
    """

    ob_message_id: str
    oopz_message_id: str
    detail_type: str

    area: str = ""
    channel: str = ""
    target: str = ""
    user_id: str = ""

    created_at: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)


class MessageStore:
    def __init__(self, db_path: str | Path | None = None, *, version: Literal[11, 12] | None = None) -> None:
        if db_path is None:
            filename = "onebot_v11.sqlite3" if version == 11 else "onebot_v12_message_map.sqlite3"
            db_path = Path.cwd() / ".oopz_sdk" / filename

        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._version = version
        # SQLite 的 GLOB 星号可匹配任意字符，v11 要排除含有非数字的 ID。
        self._id_filter = {
            None: "1",
            11: "ob_message_id <> '' AND ob_message_id NOT GLOB '*[^0-9]*'",
            12: "ob_message_id GLOB 'oopz:*'",
        }[version]
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS message_map (
                    ob_message_id TEXT PRIMARY KEY,
                    oopz_message_id TEXT NOT NULL,
                    detail_type TEXT NOT NULL,

                    area TEXT NOT NULL DEFAULT '',
                    channel TEXT NOT NULL DEFAULT '',
                    target TEXT NOT NULL DEFAULT '',
                    user_id TEXT NOT NULL DEFAULT '',

                    created_at REAL NOT NULL,
                    raw_json TEXT NOT NULL DEFAULT '{}'
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_message_map_oopz
                ON message_map(oopz_message_id, detail_type, area, channel, target)
                """
            )
            conn.commit()

    def _matches_id(self, message_id: str) -> bool:
        if self._version == 11:
            return message_id.isascii() and message_id.isdecimal()
        if self._version == 12:
            return message_id.startswith("oopz:")
        return bool(message_id)

    def save(self, record: MessageRecord, *, from_send: bool = False) -> MessageRecord:
        if not self._matches_id(str(record.ob_message_id)):
            raise ValueError(f"invalid message ID for this store: {record.ob_message_id!r}")
        if not record.created_at:
            record.created_at = time.time()

        raw_json = json.dumps(record.raw, ensure_ascii=False)

        # 回显可能先到。发送结果仍要补上收件人，但不能覆盖已保存的事件和后续编辑。
        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT INTO message_map (
                    ob_message_id,
                    oopz_message_id,
                    detail_type,
                    area,
                    channel,
                    target,
                    user_id,
                    created_at,
                    raw_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ob_message_id) DO UPDATE SET
                    oopz_message_id = excluded.oopz_message_id,
                    detail_type = excluded.detail_type,
                    area = excluded.area,
                    channel = excluded.channel,
                    target = excluded.target,
                    user_id = CASE WHEN excluded.user_id = '' THEN message_map.user_id ELSE excluded.user_id END,
                    raw_json = CASE WHEN ? THEN message_map.raw_json ELSE excluded.raw_json END
                """,
                (
                    record.ob_message_id,
                    record.oopz_message_id,
                    record.detail_type,
                    record.area,
                    record.channel,
                    record.target,
                    record.user_id,
                    record.created_at,
                    raw_json,
                    from_send,
                ),
            )
            conn.commit()

        return record

    def get(self, ob_message_id: str) -> MessageRecord | None:
        ob_message_id = str(ob_message_id or "")
        if not self._matches_id(ob_message_id):
            return None

        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT *
                FROM message_map
                WHERE ob_message_id = ?
                """,
                (ob_message_id,),
            ).fetchone()

        if row is None:
            return None

        return MessageRecord(
            ob_message_id=row["ob_message_id"],
            oopz_message_id=row["oopz_message_id"],
            detail_type=row["detail_type"],
            area=row["area"],
            channel=row["channel"],
            target=row["target"],
            user_id=row["user_id"],
            created_at=row["created_at"],
            raw=json.loads(row["raw_json"]),
        )

    def get_reply(
        self, message_id: str, detail_type: str, area: str = "", channel: str = "",
    ) -> MessageRecord:
        record = self.get(message_id)
        if record is None:
            raise ValueError(f"message mapping not found: {message_id}")
        if record.detail_type != detail_type or (
            detail_type != "private" and (record.area, record.channel) != (area, channel)
        ):
            raise ValueError("reply must be in the same conversation")
        return record

    def get_author(self, message_id: str, detail_type: str, area: str, channel: str) -> str:
        """编辑或撤回缺少作者时，按原消息所在的会话查找。"""
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                f"""
                SELECT user_id FROM message_map
                WHERE oopz_message_id = ? AND detail_type = ? AND area = ? AND channel = ?
                  AND user_id != '' AND {self._id_filter}
                """,
                (message_id, detail_type, area, channel),
            ).fetchone()
        return row["user_id"] if row else ""

    def cleanup(self, older_than_seconds: int | str | None = None) -> int:
        seconds = 7 * 24 * 3600 if older_than_seconds is None else int(str(older_than_seconds))
        if seconds < 0:
            raise ValueError("older_than_seconds must be non-negative")
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute(
                f"DELETE FROM message_map WHERE {self._id_filter} AND (? = 0 OR created_at < ?)",
                (seconds, time.time() - seconds),
            )
            conn.commit()
            return cur.rowcount


def make_ob_message_id(
    *,
    oopz_message_id: str,
    detail_type: str,
    area: str = "",
    channel: str = "",
    target: str = "",
    user_id: str = "",
) -> str:
    """
    用上下文生成 OneBot 内部 ID，避免 Oopz messageId 非全局唯一。
    """
    source = "|".join(
        [
            detail_type,
            str(oopz_message_id or ""),
            str(area or ""),
            str(channel or ""),
            str(target or ""),
            str(user_id or ""),
        ]
    )
    digest = hashlib.sha1(source.encode("utf-8")).hexdigest()
    return f"oopz:{digest[:24]}"
