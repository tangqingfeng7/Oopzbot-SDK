"""通过 OOPZ 账号密码登录并提取 SDK 所需凭据。"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import shlex
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from oopz_sdk.config.constants import DEFAULT_APP_VERSION
from oopz_sdk.config.settings import OopzConfig, ProxyConfig
from oopz_sdk.exceptions.auth import OopzPasswordLoginError
from oopz_sdk.utils.jwt import decode_jwt_payload


@dataclass(frozen=True, slots=True)
class OopzLoginCredentials:
    """一次 OOPZ 登录后提取到的 SDK 凭据。"""

    device_id: str
    person_uid: str
    jwt_token: str
    private_key_pem: str
    app_version: str = ""
    expires_at: str = ""
    expires_in_seconds: int | None = None

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "OopzLoginCredentials":
        """从字典创建凭据对象，兼容 `private_key` 和 `private_key_pem` 两种键名。"""
        private_key = data.get("private_key_pem") or data.get("private_key")
        payload = _jwt_exp_info(str(data.get("jwt_token") or ""))
        return cls(
            device_id=_required_text(data.get("device_id"), "device_id"),
            person_uid=_required_text(data.get("person_uid"), "person_uid"),
            jwt_token=_required_text(data.get("jwt_token"), "jwt_token"),
            private_key_pem=_required_text(private_key, "private_key"),
            app_version=str(data.get("app_version") or ""),
            expires_at=str(payload.get("expires_at") or ""),
            expires_in_seconds=payload.get("expires_in_seconds"),
        )

    def to_config(self, **overrides: Any) -> OopzConfig:
        """转换为 `OopzConfig`，可通过关键字参数覆盖默认配置。"""
        values: dict[str, Any] = {
            "device_id": self.device_id,
            "person_uid": self.person_uid,
            "jwt_token": self.jwt_token,
            "private_key": self.private_key_pem,
        }
        if self.app_version:
            values["app_version"] = self.app_version
        values.update(overrides)
        return OopzConfig(**values)

    def to_dict(self, *, include_private_key: bool = True) -> dict[str, Any]:
        """转换为适合保存的字典。"""
        data: dict[str, Any] = {
            "device_id": self.device_id,
            "person_uid": self.person_uid,
            "jwt_token": self.jwt_token,
            "app_version": self.app_version,
        }
        if include_private_key:
            data["private_key"] = self.private_key_pem
        if self.expires_at:
            data["expires_at"] = self.expires_at
        if self.expires_in_seconds is not None:
            data["expires_in_seconds"] = self.expires_in_seconds
        return data

    def to_env(self, prefix: str = "OOPZ_") -> dict[str, str]:
        """转换为环境变量字典。"""
        data = {
            f"{prefix}DEVICE_ID": self.device_id,
            f"{prefix}PERSON_UID": self.person_uid,
            f"{prefix}JWT_TOKEN": self.jwt_token,
            f"{prefix}PRIVATE_KEY": self.private_key_pem,
        }
        if self.app_version:
            data[f"{prefix}APP_VERSION"] = self.app_version
        return data

    def masked(self) -> dict[str, Any]:
        """返回脱敏摘要，便于日志或界面展示。"""
        return {
            "device_id": _mask(self.device_id),
            "person_uid": _mask(self.person_uid),
            "jwt_token": _mask(self.jwt_token, keep=10),
            "private_key": bool(self.private_key_pem),
            "app_version": self.app_version,
            "expires_at": self.expires_at,
            "expires_in_seconds": self.expires_in_seconds,
        }

    def __repr__(self) -> str:
        # 默认 dataclass __repr__ 会把 jwt_token / private_key_pem 完整打出来，
        # 走脱敏摘要避免凭据泄漏到日志或异常回溯。
        masked = self.masked()
        fields = ", ".join(f"{k}={v!r}" for k, v in masked.items())
        return f"OopzLoginCredentials({fields})"


def save_credentials_json(credentials: OopzLoginCredentials, path: str | os.PathLike[str]) -> Path:
    """把凭据保存为 UTF-8 JSON 文件。"""
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(credentials.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return output_path


def load_credentials_json(path: str | os.PathLike[str]) -> OopzLoginCredentials:
    """从 UTF-8 JSON 文件读取凭据。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise OopzPasswordLoginError("凭据 JSON 必须是对象")
    return OopzLoginCredentials.from_mapping(data)


