# Changelog

## 未发布

### 消息和图片

- Pydantic 最低版本提高到 2.4，支持把接口返回的数字 ID 和时间戳转换为模型所需的字符串。
- 新增 `RichText`，可组合粗体、斜体、删除线、下划线、图片和成员提醒。用 `send_message(*msg, ...)` 或 `ctx.reply(*msg)` 发送。
- 新增私信会话列表、私信历史和频道置顶查询。频道与私信历史支持用 `before_message_id` 翻页。查询结果会补上缺失的会话或频道信息，并按消息 ID 关联引用原文。
- 新增域内各频道的未读消息数、未读 @ 数和系统消息未读总数查询。
- 频道和私信的手动提醒与正文提及按用户 ID 去重。重复时保留第一条手动提醒的属性，正文中的每次提及都保留。
- 用 Python 字段名构造私信会话、消息、图片附件和撤回事件时，保留会话 ID、作者、引用及附件信息。
- 可用 `Image(file_key=...)` 复用近期上传、收到或查询到的图片，包括引用原文和私信会话预览中的图片。再次收到或查到同一张图时重新计算 5 分钟有效期。
- 下载图片补全尺寸期间收到新签名地址时，本次发送和后续复用都使用新地址。补全尺寸不会延长有效期。转发动图时保留动图标记、文件名及预览图。
- 下载外部图片时不携带网关请求头和 Cookie。获取尺寸失败的发送参数不会写入图片缓存。

### Bot 和语音

- 每次连接收到首条可解析的网关事件后触发 `ready`，转为离线时触发 `offline`。`bot.is_ready()` 和 OneBot 的 `get_status` 随连接状态更新。
- 重复启动同一个 Bot 会报错，原连接继续运行。启动或分发事件期间调用 `bot.stop()` 会跳过后续业务回调和分发阶段。启动失败或取消后可重新启动。
- 单独调用 `bot.ws.stop()` 会保留 REST、语音和适配器，方便处理已接收的命令。调用 `bot.stop()` 时再关闭全部服务。
- 取消 `OopzWSClient.start()` 时会结束续期任务。心跳发送失败会触发重连。在错误回调期间取消 Bot，或在离线回调里停止网关，Bot 的 `on_close` 都会收到 `reconnecting=False`。
- 原生语音自然播完触发 `@bot.on_voice_play_end`，连接终止触发 `@bot.on_voice_disconnected`。收到本账号移出、切换频道的域事件时，原生和浏览器后端都会停播并通知断线。
- 并发 `voice.join()` 只保留最后一次请求。退房或关闭语音会中断入房。重新入房成功后，旧连接的清理不会误退新房间或补发断线通知。
- 网关先于入房接口确认本人进入目标频道时，取消入房或停机也会退出该频道。换房后新连接建立或身份绑定失败时，会退出目标频道并通知原频道的播放队列。断线回调发生鉴权错误时，Bot 会上报错误并停机。
- 原生语音切歌时取消等待，播完事件会报告实际播放的音轨时长。新音轨先于状态广播结束时，取消等待仍能收到一次通知。
- 语音示例的 `--on-command` 模式接受指定文字频道中的「加入语音」指令，包括登录账号自己的消息。
- 原生语音解码下一首失败时，仍会上报切歌前或解码期间自然播完的上一首。
- 关闭语音时取消任务仍会释放后端。关闭期间重新入房，新连接会等待旧后端退出。
- 换房或退房时，已失败的入房请求保留原始鉴权异常。退房清理中有多项失败时，调用方收到第一个异常。
- 停播、切歌和退房会取消未完成的音频下载。切歌失败或取消后，旧播放结果不会误报播放结束。换房、离房和异常断开会取消原频道仍在等待下一首的回调。
- 浏览器后端停播、换房或连续切歌后，尚在读取或加载的旧音频不会再开始播放。取消下一首的文件读取时，当前音轨继续播放。
- 播完回调可以用 `asyncio.wait_for()` 或 `asyncio.gather()` 换房、退房。之后从外部退房时，仍会取消该房间未完成的回调。
- 从其他任务调用 `bot.stop()` 时，`bot.run()` 会等退房和服务关闭后再返回。主动退房失败时，`stop()` 会报告错误。语音回调鉴权失败时会中断正在等待的网关回调，完成清理后抛出原异常。

### OneBot

