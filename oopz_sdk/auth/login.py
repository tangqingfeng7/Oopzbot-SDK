"""决定一次登录用哪套凭据，以及 token 失效后怎么续期。

``OopzConfig`` 的所有登录入口都走 :func:`login_config`。
"""

from __future__ import annotations

from typing import Any, Mapping

from oopz_sdk.auth import password_login
from oopz_sdk.auth.retry import retry_transient
from oopz_sdk.config.settings import OopzConfig, ProxyConfig
from oopz_sdk.exceptions import OopzAuthError
from oopz_sdk.utils.jwt import jwt_expired

DEFAULT_LOGIN_TIMEOUT = 20
# 首次登录时调用方在等结果，限流要求等更久就直接报错。
MAX_LOGIN_WAIT_SECONDS = 60

_LOGIN_METHODS = ("auto", "credentials", "password", "password_api")


def _normalize_method(method: str) -> str:
    normalized = str(method or "auto").strip().lower().replace("-", "_")
    if normalized == "password_browser":
        raise ValueError(
            "login.method='password_browser' has been removed. Run script/credential_tool.py "
            "from the repository and log in with the extracted credentials instead."
        )
    if normalized not in _LOGIN_METHODS:
        raise ValueError(f"login.method must be one of: {', '.join(_LOGIN_METHODS)}")
    return normalized


async def login_config(
    config: OopzConfig,
    *,
    method: str = "auto",
    phone: str = "",
    password: str = "",
    device_id: str = "",
    person_uid: str = "",
    jwt_token: str = "",
    private_key: Any = None,
    app_version: str = "",
    timeout: float | None = None,
    proxy: ProxyConfig | str | None = None,
    names: Mapping[str, str] | None = None,
) -> None:
    """登录并把凭据和续期方法写入 ``config``，失败时不改动 ``config``。

    本次传入的参数优先于配置里已有的凭据：

    - 传了账号密码就重新登录，配置里的旧凭据只用来沿用设备 ID。
    - 账号密码和 ``jwt_token`` 一起传时，token 没过期就先用，账号密码留作续期。
    - 只传凭据时，缺少的字段从配置里补齐，这种登录不能自动续期。

    ``names`` 是报错时使用的字段名，读取环境变量时传入变量名。
    """
    method = _normalize_method(method)
    phone = str(phone or "").strip()
    password = str(password or "")
    device_id = str(device_id or config.device_id or "").strip()
    person_uid = str(person_uid or config.person_uid or "").strip()
    new_token = config._normalize_jwt_token(jwt_token)
    version = str(app_version or config.app_version).strip()

    def missing(**values: str) -> str:
        return ", ".join((names or {}).get(field, field) for field, value in values.items() if not value)

    has_password = bool(phone and password)
    has_new_token = bool(device_id and person_uid and new_token)
    if method == "credentials":
        use_password = can_renew = False
    elif method == "auto":
        if (phone or password) and not has_password and not has_new_token:
            raise ValueError(f"Incomplete password login, missing: {missing(phone=phone, password=password)}")
        can_renew = has_password
        use_password = has_password and not (has_new_token and not jwt_expired(new_token))
    else:
        if not has_password:
            raise ValueError(f"Password login requires: {missing(phone=phone, password=password)}")
        use_password = can_renew = True

    async def password_login_once(device: str, client_version: str):
        return await password_login.login_with_password(
            phone,
            password,
            device_id=device or None,
            timeout=DEFAULT_LOGIN_TIMEOUT if timeout is None else timeout,
            proxy=config.proxy if proxy is None else proxy,
            app_version=client_version,
        )

    async def relogin():
        credentials = await password_login_once(config.device_id, config.app_version)
        # 账号密码和 token 可以分别填写，填成两个账号时不能在续期时悄悄换号。
        if str(credentials.person_uid).strip() != config.person_uid:
            raise OopzAuthError("续期登录的账号与当前 token 不是同一个账号，请检查账号密码和凭据配置")
        return credentials

    if use_password:
        config._apply_login_credentials(await retry_transient(
            lambda: password_login_once(device_id, version), max_wait=MAX_LOGIN_WAIT_SECONDS,
        ))
    else:
        token = new_token or config.jwt_token
        if not (device_id and person_uid and token):
            lacking = missing(device_id=device_id, person_uid=person_uid, jwt_token=token)
            hint = "" if method == "credentials" else f", or log in with {missing(phone='', password='')}"
            raise ValueError(f"Login credentials are incomplete, missing: {lacking}{hint}")
        config.device_id = device_id
        config.person_uid = person_uid
        config.jwt_token = token
        if not config._is_missing_private_key(private_key):
            config.private_key = private_key
        elif config._is_missing_private_key(config.private_key):
            config.private_key = config._fallback_private_key()

    config.app_version = version
    config._auth_relogin = relogin if can_renew else None
