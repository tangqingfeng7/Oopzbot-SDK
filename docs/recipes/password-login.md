# 账号密码登录提取凭据

SDK 用手机号和密码直接调用登录接口，不需要浏览器。机器人一般在代码中登录即可；需要把凭据导出到别处使用时，再用命令行工具。

## 代码中直接登录

先设置环境变量 `OOPZ_LOGIN_PHONE` 和 `OOPZ_LOGIN_PASSWORD`，然后：

```python
import asyncio

from oopz_sdk import OopzConfig


async def main() -> None:
    config = await OopzConfig.from_env_async()
    print(config.person_uid)


asyncio.run(main())
```

也可以直接传入账号密码：

```python
config = OopzConfig()
await config.login_async(phone="手机号", password="密码")
```

需要选择登录后的 API 与事件线路时，可使用：

```python
config = await OopzConfig.from_env_async(
    base_url="https://gateway1.oopz.cn",
    ws_url="",  # 清除环境中的显式事件地址，使用自动配对。
)
```

也可以在启动进程前设置 `OOPZ_BASE_URL` 和可选的 `OOPZ_WS_URL`。
这些配置不改变密码登录接口；完整规则见 [配置方法](../guide/configuration.md)。

## 命令行提取凭据

Windows PowerShell：

```powershell
oopz-login --phone "你的 OOPZ 登录账号" --print-env powershell
```

Linux / macOS：

```bash
oopz-login --phone "你的 OOPZ 登录账号" --print-env bash
```

命令会安全询问密码，成功后输出 `OOPZ_DEVICE_ID`、`OOPZ_PERSON_UID`、`OOPZ_JWT_TOKEN` 和 `OOPZ_PRIVATE_KEY` 的设置命令。把输出复制到本地 shell 执行后，就可以从这些凭据创建配置：

```python
from oopz_sdk import OopzConfig


config = OopzConfig.from_env()
print(config.person_uid)
```

不要把输出的真实 token、私钥或任何保存了这些内容的文件提交到仓库。

走代理登录时加 `--proxy http://127.0.0.1:7890`。

## 登录接口失效时用浏览器兜底

官方更换登录接口或密钥、或者账号需要人工验证时，账号密码登录会失败。这时可以用仓库里的 [`script/credential_tool.py`](https://github.com/tangqingfeng7/Oopzbot-SDK/blob/main/script/credential_tool.py) 打开真实浏览器登录，再提取凭据：

```bash
pip install "oopz-sdk[browser]"
python -m playwright install chromium
python credential_tool.py
```

在打开的窗口里登录后，脚本会打印 `OOPZ_LOGIN_METHOD`、`OOPZ_DEVICE_ID`、`OOPZ_PERSON_UID`、`OOPZ_JWT_TOKEN`、`OOPZ_APP_VERSION` 和 `OOPZ_PRIVATE_KEY` 的设置命令，执行后用 `OopzConfig.from_env()` 创建配置。Windows 默认输出 PowerShell 格式，其他系统输出 Bash 格式，也可以用 `--print-env` 指定，或用 `--output credentials.json` 保存为文件。

- **登录方式要设为 `credentials`。** 环境里还有手机号密码时，SDK 会优先用它们登录。脚本已经输出 `OOPZ_LOGIN_METHOD=credentials`，恢复账号密码登录时删掉它。
- **私钥要一起填。** 不填时 SDK 使用内置私钥，官方更换密钥后内置私钥也会失效。
- **这组凭据不能自动续期。** 过期后 Bot 会停机，需要重新运行脚本。
- 脚本会在上级目录的 `.oopz_capture_credentials` 中保留浏览器登录状态，换账号或不再使用时可以删除。