- v12 支持通过 `upload_file` 上传本地图片、图片字节和网络图片。两版上传 GIF 时，即使图片段已提供宽高也会识别动图，并将不匹配的展示后缀改为 `.gif`。
- v11 和 v12 的 HTTP 请求体及正反向 WebSocket 单条动作上限统一为 16 MiB，包含 Base64 编码后的图片和其他参数。
- v11 和 v12 重复注册同一个事件接收器只投递一次。提前解绑事件推送后，停止服务仍会关闭连接并释放端口。`get_latest_events` 的 `limit` 传入负数或小数时返回参数错误。
- 消息接收器抛出 `OopzAuthError` 时，Bot 会上报错误并停机。v12 接收器在离线通知期间鉴权失败时，其他接收器仍能收到离线状态，`on_close` 会收到 `reconnecting=False`。
- v11 用 `auto_escape=true` 发送的文字在 `get_msg` 和 NoneBot 引用中保持原样。无法识别的 `auto_escape` 值返回 `1400`，避免将文字误解析为提及。快速回复只有引用段时跳过自动提及，其他操作照常执行。
- v11 支持通过 `reply` 消息段和 `[CQ:reply,id=...]` 引用频道消息和私信。跨会话引用、重复引用和仅含引用的消息返回 `1400`。
- v11 和 v12 支持 NoneBot 通过 `event.reply` 读取引用，并用 `to_me()` 识别对机器人的回复。v11 收到缺少作者的编辑事件时保留已知作者，也能从后续引用补齐作者和私信收件人，保留编辑后的正文。v12 无法确定引用原作者时只上报正文。
- 两版回复私信时都核对收发双方，切换账号后不会复用其他账号的会话。更换 v12 的 `self_id` 后，收到带原文且能确定作者的私信引用时仍能用新登录号回复。
- 两版拒绝空消息和格式错误的收件人、频道及图片参数。无效的图片地址、尺寸、动图标记或预览图信息不会覆盖已有缓存。v12 单独发送引用段时会报告缺少消息内容。
- v11 和 v12 分别优先读取图片的 `file` 和 `file_id`。显式路径或已存在的相对路径与 URL 同时出现时读取本地文件，`base64://` 只接受 Base64 数据。
- `cleanup_message_mapping` 接受非负整数秒。传入数字 `0` 或字符串 `"0"` 会清理当前协议的全部消息记录，包括消息时间晚于本机时钟的记录。省略时保留最近 7 天。v11 和 v12 共用 SQLite 文件时，各自查询和清理自己的记录。
- 两版统一识别秒、毫秒和微秒时间戳。v11 返回整数秒，v12 保留小数。
- v11 收到无效的消息类型、好友审批参数、备注、改名或踢人参数时返回 `1400`，不会提交到平台。
- v12 修改域或频道名称时，空白名称和非字符串参数返回 `10003`。
- v11 清理消息记录后仍按数字 ID 撤回原频道或私信会话中的消息，支持含冒号的自定义登录号。私信收件人可用 v11 的 `user_id` 或 Oopz UID `target` 指定。
- v12 的 HTTP 和 WebSocket 请求格式错误统一返回 `10001`，消息段参数错误返回 `10006`。鉴权失败返回 HTTP 401。
- v11 和 v12 返回当前 SDK 版本。监听端口冲突后可以重试。停机时关闭正在发送初始事件的正向 WebSocket，跳过后续上报地址和尚未执行的快速操作或 Webhook 动作。
- Bot 停机或取消启动任务时，OneBot 服务关闭前只接受 `get_status` 查询。等待 WebSocket 关闭握手时，新的 HTTP 动作请求返回 503。取消关闭握手后仍会释放监听端口，同一服务可用原端口重启。
- 两个版本均支持 `file://localhost/`、带正斜杠的盘符路径和父目录相对路径。v11 可还原 CQ 码参数和普通文字中的转义字符，转义过的提及保留为普通文字。
- 修复私信发送、本人回显和撤回通知的消息 ID 与收件人不一致的问题，支持自定义 `self_id`。发送结果晚于回显时保留原事件。v12 可从后续引用补齐本人私信的收件人，此后只用消息 ID 即可撤回。
- 频道撤回通知用 `user_id` 标识原作者，未知操作人 `operator_id` 在 v11 中为 `0`，在 v12 中为空字符串。改名、群管理和好友操作失败时返回 Oopz 的错误原因。
- v11 的登录号可用于查询本人资料。本人提及、消息、撤回、成员和好友查询使用同一登录号。缺少作者时使用 `0`，昵称查询失败仍会投递消息。
- v11 的 `send_msg` 支持根据单个目标 ID 选择私聊或群聊。`get_msg` 保留回显的群号、昵称和消息段，更换登录号后仍能识别引用原文的作者和提及对象。`get_group_info` 会报告频道查询失败。
- v11 快速回复群消息默认提及发送者，支持 `at_sender=false`。好友请求上报可返回 `approve` 和 `remark`。直接调用 `set_friend_add_request` 时省略 `approve` 表示同意。申请通过后才设置备注。
- v11 的 `set_group_ban` 省略时长时按 1800 秒请求，对应 Oopz 的 1 小时档位。直接调用和快速操作中显式传 `0` 均解除禁言。该操作默认关闭，启用后作用于整个域。
- v12 可在 `OopzConfig` 中直接配置。正反向 WebSocket 建连后依次发送 `connect` 和 `status_update`，在线状态变化时继续上报。已上线的 Bot 停机前会发送一次离线状态。
- 主动停机或鉴权失败无法恢复时，v12 离线 Webhook 合计最多等待 2 秒。网络断线或单独停止网关时，仍按正常流程处理上报响应。
- v12 设置自定义 `self_id` 后，本人消息、撤回、好友和成员查询、提及使用相同 ID，NoneBot 的 `to_me()` 可以识别对机器人的提及。
- v12 回复时只接受同一会话中已保存的 v12 消息 ID。误传 v11 消息号、Oopz 原始消息 ID 或其他会话的 ID 时返回 `10003`。一条消息含多个引用段时返回 `10006`。
- v12 Webhook 携带 `X-OneBot-Version` 和 `X-Impl`，按顺序执行接收端返回的 JSON 动作列表。空的 HTTP 200 和 HTTP 204 均视为确认收件。
- v12 修复 `/status` 和 GET 动作传参。频道列表和详情补上域 ID，空语音频道返回空成员列表。自定义 `self_id` 时仍使用 Oopz 账号查询好友备注。
- v12 将撤回通知的 `message_delete` 拆分为 `channel_message_delete` 和 `private_message_delete`。编辑和撤回缺少作者时，按会话内的消息记录恢复原 ID。频道创建和删除通知支持 NoneBot 的对应事件类。
- v12 引用或撤回已清理的 OneBot 消息 ID 时返回参数错误。
- v12 区分消息 ID 和事件 ID，避免连续通知或多次编辑被误判为重复事件。`alt_message` 包含提及和图片占位。

## 0.18.0

### 新增

- `Person` 支持读取用户的当前动态和展示开关，以及设置或清空当前账号的游戏、听歌动态。设置游戏动态时可指定官方游戏图标 ID。
- 新增原生语音后端，语音功能不再需要安装 Chromium。它用 aiortc 直接接入 Agora，断线后自动重连并继续播放；加入失败时的异常会说明具体原因。

### 变更

- `voice_backend` 默认值由 `browser` 改为 `native`，其他取值现在会报错。原生后端只通过 UDP 发送音频；网络不允许出站 UDP 时，请设置 `voice_backend="browser"` 使用原来的浏览器后端。
- 新增依赖 `aiortc` 和 `av`。
- `playwright` 改为可选依赖，默认安装不再包含。使用浏览器登录或 `voice_backend="browser"` 时，请安装 `oopz-sdk[browser]`。
- `oopz-login` 命令默认改用 API 登录；需要浏览器登录时加 `--browser`，使用 `--headful` 等浏览器选项时会自动启用。
- 按 Oopz 网页端当前协议同步接口：
  - `get_joined_areas()` 改用 `/trs/subscribe/v1/list`，只返回域；新接口不返回 `banner`、`subscript`，这两个字段固定为默认值。
  - `Channel.create_channel()` 对所有频道类型发送 `vender`，只有语音频道发送 `maxMember`。
  - 新增官方线路 `gateway-n.oopz.cn` / `ws-n.oopz.cn` 的自动配对，`app_version` 默认值更新为 `91628`。
- `AreaInfo`、`AreaMembersPage`、`AreaUserDetail`、`UserInfo`、`Profile`、`Message`、`ChannelSign` 补充服务端新返回的字段。

### 修复

- 识别新的频道创建事件 `64` 和频道删除事件 `15`，仍分发为 `channel.create`、`channel.delete`；此前它们是未知事件，频道缓存也不会失效。
- 新增消息置顶事件 `30`，分发为 `message.top`。
- 新增屏幕分享事件 `33`，分发为 `voice.screen_share`。
- 新增帖子事件：审核结果 `103`（`article.audit`）、互动通知 `104`（`article.interaction`）、状态变化 `105`（`article.status`）。
- 修复撤回表情回应不生效：现与网页端一致发送 `WITHDRAWN`。此前发送的是 `WITHDRAW`，实测频道消息会返回成功，但表情仍然保留。自行拼接请求的代码也需要改用新值。
- 使用 `Mention`、`MentionAll` 片段发送消息时自动填写 `mentionList`、`isMentionAll`；此前两者为空。
- 修复 OneBot v11 私聊和 v12 发送艾特消息时抛出 `TypeError`，v11 群消息补传艾特列表。
- 修复 OneBot v11、v12 中对方撤回私信的通知与原消息 `message_id` 不一致。
- 历史消息接口返回的艾特不含用户 ID，现从正文补全，`Message.segments` 可以正确识别。
- 修复目标成员处于禁言或禁麦状态时，`get_area_user_detail()`、`get_area_info()` 因到期时间为整数而抛出校验错误；`edit_user_role()` 和 OneBot 的成员信息查询也受此影响。
- 修复 `articles.upload_image()` 上传 PNG 等图片时被服务端以“参数有误”拒绝，现与网页端一致按 `WEBP` 申请上传地址。
- `update_self_introduction()` 成功后清理当前账号的资料缓存，`get_self_detail()` 不再返回旧的自我介绍。
- `Message` 补充自定义表情消息的 `sticker_id`、`file_key`、`url`、`animated` 字段，消息事件和历史消息都能读取。

## 0.17.1

### 变更

- 删除 `Article` 上的 `create_channel()`、`update_channel()`、`delete_channel()`，帖子频道统一用 `Channel` 服务创建、修改和删除。
- `Channel.create_channel()` 新增的 `secret` 参数以及 `Channel.update_channel()` 新增的帖子频道参数（`article_gap_second`、`comment_gap_second`、`article_control_enabled`、`article_roles`）在发请求前先检查类型和范围，不再把 `"false"` 等传错的类型强转成布尔值或整数。

