from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any

import oopz_sdk.services.message as message_service
import oopz_sdk.services.voice as voice_service
from oopz_sdk.auth.manager import DEFAULT_REFRESH_THRESHOLD_SECONDS, AuthManager
from oopz_sdk.events.context import EventContext
from oopz_sdk.events.dispatcher import EventDispatcher
from oopz_sdk.events.parser import EventParser
from oopz_sdk.events.registry import EventRegistry
from oopz_sdk.models.event import VoiceChannelPresenceEvent
from oopz_sdk.services.talk_room import TalkRoom
from oopz_sdk.state.cache import CacheStore

from .rest import OopzRESTClient
from .ws import CloseInfo, OopzWSClient
from ..exceptions import OopzAuthError
from ..models import MessageEvent, TalkRoomMessageEvent

logger = logging.getLogger(__name__)


class OopzBot:
    """
    高层 Bot 入口。

    职责：
    - 统一管理 REST / WS
    - 统一事件注册入口
    - 统一事件调度
    - 维护通用 adapter 列表，但不关心具体协议细节

    协议适配器，例如 OneBot v11/v12，应通过 add_adapter() 注册。
    Bot 只负责把 Oopz 事件广播给 adapter，以及统一管理 adapter server 生命周期。
    """

    def __init__(
        self,
        config,
        *,
        on_message=None,
        on_ready=None,
        on_error=None,
        on_close=None,
        on_reconnect=None,
        on_raw_event=None,
        auth_relogin=None,
        auth_refresh_threshold_seconds=None,
    ):
        self.cache: CacheStore = CacheStore(config)
        self.config = config
        self.registry = EventRegistry()
        self.dispatcher = EventDispatcher(self.registry)
        self.parser = EventParser()
        self._ready = False
        self._run_task: asyncio.Task | None = None
        self._run_cancelling = False
        self._stop_done: asyncio.Event | None = None
        self._run_error: Exception | asyncio.CancelledError | None = None

        relogin = (
            auth_relogin
            if auth_relogin is not None
            else config._get_auth_relogin()
        )
        refresh_threshold = (
            DEFAULT_REFRESH_THRESHOLD_SECONDS
            if auth_refresh_threshold_seconds is None
            else auth_refresh_threshold_seconds
        )
        self.auth = AuthManager(
            config,
            relogin=relogin,
            refresh_threshold_seconds=refresh_threshold,
        )

        self.rest = OopzRESTClient(config, bot=self, cache=self.cache, auth_manager=self.auth)
        self.messages: message_service.Message = self.rest.messages
        self.media = self.rest.media
        self.areas = self.rest.areas
        self.channels = self.rest.channels
        self.articles = self.rest.articles
        self.person = self.rest.person
        self.members = self.person
        self.moderation = self.rest.moderation
        self.general = self.rest.general
        self.talk_rooms = TalkRoom(self, config, self.rest.transport, self.rest.signer, self.cache)
        self.voice: voice_service.Voice = voice_service.Voice(
            self,
            config,
            self.rest.transport,
            self.rest.signer,
            self.cache
        )

        # 通用 adapter 生命周期容器。
        # adapter: 负责协议转换 / action 处理 / event emit。
        # adapter server: 负责 HTTP / WS / webhook / reverse WS 等连接层。
        self.adapters: list[Any] = []
        self._adapter_servers: list[Any] = []
        self._started_adapter_servers: list[Any] = []

        from oopz_sdk.adapters.onebot.install import install_onebot

        install_onebot(self)

        # WS 客户端只负责底层连接和回调。
        self.ws = OopzWSClient(
            config=config,
            on_message=self._handle_ws_message,
            on_open=self._handle_open,
            on_error=self._handle_error,
            on_close=self._handle_close,
            on_reconnect=self._handle_reconnect,
            auth_manager=self.auth,
        )

        # 函数式事件注册。
        if on_message is not None:
            self.registry.on("message", on_message)
        if on_ready is not None:
            self.registry.on("ready", on_ready)
        if on_error is not None:
            self.registry.on("error", on_error)
        if on_close is not None:
            self.registry.on("close", on_close)
        if on_reconnect is not None:
            self.registry.on("reconnect", on_reconnect)
        if on_raw_event is not None:
            self.registry.on("raw_event", on_raw_event)

    # -------------------------
    # Adapter 注册 API
    # -------------------------
    def add_adapter(self, adapter: Any, *, server: Any | None = None) -> Any:
        """
        注册协议适配器。

        adapter 只需要按需实现：
        - emit_event(event): 接收 Oopz 事件并转换/广播到目标协议。

        server 只需要按需实现：
        - start(): 启动 HTTP / WS / webhook / reverse WS 等连接层。
        - stop(): 停止连接层。

        返回 adapter 本身，方便调用方保留引用：
            onebot = bot.add_adapter(OneBotV12Adapter(bot, ...))
        """
        if adapter not in self.adapters:
            self.adapters.append(adapter)

        if server is not None:
            self.add_adapter_server(server)

        return adapter

    def add_adapter_server(self, server: Any) -> Any:
        """只注册 adapter server。通常 install 函数内部使用。"""
        if server not in self._adapter_servers:
            self._adapter_servers.append(server)
        return server

    # -------------------------
    # 事件注册 API
    # -------------------------
    def on(self, event_name: str):
        return self.registry.on(event_name)

    def event(self, name: str):
        return self.on(name)

    @property
    def on_ready(self):
        return self.on("ready")

    @property
    def on_message(self):
        return self.on("message")

    @property
    def on_message_edit(self):
        return self.on("message.edit")

    @property
    def on_private_message(self):
        return self.registry.on("message.private")

    @property
    def on_private_message_edit(self):
        return self.registry.on("message.private.edit")

    @property
    def on_recall(self):
        return self.registry.on("recall")

    @property
    def on_private_recall(self):
        return self.registry.on("recall.private")

    @property
    def on_voice_disconnected(self):
        return self.on("voice.disconnected")

    @property
    def on_voice_play_end(self):
        return self.on("voice.play_end")

    @property
    def on_error(self):
        return self.on("error")

    @property
    def on_close(self):
        return self.on("close")

    @property
    def on_reconnect(self):
        return self.on("reconnect")

    @property
    def on_raw_event(self):
        return self.on("raw_event")

    # -------------------------
    # 生命周期
    # -------------------------
    def is_ready(self) -> bool:
        """当前连接已收到网关事件，且尚未断开。"""
        return self._ready and not self.ws.transport.closed

    def is_stopping(self) -> bool:
        """Bot 正在停止服务。"""
        return self._stop_done is not None or self._run_error is not None

    def _record_run_error(self, error: Exception | asyncio.CancelledError) -> None:
        """保留本次运行的首个致命错误，停机期间拒绝新动作。"""
        if self._run_task is not None and self._run_error is None:
            self._run_error = error

    def _cancel_run_task(self, task: asyncio.Task) -> None:
        # 语音错误回调和调用方都可能中断网关，重复取消会打断离线清理。
        if not self._run_cancelling:
            self._run_cancelling = True
            task.cancel()

    async def start(self):
        if self._run_task is not None or self._stop_done is not None:
            raise RuntimeError("OopzBot is already running")
        self._run_task = asyncio.create_task(self._run())
        try:
            await asyncio.shield(self._run_task)
            if self._run_error is not None:
                raise self._run_error
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError) and not self._run_task.done():
                # 先标记停机，再取消网关，避免离线 Webhook 在清理期间执行新动作。
                self._record_run_error(exc)
                self._cancel_run_task(self._run_task)
                await asyncio.gather(self._run_task, return_exceptions=True)
            try:
                await self.stop()
            except BaseException:
                logger.exception("Failed to clean up after Bot.start")
            if isinstance(exc, asyncio.CancelledError) and isinstance(self._run_error, OopzAuthError):
                raise self._run_error from None
            raise
        finally:
            self._run_error = None
            self._run_task = None
            self._run_cancelling = False
            # 单独停止网关时保留其他服务，调用 bot.stop() 时等退房完成。
            if self._stop_done is not None:
                await self._stop_done.wait()
                self._stop_done = None

    async def _run(self) -> None:
        if self.is_stopping():
            return
        await self.rest.start()
        # SDK 日志默认不输出，这一行直接打印，不配置日志也能看到。
        login = "手机密码" if self.config._get_auth_relogin() is not None else "凭据"
        print(f"正在使用{login}登录", file=sys.stderr)
        await self._warmup_self_identity_cache()
        if self.is_stopping():
            return
        for server in self._adapter_servers:
            start = getattr(server, "start", None)
            if start is None or server in self._started_adapter_servers:
                continue
            await start()
            if self.is_stopping():
                # 停机时还在启动的服务没有参与之前的清理。
                stop = getattr(server, "stop", None)
                if stop is not None:
                    await stop()
                return
            self._started_adapter_servers.append(server)
        await self.ws.start()

    async def run(self):
        await self.start()

    async def _mark_offline(self) -> None:
        if not self._ready:
            return
        self._ready = False
        self.voice._reset_presence()
        try:
            await self.dispatcher.dispatch("offline", None, self._make_context())
        except OopzAuthError as exc:
            self._record_run_error(exc)
            await self._handle_error(exc)
            raise

    async def stop(self) -> None:
        if self._stop_done is not None:
            return
        self._stop_done = asyncio.Event()
        # 在消息回调中停机时，网关要等回调返回后才会发出 close。
        steps = [self._mark_offline, self.ws.stop, self.talk_rooms.leave, self.voice.close]
        for server in reversed(self._started_adapter_servers):
            stop = getattr(server, "stop", None)
            if stop is not None:
                steps.append(stop)
        self._started_adapter_servers.clear()
        steps.append(self.rest.close)

        first_error = None
        for close in steps:
            try:
                await close()
            except BaseException as exc:
                if first_error is None:
                    first_error = exc
                else:
                    logger.exception("Failed to close %s", close)
        self._stop_done.set()
        if self._run_task is None:
            self._stop_done = None
        if first_error is not None:
            raise first_error

    # -------------------------
    # 高层便捷方法
    # -------------------------
    async def send(self, text: str, area: str, channel: str, **kwargs):
        return await self.messages.send_message(
            text,
            area=area,
            channel=channel,
            **kwargs,
        )

    async def recall(
        self,
        message_id: str,
        area: str,
        channel: str,
        **kwargs,
    ):
        return await self.messages.recall_message(
            message_id,
            area=area,
            channel=channel,
            **kwargs,
        )

    async def reply(
        self,
        text: str,
        area: str,
        channel: str,
        reference_message_id: str = "",
        **kwargs,
    ):
        """对某条消息进行回复。"""
        return await self.messages.send_message(
            text,
            area=area,
            channel=channel,
            reference_message_id=reference_message_id,
            **kwargs,
        )

    # -------------------------
    # 内部工具
    # -------------------------
    def _make_context(self, *, event=None) -> EventContext:
        return EventContext(
            bot=self,
            config=self.config,
            event=event,
        )

    # -------------------------
    # WS 回调入口
    # -------------------------
    async def _handle_open(self) -> None:
        await self.talk_rooms._on_open()
        await self._subscribe_account_events()

    async def _handle_ws_message(self, raw: str) -> None:
        try:
            event = self.parser.parse(raw)
            if isinstance(event, VoiceChannelPresenceEvent):
                # 先停掉本账号已离开频道的推流，避免等待外部 Webhook。
                await self.voice._handle_presence(event)
            if self.is_stopping():
                return
            # 网关拒绝鉴权时不会交付第一条事件。
            if not self._ready:
                self._ready = True
                await self.dispatcher.dispatch("ready", None, self._make_context())
                if self.is_stopping():
                    return
            ctx = self._make_context(event=event)

            if isinstance(event, MessageEvent):
                self.media.remember_images(event.message)
                if self.config.ignore_self_messages and event.message.sender_id == self.config.person_uid:
                    return
            elif isinstance(event, TalkRoomMessageEvent):
                if self.config.ignore_self_messages and event.sender == self.config.person_uid:
                    return

            await self._emit_adapter_event(event)
            for name in ("raw_event", event.event_name):
                if self.is_stopping():
                    return
                await self.dispatcher.dispatch(name, event, ctx)

        except OopzAuthError as exc:
            logger.exception("Unhandled exception while processing websocket event: %s", exc)
            setattr(exc, "_oopz_error_dispatched", True)
            # 消息回调内调用 stop() 时，离线回调的鉴权异常已经上报。
            if exc is not self._run_error:
                await self._handle_error(exc)
            raise
        except Exception as exc:
            # 抛给网关会被当成致命错误。一条事件解析或处理失败，只跳过这一条。
            logger.exception("处理网关事件失败，已跳过: %s", exc)
            await self._handle_error(exc)

    async def _handle_error(self, error) -> None:
        ctx = self._make_context(event=error)
        try:
            await self.dispatcher.dispatch("error", error, ctx)
        except OopzAuthError:
            if not isinstance(error, OopzAuthError):
                raise
            logger.exception("处理鉴权错误时，on_error 回调鉴权失败")

    async def _handle_voice_auth_error(self, error: OopzAuthError) -> None:
        if asyncio.current_task() is self._run_task:
            # 网关回调内的换房错误由网关统一上报，避免取消正在执行的回调。
            raise error
        self._record_run_error(error)
        try:
            await self._handle_error(error)
        finally:
            if self._run_task is None:
                try:
                    await self.voice.close()
                except Exception:
                    logger.exception("处理语音鉴权错误时无法关闭连接")
            elif self._run_error is error and self._stop_done is None:
                self._cancel_run_task(self._run_task)

    async def _handle_close(self, close_info: CloseInfo) -> None:
        self.talk_rooms._on_close()
        if not close_info.reconnecting:
            # 网关的致命异常会在 close 回调结束后才抛出。单独停止网关时保留其他服务。
            error = close_info.error if self.ws._is_running else self.ws._refresh_fatal_error
            if error is not None:
                self._record_run_error(error)
        try:
            await self._mark_offline()
        finally:
            payload = {
                "code": close_info.code,
                "reason": close_info.reason,
                "error": close_info.error,
                "reconnecting": close_info.reconnecting and self.ws._is_running and not self.is_stopping(),
            }
            ctx = self._make_context(event=payload)
            await self.dispatcher.dispatch("close", payload, ctx)

    async def _handle_reconnect(self) -> None:
        ctx = self._make_context()
        await self.dispatcher.dispatch("reconnect", None, ctx)

    async def _emit_adapter_event(self, event: Any) -> None:
        """把 Oopz 事件广播给所有已注册 adapter。"""
        for adapter in list(self.adapters):
            if self.is_stopping():
                break
            emit_event = getattr(adapter, "emit_event", None)
            if emit_event is None:
                continue
            try:
                await emit_event(event)
            except OopzAuthError:
                raise
            except Exception as exc:
                # 一个适配器失败，不影响其他适配器和用户注册的回调。
                logger.exception("适配器处理事件失败: event=%s adapter=%r", event.event_name, adapter)
                await self._handle_error(exc)

    async def _subscribe_account_events(self) -> None:
        """按配置订阅账号的域和语音厅事件，两者共用一次查询。"""
        config = self.config
        if not (config.auto_subscribe_joined_areas or config.auto_subscribe_talk_rooms):
            return

        try:
            subs = await self.person.get_subscriptions()
            if config.auto_subscribe_joined_areas:
                area_ids = [area.area_id for area in subs.areas]
                await self.ws.send_subscribe_area_events(area_ids)
                logger.info("Subscribed area events for %d joined area(s)", len(area_ids))
            if config.auto_subscribe_talk_rooms:
                # 当前所在的厅已由 talk_rooms._on_open() 订阅。
                room_ids = [room.room_id for room in subs.talk_rooms if room.room_id != self.talk_rooms.room_id]
                if room_ids:
                    await self.ws.send_subscribe_talk_room_events(room_ids)
                logger.info("Subscribed talk room events for %d room(s)", len(room_ids))
        except OopzAuthError:
            raise
        except Exception as exc:
            logger.error("Failed to subscribe account events: %s", exc)

    async def _warmup_self_identity_cache(self) -> None:
        if not getattr(self.config, "warmup_self_identity", True):
            return
        try:
            # 启动前进厅时已为获取 pid 读取过个人资料。
            await self.person.get_self_detail(force=self.talk_rooms.room_id is None)
        except asyncio.CancelledError:
            # stop() 关闭 REST 连接也会中断正在进行的资料请求。
            if self._stop_done is None:
                raise
        except OopzAuthError:
            raise
        except Exception as exc:
            logger.warning("Failed to warm up self identity cache: %s", exc)
