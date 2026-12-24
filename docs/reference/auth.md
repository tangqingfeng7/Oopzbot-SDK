# 认证与凭据

认证相关公开 API 可以从 `oopz_sdk` 或 `oopz_sdk.auth` 导入。

Oopz SDK 当前支持两类认证方式：

1. 使用手机号和密码登录（推荐），直接调用登录接口，不需要浏览器
2. 使用已有底层凭据：`device_id`、`person_uid`、`jwt_token`、`private_key` (可选)

一般推荐应用代码使用 `OopzConfig` 完成认证，然后再创建 `OopzBot` 或其他客户端。

---

## 登录流程

### 选择凭据

`login()`、`from_env()` 及其异步版本使用同一套流程。下图是默认的 `method="auto"`，其他取值见[登录方式](#登录方式-method)。

```mermaid
flowchart TD
    A["login() / from_env()"] --> B{"传了账号密码？"}
    B -- 是 --> C{"还传了凭据，且 token 没过期？"}
    B -- 否 --> D{"凭据齐全？"}
    C -- 是 --> E["使用 token，账号密码留作续期"]
    C -- 否 --> F["请求登录接口，临时错误最多尝试 5 次"]
    D -- 是 --> G["使用 token，不能自动续期"]
    D -- 否 --> H["报错，写明缺少什么"]
    F -- 失败 --> J["报错，不改动 OopzConfig"]
    E --> I["写入 OopzConfig"]
    F -- 成功 --> I
    G --> I
```

凭据指 `device_id`、`person_uid` 和 `jwt_token`。`private_key` 可选，留空时使用内置私钥。临时错误指网络错误、超时、HTTP 429 和 5xx。

### 启动和续期

```mermaid
flowchart TD
    A["创建 OopzBot"] -- "token 已过期，且不能续期" --> X["报错"]
    A -- 其他情况 --> C["启动，能续期且快到期时先续期"]
    C --> D["连接网关并运行"]
    D -- "能续期，且 token 快到期或被拒绝" --> R["沿用设备 ID 重新登录，临时错误最多尝试 5 次"]
    D -- "不能续期，且 token 被拒绝" --> S["停机"]
    R -- "成功后重连" --> D
    R -- "临时错误，但 token 还没被拒绝，稍后再试" --> D
    R -- 其他失败 --> S
```

- 快到期指 token 剩余不到 5 分钟，运行时由后台任务定时检查。被拒绝指网关不接受当前 token。续期成功后用新 token 重连。
- 接口返回 `401`/`428` 时也会续期，成功后重试一次请求，失败则抛出 `OopzAuthError`。
- 启动时 token 已过期又没能续期，会直接报错，不会连接网关。
- 续期登录到了另一个账号，或者新 token 仍被网关拒绝，都会停机。

续期的配置方法见[无人值守续期](#无人值守续期authmanager)。账号密码登录失效时，见[用浏览器兜底](../recipes/password-login.md#登录接口失效时用浏览器兜底)。

---

## `config.login(...)`

使用手机和密码登录，并把登录结果写入当前 `OopzConfig` 实例。

适合同步脚本或普通入口函数：

```python
from oopz_sdk import OopzBot, OopzConfig

config = OopzConfig()
config.login(
    phone="...",
    password="...",
)

bot = OopzBot(config)
```

如果你已经拥有登录使用的凭据, 也可以直接使用凭据进行登录

- `device_id`
- `person_uid`
- `jwt_token`
- `private_key` (可选)

```python
from oopz_sdk import OopzBot, OopzConfig

config = OopzConfig()
config.login(
    device_id="...",
    person_uid="...",
    jwt_token="...",
    private_key="..."
)

bot = OopzBot(config)
```

---

## `await config.login_async(...)`

异步版本的登录方法，适合在异步函数中使用

```python
import asyncio

from oopz_sdk import OopzBot, OopzConfig


async def main():
    config = OopzConfig()
    await config.login_async(
        phone="...",
        password="...",
    )

    bot = OopzBot(config)
    await bot.run()


if __name__ == "__main__":
    asyncio.run(main())
```

---

## 登录方式 `method`

`config.login(..., method=)` 和 `config.login_async(..., method=)` 都支持 `method` 参数。

| method             | 说明                              |
|--------------------|---------------------------------|
| `auto`             | 默认值，按下面的规则选择。 |
| `password`         | 用账号密码登录，忽略传入的 `jwt_token`。 |
| `password_api`     | 与 `password` 相同。 |
| `credentials`      | 只使用已有底层凭据，不能自动续期。 |

`auto` 的选择规则：

- 传了账号密码就重新登录，不管配置里有没有旧凭据。旧的 `device_id` 会沿用。`phone` 和 `password` 必须同时提供。
- 账号密码和 `jwt_token` 都传了时，token 没过期就先用，账号密码留作自动续期；token 已过期就直接用账号密码登录。两者必须属于同一个账号，否则续期时会报错停机。
- 只传底层凭据时直接使用，缺少的字段从配置里补齐。

`from_env()` 对环境变量使用同样的规则，缺少变量时会在报错里写出变量名。

密码登录和续期使用 `config.proxy`，优先取 `https`，留空时取 `http`。也可以用 `login(proxy="http://127.0.0.1:7890")` 单独指定。两处都没有配置时，使用系统代理环境变量。

示例：

```python
config = OopzConfig()
config.login(
    phone="...",
    password="...",
    method="password",
)
```

使用已有凭据：

```python
config = OopzConfig()
config.login(
    method="credentials",
    device_id="...",
    person_uid="...",
    jwt_token="...",
    private_key="...",
)
```

---

## `OopzConfig.from_env(...)`

使用环境变量创建bot更加安全, 这样密码就不用明文编码到代码中

`from_env` 默认读取以下环境变量：

| 环境变量               | 说明          |
|--------------------|-------------|
| `OOPZ_LOGIN_PHONE` | 登录的手机号。     |
| `OOPZ_LOGIN_PASSWORD` | 登录的密码。      |
| `OOPZ_DEVICE_ID`   | 当前登录设备 ID。  |
| `OOPZ_PERSON_UID`  | 当前登录账号 UID。 |
| `OOPZ_JWT_TOKEN`   | 登录态 JWT。    |
| `OOPZ_PRIVATE_KEY` | 可选，RSA 私钥 PEM。可以是多行，也可以写成一行并用 `\n` 表示换行。留空时使用内置私钥。 |
| `OOPZ_LOGIN_METHOD` | 可选，[登录方式](#登录方式-method)，默认 `auto`。 |
| `OOPZ_APP_VERSION` | 可选，客户端版本，登录、接口和网关共用，默认 `91628`。 |
| `OOPZ_BASE_URL` | 可选，登录后的 HTTP API 网关，默认 `https://gateway.oopz.cn`。 |
| `OOPZ_WS_URL` | 可选，WebSocket 网关；未设置时按 HTTP 网关自动配对。 |

`from_env()` 和 `from_env_async()` 读取进程环境，不会自动加载 `.env` 或 `test.env` 文件。
`OOPZ_PRIVATE_KEY_FILE` 是仓库 smoke 脚本使用的变量，不是这两个入口的配置字段；
应用需要自行读取 PEM 文件并通过 `private_key=` 传入，或设置 `OOPZ_PRIVATE_KEY`。
密码的首尾空白会保留。

`prefix="CUSTOM_"` 会改变上述所有变量的前缀，包括 `LOGIN_METHOD`。

`from_env`同样可以指定登录方式：

```powershell
$env:OOPZ_LOGIN_METHOD = "auto"
```

支持的值：

```text
auto
password
password_api
credentials
```


- 设置登录所需要的手机号和密码
    - PowerShell 示例：
    ```powershell
    $env:OOPZ_LOGIN_PHONE = "你的 OOPZ 登录账号"
    $env:OOPZ_LOGIN_PASSWORD = "你的 OOPZ 登录密码"
    ```
    - Linux / macOS 示例：
    ```bash
    export OOPZ_LOGIN_PHONE="..."
    export OOPZ_LOGIN_PASSWORD="..."
    ```
- 设置登录所需的凭据
    - PowerShell 示例：
    ```powershell
    $env:OOPZ_DEVICE_ID = "..."
    $env:OOPZ_PERSON_UID = "..."
    $env:OOPZ_JWT_TOKEN = "..."
    $env:OOPZ_PRIVATE_KEY = "..."
    ```

    - Linux / macOS 示例：
    ```bash
    export OOPZ_DEVICE_ID="..."
    export OOPZ_PERSON_UID="..."
    export OOPZ_JWT_TOKEN="..."
    export OOPZ_PRIVATE_KEY="..."
    ```

然后：

```python
from oopz_sdk import OopzConfig

config = OopzConfig.from_env()
```

### 通过 override 修改其他配置项

关键字参数优先于同名配置字段的环境变量。指定 `base_url` 时，环境中的显式
`OOPZ_WS_URL` 仍生效；传入 `ws_url=""` 可以覆盖它并重新按 HTTP 网关配对。
线路规则与示例见 [网关与请求配置](../guide/configuration.md#网关与请求配置)。

```python
from oopz_sdk import OopzConfig, RetryConfig, HeartbeatConfig, ProxyConfig

config = OopzConfig.from_env(
    retry=RetryConfig(max_attempts=3),
    heartbeat=HeartbeatConfig(interval=10.0, reconnect_interval=2.0),
    proxy=ProxyConfig(http="http://127.0.0.1:7890", https="http://127.0.0.1:7890"),
)
```

## `OopzConfig.from_env_async(...)`

异步版本的使用环境变量的登录方法，适合在异步函数中使用

```python
import asyncio

from oopz_sdk import OopzBot, OopzConfig


async def main():
    config = await OopzConfig.from_env_async()

    bot = OopzBot(config)
    await bot.run()


if __name__ == "__main__":
    asyncio.run(main())
```



---

## 无人值守续期（`AuthManager`）

`OopzBot` 内置统一认证管理组件 `AuthManager`，由 Bot 生命周期托管，自动处理 JWT 临期续期、鉴权失效后的单次重登重试，以及不可恢复时上报停机。

- 提供续期凭据后即可无人值守运行：token 临期会自动续期并用新 token 重连；REST 命中 `401`/`428` 会先尝试续期并对该请求重试一次。
- 未提供续期凭据（仅静态 `jwt_token`）时维持原行为：鉴权失效即上报停机，**不会**用失效 token 无限重连。
- 续期沿用现有 `device_id` 保持身份稳定。
- 有续期能力时，可以用已过期的 token 创建 Bot，启动时会先续期。续期失败则报错，不会继续连接。

### 启用方式

通过 `config.login_async()` 使用密码登录后，配置会自动携带续期能力，创建 Bot 时无需再次传入密码：

```python
from oopz_sdk import OopzBot, OopzConfig

config = OopzConfig()
await config.login_async(phone="...", password="...")
bot = OopzBot(config)
```

只使用静态 JWT 登录不会获得续期能力。可以把账号密码一起传入，或通过 `auth_relogin` 提供外部凭据更新函数。

也可以传入自定义续期回调 `auth_relogin`（一个返回 `OopzLoginCredentials` 的 async 函数），适合自带登录流程或凭据来源的场景：

```python
from oopz_sdk import OopzBot, OopzConfig, login_with_password

async def relogin():
    return await login_with_password(phone="...", password="...")

bot = OopzBot(config, auth_relogin=relogin)
```

### 单独使用 `OopzRESTClient`

密码登录得到的配置同样适用于 `OopzRESTClient`。请求返回 `401`/`428` 时，客户端会重新登录并重试一次，并发请求只会重登一次。它没有后台任务，不会在 token 临期时提前续期。

使用自定义续期回调时，传入 `AuthManager`：

```python
from oopz_sdk import AuthManager, OopzRESTClient

async with OopzRESTClient(config, auth_manager=AuthManager(config, relogin=relogin)) as client:
    ...
```

### 构造参数

以下是 `OopzBot` 的参数。

| 参数                               | 类型                | 默认值   | 说明                                                         |
|----------------------------------|-------------------|-------|------------------------------------------------------------|
| `auth_relogin`                   | `Callable \| None`| `None` | 自定义续期回调（async，返回 `OopzLoginCredentials`）；优先于配置自带的续期能力。      |
| `auth_refresh_threshold_seconds` | `float \| None`   | `300` | 临期阈值（秒）。token 剩余有效期低于该值即触发主动续期。                            |

### 高级用法

通过 `login()`、`from_env()` 登录和自动续期时，遇到网络错误、超时、HTTP 429 或 5xx 会自动重试，最多尝试 5 次，间隔逐次增加。例如登录接口的 CDN 会偶发 `522`，表示它暂时连不上源站，通常重试即可。

- 429 响应带 `Retry-After` 秒数时，至少等待这么久。首次登录要求等待超过 60 秒时不再等待，直接抛出 `OopzConnectionError`。
- 账号密码被拒绝时不重试，直接抛出 `OopzPasswordLoginError`。
- 续期失败时，后续抛出的 `OopzAuthError` 会写明原因，也可以从 `bot.auth.last_error` 读取。
- 直接调用 `login_with_password()` 等登录函数时不会重试，异常交给调用方处理。

选择备用 API 网关不会改变密码登录或续期所用的登录接口。

如果需要在自定义客户端里复用，可直接从顶层导入：

```python
from oopz_sdk import AuthManager
```

---

## `login_with_password(phone, password, ...)`

账号密码登录函数（**仅 API 登录**）。

它通过 OOPZ 的密码登录接口获取 SDK 需要的：

- `device_id`
- `person_uid`
- `jwt_token`
- `private_key`
- `app_version`

返回值是 `OopzLoginCredentials`，而不是 `OopzConfig`。

账号密码错误或风控拒绝抛 `OopzPasswordLoginError`，网络错误、超时、限流和 5xx 抛 `OopzConnectionError`。接口失效或需要人工验证时，见[登录接口失效时用浏览器兜底](../recipes/password-login.md#登录接口失效时用浏览器兜底)。

```python
import getpass
import os

from oopz_sdk import login_with_password

credentials = await login_with_password(
    os.environ["OOPZ_LOGIN_PHONE"],
    getpass.getpass("OOPZ 密码: "),
)

print(credentials.masked())
```

如果你只是想创建 SDK 配置，通常不需要直接调用它，优先使用`login` 或者 `login_async`：


常用参数：

| 参数          | 类型      | 默认值  | 说明                                                  |
|-------------|---------|------|-----------------------------------------------------|
| `phone`     | `str`   | -    | OOPZ 登录账号或手机号。                                       |
| `password`  | `str`   | -    | OOPZ 登录密码。建议交互输入，不要写入代码。                             |
| `device_id` | `str \| None` | `None` | 复用已有设备 ID 以保持身份稳定；不传则自动生成。                  |
| `timeout`   | `float` | `20` | 等待登录接口响应的秒数。                                        |
| `proxy`     | `ProxyConfig \| str \| None` | `None` | 登录使用的代理。不传则使用系统代理环境变量。 |
| `app_version` | `str` | `91628` | 登录使用的客户端版本。 |

---

## `login_with_password_sync(phone, password, ...)`

同步包装，适合一次性脚本：

```python
import getpass
import os

from oopz_sdk import login_with_password_sync

credentials = login_with_password_sync(
    os.environ["OOPZ_LOGIN_PHONE"],
    getpass.getpass("OOPZ 密码: "),
)

print(credentials.masked())
```

---

## `OopzLoginCredentials`


| 字段                   | 类型            | 说明                      |
|----------------------|---------------|-------------------------|
| `device_id`          | `str`         | 当前登录设备 ID。              |
| `person_uid`         | `str`         | 当前登录账号 UID。             |
| `jwt_token`          | `str`         | 登录态 JWT。                |
| `private_key_pem`    | `str`         | RSA 私钥 PEM。             |
| `app_version`        | `str`         | 登录时使用的客户端版本。            |
| `expires_at`         | `str`         | JWT 过期时间，无法解析时为空。       |
| `expires_in_seconds` | `int \| None` | JWT 剩余秒数，无法解析时为 `None`。 |

常用方法：

| 方法                         | 说明               |
|----------------------------|------------------|
| `to_config(**overrides)`   | 转为 `OopzConfig`。 |
| `to_env(prefix="OOPZ_")`   | 转为环境变量字典。        |
| `from_mapping(data)`       | 从字典创建凭据对象。       |
| `masked()`                 | 返回脱敏摘要，适合日志展示。   |

示例：

```python
credentials = await login_with_password(
    phone,
    password,
)

config = credentials.to_config(
    auto_subscribe_joined_areas=True,
)
```

---

## `OopzPasswordLoginError`

账号密码登录或凭据提取失败时抛出。

它继承自 `OopzAuthError`，可以从 `oopz_sdk` 或 `oopz_sdk.exceptions` 导入：

```python
from oopz_sdk import OopzConfig, OopzPasswordLoginError

try:
    config = OopzConfig()
    config.login(
        phone="...",
        password="...",
    )
except OopzPasswordLoginError as e:
    print("登录失败:", e)
    if e.code is not None:
        print("错误码:", e.code)
```

异步版本：

```python
from oopz_sdk import OopzConfig, OopzPasswordLoginError

try:
    config = OopzConfig()
    await config.login_async(
        phone="...",
        password="...",
    )
except OopzPasswordLoginError as e:
    print("登录失败:", e)
    if e.code is not None:
        print("错误码:", e.code)
```

| 属性        | 类型                   | 说明                         |
|-----------|----------------------|----------------------------|
| `code`    | `int \| str \| None` | 登录接口返回的业务错误码，无则为 `None`。   |
| `payload` | `object \| None`     | 登录接口返回的原始 payload，便于排查时打印。 |

---

## 已弃用方法

下面的方法仍可用，但已进入弃用流程。

### `OopzConfig.from_password(...)`

旧的异步构造方式。

### `OopzConfig.from_password_env(...)`

旧的异步环境变量登录方式。


### `OopzConfig.from_password_env_sync(...)`

旧的同步环境变量登录方式。

---

## 命令行 `oopz-login`

安装包后可使用 `oopz-login` 命令生成本地环境变量。

PowerShell：

```powershell
$env:OOPZ_LOGIN_PHONE = "你的 OOPZ 登录账号"
oopz-login --phone $env:OOPZ_LOGIN_PHONE --print-env powershell
```

Linux / macOS：

```bash
export OOPZ_LOGIN_PHONE="你的 OOPZ 登录账号"
oopz-login --phone "$OOPZ_LOGIN_PHONE" --print-env bash
```
