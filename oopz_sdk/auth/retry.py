"""登录和续期共用的重试。"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, TypeVar

from oopz_sdk.exceptions import OopzConnectionError

logger = logging.getLogger(__name__)

T = TypeVar("T")

# 登录接口的 CDN 会偶发 522（连不上源站），实测可能连续出现几次。
DEFAULT_LOGIN_MAX_ATTEMPTS = 5
DEFAULT_LOGIN_BACKOFF_SECONDS = 1.0


async def retry_transient(
    action: Callable[[], Awaitable[T]],
    *,
    max_attempts: int = DEFAULT_LOGIN_MAX_ATTEMPTS,
    backoff_seconds: float = DEFAULT_LOGIN_BACKOFF_SECONDS,
    max_wait: float | None = None,
) -> T:
    """只重试 ``OopzConnectionError``（网络错误、限流、5xx），重试完仍失败时抛出最后一次的错误。

    服务端要求等待的时间超过 ``max_wait`` 时不再等，直接抛出。
    """
    attempt = 1
    while True:
        try:
            return await action()
        except OopzConnectionError as exc:
            # 限流响应带 Retry-After 时以服务端给的时长为准，别抢在它前面重试。
            wait = max(backoff_seconds * attempt, exc.retry_after or 0)
            if attempt >= max_attempts or (max_wait is not None and wait > max_wait):
                raise
            logger.warning("登录失败，%.1f 秒后进行第 %d 次尝试: %s", wait, attempt + 1, exc)
        await asyncio.sleep(wait)
        attempt += 1
