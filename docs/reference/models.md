# 数据模型

常用模型从 `oopz_sdk.models` 导入。SDK 使用 Pydantic `>=2.4,<3`，声明为 `str` 的消息 ID、会话 ID 和时间戳会将数值转为字符串。

> 除 Segment 分段类型外，响应、事件和附件等 Pydantic 模型都继承自内部 `BaseModel`（`extra="ignore"` + `populate_by_name=True`），调用 `model.model_dump(by_alias=True)` 可以拿到接近 API 的 camelCase 数据。

## 缺失字段与 `null`

内部 `BaseModel` 对声明了默认值或 `default_factory` 的字段，将显式 `null` 按缺省处理，
使用该字段自己的默认值。例如频道分组的 `channels: null` 会得到空列表，
不再因为空分组导致整个域列表解析失败。默认值本身为 `None` 的字段仍为 `None`。
必填字段收到 `null` 时仍按类型校验；该规则不会把错误类型自动转换成默认值。

## 消息相关

| 模型                  | 导入路径 | 说明                                                                                                                            |
|---------------------|---|-------------------------------------------------------------------------------------------------------------------------------|
| `Message`           | `oopz_sdk.models.Message` | Oopz 消息模型。常用字段：`area`、`channel`、`message_id`、`sender_id`（=`person`）、`text`、`content`、`attachments`、`mention_list`、`is_mention_all`、`reference_message_id`、`timestamp`。详见 [Message 字段](#message-字段)。 |
| `MentionInfo`       | `oopz_sdk.models.message.MentionInfo` | 单条消息里的一个 mention，字段：`person`、`is_bot`、`bot_type`、`offset`。 |
| `MediaInfo`         | `oopz_sdk.models.message.MediaInfo` | 消息附带的视频/封面元信息（`previewImage` / `rawVideo`）。字段：`file_key`、`file_size`、`hash`、`url`、`width`、`height`。 |
| `MessageSendResult` | `oopz_sdk.models.MessageSendResult` | 发送消息成功的返回值，含 `message_id` 和 `timestamp`。 |
| `PrivateSession`    | `oopz_sdk.models.PrivateSession` | 私信会话。含 `uid`、`session_id`、`last_time`、`mute`、未读数 `unread_count` 和会话预览 `message`。 |
| `ChannelUnread` | `oopz_sdk.models.ChannelUnread` | 频道未读统计。含 `channel`、`count`、`message_id` 和 `has_read_time`。 |
| `Attachment`        | `oopz_sdk.models.Attachment` | 附件抽象基类。子类：`ImageAttachment` / `AudioAttachment` / `FileAttachment`。`Attachment.parse(payload)` 会按 `attachmentType` 自动派发到正确子类。 |
| `ImageAttachment`   | `oopz_sdk.models.ImageAttachment` | 图片附件，含 `width` / `height` / `preview_file_key` / `animated`。可用 `ImageAttachment.from_manually(...)` 手动构造。 |
| `AudioAttachment`   | `oopz_sdk.models.AudioAttachment` | 语音附件（`attachmentType=AUDIO`），额外字段 `duration`。 |
| `FileAttachment`    | `oopz_sdk.models.FileAttachment` | 普通文件附件（`attachmentType=FILE`）。 |
| `UploadTicket`      | `oopz_sdk.models.UploadTicket` | 上传服务返回的临时凭证：`auth`、`signed_url`、`url`、`file_key`、`expire_in_second`。 |
| `UploadedFileResult`| `oopz_sdk.models.UploadedFileResult` | 上传完成后的结果：`file_key`、`url`、`file_type`、`display_name`、`file_size`、`animated`。 |

### Message 字段

| 字段                     | 类型                  | API 别名               | 说明                            |
|------------------------|---------------------|----------------------|-------------------------------|
| `target`               | `str`               | `target`             | 私信目标 UID；频道消息为空。              |
| `area`                 | `str`               | `area`               | 域 ID。私信为空字符串。                 |
| `channel`              | `str`               | `channel`            | 频道 ID 或私信会话 ID。               |
| `message_type`         | `str`               | `type`               | 消息类型，例如 `TEXT`。               |
| `message_id`           | `str`               | `messageId`          | 消息 ID。                        |
| `client_message_id`    | `str`               | `clientMessageId`    | 客户端生成的消息 ID。                  |
| `timestamp`            | `str`               | `timestamp`          | 微秒级时间戳。                       |
| `sender_id`            | `str`               | `person`             | 发送者 UID。                      |
| `content`              | `str`               | `content`            | 消息原始 content（含 markdown / 占位符）。 |
| `text`                 | `str`               | `text`               | 渲染用的纯文本。                      |
| `edit_time`            | `int`               | `editTime`           | 编辑时间，未编辑为 `0`。                |
| `top_time`             | `str`               | `topTime`            | 置顶时间。缺失或为 `None` 时返回 `""`，零值返回 `"0"`。 |
| `is_mention_all`       | `bool`              | `isMentionAll`       | 是否艾特全体。                       |
| `mention_list`         | `list[MentionInfo]` | `mentionList`        | mention 列表。                   |
| `sticker_id` / `file_key` / `url` / `animated` | `str` / `str` / `str` / `bool` | `id` / `fileKey` / `url` / `animated` | 仅自定义表情消息（`message_type` 为 `STICKER`）有值，这类消息的 `text` 为空。历史消息接口把它们放在 `attachments` 中，SDK 会取到这里。 |
| `style_tags`           | `list[Any]`         | `styleTags`          | 样式标签，例如 `IMPORTANT`。          |
| `area_page`            | `str`               | `areaPage`           | 域翻页/分页相关字段，多数消息为空。     |
| `area_count`           | `int`               | `areaCount`          | 域内某种计数，缺失时为 `0`。          |
| `sender_is_bot`        | `bool`              | `senderIsBot`        | 发送者是否为机器人。                    |
| `platform` | `str` | `platform` | 发送平台。 |
| `version_limit` | `int` | `versionLimit` | 消息版本限制。 |
| `fraud_warning` | `bool` | `fraudWarning` | 是否带有风险提醒。 |
| `sender_bot_type`      | `str`               | `senderBotType`      | 机器人类型。                        |
| `attachments`          | `list[Attachment]`  | `attachments`        | 解析后的附件列表。                     |
| `reference_message`    | `Any`               | `referenceMessage`   | 引用原文的字典，无原文时为 `None`。 |
| `reference_message_id` | `str`               | `referenceMessageId` | 被回复消息 ID。                     |
| `preview_image`        | `MediaInfo \| None`  | `previewImage`       | 视频消息的预览图。                     |
| `raw_video`            | `MediaInfo \| None`  | `rawVideo`           | 视频消息的原始流信息。                   |
| `cards`                | `Any`               | `cards`              | 卡片消息原始数据，未建模。                 |
| `display_name`         | `str`               | `displayName`        | 展示名。                          |
| `duration`             | `int`               | `duration`           | 媒体时长（秒）。                      |

`Message` 还提供两个 cached property：

- `message.segments` —— 把 `text` / `attachments` / `mention_list` 解析成 `Segment` 列表，方便结构化处理。
- `message.plain_text` 拼接文字片段，去掉粗体、斜体和删除线等标记，保留成对的 `<u>`。读取原始标记用 `message.text` 或 `message.content`。

## RichText

从 `oopz_sdk` 导入 `RichText`。每次调用都会修改当前对象并返回它。用 `*msg` 展开 `msg.segments` 中的消息段，例如 `await ctx.send(*msg)`。参见[富文本和图文混排](../guide/messaging.md#富文本和图文混排)。

| 用法 | 效果 |
| --- | --- |
| `RichText()`、`RichText("开头")` | 创建空消息或写入开头的文字 |
| `.text("正文")`、`.newline()` | 追加文字或换行 |
| `.bold("标题")` | 粗体，发送为 `**标题**` |
| `.italic("歌手")` | 斜体，发送为 `*歌手*` |
| `.strikethrough("旧时间")` | 删除线，发送为 `~~旧时间~~` |
| `.underline("规则")` | 下划线，发送为 `<u>规则<u>`，两端都是 `<u>` |
| `.image(source)` | 插入一行图片，接受图片文件输入、`Image` 或 `ImageAttachment` |
| `.mention(user_id)`、`.mention_all()` | 提醒指定用户或全体成员 |

如果文字本身带有该样式的标记，SDK 会保留原文。例如 `.italic("DECO*27")` 直接写入 `DECO*27`，避免把歌手名中的星号当作斜体结束符。

## Segment 模型

`oopz_sdk.models.segment` 下提供消息分段类型，构造发送内容时使用。

| 类型           | 说明                          |
|--------------|-----------------------------|
| `Text`       | 文本片段。                       |
| `Mention`    | 艾特指定用户，构造参数为 `user_id`。     |
| `MentionAll` | 艾特全体。                       |
| `Image`      | 图片片段，可用 `Image(...)` / `Image.from_file(...)` 从图片输入构造；输入类型与 [Media Service](media-service.md) 的 `ImageInput` 一致，支持路径、bytes、base64 / data URL 和 file-like。也可用 `Image.from_uploaded(...)` / `Image.from_attachment(...)` 从已上传结果构造。 |

`build_segments(segments)` 把已 resolve 的 segment 列表编译成 Oopz `send_message` 所需的 `(text, attachments)`。

Segment 分段类型不是 Pydantic 模型，不提供 `model_dump()` 或 `to_dict()`。需要查看单个片段的发送文本时使用 `segment.to_message_text()`；需要编译为 `send_message()` 使用的 `(text, attachments)` 时使用 `build_segments(...)`。

## 域与频道

| 模型                          | 导入路径 | 说明                                                                |
|-----------------------------|---|-------------------------------------------------------------------|
| `JoinedAreaInfo`            | `oopz_sdk.models.JoinedAreaInfo` | 当前用户加入的域信息（`area_id`、`code`、`name`、`avatar`、`level` 等）。 |
| `AreaInfo`                  | `oopz_sdk.models.AreaInfo` | 域详细信息，含 `role_list`、`area_role_infos`、`subscribed` 等。 |
| `AreaRole`                  | `oopz_sdk.models.area.AreaRole` | 域内单个身份组（`role_id`、`name`、`type`、`sort` 等）。 |
| `AreaRoleInfo`              | `oopz_sdk.models.area.AreaRoleInfo` | 当前用户在域内的角色与权限（`is_owner`、`max_role`、`roles`、`privilege_keys`）。 |
| `AreaMemberInfo`            | `oopz_sdk.models.area.AreaMemberInfo` | 域成员摘要（`uid`、`role`、`online`、`role_status` 等）。 |
| `AreaRoleCountInfo`         | `oopz_sdk.models.area.AreaRoleCountInfo` | 域内身份组人数统计。 |
| `AreaMembersPage`           | `oopz_sdk.models.AreaMembersPage` | 域成员分页结果（`total_count`、`members`、`role_count`、`from_cache`）。 |
| `AreaUserDetail`            | `oopz_sdk.models.AreaUserDetail` | 用户在指定域内的详情、身份组与禁用状态。 |
| `RoleInfo`                  | `oopz_sdk.models.RoleInfo` | 用户身份组列表项，含 `owned` 字段标识当前用户是否拥有该身份组。 |
| `ChannelGroupInfo`          | `oopz_sdk.models.ChannelGroupInfo` | 频道分组（包含其下 `channels` 列表）。 |
| `ChannelInfo`               | `oopz_sdk.models.area.ChannelInfo` | 频道分组里的单个频道项。 |
| `ChannelInfoSettings`       | `oopz_sdk.models.area.ChannelInfoSettings` | 频道分组场景下使用的频道设置。 |
| `ChannelSetting`            | `oopz_sdk.models.ChannelSetting` | `Channel.get_channel_setting_info(channel)` 返回的频道设置。 |
| `ChannelEdit`               | `oopz_sdk.models.ChannelEdit` | 频道编辑请求模型。SDK 内部用 `ChannelEdit.from_setting(setting, area=..., channel=...)` 在 `update_channel(...)` 里构造请求 body，正常情况下不需要直接调用。 |
| `ChannelType`               | `oopz_sdk.models.ChannelType` | 枚举：`TEXT` / `VOICE` / `AUDIO` / `ARTICLE`（`AUDIO` 是历史协议中语音类型的别名，`ARTICLE` 为帖子频道）。 |
| `CreateChannelResult`       | `oopz_sdk.models.CreateChannelResult` | 创建频道结果，含新频道 ID 和默认设置。 |
| `ChannelSign`               | `oopz_sdk.models.ChannelSign` | 进入频道或语音频道时返回的 sign 信息（`agora_sign`、`room_id` 等）。 |
| `VoiceDisconnectedEvent` | `oopz_sdk.models.VoiceDisconnectedEvent` | [语音连接中断](events.md#voicedisconnectedevent)时所在的域和频道。 |
| `VoicePlayEndEvent` | `oopz_sdk.models.VoicePlayEndEvent` | [自然播放结束](events.md#voiceplayendevent)时的域、频道和音频时长。 |
| `VoiceChannelMemberInfo`    | `oopz_sdk.models.channel.VoiceChannelMemberInfo` | 单个语音频道成员信息。 |
| `VoiceChannelMembersResult` | `oopz_sdk.models.VoiceChannelMembersResult` | 语音频道成员集合，按 `channel_id` 索引到成员列表。 |

## 帖子与评论

| 模型 | 导入路径 | 说明 |
| --- | --- | --- |
| `ArticleSection` | `oopz_sdk.models.ArticleSection` | 帖子频道分区信息（`section_id`、`name`、`sort`）。 |
| `ArticlePresignResult` | `oopz_sdk.models.ArticlePresignResult` | 帖子/评论媒体上传预签名结果（`url`、`path`、`host_url`、`auth`、`expire_second`）。 |
| `ArticleAttachment` | `oopz_sdk.models.ArticleAttachment` | 帖子附件（图片 / 短视频），含 `attachment_type`、`resource`、`cover`、`width`、`height`、`duration`、`size`。 |
| `ArticleCover` | `oopz_sdk.models.ArticleCover` | 帖子封面元信息（`resource`、`width`、`height`）。 |
| `ArticlePublishResult` | `oopz_sdk.models.ArticlePublishResult` | 发布或编辑帖子的结果（`article_id`、`state`）。 |
| `ArticleInfo` | `oopz_sdk.models.ArticleInfo` | 帖子详情与列表项（标题、正文、分区 `section_id`、`show_cover`、附件、点赞/评论/浏览计数等）。 |
| `ArticleListPage` | `oopz_sdk.models.ArticleListPage` | 帖子列表分页结果（`items`、`next_cursor`、`next_cursor_state`、`page_size`）。 |
| `ArticleLikeUser` | `oopz_sdk.models.ArticleLikeUser` | 帖子点赞用户项（`uid`、`liked_at`）。 |
| `ArticleLikeListPage` | `oopz_sdk.models.ArticleLikeListPage` | 帖子点赞列表分页结果（`article_id`、`like_count`、`items`、`next_cursor`）。 |
| `ArticleCommentImage` | `oopz_sdk.models.ArticleCommentImage` | 评论附带的图片项（`url`、`type`、`width`、`height`）。 |
| `ArticleComment` | `oopz_sdk.models.ArticleComment` | 帖子评论模型（`comment_id`、`uid`、`content`、`image_list`、`parent_id`、`reply_id`、`liked` 等）。 |
| `ArticleCommentCreateResult` | `oopz_sdk.models.ArticleCommentCreateResult` | 发表或回复评论的返回值（`comment_id`、`ip_address`）。 |
| `ArticleCommentListPage` | `oopz_sdk.models.ArticleCommentListPage` | 帖子评论列表分页结果（`comment_count`、`items`、`next_cursor`、`page_size`）。 |

## 用户与关系

| 模型                  | 说明                                                |
|---------------------|---------------------------------------------------|
| `UserInfo`          | 用户基本信息（公开资料）。                                     |
| `Profile`           | 用户完整资料，包含设置与隐私选项。                                 |
| `PlayingState`      | 用户当前动态的展示类型、游戏文案与图标、游戏时间、音乐软件、歌名。 |
| `UserLevelInfo`     | 用户等级信息。                                           |
| `Subscriptions` | 账号订阅的域 `areas` 和语音厅 `talk_rooms`。 |
| `SubscribedTalkRoom` | 账号订阅的语音厅，字段：`room_id`、`name`、`code`、`avatar`、`owner`。 |
| `Friendship`        | 好友关系，字段：`uid`、`name`、`online`。                                       |
| `FriendshipRequest` | 好友请求记录。                                           |

## 语音厅

由 [TalkRoom Service](talk-room-service.md) 返回。禁言和禁麦的到期时间是秒级时间戳，未禁言、未禁麦时为 `0`。

| 模型 | 说明 |
| --- | --- |
| `TalkRoomInfo` | 语音厅详情。含 `TalkRoomSummary` 的字段，以及背景图 `background`、公告 `announcement`、上麦模式 `mic_mode`、是否上锁 `is_locked`、热度 `hot_num`、小时榜 `hourly_rank`、角色列表 `roles`，以及是否通过 CDN 分发消息 `event_cdn_state`（`ON`、`OFF`，平台没有返回时为空）。 |
| `TalkRoomSummary` | 语音厅的基本信息，字段：`room_id`、`name`、短号 `code`、`avatar`、`category`。 |
| `TalkRoomRole` | 厅内角色，字段：`role_id`、`name`、`level`、权限列表 `privilege_ids`，例如 `USER_DISABLE_TEXT`。 |
| `TalkRoomHourlyRank` | 小时榜名次，字段：`rank`、上小时名次 `last_hour_rank`、与前一名或上榜的热度差 `distance_heat`。 |
| `TalkRoomMembersPage` | 成员分页结果，字段：`members`、`total_count`、`page_size`。`online_count` 仅查询粉丝时有值。 |
| `TalkRoomMember` | 列表中的用户，字段：`uid`、`role_id`、`wealth_level`、`contribution`、`tags`。接口没有返回的字段为 `None`。 |
| `TalkRoomUserState` | 用户在厅内的状态。含 `role_id`、当前账号等级是否高于对方 `is_higher`、`text_muted`、`text_muted_until`、`mic_muted`、`mic_muted_until`、`in_room`、`on_mic`。 |
| `TalkRoomMicSeat` | 麦位，字段：`seat_no`、`uid`、魅力值 `charm`、`mic_muted_until`。麦位没人时 `uid` 为空。 |
| `TalkRoomMicApplyResult` | 申请上麦的结果。`in_queue` 为 `True` 时进入排麦队列，否则已上到 `seat_no` 号麦。 |
| `TalkRoomRankItem` | 榜单上的用户，字段：`uid`、`rank`、数值 `value`、展示用的文字 `value_text`。 |

## 通用

| 模型                  | 说明                                                                    |
|---------------------|-----------------------------------------------------------------------|
| `OperationResult`   | 通用操作结果：`ok: bool`、`message: str`。`OperationResult.from_api(...)` 会把 bool / dict 都规范化为该结构。 |

## 认证辅助数据

| 类型 | 导入路径 | 说明 |
|---|---|---|
| `OopzLoginCredentials` | `oopz_sdk.OopzLoginCredentials` | 账号密码登录提取到的凭据 dataclass，不是 Pydantic 响应模型。常用方法：`to_env()`、`from_env()`、`to_config()`、`masked()`。详见 [认证与凭据](auth.md)。 |

## 枚举

| 枚举                  | 说明                                              |
|---------------------|-------------------------------------------------|
| `ChannelType`       | 频道类型，`TEXT` / `VOICE` / `AUDIO` / `ARTICLE`（`AUDIO` 是 `VOICE` 的旧别名，`ARTICLE` 为帖子频道）。     |
| `TextMuteInterval`  | `Moderation.mute_user(...)` 和 `TalkRoom.mute_user(...)` 用的预设禁言时长（`S60` / `M5` / `H1` / `D1` / `D3` / `D7`，对应 60 秒、5 分钟、1 小时、1 / 3 / 7 天）。 |
| `VoiceMuteInterval` | `Moderation.mute_mic(...)` 和 `TalkRoom.mute_mic(...)` 用的预设禁麦时长（同上 `S60` / `M5` / `H1` / `D1` / `D3` / `D7`）。  |
| `TalkRoomMicMode` | 语音厅的上麦模式，抢麦 `SNATCH`、排麦 `QUEUE`。 |

## 模型使用建议

- 优先使用模型字段（多数为 snake_case 属性），不要直接依赖原始 payload。少数历史兼容字段例外，例如 `UserInfo.memberLevel` 当前仍保留 camelCase 属性名，没有 `member_level`。
- 如果 API 变更导致字段缺失或类型变化，模型会尽量规范化；严重格式错误会抛出 `OopzApiError`。
- 调试或回传给上游时使用 `model.model_dump(by_alias=True)` 拿到接近 API 的 camelCase 数据。
- 大多数模型的 `from_api(payload)` 会做严格校验；自己拼装时建议直接用 `Model(**kwargs)` 或 `Model.model_validate(payload)`。
