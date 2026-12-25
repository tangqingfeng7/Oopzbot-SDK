"""Runtime configuration objects for the Oopz SDK."""

from __future__ import annotations

import asyncio
import logging
import os
import warnings
from dataclasses import dataclass, field
from typing import Any, ClassVar
from .constants import DEFAULT_APP_VERSION, DEFAULT_HEADERS
from .routes import resolve_ws_url

logger = logging.getLogger(__name__)

# from_env() 读取的环境变量，不含前缀。
_ROUTE_ENV = {"base_url": "BASE_URL", "ws_url": "WS_URL"}
_LOGIN_ENV = {
    "method": "LOGIN_METHOD",
    "phone": "LOGIN_PHONE",
    "password": "LOGIN_PASSWORD",
    "device_id": "DEVICE_ID",
    "person_uid": "PERSON_UID",
    "jwt_token": "JWT_TOKEN",
    "private_key": "PRIVATE_KEY",
    "app_version": "APP_VERSION",
}


@dataclass
class RequestConfig:
    timeout: float | tuple[float, float] = (10, 30)


@dataclass
class RetryConfig:
    max_attempts: int = 3


@dataclass
class RateLimitConfig:
    interval: float = 0.0


@dataclass
class HeartbeatConfig:
    interval: float = 10.0
    reconnect_interval: float = 2.0
    max_reconnect_interval: float = 120.0


@dataclass
class ProxyConfig:
    http: str | None = None
    https: str | None = None
    websocket: str | None = None


@dataclass
class OneBotV12Config:
    """
    OneBot v12 适配配置。

    enabled:
        是否启用 OneBot v12 适配器。

    auto_start_server:
        是否在 OopzBot.start() 时自动启动 OneBot v12 server。
        如果只是想内部调用 adapter，可以设为 False。

    host / port:
        正向 HTTP / WebSocket server 监听地址。

    access_token:
        OneBot 连接层鉴权 token。

    ws_reverse_urls:
        反向 WebSocket 地址。配置后 SDK 会主动连接这些地址。

    webhook_urls:
        HTTP webhook 地址。事件会 POST 到这些 URL。
    """

    enabled: bool = False
    auto_start_server: bool = True

    platform: str = "oopz"
    self_id: str = ""

    db_path: str | None = None

    host: str = "127.0.0.1"
    port: int = 6727

    access_token: str = ""

    enable_http: bool = True
    enable_ws: bool = True

    webhook_urls: list[str] = field(default_factory=list)

    ws_reverse_urls: list[str] = field(default_factory=list)
    ws_reverse_reconnect_interval: float = 3.0

    send_connect_event: bool = True


@dataclass
class OneBotV11Config:
    """
    OneBot v11 适配配置。

    v11 的 group_id 对应 Oopz 的域和频道。使用 get_group_list 返回的群号，
    或在发送时同时提供 oopz_area_id 和 oopz_channel_id。
    """

    enabled: bool = False
    auto_start_server: bool = True

    platform: str = "oopz"
    self_id: str = ""

    db_path: str | None = None

    host: str = "127.0.0.1"
    port: int = 6700

    access_token: str = ""
    secret: str = ""

    enable_http: bool = True
    enable_ws: bool = True
    enable_http_post: bool = True
    enable_ws_reverse: bool = True

    # OneBot v11 HTTP POST 事件上报地址
    http_post_urls: list[str] = field(default_factory=list)
    http_post_timeout: float = 0.0

    # OneBot v11 反向 WebSocket。
    # ws_reverse_url 表示 Universal 连接
    ws_reverse_url: str = ""
    # ws_reverse_api_url / ws_reverse_event_url 表示 API / Event 分离连接。
    ws_reverse_api_url: str = ""
    ws_reverse_event_url: str = ""
    ws_reverse_reconnect_interval: float = 3.0

    send_connect_event: bool = True

    # 因为目前的实现将area+channel作为group进行处理, 所以有些对群组的危险操作会影响整个域
    # 是否启用群组禁言被当做整个域禁言的action
    enable_area_scoped_group_ban: bool = False
    # 是否启用群组离开被当做整个域离开的action
    enable_set_group_leave_as_area_leave: bool = False
    # 是否启用群组踢人被当做整个域移除的action
    enable_set_group_kick_as_area_kick: bool = False


