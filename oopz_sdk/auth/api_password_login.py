from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from typing import Any, Mapping

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from oopz_sdk.auth._builtin_login_bundle import (
    get_client_password_modulus,
    get_client_signing_key,
)
from oopz_sdk.auth.password_login import OopzLoginCredentials
from oopz_sdk.auth.signer import normalize_private_key
from oopz_sdk.config.constants import DEFAULT_APP_VERSION
from oopz_sdk.config.settings import ProxyConfig
from oopz_sdk.exceptions.auth import OopzPasswordLoginError
from oopz_sdk.exceptions.transport import OopzConnectionError


BASE_URL = "https://gateway.oopz.cn"
LOGIN_PATH = "/client/v1/login/v2/login"
LOGIN_URL = BASE_URL + LOGIN_PATH

OOPZ_PLATFORM = "windows"
OOPZ_CHANNEL = "Web"
PUBLIC_E = "AQAB"


def _compact_json(data: Mapping[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _now_ms() -> str:
    return str(int(time.time() * 1000))


def _load_private_key(private_key_pem: str):
    private_key_pem = normalize_private_key(private_key_pem)

    if not private_key_pem.startswith("-----BEGIN PRIVATE KEY-----"):
        raise OopzPasswordLoginError("内置登录签名私钥格式错误")

    if "-----END PRIVATE KEY-----" not in private_key_pem:
        raise OopzPasswordLoginError("内置登录签名私钥缺少 END PRIVATE KEY")

    try:
        return serialization.load_pem_private_key(
            private_key_pem.encode("utf-8"),
            password=None,
        )
    except Exception as exc:
        raise OopzPasswordLoginError(f"无法加载内置登录签名私钥: {exc}") from exc


def _b64url_decode_int(value: str) -> int:
    value += "=" * ((4 - len(value) % 4) % 4)
    raw = base64.urlsafe_b64decode(value.encode("utf-8"))
    return int.from_bytes(raw, "big")


def _load_rsa_public_key_from_jwk(n: str, e: str = "AQAB"):
    public_numbers = rsa.RSAPublicNumbers(
        e=_b64url_decode_int(e),
        n=_b64url_decode_int(n),
    )
    return public_numbers.public_key()


def _encrypt_password_code(password: str, public_n: str) -> str:
    public_key = _load_rsa_public_key_from_jwk(public_n, PUBLIC_E)

    encrypted = public_key.encrypt(
        password.encode("utf-8"),
        padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=None,
        ),
    )

    return base64.b64encode(encrypted).decode("utf-8")


def _build_oopz_sign(
    *,
    path: str,
    body: str,
    oopz_time: str,
    private_key_pem: str,
) -> str:
    digest = hashlib.md5((path + body).encode("utf-8")).hexdigest()
    sign_input = (digest + oopz_time).encode("utf-8")

    private_key = _load_private_key(private_key_pem)

    signature = private_key.sign(
        sign_input,
        padding.PKCS1v15(),
        hashes.SHA256(),
    )

    return base64.b64encode(signature).decode("utf-8")


def _parse_retry_after(value: str | None) -> int:
    """解析 Retry-After 头，只认秒数形式；缺失或非法一律返回 0。"""
    try:
        seconds = int(str(value or "").strip())
    except (TypeError, ValueError):
        return 0
    return seconds if seconds > 0 else 0


def _client_version(app_version: str) -> str:
    """登录请求体里的版本写法，例如 91628 对应 0.91.628。"""
    return f"0.{app_version[:-3]}.{app_version[-3:]}"


def _build_password_login_body(
    *,
    phone: str,
    password: str,
    device_id: str,
    public_n: str,
    app_version: str,
) -> str:
    code = _encrypt_password_code(password, public_n)

    payload = {
        "auto": True,
        "code": code,
        "loginType": "PASSWORD",
        "phone": phone,
        "autoRegister": True,
        "deviceId": device_id,
        "deviceRam": "TBD",
        "deviceProcessor": "0",
        "loggedIn": device_id,
        "osEdition": "web",
        "osVersion": "web/BrowserName.chrome",
        "resolution": "TBD",
        "graphics": "TBD",
        "clientVersion": _client_version(app_version),
    }

    return _compact_json(payload)


def _build_headers(
    *,
    device_id: str,
    body: str,
    private_key_pem: str,
    app_version: str,
) -> dict[str, str]:
    oopz_time = _now_ms()

    headers = {"Accept": "*/*", "Content-Type": "application/json;charset=utf-8",
               "Oopz-App-Version-Number": app_version, "Oopz-Channel": OOPZ_CHANNEL, "Oopz-Device-Id": device_id,
               "Oopz-Platform": OOPZ_PLATFORM, "Oopz-Request-Id": str(uuid.uuid4()), "Oopz-Time": oopz_time,
               "Oopz-Web": "true", "Origin": "https://web.oopz.cn", "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/147.0.0.0 Safari/537.36"
        ), "Oopz-Sign": _build_oopz_sign(
            path=LOGIN_PATH,
            body=body,
            oopz_time=oopz_time,
            private_key_pem=private_key_pem,
        )}

    return headers


