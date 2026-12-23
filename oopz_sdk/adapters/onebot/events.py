"""OneBot 事件队列与订阅。"""

import logging
from collections import deque
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Mapping

from oopz_sdk.exceptions import OopzAuthError

from .utils import require_int

if TYPE_CHECKING:
    from oopz_sdk import OopzBot

logger = logging.getLogger(__name__)
JsonDict = dict[str, Any]
EventSink = Callable[[JsonDict], Awaitable[None] | None]


class EventPublisher:
    protocol: str

    def __init__(self, oopz_bot: "OopzBot") -> None:
        self.oopz_bot = oopz_bot
        self._event_sinks: list[EventSink] = []
        self._event_queue: deque[JsonDict] = deque(maxlen=1000)

    def add_event_sink(self, sink: EventSink) -> None:
        if sink not in self._event_sinks:
            self._event_sinks.append(sink)

    def remove_event_sink(self, sink: EventSink) -> None:
        # 服务关闭之前可以单独停用事件推送。
        if sink in self._event_sinks:
            self._event_sinks.remove(sink)

    async def _publish(self, payload: JsonDict) -> JsonDict:
        self._event_queue.append(payload)
        logger.debug("emit %s event: %s", self.protocol, payload)
        offline_error = None
        for sink in self._event_sinks.copy():
            try:
                result = sink(payload)
                if result is not None:
                    await result
            except OopzAuthError as exc:
                # 离线状态需要送达剩余接收器，尤其是后注册的 WebSocket 服务。
                if payload.get("detail_type") != "status_update" or payload["status"]["good"]:
                    raise
                if offline_error is None:
                    offline_error = exc
                    self.oopz_bot._record_run_error(exc)
            except Exception:
                logger.exception("failed to emit %s event", self.protocol)
        if offline_error is not None:
            raise offline_error
        return payload

    async def get_latest_events(self, params: Mapping[str, Any]) -> list[JsonDict]:
        limit = require_int(params, "limit") if "limit" in params else 0
        if limit < 0:
            raise ValueError("limit must be non-negative")
        events = list(self._event_queue)
        return events[-limit:] if limit else events