def _required_text(value: Any, field_name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise OopzPasswordLoginError(f"{field_name} is required")
    return text


def _mask(value: str | None, keep: int = 4) -> str:
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= keep * 2:
        return text[:keep] + "***"
    return f"{text[:keep]}***{text[-keep:]}"


def _jwt_payload(token: str) -> dict[str, Any]:
    return decode_jwt_payload(token)


def _jwt_exp_info(token: str) -> dict[str, Any]:
    payload = _jwt_payload(token)
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)):
        return {"expires_at": "", "expires_in_seconds": None, "expired": False}
    now = time.time()
    return {
        "expires_at": datetime.fromtimestamp(exp, tz=timezone.utc).isoformat(),
        "expires_in_seconds": max(0, int(exp - now)),
        "expired": exp <= now,
    }


async def login_with_password(
    phone: str,
    password: str,
    *,
    device_id: str | None = None,
    timeout: float = 20,
    proxy: ProxyConfig | str | None = None,
    app_version: str = DEFAULT_APP_VERSION,
) -> OopzLoginCredentials:
    """用账号密码调用登录接口。

    - 账号密码错误、风控拒绝 -> ``OopzPasswordLoginError``
    - 网络错误、超时、限流、5xx -> ``OopzConnectionError``
    """
    from oopz_sdk.auth.api_password_login import login_with_api_password

    return await asyncio.to_thread(
        login_with_api_password,
        phone,
        password,
        device_id=device_id or None,
        timeout=timeout,
        proxy=proxy,
        app_version=app_version,
    )


def login_with_password_sync(
    phone: str,
    password: str,
    *,
    device_id: str | None = None,
    timeout: float = 20,
    proxy: ProxyConfig | str | None = None,
    app_version: str = DEFAULT_APP_VERSION,
) -> OopzLoginCredentials:
    """同步包装，便于脚本或一次性工具调用。"""
    return asyncio.run(
        login_with_password(
            phone, password, device_id=device_id, timeout=timeout, proxy=proxy, app_version=app_version
        )
    )


def _powershell_single_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _powershell_env_lines(credentials: OopzLoginCredentials) -> str:
    env = credentials.to_env()
    lines = [
        f"$env:OOPZ_DEVICE_ID = {_powershell_single_quote(env['OOPZ_DEVICE_ID'])}",
        f"$env:OOPZ_PERSON_UID = {_powershell_single_quote(env['OOPZ_PERSON_UID'])}",
        f"$env:OOPZ_JWT_TOKEN = {_powershell_single_quote(env['OOPZ_JWT_TOKEN'])}",
    ]
    if env.get("OOPZ_APP_VERSION"):
        lines.append(f"$env:OOPZ_APP_VERSION = {_powershell_single_quote(env['OOPZ_APP_VERSION'])}")
    lines.append("$env:OOPZ_PRIVATE_KEY = @'\n" + env["OOPZ_PRIVATE_KEY"].strip() + "\n'@")
    return "\n".join(lines)


def _bash_env_lines(credentials: OopzLoginCredentials) -> str:
    return "\n".join(
        f"export {key}={shlex.quote(value)}"
        for key, value in credentials.to_env().items()
    )


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="使用 OOPZ 账号密码登录并提取 SDK 凭据")
    parser.add_argument("--phone", default="", help="OOPZ 登录账号/手机号；不传则交互输入")
    parser.add_argument("--password", default="", help="OOPZ 登录密码；不传则安全输入，命令历史可能记录明文")
    parser.add_argument("--timeout", type=float, default=20, help="等待登录响应的秒数，默认 20")
    parser.add_argument("--proxy", default="", help="登录使用的代理，例如 http://127.0.0.1:7890")
    parser.add_argument("--output", default="", help="保存原始凭据 JSON 的路径；文件含真实 token 和私钥")
    parser.add_argument("--print-env", choices=("powershell", "bash"), default="", help="打印可直接设置的环境变量")
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行入口。"""
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    phone = args.phone.strip() or input("OOPZ 账号/手机号: ").strip()
    password = args.password or getpass.getpass("OOPZ 密码: ")
    credentials = login_with_password_sync(
        phone, password, timeout=args.timeout, proxy=args.proxy or None
    )

    print(json.dumps(credentials.masked(), ensure_ascii=False, indent=2))
    if args.output:
        output = save_credentials_json(credentials, args.output)
        print(f"已保存凭据 JSON: {output}")
    if args.print_env == "powershell":
        print(_powershell_env_lines(credentials))
    elif args.print_env == "bash":
        print(_bash_env_lines(credentials))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
