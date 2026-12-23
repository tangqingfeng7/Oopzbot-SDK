from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from oopz_sdk.client.bot import OopzBot


def install_onebot(bot: OopzBot) -> None:
    """根据 Bot 配置注册 OneBot 适配器及通信服务。"""
    install_onebot_v11(bot)
    install_onebot_v12(bot)


def install_onebot_v11(bot: OopzBot) -> Any | None:
    config = bot.config.onebot_v11
    if not config.enabled:
        return None

    from oopz_sdk.adapters.onebot.v11 import (
        OneBotV11Adapter,
        OneBotV11Server,
        OneBotV11ServerConfig,
    )

    adapter = OneBotV11Adapter(
        bot,
        platform=config.platform,
        self_oopz_id=config.self_id,
        db_path=config.db_path,
        enable_area_scoped_group_ban=config.enable_area_scoped_group_ban,
        enable_set_group_leave_as_area_leave=config.enable_set_group_leave_as_area_leave,
        enable_set_group_kick_as_area_kick=config.enable_set_group_kick_as_area_kick,
    )

    server = None
    if config.auto_start_server:
        server_config = OneBotV11ServerConfig(
            host=config.host,
            port=config.port,
            access_token=config.access_token,
            enable_http=config.enable_http,
            enable_ws=config.enable_ws,
            secret=config.secret,
            enable_http_post=config.enable_http_post,
            enable_ws_reverse=config.enable_ws_reverse,
            http_post_urls=list(config.http_post_urls),
            http_post_timeout=config.http_post_timeout,
            ws_reverse_url=config.ws_reverse_url,
            ws_reverse_api_url=config.ws_reverse_api_url,
            ws_reverse_event_url=config.ws_reverse_event_url,
            ws_reverse_reconnect_interval=config.ws_reverse_reconnect_interval,
            send_connect_event=config.send_connect_event,
        )
        server = OneBotV11Server(adapter, server_config)

    bot.add_adapter(adapter, server=server)
    return adapter


def install_onebot_v12(bot: OopzBot) -> Any | None:
    config = bot.config.onebot_v12
    if not config.enabled:
        return None

    from oopz_sdk.adapters.onebot.v12 import (
        OneBotV12Adapter,
        OneBotV12Server,
        OneBotV12ServerConfig,
    )

    adapter = OneBotV12Adapter(
        bot,
        platform=config.platform,
        self_id=config.self_id,
        db_path=config.db_path,
    )

    server = None
    if config.auto_start_server:
        server_config = OneBotV12ServerConfig(
            host=config.host,
            port=config.port,
            access_token=config.access_token,
            enable_http=config.enable_http,
            enable_ws=config.enable_ws,
            webhook_urls=list(config.webhook_urls),
            ws_reverse_urls=list(config.ws_reverse_urls),
            ws_reverse_reconnect_interval=config.ws_reverse_reconnect_interval,
            send_connect_event=config.send_connect_event,
        )
        server = OneBotV12Server(adapter, server_config)

    bot.add_adapter(adapter, server=server)
    return adapter