### 修复

- 发帖和改帖没有附件时，`cover_index` 传非 `0` 会直接报错。
- 发评论时 `image_list`、`mention_list` 里有空字符串不再忽略，直接报错。
- `show_cover` 类型传错时改抛 `TypeError`，整数不是 `0`/`1` 时抛 `ValueError`。
- `Article.upload_image()` 上传时带上图片对应的 `Content-Type`，传入 `"MP4"` 等非图片类型时直接报错。

## 0.17.0

### 新增

- 新增 `Article` 帖子频道服务，并挂载至 `OopzRESTClient.articles` 与 `OopzBot.articles`（同时从顶层 `oopz_sdk` 导出 `Article`）：
  - 帖子频道管理：`create_channel()`、`update_channel()`、`delete_channel()`。
  - 分区管理：`get_sections()`、`create_section()`、`edit_section()`、`delete_section()`。
  - 媒体上传：`get_upload_presign()`、`upload_image()`，支持帖子正文、封面与评论图片上传。
  - 帖子与点赞：`get_articles()`、`get_article_detail()`、`create_article()`、`edit_article()`、`delete_article()`、`like_article()`、`unlike_article()`、`get_article_likes()`。
  - 评论与互动：`get_comments()`、`create_comment()`、`reply_comment()`、`delete_comment()`、`like_comment()`、`unlike_comment()`。
- `ChannelType` 新增 `ARTICLE`；`Channel.create_channel()` 支持创建帖子频道与 `secret` 参数，`Channel.update_channel()` 支持配置发帖/评论频率与发帖权限控制；`ChannelSetting`、`ChannelEdit`、`ChannelInfoSettings`、`ChannelCreateEvent`、`ChannelUpdateEvent` 同步补充 `article_gap_second`、`comment_gap_second`、`article_control_enabled`、`article_roles` 字段。
- `oopz_sdk.models` 新增并导出 13 个帖子相关模型：`ArticleSection`、`ArticlePresignResult`、`ArticleAttachment`、`ArticleCover`、`ArticlePublishResult`、`ArticleInfo`、`ArticleListPage`、`ArticleLikeUser`、`ArticleLikeListPage`、`ArticleCommentImage`、`ArticleComment`、`ArticleCommentCreateResult`、`ArticleCommentListPage`。

### 文档

- 新增 `docs/reference/article-service.md` 并接入 `mkdocs.yml` 导航；同步补充 `channel-service.md`、`services.md`、`models.md`、`events.md` 中帖子频道与帖子模型说明。

## 0.16.0

### 新增

- 官方 HTTP 与 WebSocket 网关自动配对：构造 `OopzConfig` 时，未指定 `ws_url` 会按 `base_url` 选择主线路、`gateway1/ws1`、`gateway2/ws2` 或 `gateway-web1/ws-web1`。显式 `ws_url` 优先，自定义 HTTP 地址不推测事件域名，默认回退到主 WebSocket 线路。
- `OopzConfig.from_env()` / `from_env_async()` 支持读取 `OOPZ_BASE_URL` 与 `OOPZ_WS_URL`，支持自定义前缀，关键字参数覆盖对应环境变量。线路设置适用于登录后的 API 和事件连接，不改变密码登录接口；运行中切换线路需重新创建配置与客户端。

### 修复

- `OopzConfig._require_env()` 校验通过后没有返回值，`OopzConfig.from_env()` 走凭据分支时读到的 `device_id` / `person_uid` / `jwt_token` / `private_key` 全部为空，配置对象创建成功但凭据为空，直到首个请求鉴权失败才暴露；`strip` 参数同时一直未生效，PEM 私钥和密码的首尾空白现在按原样保留。
- `OopzRateLimitError` 把 `status_code=429` 写死后再转发 `**kwargs`，与调用方传入的同名参数冲突，命中 429 时抛出的是 `TypeError` 而不是 `OopzRateLimitError`，`request_data_with_retry` 的退避重试因此从未生效，下游按 `except OopzRateLimitError` 编写的限流处理同样不生效。`status_code` 改为默认值 429 的关键字参数，显式传入时以传入值为准。
- 模型层对可选字段收到的显式 `null` 统一按缺省处理：`default_factory` 只在键缺失时生效，接口对空频道分组返回 `"channels": null` 会抛 `ValidationError`，只要账号加入的任意一个域里存在空分组，`AreaService.populate_names()` 就会中断、客户端无法启动。必填字段收到 `null` 仍照常报错。
- `HttpTransport._error_message()` 对 `message` 字段直接调 `.strip()`，键存在且值为 `null` 时抛 `AttributeError` 并覆盖服务端返回的真实错误信息；该方法是 429、鉴权失败、非 200 和业务失败四个分支的公共出口。相邻 `error` 字段的同类问题已在 0.15.0 修复，本次补上遗漏的 `message`。
- `oopz_sdk/version.py` 的 `__version__` 自 0.9.0 起未随发版更新，与 `pyproject.toml` 声明的版本号不一致，导致 `oopz_sdk.__version__` 长期报告过时版本；现已同步，并新增测试防止两处再次跑偏。
- 登录接口返回 `429` 改按瞬时错误处理。此前 429 落进 `status_code >= 400` 分支，抛的是 `OopzPasswordLoginError`（`OopzAuthError` 子类），`AuthManager` 当作凭据被拒绝直接上报停机，无人值守的 Bot 会被一次限流打死；而 5xx 和网络错误早已归为可重试。现改抛 `OopzConnectionError` 并携带解析后的 `Retry-After`，`AuthManager` 退避时取自身递增退避与 `Retry-After` 的较大值。`Retry-After` 只识别秒数形式，缺失或非法时退化为原有退避。401 等真正的凭据失败仍保持永久性错误。

## 0.15.0

### 新增

- 新增 `General` 通用服务，并在 `OopzRESTClient.general` 与 `OopzBot.general` 上挂载；新增 `get_daily_speech()` 获取每日一言及作者，返回 `DailySpeech` 模型。
- `AreaService` 新增 `get_area_operate_logs()`，支持按分页偏移量和操作类型查询域操作日志，返回 `list[AreaOperateLogEntry]`。
- `Channel` 服务新增 `drag_member()`，支持将成员移动到指定语音频道；未提供来源频道时会自动查询成员当前所在频道。
- 新增并导出 `AreaOperateLogEntry`、`DailySpeech`、`NamePopulationResult` 模型，同时补充导出 `VoiceChannelMemberInfo`。

### 变更
- 
- `AreaService.enter_area()` 的返回值由原始 `dict` 收敛为 `OperationResult`，与其他操作类接口保持一致。
- `AreaService.populate_names()` 的返回值由 `dict` 改为带类型的 `NamePopulationResult`；字段仍为 `areas_named` 和 `channels_named`。
- 消息发送的 `attachments` 与 `mention_list` 现在要求分别传入 `Attachment` 和 `MentionInfo` 模型，并在发送前统一序列化为 API payload；传入错误类型会立即抛出 `TypeError`。

### 修复

- 修复 HTTP 错误响应中的 `error` 字段为 `null` 时调用 `.strip()` 导致异常的问题。

### 文档

- 补充域操作日志、语音频道成员移动和每日一言接口文档，并将 `General Service` 加入 Service 总览与文档导航。

## 0.14.0

### 新增

