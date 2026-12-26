from .base import OopzError


class OopzTransportError(OopzError):
    """Transport failure."""


class OopzConnectionError(OopzTransportError):
    """Connection failure."""

    # 服务端要求的最短等待秒数（Retry-After），0 表示没有要求。
    retry_after: int = 0
