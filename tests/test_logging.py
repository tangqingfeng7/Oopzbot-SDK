"""导入 SDK 不应改变调用方的日志配置。"""

from __future__ import annotations

import subprocess
import sys

_SCRIPT = """
import io, logging
root = io.StringIO()
logging.basicConfig(stream=root, level=logging.INFO)
import oopz_sdk

logger = logging.getLogger("oopz_sdk.events.dispatcher")
logger.error("handler failed")
assert "handler failed" in root.getvalue()

# setup_logging 使用自己的 handler，不再向上传播，避免重复输出。
oopz_sdk.setup_logging("INFO")
logger.error("printed once")
assert "printed once" not in root.getvalue()
"""


def test_sdk_logs_reach_standard_logging_config() -> None:
    # 其他用例会改动 SDK 的 logger，用新进程检查刚导入时的状态。
    result = subprocess.run([sys.executable, "-c", _SCRIPT], capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    assert result.stderr.count("printed once") == 1