- 新增统一认证管理组件 `AuthManager`（可从 `oopz_sdk` 或 `oopz_sdk.auth` 导入），由 `OopzBot` 生命周期托管，统一处理 JWT 临期续期、鉴权失效后的单次重登重试，以及不可恢复时上报停机：
  - 密码登录后的 `OopzConfig` 自动携带续期能力；静态凭据可通过自定义 `auth_relogin` 回调启用无人值守续期，未提供时退化为「失效即上报」。
  - REST：命中 `401`/`428` 时若可续期，自动重登并对该请求重试一次；不可恢复则抛 `OopzAuthError`。
  - WebSocket：运行期 JWT 临期由后台任务主动续期并用新 token 重连（计划内轮换走静默干净重连，不触发 `on_error`）；握手被 `401`/`428` 拒绝、或运行期鉴权校验失败（服务端 `event=21` 且 `body.checkRes=false`）均升级为 `OopzAuthError`，先尝试续期恢复，不可恢复才升级为致命错误停止重连，避免用失效 token 无限重连。
  - 续期沿用现有 `device_id` 和签名私钥，新凭据就地写回当前 `OopzConfig`，REST 请求头与 WS 鉴权帧随即使用新 token。
  - `auth_refresh_threshold_seconds` 可配置临期阈值（默认 300 秒）。
  - 无人值守续期遇瞬时错误（网络/超时/5xx，`OopzConnectionError`）会有限次退避重试，仅凭据被拒（`OopzAuthError`）才上报为不可恢复并停机。

### 变更

- 密码登录改为「纯 API 登录」：`login_with_password` / `login_with_password_sync` 不再在 API 登录失败时自动回退到浏览器（Playwright）登录，失败按真实原因抛出（账号密码错误/风控 `OopzPasswordLoginError`，网络/超时/5xx `OopzConnectionError`）。`login(method="password")` / `password_api` / `auto` 默认均走 API 登录；浏览器登录仅在显式 `method="password_browser"`、直接调用 `login_with_playwright_password`，或命令行 `oopz-login` 时进行。此举去除隐式降级，避免无人值守场景被浏览器验证码/风控交互阻塞。
  - `login_with_password(...)` 参数收敛为 `phone` / `password` / `device_id` / `timeout`（默认 `20`），不再接受浏览器相关参数（`headless` / `browser_data_dir` / `chromium_executable_path` / `proxy` 等仅在 `login_with_playwright_password` 上保留）。

### 优化

- `AuthManager.handle_auth_error(...)` 新增 `observed_token_version` 入参：HTTP 请求在失效重试前会快照 token 版本，若请求在途期间凭据已被后台续期轮换，则直接复用当前新 token 重试，不再触发一次多余的强制重登。

### 修复

- 事件分发器不再吞掉来自事件处理器的 `OopzAuthError`：处理器内 REST 调用遇到不可恢复的鉴权失效（HTTP 层单次重登重试后仍失败）时，异常会向上传播并由 WS 客户端升级为致命错误触发全局停机，不再出现「连接仍在但后续鉴权请求持续失败」的状态。其它处理器异常仍维持原语义：记录日志并派发 `error` 事件，不中断 Bot。
- 补充声明缺失的 `requests` 运行时依赖：`oopz_sdk.auth.api_password_login`（纯 API 密码登录）顶层 `import requests`，但 `pyproject.toml` 未声明该依赖，全新环境安装 SDK 后 `import oopz_sdk` 会直接抛 `ModuleNotFoundError: No module named 'requests'`。
- 认证失败状态码不再把 `403` 当作凭据失效：`403` 通常表示对具体资源无权限（如向无权限频道发消息），属正常业务返回，之前会被升级为 `OopzAuthError` 并导致整个客户端停机。现仅 `401`/`428` 视为凭据失效。
- `OopzAuthError` 现携带 `status_code`/`payload`/`response`，便于 `on_error` 等处理器编程判断，而非解析报错字符串。
- `jwt_expired()` 新增 `leeway` 时钟容差参数，`OopzConfig` 启动期 JWT 过期预检默认容忍 `JWT_EXPIRY_LEEWAY_SECONDS`（60 秒），避免本地时钟偏快误判有效 token 过期。

### 说明

- 启动期凭据校验为快速失败语义：`OopzConfig.ensure_credentials()` 检测到本地可判定的 JWT 过期会抛 `OopzAuthError`；未配置续期能力时 `_warmup_self_identity_cache` 在遇到 `OopzAuthError` 时会中断 `OopzBot.start()`（不再仅记录 warning）。
- 未提供续期凭据（仅静态 `jwt_token`）时，鉴权失效仍为「快速失败 / 停机」语义；提供续期凭据后则优先尝试续期恢复。

## 0.13.0

### Changed

- 推荐登录入口调整为先创建 `OopzConfig(...)`，再调用 `await config.login(...)`。
- 添加`from_env_async`和`from_env`使用环境变量的方法
- 修复`RetryConfig`中语义不一致的问题, 将`rate_limit`和`request_config`的设置从`retry`中分离, 将 `RateLimitConfig` 中 `interval`
的值置零, 默认不设置请求频率控制

### Deprecated

- `OopzConfig.from_password()`
- `OopzConfig.from_password_env()`
- `OopzConfig.from_password_env_sync()`

## 0.12.0

### 修复

- 改进agora playweight client, 修复了因为random id导致的无法让用户在client中调整声音, 显示闭麦闭扬声器但是有声音, 没有声音提示的问题

## 0.11.1

### 修复
- 修复文档

## 0.11.0

### 新增

  * 新增 SDK 内部缓存存储 `CacheStore`，支持用户基础信息、用户详细资料、域频道、域成员分页和域内昵称等高频查询结果缓存。
  * `Person` 服务新增用户基础信息批量查询缓存，并为 `get_person_info()`、`get_person_detail_full()`、`get_self_detail()` 增加 `force` 参数，支持跳过缓存强制刷新。
  * `AreaService.get_area_members()` 新增短 TTL 分页缓存，并新增 `get_all_area_members()` 用于分页拉取域成员列表。
  * OneBot v11 适配器新增 `get_group_member_list` action，用于返回 Oopz 域成员到 OneBot 群成员列表的兼容结构。
  * 新增语音频道互动贴纸枚举 `VoiceInteractionSticker`，并新增 `Message.send_voice_channel_interaction()` 用于向语音频道成员发送互动贴纸。

### 变更

  * `OopzConfig` 增加多项缓存容量和 TTL 配置项，允许调用方按使用场景调整缓存策略。
  * `get_area_members()`、`get_user_area_nicknames()` 等读接口支持通过 `force=True` 跳过缓存读取。


## 0.10.0

### 新增
- 添加 Message Reaction 相关接口。
- 添加 `ctx.react()` 快捷方法。
- 添加 reaction emoji 映射工具。
- 补充 reaction 相关文档。

### 修复
- 修复 README OneBot badge 链接。
- 修复 OneBot 配置文档链接括号错误。

## 0.9.1 - 2026-05-05

### 修复

修复PyPI上传问题

## 0.9.0 - 2026-05-05

### 新增

- OneBot 适配器：`v11` / `v12` 拆分为子包（`adapter`、`server`、`event`、`message`、`types`），结构与文档对齐；补充安装与工具方法。
- 配置项扩展：`OopzConfig` 增加 OneBot 与反向 WebSocket（含 `universal`）等相关开关，便于与框架对接。
- 域服务：支持批量订阅域事件。
- 文档：适配器总览、OneBot v11/v12 专页、`message-id` 说明；新增 AstrBot、HoshinoBot 等平台接入说明。

### 变更

- 反向 WebSocket 的 universal 行为与配置说明已按实现调整。

### 修复

