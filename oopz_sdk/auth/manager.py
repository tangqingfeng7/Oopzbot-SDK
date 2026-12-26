"""
由 Bot 生命周期托管的统一认证管理组件
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Awaitable, Callable, Optional

from oopz_sdk.auth.retry import (
    DEFAULT_LOGIN_BACKOFF_SECONDS,
    DEFAULT_LOGIN_MAX_ATTEMPTS,
    retry_transient,
)
from oopz_sdk.config.settings import OopzConfig
from oopz_sdk.exceptions import OopzAuthError
from oopz_sdk.utils.jwt import decode_jwt_payload, jwt_expired

if TYPE_CHECKING:
    from oopz_sdk.auth.password_login import OopzLoginCredentials

logger = logging.getLogger(__name__)

ReloginCallback = Callable[[], Awaitable["OopzLoginCredentials"]]
DEFAULT_REFRESH_THRESHOLD_SECONDS = 300.0


class AuthManager:
    """统一管理 JWT 续期、鉴权失效重试与不可恢复上报。"""

    def __init__(
        self,
        config: OopzConfig,
        *,
        relogin: Optional[ReloginCallback] = None,
        refresh_threshold_seconds: float = DEFAULT_REFRESH_THRESHOLD_SECONDS,
        relogin_max_attempts: int = DEFAULT_LOGIN_MAX_ATTEMPTS,
        relogin_backoff_seconds: float = DEFAULT_LOGIN_BACKOFF_SECONDS,
    ) -> None:
        self._config = config
        self._relogin = relogin
        self._refresh_threshold = max(0.0, float(refresh_threshold_seconds))
        self._relogin_max_attempts = max(1, int(relogin_max_attempts))
        self._relogin_backoff_seconds = max(0.0, float(relogin_backoff_seconds))
        self._lock = asyncio.Lock()
        self._token_version = 0
        self._last_error: Exception | None = None
        self._failures = 0

    @property
    def config(self) -> OopzConfig:
        return self._config

    @property
    def can_refresh(self) -> bool:
        """是否持有重登能力（有 relogin 回调）。"""
        return self._relogin is not None

    @property
    def token_version(self) -> int:
        """每次成功续期自增，用于 single-flight 去重与触发副作用。"""
        return self._token_version

    @property
    def last_error(self) -> Exception | None:
        """最近一次续期失败的原因，续期成功后清空。"""
        return self._last_error

    @property
    def refresh_threshold_seconds(self) -> float:
        return self._refresh_threshold

    def seconds_until_expiry(self, *, now: float | None = None) -> float | None:
        """返回当前 token 距离 ``exp`` 的剩余秒数；无 exp 时返回 None。"""
        exp = decode_jwt_payload(self._config.jwt_token).get("exp")
        if not isinstance(exp, (int, float)):
            return None
        return exp - (time.time() if now is None else now)

    def needs_refresh(self, *, now: float | None = None) -> bool:
        """token 是否已进入临期窗口（含已过期）。无 exp 时返回 False。

        这里刻意不像 ``jwt_expired`` 那样再叠加时钟容差(leeway)，续期阈值
        (``refresh_threshold``，默认 300s) 本身就是一段提前量，已经覆盖了本地时钟偏差，
        时钟偏快只会让续期“提前”发生（安全方向），不会像启动期硬校验那样误拒有效 token，
        故无需额外 leeway。
        """
        remaining = self.seconds_until_expiry(now=now)
        if remaining is None:
            return False
        return remaining <= self._refresh_threshold

    async def ensure_fresh(self) -> bool:
        """临期且可续期则续期；返回当前 token 是否可用。"""
        if not self.needs_refresh():
            return True
        if not self.can_refresh:
            return False
        return await self.refresh()

    async def renew_before_start(self) -> None:
        """启动前续期。token 已过期又没能续期时抛出 ``OopzAuthError``。"""
        if await self.ensure_fresh():
            return
        if self.can_refresh and jwt_expired(
            self._config.jwt_token, leeway=self._config.JWT_EXPIRY_LEEWAY_SECONDS
        ):
            raise OopzAuthError(f"JWT token 已过期，自动续期失败: {self._last_error}") from self._last_error

    async def handle_auth_error(
        self,
        error: OopzAuthError | None = None,
        *,
        observed_token_version: int | None = None,
    ) -> bool:
        """鉴权失效后的单次重登尝试。

        返回 True 表示已有可用的新 token（调用方可重试一次）；返回 False 表示不可
        恢复（无重登能力或重登失败），调用方应升级为致命错误并停机。

        ``observed_token_version`` 是失败请求所用的 token 版本快照。若当前版本已领先于
        该快照，说明在请求在途期间凭据已被其它路径（如后台续期）轮换，手中已有更新的
        token，调用方直接重试即可，无需再次重登——避免一次网络在途请求的过期 401 触发
        多余的登录调用。
        """
        if not self.can_refresh:
            return False
        if (
            observed_token_version is not None
            and observed_token_version != self._token_version
        ):
            return True
        logger.debug(
            "AuthManager 处理鉴权失效，尝试强制续期 (status_code=%s)",
            getattr(error, "status_code", None),
        )
        try:
            if await self.refresh(force=True):
                return True
        except OopzAuthError as exc:
            self._explain(error, exc)
            raise
        self._explain(error, self._last_error)
        return False

    @staticmethod
    def _explain(error: OopzAuthError | None, reason: Exception | None) -> None:
        """把续期失败的原因写进调用方随后抛出的鉴权错误。"""
        if error is not None and reason is not None:
            error.args = (f"{error}；自动续期失败: {reason}",)
            error.__cause__ = reason

    async def refresh(self, *, force: bool = False) -> bool:
        """执行一次续期（single-flight）。

        - ``force=False``：仅在临期时续期，否则视为已新鲜直接返回 True。
        - ``force=True``：失效场景强制重登。
        等待锁期间其他协程已经续期过时，直接复用其结果，失败也一样，避免排队逐个重登。
        """
        if not self.can_refresh:
            return False

        version_before = self._token_version
        failures_before = self._failures
        async with self._lock:
            if self._token_version != version_before:
                return True
            if self._failures != failures_before:
                return False
            if not force and not self.needs_refresh():
                return True

            assert self._relogin is not None
            try:
                credentials = await retry_transient(
                    self._relogin,
                    max_attempts=self._relogin_max_attempts,
                    backoff_seconds=self._relogin_backoff_seconds,
                )
            except OopzAuthError as exc:
                # 账号密码失效等不可恢复的错误，由调用方上报停机。
                self._last_error = exc
                self._failures += 1
                raise
            except Exception as exc:
                # 网络、限流等临时错误，调用方可以稍后再试。
                self._last_error = exc
                self._failures += 1
                logger.warning("AuthManager 续期失败: %s", exc)
                return False

            self._apply(credentials)
            self._last_error = None
            logger.info(
                "AuthManager 已刷新凭据 (token_version=%d)", self._token_version
            )
            return True

    def _apply(self, credentials: "OopzLoginCredentials") -> None:
        # Signer 在客户端生命周期内固定使用初始化时的私钥。正常续期返回的密钥
        # 必定与原密钥一致，否则根本无法进行请求；当前只轮换登录凭据，
        # 暂不支持私钥热更新，因此明确保留原值。
        private_key = self._config.private_key
        self._config._apply_login_credentials(credentials)
        self._config.private_key = private_key
        self._token_version += 1