@dataclass
class OopzConfig:
    # Clock-skew tolerance (seconds) for the local JWT expiry pre-check.
    JWT_EXPIRY_LEEWAY_SECONDS: ClassVar[float] = 60.0

    device_id: str = ""
    person_uid: str = ""
    jwt_token: str = ""
    private_key: Any = None

    base_url: str = "https://gateway.oopz.cn"
    ws_url: str = ""  # 留空时在构造配置时按 HTTP 网关选择配套线路。
    app_version: str = DEFAULT_APP_VERSION
    channel: str = "Web"
    platform: str = "windows"
    web: bool = True

    use_announcement_style: bool = False

    agora_app_id: str = "358eebceadb94c2a9fd91ecd7b341602"
    agora_init_timeout: int = 1800

    # native：纯 Python 接入 Agora，无需浏览器；browser：用 Playwright 驱动 Agora Web SDK。
    voice_backend: str = "native"
    voice_browser_headless: bool = True
    voice_browser_executable_path: str = ""
    voice_agora_sdk_url: str = "https://download.agora.io/sdk/release/AgoraRTC_N.js"

    userinfo_cache_max_entries: int = 5000
    userinfo_cache_ttl: float = 1800.0

    area_channels_cache_max_entries: int = 1000
    area_channels_cache_ttl: float = 300.0

    person_profiles_cache_max_entries: int = 3000
    person_profile_cache_ttl: float = 1800.0

    area_user_nickname_cache_max_entries: int = 20000
    area_user_nickname_cache_ttl: float = 300.0

    area_members_page_cache_max_entries: int = 200
    area_members_page_cache_ttl: float = 10.0

    headers: dict[str, str] = field(default_factory=dict)
    retry: RetryConfig = field(default_factory=RetryConfig)
    request_config: RequestConfig = field(default_factory=RequestConfig)
    rate_limit: RateLimitConfig = field(default_factory=RateLimitConfig)
    heartbeat: HeartbeatConfig = field(default_factory=HeartbeatConfig)
    proxy: ProxyConfig = field(default_factory=ProxyConfig)

    ignore_self_messages: bool = True   # 如果设置为False, 会导致bot接收到自己处理的消息, 可能导致死循环

    auto_subscribe_joined_areas: bool = False # 加入后自动请求账号加入的所有域, 然后向websocket注册加入的域, 接受来自域的事件

    auto_subscribe_talk_rooms: bool = False # 每次连接网关后订阅账号订阅的所有语音厅的事件，不会自动进厅

    onebot_v11: OneBotV11Config = field(default_factory=OneBotV11Config)
    onebot_v12: OneBotV12Config = field(default_factory=OneBotV12Config)
    _auth_relogin: Any = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.base_url = str(self.base_url or "").strip().rstrip("/")
        self.ws_url = resolve_ws_url(self.base_url, self.ws_url)
        self.device_id = str(self.device_id or "").strip()
        self.person_uid = str(self.person_uid or "").strip()
        self.jwt_token = self._normalize_jwt_token(self.jwt_token)

        if self.has_credentials() and self._is_missing_private_key(self.private_key):
            self.private_key = self._fallback_private_key()

    @staticmethod
    def _normalize_jwt_token(value: Any) -> str:
        """Remove whitespace and accidental shell quotes around a JWT value."""
        token = str(value or "").strip()
        if len(token) >= 2 and token[0] == token[-1] and token[0] in {"'", '"'}:
            return token[1:-1].strip()
        return token

    @staticmethod
    def _is_missing_private_key(value: Any) -> bool:
        if value is None:
            return True
        if isinstance(value, str):
            return not value.strip()
        if isinstance(value, (bytes, bytearray)):
            return not value
        return False

    @staticmethod
    def _require_env(name: str, *, strip: bool = True) -> str:
        raw = os.environ.get(name, "")
        if not raw or not raw.strip():
            raise ValueError(f"{name} environment variable is required")
        # strip=False 保留原值：PEM 私钥依赖换行，密码可能含首尾空格。
        return raw.strip() if strip else raw

    @staticmethod
    def _fallback_private_key() -> Any:
        from oopz_sdk.auth._builtin_login_bundle import get_client_signing_key

        logger.warning(
            "OOPZ private_key not provided, falling back to builtin client signing key."
        )
        return get_client_signing_key()

    def has_credentials(self) -> bool:
        return all(
            str(value or "").strip()
            for value in (self.device_id, self.person_uid, self.jwt_token)
        )

    def ensure_credentials(self, *, renewable: bool = False) -> None:
        """检查凭据是否齐全。``renewable`` 表示能自动续期，此时允许 token 已过期。"""
        if self.has_credentials():
            from oopz_sdk.exceptions import OopzAuthError
            from oopz_sdk.utils.jwt import jwt_expired

            # Allow a small clock skew so a slightly fast local clock does not
            # wrongly reject a token that the server still accepts.
            if not renewable and jwt_expired(self.jwt_token, leeway=self.JWT_EXPIRY_LEEWAY_SECONDS):
                raise OopzAuthError(
                    "JWT token has expired. Update OOPZ_JWT_TOKEN or log in again before starting the client."
                )
            if self._is_missing_private_key(self.private_key):
                self.private_key = self._fallback_private_key()
            return

        raise ValueError(
            "OopzConfig credentials are incomplete. Fill device_id/person_uid/jwt_token, "
            "or call `config.login(...)` / `await config.login_async(...)` / "
            "`OopzConfig.from_env()` / `await OopzConfig.from_env_async(...)` "
            "before creating clients."
        )

    def _apply_login_credentials(
        self,
        credentials: Any,
    ) -> "OopzConfig":
        self.device_id = str(credentials.device_id or "").strip()
        self.person_uid = str(credentials.person_uid or "").strip()
        self.jwt_token = self._normalize_jwt_token(credentials.jwt_token)
        self.private_key = credentials.private_key_pem

        if self.has_credentials() and self._is_missing_private_key(self.private_key):
            self.private_key = self._fallback_private_key()

        return self

    def _get_auth_relogin(self) -> Any:
        return self._auth_relogin

    @staticmethod
    def _run_coroutine_sync(
        coro: Any,
        *,
        sync_api: str,
        async_api: str,
    ) -> Any:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)

        coro.close()
        raise RuntimeError(
            f"{sync_api} cannot be used inside a running event loop. "
            f"Use `{async_api}` instead."
        )

    @classmethod
    async def from_env_async(
        cls,
        prefix: str = "OOPZ_",
        **overrides: Any,
    ) -> "OopzConfig":
        """从环境变量创建配置并登录，关键字参数优先于环境变量。"""
        from oopz_sdk.auth.login import login_config

        login = {
            key: overrides.pop(key, None) or os.environ.get(prefix + name, "")
            for key, name in _LOGIN_ENV.items()
        }
        for key, name in _ROUTE_ENV.items():
            value = os.environ.get(prefix + name, "").strip()
            if value:
                overrides.setdefault(key, value)

        config = cls(**overrides)
        await login_config(
            config,
            names={key: prefix + name for key, name in _LOGIN_ENV.items()},
            **login,
        )
        return config

    @classmethod
    def from_env(
        cls,
        prefix: str = "OOPZ_",
        **overrides: Any,
    ) -> "OopzConfig":
        return cls._run_coroutine_sync(
            cls.from_env_async(prefix=prefix, **overrides),
            sync_api="OopzConfig.from_env()",
            async_api="await OopzConfig.from_env_async(...)",
        )

    async def login_async(
        self,
        *,
        phone: str = "",
        password: str = "",
        device_id: str = "",
        person_uid: str = "",
        jwt_token: str = "",
        private_key: Any = None,
        method: str = "auto",
        app_version: str = "",
        timeout: float | None = None,
        proxy: ProxyConfig | str | None = None,
    ) -> "OopzConfig":
        """登录并写入当前配置，返回配置本身。规则见 ``oopz_sdk.auth.login``。"""
        from oopz_sdk.auth.login import login_config

        await login_config(
            self,
            method=method,
            phone=phone,
            password=password,
            device_id=device_id,
            person_uid=person_uid,
            jwt_token=jwt_token,
            private_key=private_key,
            app_version=app_version,
            timeout=timeout,
            proxy=proxy,
        )
        return self

    def login(
        self,
        *,
        phone: str = "",
        password: str = "",
        device_id: str = "",
        person_uid: str = "",
        jwt_token: str = "",
        private_key: Any = None,
        method: str = "auto",
        app_version: str = "",
        timeout: float | None = None,
        proxy: ProxyConfig | str | None = None,
    ) -> "OopzConfig":
        return type(self)._run_coroutine_sync(
            self.login_async(
                phone=phone,
                password=password,
                device_id=device_id,
                person_uid=person_uid,
                jwt_token=jwt_token,
                private_key=private_key,
                method=method,
                app_version=app_version,
                timeout=timeout,
                proxy=proxy,
            ),
            sync_api="OopzConfig.login()",
            async_api="await config.login_async(...)",
        )

    @classmethod
    async def _from_password_impl(cls, phone: str, password: str, **kwargs: Any) -> "OopzConfig":
        config = cls(**(kwargs.pop("config_overrides", None) or {}))
        return await config.login_async(method="password", phone=phone, password=password, **kwargs)

    @classmethod
    async def from_password(
        cls,
        phone: str,
        password: str,
        **kwargs: Any,
    ) -> "OopzConfig":
        warnings.warn(
            "OopzConfig.from_password() is deprecated; create OopzConfig(...) first "
            "and then call `await config.login_async(...)`.",
            DeprecationWarning,
            stacklevel=2,
        )
        return await cls._from_password_impl(phone, password, **kwargs)

    @classmethod
    async def from_password_env(
        cls,
        *,
        phone_env: str = "OOPZ_LOGIN_PHONE",
        password_env: str = "OOPZ_LOGIN_PASSWORD",
        **kwargs: Any,
    ) -> "OopzConfig":
        warnings.warn(
            "OopzConfig.from_password_env() is deprecated; use `from_env_async` instead, "
            "or create `OopzConfig(...)` and then call `await config.login_async(...)`.",
            DeprecationWarning,
            stacklevel=2,
        )
        return await cls._from_password_impl(
            cls._require_env(phone_env),
            cls._require_env(password_env, strip=False),
            **kwargs,
        )

    @classmethod
    def from_password_env_sync(cls, **kwargs: Any) -> "OopzConfig":
        warnings.warn(
            "OopzConfig.from_password_env_sync() is deprecated; use "
            "`OopzConfig.from_env()` or `config = OopzConfig(); config.login(...)`.",
            DeprecationWarning,
            stacklevel=2,
        )

        return cls._run_coroutine_sync(
            cls._from_password_impl(
                cls._require_env(kwargs.pop("phone_env", "OOPZ_LOGIN_PHONE")),
                cls._require_env(kwargs.pop("password_env", "OOPZ_LOGIN_PASSWORD"), strip=False),
                **kwargs,
            ),
            sync_api="OopzConfig.from_password_env_sync()",
            async_api="await OopzConfig.from_password_env(...)",
        )

    @property
    def rate_limit_interval(self) -> float:
        return self.rate_limit.interval

    @rate_limit_interval.setter
    def rate_limit_interval(self, value: float) -> None:
        self.rate_limit.interval = value

    @property
    def request_timeout(self) -> float | tuple[float, float]:
        return self.request_config.timeout

    @request_timeout.setter
    def request_timeout(self, value: float | tuple[float, float]) -> None:
        self.request_config.timeout = value

    def get_headers(self) -> dict[str, str]:
        return {**DEFAULT_HEADERS, **self.headers}