- `set_user_remark_name` 等行为与文档/协议不一致处已修正。
- 频道删除等事件在仅返回 `group` 等字段时的解析问题已修复。
- 合并分支后的 import 错误已清理。

## 0.8.0 - 2026-04-28

### 变更

- **BREAKING**：彻底移除内置「自动撤回」机制。删除 `AutoRecallConfig` 类、`OopzConfig.auto_recall` / `auto_recall_enabled` / `auto_recall_delay` 四个字段及 property、`Message.send_message` 的 `auto_recall` 参数，以及 `_schedule_auto_recall` / `_do_auto_recall` 两个内部协程。原实现用 `loop.create_task` 起的撤回任务不进 bot 任务集合，`bot.stop()` 不会 cancel，错误只进 logger 不抛、调用方无法感知撤回成败、也无法取消未到期的撤回；同时 `send_private_message` 不参与这套机制，所谓"全局"从一开始就是半残的。需要"发完延迟撤回"行为的调用方自行 `asyncio.create_task(asyncio.sleep + bot.messages.recall_message)`，task 生命周期与错误处理由调用方掌握；docs `recipes/recall-message.md` 给出 5 行的参考写法。`recall_message` / `recall_private_message` / `ctx.recall()` 三个真正的撤回 API 不变。
- `ChannelEdit.accessible` 属性内部更名为 `accessible_roles`（Pydantic alias 仍为 `"accessible"`，`to_request_body()` 产出的 JSON 字段不变，对服务端完全兼容）。直接通过属性访问 `.accessible` 的调用方需要改为 `.accessible_roles`。
- `HttpTransport.request_json` 与 `OperationResult.from_api` 对 `status` 字段改为严格布尔：字符串 `"false"` / `"0"` / `"no"` 等会被正确判为失败，不再因为 Python 真值规则被当成"字符串 true"而误判成功。若服务端个别接口用字符串下发 `status`，之前被静默当成功的响应现在会按真实失败处理。

### 新增

- `oopz_sdk.utils.payload.coerce_bool`：严格把 API payload 里的值转成 `bool`——`bool` 原样；`int` / `float` 按 `!= 0`；`str` 大小写不敏感白名单（`true/1/yes/y/on` → True，`false/0/no/n/off/""` → False）；未知字面量走 `default` 兜底。与 `safe_json_loads` 一并从 `oopz_sdk.utils` 导出。
- `ChannelType.AUDIO`：语音频道在协议里可能返回 `AUDIO` 而不是 `VOICE`，枚举补齐，`CreateChannelResult` / `VoiceChannelMemberInfo` 不再因此 `ValidationError`。`Channel._get_voice_channel_ids` 继续兼容两个值。
- `AudioAttachment` / `FileAttachment`：`Attachment.parse` 现在支持 `attachmentType=AUDIO / FILE`，消息里的语音与文件附件不再被当作未知类型丢掉；两者均提供 `from_manually(...)` 构造器，并从 `oopz_sdk.models` 导出。`AudioAttachment.duration` 自动强转 `int`。
- `ChannelDeleteEvent` + 事件名 `channel.delete`：`EVENT_CHANNEL_DELETE` 现在会被 `EventParser` 归类为独立事件（此前走 `UnknownEvent`）。
- `CreateChannelResult.channel_id` 字段：服务端在创建频道响应里可能用 `id` / `channel` / `channelId`，现在都归一到 `channel_id`（模型 alias `"id"`），且支持 `int` / `float` / `str` 三种原始值。
- `examples/voice_join_and_play.py`：语音频道加入 + 推流播放示例。展示 `bot.start()` 放入 `asyncio.create_task`、主协程通过 `@bot.on_ready` + `asyncio.Event` 等 WS 就绪后再做 `voice.join` / `voice.play_file` 的正确异步生命周期，最后在 `finally` 里 `bot.stop()` 并回收后台任务。

### 修复

- `OperationResult.from_api(None)` 现在会返回 `ok=True`。这和 `HttpTransport.request_data()` 对 `{"status": true, "data": null}` 的处理保持一致：外层响应已经确认成功时，空 `data` 代表“没有额外结果”，不再把撤回、禁言、删频道等操作误报为失败。
- 发布包现在包含 `oopz_sdk/assets/voice/agora_player.html`。此前 wheel 里只带了 `py.typed`，安装后的语音浏览器后端会因为找不到页面文件而无法启动。
- `Voice.join` 在调用 `enter_channel` 之前严格校验 `rtc_uid`：`None` 用后端默认 UID；非负整数或"整数字符串"通过；`bool` / `float` / 非数字字符串 / 负数一律提前抛 `TypeError` / `ValueError`。此前非法 UID 要等 `BrowserVoiceTransport.join` 里 `int(uid)` 才崩，届时服务端已经记录加入语音房，留下脏状态。
- `Voice.join` 的 post-`enter_channel` 失败完整回滚：`sign` 为空、`backend.join` 抛错或返回 `False`、`_send_identity_once` 返回 `False` 这三条路径都会调用 `backend.leave()` + 服务端 `leave_voice_channel`（后者 try/except 吞错，防御性），不再出现"Oopz 侧已记录加入、Agora / 浏览器桥实际没进去"的不一致。`_send_identity_once` 返回 `bool`，首次失败触发 `Voice.leave()` 完全清理；心跳循环里的后续失败仍只记 debug 日志、等下次重试。
- `AreaService.cache_max_entries <= 0` 现在真正关闭域成员缓存：新增 `_cache_disabled()`，`get` 直接返回 `None`、`set` 清空已有条目并跳过写入。此前因 `if len(store) >= 0` 恒真、空字典再去 `min()` 会抛 `ValueError`，把缓存开关卡死在"永远写不进来"。驱逐从 `if` 改为 `while`，支持阈值调小时一次性清理多条。
- `PrivateSession.from_api` 不再因为数字型 `sessionId` / `uid` / `lastTime` 抛 `ValidationError`：这些字段统一强转 `str`（`None → ""`、`bool → "true"/"false"`、`float.is_integer() → "1"`、其它 `float → str(value)`），`mute` 走 `coerce_bool`。
- `Channel.create_channel(channel_type=ChannelType.TEXT)` 不再 `Object of type ChannelType is not JSON serializable`：枚举入参会统一取 `.value` 字符串；非 `str` / 非 `ChannelType` 类型抛 `TypeError`，不再把错误留给 `aiohttp` 的 JSON 序列化。
- `ChannelSetting` / `ChannelCreateEvent` 合并 `accessibleRoles` 与 `accessible` 两种 key：只给短 key 的响应不再被读成空列表，避免"改频道名不改权限"的编辑请求把 `accessible: []` 回写到服务端清掉可见角色。优先级：非空 `accessibleRoles` > 非空 `accessible` > 空列表兜底。
- `ChannelCreateEvent` 支持协议里 `type` 或 `channelType` 任一写法：之前只读 `channelType`，对端只下发 `type` 时 `channel_type` 会读成空串。
- `MessageDeleteEvent.isMentionAll` 从 `bool(v or "")` 的诡异写法改为 `coerce_bool(v, default=False)`；原写法字符串 `"false"` 会被当成 mention 全员。
- 各模型 / 事件的布尔字段整体切到 `coerce_bool`，修掉 "`bool("false") == True`" 这类 Python 真值陷阱。覆盖：`UserInfo.online`、`Profile` 9 个字段、`UserLevelInfo.hasNotReceivePrize`、`ChannelSetting` 6 个字段、`VoiceChannelMemberInfo.isBot`、`CreateChannelResult.secret`、`ChannelUpdateEvent` / `ChannelCreateEvent` 布尔字段、`RoleChangedEvent.isDisplay`、`Message.isMentionAll` / `Message.senderIsBot`、`MentionInfo.isBot`、`Attachment.animated`、`RoleInfo.owned`。
- `ChannelGroupInfo.is_enable_temp` 用 `AliasChoices("IsEnableTemp", "isEnableTemp")` 兼容两种 casing；序列化仍走 `"IsEnableTemp"` 不破坏回写。

