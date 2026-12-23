"""Modern Oopz SDK package layout."""
from __future__ import annotations
import logging

_logger = logging.getLogger(__name__)
_logger.addHandler(logging.NullHandler())
_logger.propagate = False

from .logger import setup_logging
from .auth import (
    AuthManager,
    OopzLoginCredentials,
    OopzPasswordLoginError,
    Signer,
    load_credentials_json,
    login_with_playwright_password,
    login_with_playwright_password_sync,
    login_with_password,
    login_with_password_sync,
    save_credentials_json,
)
from .client import OopzRESTClient
from .config import (
    DEFAULT_HEADERS,
    EVENT_AUTH,
    EVENT_CHAT_MESSAGE,
    EVENT_HEARTBEAT,
    EVENT_SERVER_ID,
    HeartbeatConfig,
    OneBotV11Config,
    OneBotV12Config,
    OopzConfig,
    ProxyConfig,
    RetryConfig,
)
from .exceptions import (
    OopzApiError,
    OopzAuthError,
    OopzConnectionError,
    OopzError,
    OopzParseError,
    OopzRateLimitError,
    OopzTransportError,
)
from .models import (
    JoinedAreaInfo,
    AreaMembersPage,
    Attachment,
    ChannelSetting,
    Event,
    ImageAttachment,
    JsonList,
    JsonObject,
    Message as MessageModel,
    MessageEvent,
    MessageSendResult,
    OperationResult,
    TalkRoomMessageEvent,
    TalkRoomPresenceEvent,
    VoiceChannelMembersResult,
)
from .rich_text import RichText
from .services.area import AreaService
from .services.article import Article
from .services.channel import Channel
from .services.media import Media
from .services.person import Person
from .services.message import Message as MessageService
from .services.moderation import Moderation
from .services.talk_room import TalkRoom
from .services.voice import Voice

from .version import __version__

from .client.bot import OopzBot
from .client.ws import OopzWSClient

Message = MessageService

__all__ = [
    "AreaMembersPage",
    "AreaService",
    "Article",
    "Attachment",
    "AuthManager",
    "Channel",
    "ChannelSetting",
    "DEFAULT_HEADERS",
    "EVENT_AUTH",
    "EVENT_CHAT_MESSAGE",
    "EVENT_HEARTBEAT",
    "EVENT_SERVER_ID",
    "Event",
    "HeartbeatConfig",
    "ImageAttachment",
    "JoinedAreaInfo",
    "JsonList",
    "JsonObject",
    "Media",
    "Person",
    "Message",
    "MessageEvent",
    "MessageModel",
    "MessageSendResult",
    "Moderation",
    "OopzApiError",
    "OopzAuthError",
    "OopzBot",
    "OopzConfig",
    "OopzConnectionError",
    "OopzError",
    "OopzParseError",
    "OopzRESTClient",
    "OopzRateLimitError",
    "OopzTransportError",
    "OopzWSClient",
    "OperationResult",
    "OopzLoginCredentials",
    "OopzPasswordLoginError",
    "ProxyConfig",
    "RetryConfig",
    "RichText",
    "Signer",
    "TalkRoom",
    "TalkRoomMessageEvent",
    "TalkRoomPresenceEvent",
    "Voice",
    "VoiceChannelMembersResult",
    "__version__",
    "load_credentials_json",
    "login_with_playwright_password",
    "login_with_playwright_password_sync",
    "login_with_password",
    "login_with_password_sync",
    "save_credentials_json",
    "setup_logging",
    "OneBotV11Config",
    "OneBotV12Config",
]
