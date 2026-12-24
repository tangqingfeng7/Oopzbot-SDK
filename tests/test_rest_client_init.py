"""
对 OopzRESTClient 构造入参和自动续期的测试。
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import pytest

from oopz_sdk import OopzAuthError, OopzBot, OopzConfig, OopzLoginCredentials, OopzRESTClient
from oopz_sdk.testing.factories import make_config
from oopz_sdk.transport.http import HttpResponse


def test_rest_client_rejects_non_config_first_arg_string() -> None:
    with pytest.raises(TypeError, match="OopzConfig"):
        OopzRESTClient("not a config")  # type: ignore[arg-type]


def test_rest_client_rejects_non_config_first_arg_none() -> None:
    with pytest.raises(TypeError, match="OopzConfig"):
        OopzRESTClient(None)  # type: ignore[arg-type]


def test_rest_client_rejects_legacy_positional_bot_signature() -> None:
    """模拟 v0.5 之前 `OopzRESTClient(bot, config)` 的误用：bot 不是 OopzConfig，
    应该直接被早期 TypeError 拦下，而不是走到 Signer 里抛出看不懂的 PEM 错误。"""

    class FakeBot:
        pass

    with pytest.raises(TypeError, match=r"OopzRESTClient\(config, \*, bot=None\)"):
        OopzRESTClient(FakeBot())  # type: ignore[arg-type]


def test_rest_client_requires_authenticated_config() -> None:
    with pytest.raises(ValueError, match="credentials are incomplete"):
        OopzRESTClient(OopzConfig())


def _reject_other_tokens(client: OopzRESTClient, valid_token: str) -> list[str]:
    """只接受 valid_token，返回每次请求使用的 token。"""
    tokens: list[str] = []

    async def request(method, path, **kwargs) -> HttpResponse:
        token = client.config.jwt_token
        tokens.append(token)
        await asyncio.sleep(0)
        ok = token == valid_token
        text = json.dumps({"status": ok, "data": {"unreadCount": 3}, "message": "" if ok else "expired"})
        return HttpResponse(200 if ok else 401, {}, text.encode(), text)

    client.transport.request = request
    return tokens


def test_rest_client_renews_after_password_login() -> None:
    issued = iter(("old", "new"))
    device_ids: list[str | None] = []

    def login(phone, password, *, device_id=None, **kwargs):
        device_ids.append(device_id)
        return OopzLoginCredentials(
            device_id=device_id or "device", person_uid="person", jwt_token=next(issued), private_key_pem="",
        )

    async def scenario() -> None:
        config = OopzConfig()
        await config.login_async(phone="1", password="2")
        async with OopzRESTClient(config) as client:
            tokens = _reject_other_tokens(client, "new")
            # 并发请求同时失效时只重登一次。
            counts = await asyncio.gather(*(client.messages.get_system_message_unread_count() for _ in range(2)))
            assert counts == [3, 3]
            assert tokens == ["old", "old", "new", "new"]
        assert device_ids == [None, "device"]

    with patch("oopz_sdk.auth.api_password_login.login_with_api_password", login):
        asyncio.run(scenario())


def test_rest_client_without_relogin_reports_auth_error_once() -> None:
    async def scenario() -> None:
        async with OopzRESTClient(make_config()) as client:
            tokens = _reject_other_tokens(client, "new")
            with pytest.raises(OopzAuthError):
                await client.messages.get_system_message_unread_count()
            assert len(tokens) == 1

    asyncio.run(scenario())


def test_bot_shares_auth_manager_with_rest_client() -> None:
    bot = OopzBot(make_config())
    assert bot.rest.auth is bot.auth