### 改进

- `pyproject.toml` 将 `license-files = []` 改回 `["LICENSE"]`，消除 setuptools 关于 `LICENSE` 未声明的告警，与 `MANIFEST.in` 的 include 保持一致（0.6.1 修过一次，0.7.0/0.7.1 又回退成空数组，这里重新落地）。
- `oopz_sdk/models/attachment.py` 删除 `Attachment.parse` 中 `raise` 之后的 unreachable 赋值。

## 0.7.2 - 2026-04-26

### 变更

调整了 `edit_user_role`、`enter_channel`、`leave_voice_channel`、`get_voice_channel_for_user`、`top_message`、`mute_mic` 的参数顺序，提高可读性。

## 0.7.1 - 2026-04-24

### 变更

- 移除 `OopzConfig.default_area` / `default_channel` 两个字段。`OopzBot.send / reply / recall` 的 `area / channel` 固定为必填位置参数（延续 0.7.0 行为），不再从配置回落。0.6.2 曾引入的回落机制本版本确认放弃，调用方需显式传 `area / channel`，或使用 `ctx.reply()` 等从事件上下文推导的便捷入口。

### 修复

- `Channel.leave_voice_channel` 把 `area` 从 `Optional[str] = None` 改为必填 `str`，并补充空串校验。原先 `area=None` 会被原样拼进 `params`，实际只会让服务端返回错误，没有可用场景。
- `Channel.enter_channel` / `get_voice_channel_members` 补上 `area` / `channel` 的类型标注与空串校验，对齐 0.6.0 立的「必填参数缺失一律抛 `ValueError`」约定。
- `AreaInfo.private_channels` 从 `list[dict[str, Any]]` 改为 `list[str]`。服务端实际下发的是私密频道的 id 字符串列表，原先的 `dict` 声明会让 `areas.get_area_info` 在任何含有私密频道的域上直接 pydantic `ValidationError`（联调已复现）。

### 改进

- `services/message.py` 的参数类型标注修齐：`send_message` 的 `attachments / mention_list / style_tags / reference_message_id` 改为 `Optional[...]`、`auto_recall` 补 `bool`；`recall_message.timestamp` 改为 `Optional[str]`。此前同一个文件里 `send_private_message` 已写成 `Optional[...]`，两种风格并存会让类型检查器误报。
- `Channel._get_voice_channel_ids` 的返回类型从 `list[str] | dict[str, str]` 收敛到真实的 `list[str]`，`dict` 分支是历史遗留注解，从未出现过。
- `AutoRecallConfig.delay` 由 `int` 改为 `float`（配套 `OopzConfig.auto_recall_delay` / `Message._do_auto_recall.delay`），允许设置亚秒级延迟，和 `asyncio.sleep` 的实际类型对齐。
- 删除 `oopz_sdk/transport/__init__.py` 的 `try / except ModuleNotFoundError: WebSocketTransport = None` 兜底：`transport/ws.py` 只依赖 `aiohttp` 和 stdlib，而 `aiohttp` 已经是硬依赖，真正缺失时 `transport/http.py` 的 `import aiohttp` 就已经先炸；和 0.7.0 已清理的两段 `OopzBot / OopzWSClient` 占位块是同类死代码。
- `transport/proxy.py::build_requests_proxies` 注释说明它是遗留 API、仅为兼容保留，新代码应使用 `build_aiohttp_proxy`。

## 0.7.0 - 2026-04-24

### 变更

- `AreaService.enter_area` 失败行为从返回 `{"error": ...}` dict 改为抛 `OopzApiError`，与其它 service 统一。调用方需从判断返回值改为 `try/except OopzApiError`。
- 依赖集合调整：从 `dependencies` 移除 `requests` 与 `websocket-client`（SDK 运行时早已不再使用，保留反而会强迫使用方额外安装）。如果上层项目间接依赖这两个包，请自行在自家 `requirements` 声明。

### 新增

- 事件解析器支持三种此前会被静默丢弃的事件类型:`EVENT_MESSAGE_EDIT` → `message.edit`、`EVENT_PRIVATE_MESSAGE_EDIT` → `message.private.edit`、`EVENT_PRIVATE_MESSAGE_DELETE` → `recall.private`。
- `OopzBot` 新增 `on_message_edit` / `on_private_message_edit` / `on_private_recall` 三个 decorator,对应上述事件。
- `pyproject.toml` 补上 `Programming Language :: Python :: 3.13` classifier。
- `VoiceChanelMemberInfo`(历史拼写错误)现在同时以正确拼写 `VoiceChannelMemberInfo` 暴露,老名字保留作为 alias 不破坏既有代码。

### 修复

- `HttpTransport.request_data` 把合法的 `{"status": true, "data": null}` 响应错误地当成失败抛 `OopzApiError`,改为只在真正没有 `"data"` 键时才抛,行为与 `request_data_with_retry` 对齐。
- `CreateChannelResult.from_api` / `UserInfo.from_api` 的返回类型注解写成了别的模型名,导致静态类型检查报错,修正为各自模型本身。
- `Channel.get_voice_channel_for_user` 此前遍历 `.roles()`(语音成员结构上并没有这个方法),改为 `.items()` 真正可用;同时补上 `area: str` 类型标注与说明。
- `Message.get_channel_messages` 补上 `area / channel / size` 的必填与范围校验,避免把空串 / 非法 size 直接发给服务端。

### 改进

- `Media.upload_file` 的本地文件读取改走 `asyncio.to_thread`,不再在事件循环里做同步 I/O。
- 删除 `oopz_sdk/__init__.py` 与 `oopz_sdk/client/__init__.py` 中两份"缺 `aiohttp` 时给 `OopzBot`/`OopzWSClient` 塞占位类"的 try/except 块：真实导入链路在更早的 `from .client.rest import ...` 就会因为缺 `aiohttp` 失败,这两段兜底永远走不到,是纯死代码。
- 删除 `BaseService` 中未被任何 service 调用的 HTTP 包装方法(`_get / _post / _put / _patch / _delete / _request`)及配套的 `_raise_api_error / _error_payload / _error_message / _retry_after_seconds` 错误处理助手,以及 `copy` / `safe_json` 两个只服务于这些死代码的 import。
- `Config.DEFAULT_HEADERS` 的 `Accept-Encoding` 不再从 `requests.utils.DEFAULT_ACCEPT_ENCODING` 取值,改为直接写 `"gzip, deflate"`,去掉对 `requests` 的最后一处硬依赖。
- `services/member.py::get_person_info` 的 `uid: str = None` 修正为 `uid: Optional[str] = None`。

### 备注

- `Moderation.mute_mic` 同时传 `params` 与 `body`,和同文件其它 mute/unmute 方法的调用风格不一致,本版本未改动行为,仅在源码里留了 TODO 说明,等确认服务端真实契约后再处理。

## 0.6.2 - 2026-04-23

### 修复

