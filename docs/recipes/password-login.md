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

## 浏览器登录（可选）

API 登录遇到验证码或风控时，可以改用浏览器登录。SDK 不会自动切换到浏览器，需要先安装可选依赖：

```bash
pip install "oopz-sdk[browser]"
python -m playwright install chromium
```

命令行加 `--browser`；需要显示窗口进行人工验证时，用 `--headful`：

```powershell
oopz-login --phone "你的 OOPZ 登录账号" --headful --print-env powershell
```

`--headful`、`--browser-data-dir`、`--chromium-executable-path` 和 `--proxy` 只对浏览器登录有效，使用其中任何一个都会自动启用浏览器登录。

在代码中，设置环境变量 `OOPZ_LOGIN_METHOD=password_browser`，或传入 `login(method="password_browser")`。需要显示窗口时设置 `OOPZ_LOGIN_HEADFUL=1`（也接受 `true` / `yes` / `on`）。
