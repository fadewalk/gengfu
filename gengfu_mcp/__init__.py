"""更夫（Gengfu，基于 Keep）MCP Server 独立包。

分层设计：
- 核心层（``gengfu_mcp.config`` / ``client`` / ``yaml_builder`` / ``tools``）
  只依赖 ``httpx`` 与 ``pyyaml``，可脱离 ``mcp`` SDK 直接导入与测试；
- 协议层（``gengfu_mcp.server``）在安装 ``mcp[cli]>=1.6`` 后提供
  stdio / streamable-http 两种 MCP Server。
"""

__version__ = "0.1.0"

from gengfu_mcp.config import GengfuConfig  # noqa: F401
from gengfu_mcp.client import GengfuApiError, GengfuClient  # noqa: F401

__all__ = [
    "GengfuConfig",
    "GengfuClient",
    "GengfuApiError",
    "__version__",
]