- 事件名对齐：`EventParser` 对 `EVENT_MESSAGE_DELETE` 发出的事件名从 `"message.delete"` 改为 `"recall"`，使 `@bot.on_recall` 真正能收到撤回事件（原先注册和派发名字不一致，回调永远不触发）。
- `Message.get_channel_messages` 响应校验逻辑修正：之前 `not isinstance(data, dict) and data.get("message", ...)` 条件既判断反（`and` 让正常 dict 跳过校验）又字段名写错（单数 `message`）且未处理 `data.get("messages") is None` 的情况；现在改为 `or` + 复数字段名，保证 payload 不合法时立即抛 `OopzApiError`。
- `HttpTransport.request_data_with_retry` 行为与 `request_data` 对齐：缺少 `data` 字段改为抛 `OopzApiError`，不再静默返回 `None`；移除永远不会触发的 `except KeyError` 分支，并修正兜底 `RuntimeError` 错误文本。
- `HttpTransport.request` 非 429 错误现在会读取服务端返回的 `message / error` 字段作为错误消息，与 429 分支保持一致，不再丢服务端的错误原因。
- `Signer._resolve_key` 不再在 `private_key=None` 时静默生成一把随机 RSA 密钥（那会导致签名完全对不上服务端），直接抛 `OopzAuthError`。

### 改进

- `OopzBot.send / reply / recall` 在未显式传 `area / channel` 时会回落到 `OopzConfig.default_area / default_channel`，都没有则抛出明确的 `ValueError`，而不是把 `None` 一路送到 API 里得到一个看不懂的服务端错误。
- 删除 `HttpResponse.raise_for_status`（内部无调用，且抛的是 `RuntimeError` 与 SDK 的 `OopzApiError` 体系不一致）。
- 清理 `BaseService` 中未被调用的 `_model_error` / `_invalid_dict_item_payload` 方法，以及相关 `inspect` 依赖。
- 清理 `oopz_sdk/models/base.py` 与 `oopz_sdk/models/message.py` 中未使用的 `dataclasses` / `Self` 等 import 和双空格。

### 测试

- 新增 `tests/test_event_parser.py`，固定 `EventParser` 对 chat / private / recall / heartbeat 事件的事件名契约，防止以后再次漂移。

## 0.6.1 - 2026-04-23

### 修复

- 打包恢复 `LICENSE` 文件：`pyproject.toml` 将 `license-files` 从空数组改为 `["LICENSE"]`，并在 `MANIFEST.in` 中显式 include，符合 MIT 协议的传递要求。
- 移除随 wheel 一起发布的调试脚本 `oopz_sdk/test-client.py`，同步清理 `.gitignore` 中的相关条目。
- 移除空壳的 `OopzApiMixin`（原实现只靠 `vars(OopzRESTClient)` 复制类属性，无法拿到 `messages` / `media` / `areas` 等实例属性，继承使用必然 `AttributeError`）；同步从 `oopz_sdk.__init__` 的 `__all__` 中移除。

### 改进

- README 补充安装、凭证、发送消息、事件监听等快速上手示例，替换原先"文档暂未完成"的占位内容。
- `BaseService` 的 docstring 同步到 0.6.0 的新错误约定（必填参数缺失一律抛 `ValueError`，不再软失败）。
- CI 在 `push` 到 `main` 时也会触发测试和打包，避免主干回归遗漏。
- 清理 `oopz_sdk.utils.message_builder` 里未使用的 `import os` / `ImageAttachment`，修掉 `oopz_sdk/__init__.py` 的多余空格。
- 新增 `test.env.example`，提供 smoke 测试所需的环境变量模板。

## 0.6.0 - 2026-04-23

### 变更

- 所有 service 构造签名统一为 `(owner, config, transport, signer)`，owner 持有同级其它 service 的引用并通过 `_require_service` 访问；对老签名（`config` 首参）误用直接抛 `TypeError`，不再静默兼容。
- `OopzRESTClient` 构造签名改为 `(config, *, bot=None)`，`bot` 仅接受关键字参数。
- 所有 data model 从原先的 dataclass 风格 `BaseModel` 全面迁移到 `pydantic.BaseModel`，统一接入 `@model_validator(mode="before")` 做入参归一化，非字典 payload 直接抛 `OopzApiError`。
- 统一错误约定：service 方法的必填参数（`area` / `channel` / `channel_id` / `uid` / `target` / `message_id` 等）缺失时一律抛 `ValueError`，不再走 "`OperationResult(ok=False, message="缺少 xxx")`" 软失败。后端业务失败仍用 `OperationResult.ok=False` 或 `OopzApiError` 体系表达，调用方按需 `if not result.ok` 或 try/except。
- 删除旧的 `oopz_sdk/response.py` 和 `oopz_sdk/models/response.py`，响应构造统一收口到各模型自己的 `from_api`。
- `Message.from_api` 遇到未知附件类型从抛错改为跳过并 WARNING，避免一条坏附件拖垮整条消息解析。
- `AreaService` 缓存 TTL 的兜底值对齐 `OopzConfig` 默认值 `15.0` 秒。

### 新增

- 新增 `oopz_sdk/models/moderation.py`，承载禁言 / 禁麦相关枚举（`TextMuteInterval`、`VoiceMuteInterval` 等）与结果模型。
- `channel` / `message` / `area` / `member` service 补齐若干常用方法，并统一走 `_request_data + from_api` 的调用风格。

### 改进

- 精简 `area` / `channel` / `media` / `member` / `message` / `moderation` 等 service 代码，合计约 -4200 / +2800 行，删除大量旧兼容分支和散落在 service 内部的原始响应处理逻辑。
- `transport/http.py` 汇总公共的 `_request_data` / `_request_data_with_retry` / `request_raw` 入口，service 层直接调用，不再各自拼装。
- `member.py` 所有方法统一改为 `_request_data + from_api`，移除手写的响应解析。

### 修复

- 修复 `get_channel_messages` 响应校验字段名和类型判断错误，正确按 `messages` 数组解析。
- 修复 `channel` / `moderation` 成功路径上给 `OperationResult` 等 Result 模型误传 `response=` 参数导致的构造异常。
- WebSocket 重连等待从 `asyncio.sleep` 改为 `asyncio.Event.wait`，收到停止信号可立即退出重连循环。
- 清理 `rest.py` 里残留的 `_config` 引用。

## 0.5.0 - 2026-04-19

### 变更

- 包入口从 `oopz` 迁移为 `oopz_sdk`，旧 `oopz` 包正式移除，对外导出统一收口到 `oopz_sdk.__init__`。
- SDK 目录重组为 `auth`、`client`、`config`、`events`、`exceptions`、`models`、`services`、`transport`、`utils`、`testing`、`adapters` 等模块，原先分散实现改为按职责拆分，并加入包内 `README`、`py.typed`、调试入口和基础脚手架。
- `OopzBot` 改为统一管理 REST、WebSocket 和事件调度的高层入口，旧生命周期写法收敛为函数式事件注册；`on`、`event`、属性式事件入口统一走同一套注册路径，并新增 `on_recall`。
- 消息发送、私信、上传和部分上下文调用统一改为异步流程；HTTP 与 WebSocket 共用同一事件循环，避免连接关闭后出现循环状态异常。
- 事件上下文移除对默认 `area`、`channel` 的直接依赖，最终交给底层 service 解析；上下文同时补齐私聊发送、回复和处理能力。
- 兼容层经历从旧 `oopz` 迁入 `oopz_sdk`、再逐步清理的过程；最终删除 `compat` 目录、旧私聊 service、旧公开接口检查和 `smoke` 联调脚本，保留 `0.5.0` 需要继续维护的公开结构。
- 旧 sender facade 合并进 REST client，`OopzSender` 别名移除；示例、文档和对外入口全部切换到 `oopz_sdk`。

### 新增