def _extract_login_error(payload: Any) -> str:
    if not isinstance(payload, dict):
        return "登录接口返回异常"

    data = payload.get("data")
    if not isinstance(data, dict):
        data = {}

    for source in (payload, data):
        for key in ("message", "msg", "error", "errorMessage", "reason"):
            value = source.get(key)
            if value:
                return str(value)

    code = payload.get("code") or data.get("code")
    if code not in (None, ""):
        return f"登录失败，错误码：{code}"

    return "登录失败，请检查账号密码或风控验证"


def _login_proxies(proxy: ProxyConfig | str | None) -> dict[str, str] | None:
    """登录接口固定是 HTTPS。没有配置代理时返回 None，由 requests 读取系统代理。"""
    if isinstance(proxy, ProxyConfig):
        proxy = proxy.https or proxy.http
    if proxy is not None and not isinstance(proxy, str):
        raise TypeError(f"proxy must be ProxyConfig or str, got {type(proxy).__name__}")
    return {"https": proxy.strip()} if proxy and proxy.strip() else None


def login_with_api_password(
    phone: str,
    password: str,
    *,
    device_id: str | None = None,
    timeout: float = 20,
    proxy: ProxyConfig | str | None = None,
    app_version: str = DEFAULT_APP_VERSION,
) -> OopzLoginCredentials:
    phone = str(phone or "").strip()
    password = str(password or "")

    if not phone or not password:
        raise OopzPasswordLoginError("账号和密码不能为空")

    device_id = str(device_id or uuid.uuid4())

    public_n = get_client_password_modulus()
    private_key_pem = get_client_signing_key()

    body = _build_password_login_body(
        phone=phone,
        password=password,
        device_id=device_id,
        public_n=public_n,
        app_version=app_version,
    )

    headers = _build_headers(
        device_id=device_id,
        body=body,
        private_key_pem=private_key_pem,
        app_version=app_version,
    )

    try:
        response = requests.post(
            LOGIN_URL,
            data=body.encode("utf-8"),
            headers=headers,
            timeout=timeout,
            proxies=_login_proxies(proxy),
        )
    except requests.RequestException as exc:
        # 网络错误/超时属瞬时故障：抛 OopzConnectionError（非 OopzAuthError 子类），
        # 让 AuthManager 续期时按「可重试」处理，而非误判为凭据失效而永久停机。
        raise OopzConnectionError(f"OOPZ 登录请求失败: {exc}") from exc

    # 429 是限流，和 5xx 一样属临时状态而非凭据问题。若归入下面的 4xx 分支会变成
    # OopzAuthError，AuthManager 便直接上报停机，无人值守的 Bot 会被一次限流打死。
    if response.status_code == 429:
        error = OopzConnectionError("OOPZ 登录接口限流 (HTTP 429)")
        error.retry_after = _parse_retry_after(response.headers.get("Retry-After"))
        raise error

    # 5xx 属服务端瞬时不可用，同样按可重试处理，避免无人值守续期被一次抖动打死。
    if response.status_code >= 500:
        raise OopzConnectionError(
            f"OOPZ 登录服务暂时不可用 (HTTP {response.status_code})"
        )

    try:
        payload = response.json()
    except Exception as exc:
        raise OopzPasswordLoginError(
            f"OOPZ 登录接口返回非 JSON 响应: HTTP {response.status_code}"
        ) from exc

    # 4xx 或业务 status=false 属凭据/风控等永久性失败：保持 OopzPasswordLoginError
    # （OopzAuthError 子类），由 AuthManager 上报为不可恢复并停机。
    if response.status_code >= 400 or not isinstance(payload, dict) or not payload.get("status"):
        raise OopzPasswordLoginError(
            _extract_login_error(payload),
            payload=payload,
        )

    data = payload.get("data")
    if not isinstance(data, dict):
        raise OopzPasswordLoginError("登录成功但响应 data 格式异常", payload=payload)

    person_uid = data.get("uid")
    jwt_token = data.get("signature")

    if not person_uid:
        raise OopzPasswordLoginError("登录成功但未返回 uid", payload=payload)

    if not jwt_token:
        raise OopzPasswordLoginError("登录成功但未返回 signature", payload=payload)

    return OopzLoginCredentials.from_mapping(
        {
            "device_id": device_id,
            "person_uid": person_uid,
            "jwt_token": jwt_token,
            "private_key": private_key_pem,
            "app_version": app_version,
            "expires_at": data.get("signatureNearExpired")
        }
    )
