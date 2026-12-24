"""一次登录用哪套凭据、之后能不能续期。"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from types import SimpleNamespace

import pytest

import oopz_sdk.auth.api_password_login as api_password_login
from oopz_sdk import (
    AuthManager,
    OopzAuthError,
    OopzBot,
    OopzConfig,
    OopzConnectionError,
    OopzLoginCredentials,
    OopzRESTClient,
    ProxyConfig,
)
from oopz_sdk.auth import Signer, build_oopz_headers
from oopz_sdk.auth._builtin_login_bundle import get_client_signing_key
from oopz_sdk.client.ws import OopzWSClient
from oopz_sdk.transport.http import HttpResponse


def _jwt(lifetime: float) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + lifetime}).encode())
    return f"header.{payload.decode().rstrip('=')}.signature"


VALID, EXPIRED, ISSUED = _jwt(3600), _jwt(-3600), _jwt(7200)


@pytest.fixture
def server(monkeypatch):
    """假登录接口：记录请求，并按手机号返回账号。"""
    for name in ("DEVICE_ID", "PERSON_UID", "JWT_TOKEN", "PRIVATE_KEY", "APP_VERSION",
                 "LOGIN_PHONE", "LOGIN_PASSWORD", "LOGIN_METHOD", "BASE_URL", "WS_URL"):
        monkeypatch.delenv(f"OOPZ_{name}", raising=False)
    requests = []

    def post(url, *, data, headers, proxies, **kwargs):
        body = json.loads(data)
        requests.append(SimpleNamespace(
            phone=body["phone"],
            device_id=body["deviceId"],
            proxies=proxies,
            versions=(headers["Oopz-App-Version-Number"], body["clientVersion"]),
        ))
        payload = {"status": True, "data": {"uid": f"uid-{body['phone']}", "signature": ISSUED}}
        return SimpleNamespace(status_code=200, headers={}, json=lambda: payload)

    monkeypatch.setattr(api_password_login.requests, "post", post)
    return requests


def _config(token: str = VALID, **kwargs) -> OopzConfig:
    return OopzConfig(device_id="device", person_uid="uid-1", jwt_token=token, **kwargs)


def _set_env(monkeypatch, **values: str) -> None:
    for name, value in values.items():
        monkeypatch.setenv(f"OOPZ_{name}", value)


@pytest.mark.parametrize("token", [VALID, EXPIRED])
def test_password_login_replaces_existing_credentials(server, token) -> None:
    config = _config(token)
    config.login(phone="2", password="p")

    assert (config.person_uid, config.jwt_token) == ("uid-2", ISSUED)
    assert config._get_auth_relogin() is not None
    # 换登录方式时沿用设备 ID。
    assert [request.device_id for request in server] == ["device"]


def test_switching_account_logs_in_again(server) -> None:
    config = OopzConfig().login(phone="1", password="p").login(phone="2", password="p", device_id="other")

    assert (config.person_uid, config.device_id) == ("uid-2", "other")
    assert [request.phone for request in server] == ["1", "2"]


def test_failed_login_keeps_config_unchanged(server, monkeypatch) -> None:
    config = OopzConfig().login(phone="1", password="p")
    relogin = config._get_auth_relogin()
    rejected = SimpleNamespace(status_code=200, headers={}, json=lambda: {"status": False, "message": "密码错误"})
    monkeypatch.setattr(api_password_login.requests, "post", lambda *args, **kwargs: rejected)

    with pytest.raises(OopzAuthError, match="密码错误"):
        config.login(phone="2", password="p")

    assert (config.person_uid, config.jwt_token) == ("uid-1", ISSUED)
    assert config._get_auth_relogin() is relogin


@pytest.mark.parametrize(("arguments", "missing"), [({"phone": "1"}, "password"), ({"password": "p"}, "phone")])
def test_incomplete_password_arguments_are_rejected(server, arguments, missing) -> None:
    with pytest.raises(ValueError, match=f"missing: {missing}$"):
        _config().login(**arguments)


def test_token_login_fills_missing_fields_from_config(server) -> None:
    config = _config(EXPIRED, private_key="pem").login(jwt_token=VALID)

    assert (config.device_id, config.person_uid, config.jwt_token) == ("device", "uid-1", VALID)
    assert config.private_key == "pem"
    assert config._get_auth_relogin() is None
    assert server == []


def test_removed_browser_login_points_to_script() -> None:
    with pytest.raises(ValueError, match="credential_tool.py"):
        OopzConfig().login(phone="1", password="p", method="password_browser")


def test_env_uses_valid_token_and_keeps_password_for_renewal(server, monkeypatch) -> None:
    _set_env(monkeypatch, DEVICE_ID="device", PERSON_UID="uid-1", JWT_TOKEN=VALID, PRIVATE_KEY="pem",
             LOGIN_PHONE="1", LOGIN_PASSWORD="p")
    config = OopzConfig.from_env()

    assert (config.jwt_token, config.private_key) == (VALID, "pem")
    assert server == []

    assert asyncio.run(AuthManager(config, relogin=config._get_auth_relogin()).refresh(force=True))
    assert (config.jwt_token, config.private_key) == (ISSUED, "pem")
    assert [request.device_id for request in server] == ["device"]


def test_env_falls_back_to_password_when_token_expired(server, monkeypatch) -> None:
    _set_env(monkeypatch, DEVICE_ID="device", PERSON_UID="uid-1", JWT_TOKEN=EXPIRED,
             LOGIN_PHONE="1", LOGIN_PASSWORD="p")
    config = OopzConfig.from_env(app_version="99999")

    assert (config.jwt_token, config.app_version) == (ISSUED, "99999")
    assert [request.device_id for request in server] == ["device"]
    OopzBot(config)


def test_env_method_password_ignores_token(server, monkeypatch) -> None:
    _set_env(monkeypatch, DEVICE_ID="device", PERSON_UID="uid-1", JWT_TOKEN=VALID,
             LOGIN_PHONE="1", LOGIN_PASSWORD="p", LOGIN_METHOD="password")

    assert OopzConfig.from_env().jwt_token == ISSUED


def test_env_method_credentials_disables_renewal(server, monkeypatch) -> None:
    _set_env(monkeypatch, DEVICE_ID="device", PERSON_UID="uid-1", JWT_TOKEN=VALID,
             LOGIN_PHONE="1", LOGIN_PASSWORD="p", LOGIN_METHOD="credentials")

    assert OopzConfig.from_env()._get_auth_relogin() is None


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({}, "missing: A_DEVICE_ID, A_PERSON_UID, A_JWT_TOKEN, or log in with A_LOGIN_PHONE, A_LOGIN_PASSWORD"),
        ({"DEVICE_ID": "device", "JWT_TOKEN": VALID}, "missing: A_PERSON_UID, or log in"),
        ({"LOGIN_PHONE": "1"}, "missing: A_LOGIN_PASSWORD$"),
        ({"LOGIN_METHOD": "credentials"}, "missing: A_DEVICE_ID, A_PERSON_UID, A_JWT_TOKEN$"),
        ({"LOGIN_METHOD": "password", "LOGIN_PHONE": "1"}, "requires: A_LOGIN_PASSWORD$"),
    ],
)
def test_env_errors_name_the_missing_variables(server, monkeypatch, env, message) -> None:
    for name, value in env.items():
        monkeypatch.setenv(f"A_{name}", value)

    with pytest.raises(ValueError, match=message):
        OopzConfig.from_env(prefix="A_")


def test_env_login_method_follows_prefix(server, monkeypatch) -> None:
    for name, value in {"DEVICE_ID": "device", "PERSON_UID": "uid-1", "JWT_TOKEN": VALID,
                        "LOGIN_PHONE": "1", "LOGIN_PASSWORD": "p", "LOGIN_METHOD": "password"}.items():
        monkeypatch.setenv(f"A_{name}", value)
    monkeypatch.setenv("OOPZ_LOGIN_METHOD", "credentials")

    assert OopzConfig.from_env(prefix="A_").jwt_token == ISSUED


@pytest.mark.parametrize("template", ["{}", "'{}'", '"{}"'])
def test_env_accepts_private_key_on_one_line(server, monkeypatch, template) -> None:
    pem = get_client_signing_key().strip()
    _set_env(monkeypatch, DEVICE_ID="device", PERSON_UID="uid-1", JWT_TOKEN=VALID,
             PRIVATE_KEY=template.format(pem.replace("\n", "\\n")))

    assert Signer(OopzConfig.from_env()).sign("data") == Signer(_config(private_key=pem)).sign("data")


def test_env_phone_without_password_still_uses_token(server, monkeypatch) -> None:
    _set_env(monkeypatch, DEVICE_ID="device", PERSON_UID="uid-1", JWT_TOKEN=VALID, LOGIN_PHONE="1")

    assert OopzConfig.from_env().jwt_token == VALID


def test_renewal_rejects_a_different_account(server, monkeypatch) -> None:
    _set_env(monkeypatch, DEVICE_ID="device", PERSON_UID="uid-1", JWT_TOKEN=VALID,
             LOGIN_PHONE="2", LOGIN_PASSWORD="p")
    config = OopzConfig.from_env()

    with pytest.raises(OopzAuthError, match="不是同一个账号"):
        asyncio.run(AuthManager(config, relogin=config._get_auth_relogin()).refresh(force=True))
    assert (config.person_uid, config.jwt_token) == ("uid-1", VALID)


@pytest.mark.parametrize(
    ("configured", "argument", "expected"),
    [
        (ProxyConfig(), None, None),
        (ProxyConfig(http="http://a", https="http://b"), None, {"https": "http://b"}),
        (ProxyConfig(http="http://a"), None, {"https": "http://a"}),
        (ProxyConfig(http="http://a"), "http://c", {"https": "http://c"}),
        (ProxyConfig(), ProxyConfig(https="http://d"), {"https": "http://d"}),
    ],
)
def test_login_and_renewal_use_proxy(server, configured, argument, expected) -> None:
    config = OopzConfig(proxy=configured).login(phone="1", password="p", proxy=argument)
    asyncio.run(config._get_auth_relogin()())

    assert [request.proxies for request in server] == [expected, expected]


def test_env_login_uses_overridden_proxy(server, monkeypatch) -> None:
    _set_env(monkeypatch, LOGIN_PHONE="1", LOGIN_PASSWORD="p")
    OopzConfig.from_env(proxy=ProxyConfig(https="http://b"))

    assert server[0].proxies == {"https": "http://b"}


@pytest.mark.parametrize(
    ("configured", "argument", "expected"),
    [
        ({}, "", ("91628", "0.91.628")),
        ({"app_version": "91841"}, "", ("91841", "0.91.841")),
        ({"app_version": "91841"}, "73817", ("73817", "0.73.817")),
    ],
)
def test_login_renewal_and_requests_share_app_version(server, configured, argument, expected) -> None:
    config = OopzConfig(**configured).login(phone="1", password="p", app_version=argument)
    assert asyncio.run(AuthManager(config, relogin=config._get_auth_relogin()).refresh(force=True))

    assert [request.versions for request in server] == [expected, expected]
    headers = build_oopz_headers(config, Signer(config), "/path", "")
    assert headers["Oopz-App-Version-Number"] == expected[0]


def test_env_app_version_applies_to_password_login(server, monkeypatch) -> None:
    _set_env(monkeypatch, LOGIN_PHONE="1", LOGIN_PASSWORD="p", APP_VERSION="91841")

    assert OopzConfig.from_env().app_version == "91841"
    assert server[0].versions == ("91841", "0.91.841")


def test_expired_token_is_renewed_before_start(server) -> None:
    async def relogin() -> OopzLoginCredentials:
        return OopzLoginCredentials(
            device_id="device", person_uid="uid-1", jwt_token=ISSUED, private_key_pem="",
        )

    async def scenario() -> None:
        config = _config(EXPIRED)
        bot = OopzBot(config, auth_relogin=relogin)
        started = []

        async def start() -> None:
            started.append(config.jwt_token)

        bot.rest.transport.start = start
        await bot.rest.start()
        assert started == [ISSUED]

    asyncio.run(scenario())


def test_start_fails_when_expired_token_cannot_be_renewed(server) -> None:
    async def relogin() -> OopzLoginCredentials:
        raise OopzConnectionError("network down")

    async def scenario(token: str) -> None:
        config = _config(token)
        client = OopzRESTClient(
            config, auth_manager=AuthManager(config, relogin=relogin, relogin_backoff_seconds=0)
        )
        try:
            await client.start()
        finally:
            await client.close()

    with pytest.raises(OopzAuthError, match="自动续期失败: network down"):
        asyncio.run(scenario(EXPIRED))
    # 只是临期，token 还能用，不影响启动。
    asyncio.run(scenario(_jwt(120)))


@pytest.mark.parametrize("client", [OopzBot, OopzRESTClient, OopzWSClient])
def test_expired_token_without_renewal_fails_early(client) -> None:
    with pytest.raises(OopzAuthError, match="JWT token has expired"):
        client(_config(EXPIRED))


# --------------------------------------------------------------------------- #
# 临时错误重试，以及续期失败的原因
# --------------------------------------------------------------------------- #


@pytest.fixture
def waits(monkeypatch):
    """跳过真实等待，记录每次等待的秒数。"""
    recorded = []
    real_sleep = asyncio.sleep

    async def sleep(seconds, *args):
        recorded.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    return recorded


def _fail_login(monkeypatch, status: int, *, times: int | None = None, headers=None) -> list[int]:
    """让登录接口先失败 times 次，None 表示一直失败。返回收到的请求。"""
    succeed = api_password_login.requests.post
    calls = []

    def post(url, **kwargs):
        calls.append(status)
        if times is not None and len(calls) > times:
            return succeed(url, **kwargs)
        return SimpleNamespace(
            status_code=status, headers=headers or {}, json=lambda: {"status": False, "message": "密码错误"},
        )

    monkeypatch.setattr(api_password_login.requests, "post", post)
    return calls


def test_first_login_retries_transient_errors(server, waits, monkeypatch) -> None:
    calls = _fail_login(monkeypatch, 522, times=3)

    assert OopzConfig().login(phone="1", password="p").jwt_token == ISSUED
    assert len(calls) == 4
    assert waits == [1, 2, 3]


def test_first_login_reports_last_error_after_retries(server, waits, monkeypatch) -> None:
    calls = _fail_login(monkeypatch, 522)

    with pytest.raises(OopzConnectionError, match="HTTP 522"):
        OopzConfig().login(phone="1", password="p")
    assert len(calls) == 5


@pytest.mark.parametrize(
    ("status", "headers", "error"),
    [(200, {}, OopzAuthError), (429, {"Retry-After": "3600"}, OopzConnectionError)],
)
def test_first_login_does_not_wait_when_retry_is_useless(server, waits, monkeypatch, status, headers, error) -> None:
    calls = _fail_login(monkeypatch, status, headers=headers)

    with pytest.raises(error):
        OopzConfig().login(phone="1", password="p")
    assert (len(calls), waits) == (1, [])


def _client_with_rejected_token() -> OopzRESTClient:
    client = OopzRESTClient(OopzConfig().login(phone="1", password="p"))

    async def request(method, path, **kwargs) -> HttpResponse:
        text = json.dumps({"message": "expired"})
        return HttpResponse(401, {}, text.encode(), text)

    client.transport.request = request
    return client


@pytest.mark.parametrize(("status", "reason"), [(522, "HTTP 522"), (200, "密码错误")])
def test_auth_errors_explain_why_renewal_failed(server, waits, monkeypatch, status, reason) -> None:
    client = _client_with_rejected_token()
    _fail_login(monkeypatch, status)

    with pytest.raises(OopzAuthError, match=reason):
        asyncio.run(client.messages.get_system_message_unread_count())

    # 网关被拒时，停机抛出的是原来的鉴权错误。
    error = OopzAuthError("gateway rejected")
    gateway = OopzWSClient(client.config, auth_manager=client.auth)
    assert asyncio.run(gateway._recover_from_auth_error(error)) is False
    assert str(error).startswith("gateway rejected；自动续期失败: ")
    assert reason in str(error)


def test_concurrent_requests_share_a_failed_renewal(server, waits, monkeypatch) -> None:
    client = _client_with_rejected_token()
    calls = _fail_login(monkeypatch, 522)

    async def scenario():
        return await asyncio.gather(
            *(client.messages.get_system_message_unread_count() for _ in range(3)), return_exceptions=True,
        )

    results = asyncio.run(scenario())
    assert all(isinstance(result, OopzAuthError) and "HTTP 522" in str(result) for result in results)
    assert len(calls) == 5
    assert client.auth.last_error is not None


def test_last_error_is_cleared_after_successful_renewal(server, waits, monkeypatch) -> None:
    client = _client_with_rejected_token()
    _fail_login(monkeypatch, 522, times=5)

    assert asyncio.run(client.auth.refresh(force=True)) is False
    assert asyncio.run(client.auth.refresh(force=True)) is True
    assert client.auth.last_error is None