- 新增 `OopzRESTClient`、`OopzWSClient`、`OopzBot`、`OopzApiMixin`、`Signer` 等新结构下的公开入口。
- 新增 `EventRegistry`、`EventDispatcher`、`EventParser`、`EventContext`，支持 `on` / `event` 注册，以及 `on_message`、`on_private_message`、`on_recall`、`on_ready`、`on_error`、`on_close`、`on_reconnect`、`on_raw_event` 等入口。
- 新增上下文便捷方法 `ctx.reply()`、`ctx.send()`、`ctx.recall()`，支持频道消息与私信场景共用。
- 新增 `Segment` 消息片段体系、图片片段模型、图片工具和消息构造工具，支持图文混合消息，并让图片片段接管附件发送流程。
- 新增 `oopz_sdk.models` 下的区域、频道、成员、消息、附件、事件、响应、片段等模型拆分文件与对外导出。
- 新增 `oopz_sdk.transport` 下的 HTTP、WebSocket、代理传输层；新增 `oopz_sdk.response` 响应辅助函数与分类异常模块。
- 新增 `oopz_sdk.testing` 测试辅助、`oopz_sdk.utils` 工具函数、`oopz_sdk.adapters.onebot` 适配入口，以及包内 `README` 与 `py.typed`。
- 新增 `Moderation` 管理相关 service 和 `oopz_sdk/test-client.py` 调试入口。
- 补充 IM 扩展接口：`send_message_v2`、会话列表、私信历史、已读状态、置顶消息、未读统计、系统消息、消息反应、消息详情。
- 补充用户侧基础查询接口：新手引导、通知设置、备注名、拉黑检查、隐私设置、通知偏好、实名认证状态、好友列表、黑名单、好友请求、钻石余额、混音器设置。
- 补充用户侧操作接口：设置备注名、发送好友申请、处理好友申请、删除好友、编辑隐私设置、编辑通知设置。
- 为各个 service 注入 bot 引用，便于消息、媒体、区域、频道、成员和管理相关能力互相协作调用。
- 新增私信事件与撤回事件处理。
- 新增可选依赖缺失时的降级提示，缺少图片处理或 WebSocket 相关依赖时会给出更明确的报错信息。

### 改进

- 完善 SDK 模型与 service 接口，补齐区域、频道、成员、消息、媒体、管理相关能力，补充分页结果、响应结构和更多服务层检查。
- 重构 REST 客户端与 HTTP client 结构，统一请求入口、错误处理、返回内容和更多检查逻辑，同时清理无用代码。
- WebSocket 底层改用 `aiohttp`，并改进重连、默认行为和回调衔接方式。
- 媒体上传在 bot 初始化阶段完成 service 准备；service 之间可通过 bot 串联调用。
- 整理 bot 高层方法与 context 高层方法，统一 `send`、`reply`、`recall` 等常用入口。
- 更新 README、包内文档和示例脚本，适配新的异步消息发送、回复、私信图片上传流程和兼容层收缩后的使用方式。
- 更新打包配置与清单，只发布 `oopz_sdk` 包内容，并确保 `py.typed` 一并进入发布产物。
- 同步整理 `.gitignore`、`MANIFEST.in` 和发布相关文件，让当前目录结构和发布产物保持一致。

### 修复

- 修复 `rest.py` 结构问题，改善 HTTP client 分层并清理无用代码。
- 修复 WebSocket 异步调用路径，避免多事件循环和循环提前关闭带来的连接问题。
- 修复上传处理、bot 默认值、媒体初始化时机与消息处理打包问题。
- 修复事件解析中 `message` 内容填充不准确的问题。
- 修复事件上下文兼容性回退，保证旧调用方式在新事件模型下仍能正确取到消息和上下文信息。
- 修复消息片段兼容性回退，补齐 REST、上下文和各 service 对消息片段的处理。
- 修复私聊相关上下文逻辑、事件消息内容解析，以及消息分发过程中的若干问题。
- 修复媒体上传异常处理和外链下载安全问题。
- 修复打包检查在 Python 3.10 环境下缺少 TOML 读取依赖的问题。
- 调整发布元数据写法，避免 PyPI 拒收 `license-file` 和 `license-expression` 字段。

### 测试

- 新增 `tests/test_oopz_sdk_services.py`，覆盖配置、签名、响应辅助、消息与私信、service、bot、事件、媒体、传输和可选依赖行为。
- 新增 `tests/test_examples.py`，确保示例脚本可以被加载而不直接执行主流程。
- 新增 `tests/test_packaging.py`，检查发布配置仅打包 `oopz_sdk`，并验证 `py.typed` 会进入发布产物。

## 0.4.3 - 2026-04-15

### 修复

- 将许可证声明切回兼容旧版 PyPI 校验链路的写法，避免上传阶段因 `license-expression` 字段被拒绝。

## 0.4.2 - 2026-04-15

### 修复

- 修复 PyPI 上传兼容性问题，移除会触发 `license-file` 校验失败的发布元数据字段。

## 0.4.1 - 2026-04-15

### 改进

- 补齐 PyPI 发布元数据，包括项目链接与许可证声明。
- CI 新增 `sdist` / `wheel` 构建、`twine check` 校验和基于 tag 的 PyPI 发布流程。
- README 补充 PyPI 安装说明、发布版最小示例和本地发布前检查步骤。
- 清理构建产物忽略规则与发布清单告警，减少发布过程中的无效噪音。

## 0.4.0 - 2026-04-15

### 新增

- 新增 `smoke/smoke_test.py` 真实环境联调入口，支持通过环境变量验证频道消息、撤回、上传、发图、私信和 WebSocket 认证。
- 新增高频查询结果模型：
  - `ChannelGroupsResult`
  - `JoinedAreasResult`
  - `SelfDetail`
  - `PersonDetail`
  - `ChannelSetting`
  - `VoiceChannelMembersResult`
  - `DailySpeechResult`
  - `AreaBlocksResult`
  - `ChannelMessage`

### 改进

- 为幂等读接口和上传签名请求统一了限流 / 网络异常重试策略。
- 为 `get_area_members`、`get_area_channels`、`get_joined_areas`、`get_self_detail` 增加了更明确的 `from_cache` 语义。
- `OopzClient` 生命周期事件新增 `auth_ok` / `auth_failed`，将“已发送认证”和“认证成功/失败”区分开。
- 网络异常统一翻译为 `OopzConnectionError`。

## 0.3.0 - 2026-04-14

### 变更

- `send_message`、`send_private_message`、上传相关接口不再返回原始 `requests.Response` 或错误字典，改为稳定结果模型。
- 公开查询接口失败时统一抛出 `OopzError` 体系异常，不再用 `{"error": ...}` 或空列表表示失败。
- `OopzConfig` 现在要求 `private_key` 在初始化时必须提供。
- `OopzClient.on_chat_message` 回调参数从原始 `dict` 改为 `ChatMessageEvent`。

### 新增

- 新增结果模型与类型标注：
  - `MessageSendResult`
  - `UploadResult`
  - `UploadAttachment`
  - `PrivateSessionResult`
  - `OperationResult`
  - `ChatMessageEvent`
  - `LifecycleEvent`
- 新增统一响应处理模块，统一 HTTP/业务错误翻译。
- 新增 `on_lifecycle_event` 回调，用于观测 WebSocket 生命周期。
- 新增私信图片上传示例。
- 新增 CI 工作流。

### 改进

- 收紧配置校验，初始化阶段尽早暴露缺失配置。
- 统一上传、私信、频道管理和常用查询接口的错误行为。
- 为包增加更完整的测试覆盖。
