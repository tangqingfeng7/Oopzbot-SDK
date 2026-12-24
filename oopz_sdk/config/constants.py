"""Shared constants for the Oopz SDK."""

# 登录、接口和网关共用的客户端版本，对应网页端 0.91.628。
DEFAULT_APP_VERSION = "91628"

DEFAULT_HEADERS: dict[str, str] = {
    "Accept": "*/*",
    "Accept-Encoding": "gzip, deflate",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Cache-Control": "no-cache",
    "Content-Type": "application/json;charset=utf-8",
    "Origin": "https://web.oopz.cn",
    "Pragma": "no-cache",
    "Priority": "u=1, i",
    "Sec-Ch-Ua": '"Chromium";v="140", "Not=A?Brand";v="24", "Google Chrome";v="140"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-site",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/140.0.0.0 Safari/537.36"
    ),
}

EVENT_SERVER_ID = 1

EVENT_FRIEND_REQUEST = 2 # 收到好友请求
EVENT_FRIEND_DELETE = 4 # 被删除好友事件

EVENT_PRIVATE_MESSAGE_DELETE = 6 # 私聊消息撤回事件
EVENT_PRIVATE_MESSAGE = 7 # 私聊消息事件

EVENT_MESSAGE_DELETE = 8 # 频道消息撤回事件
EVENT_CHAT_MESSAGE = 9 # 频道消息事件

EVENT_CHANNEL_VOICE_BAN = 11 # 频道禁麦
EVENT_CHANNEL_MESSAGE_BAN = 12 # 频道禁言

EVENT_CHANNEL_DELETE = 13 # 删除频道（旧版事件）
EVENT_AREA_CHANNEL_DELETE = 15 # 删除频道
EVENT_CHANNEL_UPDATE = 18 # 频道设置改变

EVENT_USER_LEAVE_VOICE_CHANNEL = 19 # 用户退出语音频道事件
EVENT_USER_ENTER_VOICE_CHANNEL = 20 # 用户进入语音频道事件
EVENT_SCREEN_SHARE = 33 # 语音频道内开始或停止屏幕分享

EVENT_PUBLIC_CHANNEL_CREATE = 25 # 创建频道（旧版事件）
EVENT_AREA_CHANNEL_CREATE = 64 # 创建频道

EVENT_USER_UPDATE = 26 # 用户信息发生改变
EVENT_USER_LOGIN_STATE_CHANGED = 27 # 用户登录/登出事件

EVENT_AREA_UPDATE = 28 # 域信息发生改变

EVENT_MESSAGE_TOP = 30 # 置顶或取消置顶频道消息
EVENT_MESSAGE_REACTION = 32 # 添加或者删除消息的reaction

EVENT_ROLE_CHANGED = 52 # 身份组信息发生改变
EVENT_PRIVATE_MESSAGE_EDIT = 56 # 私聊消息编辑事件
EVENT_MESSAGE_EDIT = 57 # 群聊消息编辑事件

EVENT_TALK_ROOM_ENTER = 83 # 进入语音厅或重连
EVENT_TALK_ROOM_LEAVE = 84 # 退出语音厅
EVENT_TALK_ROOM_MESSAGE = 86 # 语音厅消息

EVENT_ARTICLE_AUDIT = 103 # 帖子审核结果
EVENT_ARTICLE_INTERACTION = 104 # 帖子或评论收到点赞、评论、回复或艾特
EVENT_ARTICLE_STATUS = 105 # 帖子状态发生改变

EVENT_SUBSCRIBE_TALK_ROOM_EVENTS = 248 # 订阅或取消订阅语音厅事件
EVENT_SUBSCRIBE_AREA_EVENTS = 249 # 加入域, 接收来自域的事件推送
EVENT_AUTH = 253
EVENT_AUTH_RESULT = 21 # 鉴权校验结果，body.checkRes=false 表示凭据被服务端拒绝（与 EVENT_AUTH 配套）
EVENT_HEARTBEAT = 254 # 心跳

ATTACHMENT_TYPE_IMAGE = "IMAGE"
ATTACHMENT_TYPE_AUDIO = "AUDIO"
ATTACHMENT_TYPE_FILE = "FILE"

STYLE_TAG_IMPORTANT = "IMPORTANT"
STYLE_TAGS = (STYLE_TAG_IMPORTANT,)
