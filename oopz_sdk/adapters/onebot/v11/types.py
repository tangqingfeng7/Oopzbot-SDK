from __future__ import annotations

import random
import sqlite3
import time
from contextlib import closing
from copy import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..utils import ActionResponse, failed, ok, require_int, require_str
from ..utils import parse_oopz_timestamp as timestamp_seconds

JsonDict = dict[str, Any]


@dataclass(slots=True, frozen=True)
class OneBotId:
    """
    onebots 风格 ID 对象。

    string/source 保存平台原始 ID 或复合 source；number 是 OneBot v11 对外暴露的数字 ID。
    """

    string: str
    number: int
    source: str


class IdStore:
    """
    OneBot v11 数字 ID 映射表。

    行为接近 onebots 的 createId / resolveId：
    - number 原样返回；
    - string 先查 SQLite；
    - 不存在则随机生成一个稳定保存的数字 ID；
    - resolveId(number) 反查原始 source。
    """

    def __init__(
        self, db_path: str | Path | None = None, *, person_uid: str = "", self_id: str = "",
    ) -> None:
        if db_path is None:
            db_path = Path.cwd() / ".oopz_sdk" / "onebot_v11_id_map.sqlite3"

        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self._bind_account(person_uid, self_id or person_uid)

    def _bind_account(self, person_uid: str, account: str) -> None:
        self.person_uid = person_uid
        self.account = account
        self.login_id = self.create_id(make_self_source(account)).number if account else 0
        self.member_id = self.create_id(make_user_source(person_uid)).number if person_uid else 0

    def for_account(self, person_uid: str, self_id: str) -> IdStore:
        """按事件指定的账号解析本人和提及，共用映射表，保留原账号绑定。"""
        account = self_id or person_uid
        if self.person_uid == person_uid and self.account == account:
            return self
        ids = copy(self)
        ids._bind_account(person_uid, account)
        return ids

    def user_id(self, uid: str) -> int:
        """缺失的用户用 0 表示，当前账号使用登录号。"""
        if not uid:
            return 0
        if uid == self.person_uid:
            return self.login_id
        return self.create_id(make_user_source(uid)).number

    def message_id(self, *, area: str, channel: str, message_id: str, private: bool) -> int:
        """私信按机器人和会话定位，频道消息按域和频道定位。"""
        source = make_message_source(
            area="" if private else area, channel=channel,
            target=self.account if private else "", message_id=message_id,
        )
        return self.create_id(source).number

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS onebot_v11_id_map (
                    string TEXT NOT NULL UNIQUE,
                    number INTEGER NOT NULL UNIQUE,
                    source TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                )
                """
            )

    def create_id(self, raw_id: str | int) -> OneBotId:
        if isinstance(raw_id, int):
            return OneBotId(string=str(raw_id), number=raw_id, source=str(raw_id))

        source = str(raw_id or "")
        if not source:
            raise ValueError("raw_id is required")

        with closing(self._connect()) as conn, conn:
            row = conn.execute(
                """
                SELECT string, number, source
                FROM onebot_v11_id_map
                WHERE string = ?
                """,
                (source,),
            ).fetchone()

            if row is not None:
                return OneBotId(string=str(row[0]), number=int(row[1]), source=str(row[2]))

            number = self._new_unique_number(conn)
            conn.execute(
                """
                INSERT INTO onebot_v11_id_map(string, number, source, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (source, number, source, int(time.time())),
            )
            return OneBotId(string=source, number=number, source=source)

    def createId(self, raw_id: str | int) -> OneBotId:
        """onebots 风格 camelCase 别名。"""
        return self.create_id(raw_id)

    def resolve_id(self, number: int | str) -> OneBotId:
        try:
            numeric_id = int(number)
        except (TypeError, ValueError):
            raise ValueError(f"invalid onebot v11 numeric id: {number!r}") from None

        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT string, number, source
                FROM onebot_v11_id_map
                WHERE number = ?
                """,
                (numeric_id,),
            ).fetchone()

        if row is None:
            raise KeyError(f"unknown onebot v11 id: {numeric_id}")

        return OneBotId(string=str(row[0]), number=int(row[1]), source=str(row[2]))

    def resolveId(self, number: int | str) -> OneBotId:
        """onebots 风格 camelCase 别名。"""
        return self.resolve_id(number)

    def try_resolve_id(self, number: int | str) -> OneBotId | None:
        try:
            return self.resolve_id(number)
        except (ValueError, KeyError):
            return None

    def _new_unique_number(self, conn: sqlite3.Connection) -> int:
        # onebots 是随机数字；这里限制在onebot 文档所提供的32位中
        for _ in range(100):
            number = random.randint(10_000_000, 2_147_483_647)
            row = conn.execute(
                "SELECT 1 FROM onebot_v11_id_map WHERE number = ?",
                (number,),
            ).fetchone()
            if row is None:
                return number
        raise RuntimeError("failed to allocate onebot v11 id")


def make_user_source(uid: str) -> str:
    return f"user:{uid}"


def parse_user_source(source: str) -> str:
    if source.startswith(("self:", "group:", "message:")):
        raise ValueError(f"invalid user source: {source!r}")
    return source.removeprefix("user:")


def make_self_source(uid: str) -> str:
    return f"self:{uid}"


def make_group_source(*, area: str, channel: str) -> str:
    # v11 group_id 映射到 Oopz channel；area 也参与 source，避免跨 area 冲突。
    return f"group:{area}:{channel}"


def parse_group_source(source: str) -> tuple[str, str]:
    prefix = "group:"
    if not source.startswith(prefix):
        raise ValueError(f"invalid group source: {source!r}")

    rest = source.removeprefix(prefix)
    area, sep, channel = rest.partition(":")
    if not sep or not area or not channel:
        raise ValueError(f"invalid group source: {source!r}")
    return area, channel


def make_message_source(
    *,
    area: str = "",
    channel: str = "",
    target: str = "",
    message_id: str,
) -> str:
    return f"message:{area}:{channel}:{target}:{message_id}"


def parse_message_source(source: str) -> tuple[str, str, str, str]:
    prefix = "message:"
    if not source.startswith(prefix):
        raise ValueError(f"invalid message source: {source!r}")

    parts = source.removeprefix(prefix).split(":", 2)
    if len(parts) != 3:
        raise ValueError(f"invalid message source: {source!r}")
    area, channel, tail = parts
    # 私信的账号标识可以含冒号，原始消息 ID 位于末尾。
    target, sep, message_id = tail.partition(":") if area else tail.rpartition(":")
    if not sep or not message_id:
        raise ValueError(f"invalid message source: {source!r}")
    return area, channel, target, message_id


def parse_oopz_timestamp(value: str | int | float | None) -> int:
    return int(timestamp_seconds(value))
