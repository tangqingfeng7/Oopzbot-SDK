# 安装

本页只说明 SDK 安装。文档站点构建和开发环境说明见 [构建文档站点](../development/docs-site.md)。

## 环境要求

- Python `>= 3.10`
- Pydantic `>= 2.4, < 3`，安装 SDK 时会自动安装。已有项目若固定了旧版本，请同时更新依赖约束。

## 从 PyPI 安装

```bash
pip install oopz-sdk
```

## 从源码安装

```bash
git clone https://github.com/tangqingfeng7/Oopzbot-SDK.git
cd Oopzbot-SDK
pip install -e .
```

如果需要运行测试或参与开发，可以安装开发依赖：

```bash
pip install -e ".[dev]"
pytest
```

默认安装已包含账号密码登录和语音功能，不需要浏览器，也不需要单独安装 ffmpeg。

语音通过 UDP 发送，服务器的防火墙需要允许出站 UDP。

## 可选：浏览器功能

只有以下两种情况才需要安装 Playwright 和 Chromium：

- 账号密码登录失效，需要[用浏览器脚本提取凭据](../recipes/password-login.md#登录接口失效时用浏览器兜底)
- 网络不允许出站 UDP，需要改用浏览器语音后端：`OopzConfig(..., voice_backend="browser")`

```bash
pip install "oopz-sdk[browser]"
python -m playwright install chromium
```

Linux 服务器可能还需要安装浏览器系统依赖：

```bash
python -m playwright install-deps chromium
```

浏览器语音后端默认无头运行，没有图形界面的服务器请保持 `voice_browser_headless=True`。

## 验证安装

```bash
python -c "import oopz_sdk; print(oopz_sdk.__version__)"
```

能正常输出版本号即可。
