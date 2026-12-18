"""更夫 MCP Server 协议层（mcp.server.fastmcp.FastMCP）。

- 未安装 ``mcp`` SDK 时：核心层（config/client/yaml_builder/tools）仍可独立
  导入与测试；本模块的 ``main()`` 打印中文安装提示并以退出码 2 结束
  （不裸抛 Traceback）。
- 已安装时：注册 13 个工具 + 3 个 Prompts + 3 个 Resources，
  支持 ``stdio`` 与 ``streamable-http`` 两种传输。

用法：
    python -m gengfu_mcp                          # stdio（默认）
    python -m gengfu_mcp --transport streamable-http --host 127.0.0.1 --port 8765
"""

from __future__ import annotations

import functools
import inspect
import sys
from typing import Any, Callable

from gengfu_mcp.config import GengfuConfig
from gengfu_mcp.tools import READ_TOOLS, TOOL_REGISTRY, WRITE_TOOLS

__all__ = ["create_server", "main", "MCP_INSTALL_HINT"]

MCP_INSTALL_HINT = (
    "未安装 mcp SDK：更夫 MCP Server 的协议层需要 "
    "pip install 'mcp[cli]>=1.6'\n"
    "（核心逻辑层 gengfu_mcp.tools 无需该依赖即可使用）"
)


def _bind_client(fn: Callable[..., dict], client: Any) -> Callable[..., dict]:
    """把共享 GengfuClient 绑定进工具函数，并从签名中隐藏 client 参数。"""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict:
        return fn(*args, client=client, **kwargs)

    signature = inspect.signature(fn)
    params = [p for p in signature.parameters.values() if p.name != "client"]
    wrapper.__signature__ = signature.replace(parameters=params)  # type: ignore[attr-defined]
    return wrapper


# ---------------------------------------------------------------- Prompts ---
PROMPT_TRIAGE = """# 更夫值班排查 SOP

1. 拉高危告警：gengfu_query_alerts(cel='severity in ["critical","high"]', limit=20)
2. 查关联事件：gengfu_get_incident(incident_id=..., include_alerts=true)
3. 查现场：gengfu_invoke_provider_method(provider_id=..., method=..., params=...)（需 confirm）
4. 查当前值班与 MTTA：gengfu_get_oncall_status(schedule_name=...)
5. 输出结论：疑似根因 / 影响面 / 建议动作 / 需确认写操作（列出 confirm=True 的调用）。
"""

PROMPT_ONBOARD = """# 更夫 10 分钟接入指引

1. 安装告警源 Provider：夜莺/Prometheus/Zabbix（gengfu_list_providers 查看现状）
2. 安装通知渠道：dingtalk / wecom / feishu（实例名建议与渠道同名）
3. 创建值班组（设置页「值班管理」），记录 schedule_name
4. gengfu_create_notification_workflow(confirm=false) 先预览 YAML 与警告
5. 用户确认后 confirm=true 落库，再 gengfu_run_workflow(confirm=true) 推送测试告警验证。
"""

PROMPT_WORKFLOW_AUTHOR = """# 更夫工作流编写要点

- 渠道差异：feishu 用 at_emails + color（红/橙/蓝卡片头）；dingtalk 用 at_mobiles；
  wecom 带 @ 会降级纯文本（丢 title 与 markdown）。
- 值班函数：keep.oncall_current/phone/email(schedule)、
  keep.oncall_ack_link(schedule, alert_name)、
  keep.oncall_claimed(schedule, within_minutes)、
  keep.oncall_escalation_phone/email(schedule, timeout_minutes)。
- triggers[].cel 是纯 CEL（severity in ["critical","warning"]）；
  actions[].if 同为 CEL，可用 keep.oncall_claimed() 判断超时未认领。
- 超时升级模板：interval 10m + if "not keep.oncall_claimed('值班组', 30)"。
"""


def create_server(
    client: Any = None, *, name: str = "gengfu-mcp"
) -> Any:
    """创建 FastMCP Server 并注册工具/Prompts/Resources。

    Args:
        client: 可选预构建的 ``GengfuClient``（缺省按环境变量新建）。
        name: MCP Server 名称。

    Raises:
        ImportError: 未安装 ``mcp[cli]>=1.6``（含中文提示）。
    """
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:  # pragma: no cover - 视环境而定
        raise ImportError(MCP_INSTALL_HINT) from exc

    from gengfu_mcp.client import GengfuClient

    shared = client if client is not None else GengfuClient()
    mcp = FastMCP(name, instructions=(
        "更夫（Gengfu）告警值班 MCP：查询告警/事件/工作流/值班状态，"
        "安全生成与落库通知工作流。写操作需显式 confirm=True。"
    ))

    for tool_name, fn in TOOL_REGISTRY.items():
        bound = _bind_client(fn, shared)
        mcp.tool(
            name=tool_name,
            description=(fn.__doc__ or tool_name).strip(),
        )(bound)

    prompts = {
        "gengfu-triage-sop": ("值班故障排查 SOP", PROMPT_TRIAGE),
        "gengfu-onboard-guide": ("10 分钟接入指引", PROMPT_ONBOARD),
        "gengfu-workflow-author-guide": ("工作流与 CEL 专家规范", PROMPT_WORKFLOW_AUTHOR),
    }
    for prompt_name, (title, body) in prompts.items():
        mcp.prompt(name=prompt_name, description=title)(lambda body=body: body)

    resources = {
        "gengfu://tools/index": lambda: (
            f"读工具: {', '.join(READ_TOOLS)}\n写工具(confirm): {', '.join(WRITE_TOOLS)}"
        ),
        "gengfu://config": lambda: _config_summary(),
        "gengfu://workflow-author-notes": lambda: PROMPT_WORKFLOW_AUTHOR,
    }
    for uri, provider in resources.items():
        mcp.resource(uri)(provider)

    return mcp


def _config_summary() -> str:
    cfg = GengfuConfig.from_env()
    return (
        f"api_url={cfg.api_url}\nauth={cfg.auth_summary}\n"
        f"group_id={cfg.group_id or '(未设置)'}\ntimeout={cfg.timeout}s"
    )


# -------------------------------------------------------------------- CLI ---
def main(argv: list[str] | None = None) -> int:
    """CLI 入口：``python -m gengfu_mcp [--transport stdio|streamable-http]``。"""
    import argparse

    parser = argparse.ArgumentParser(
        prog="gengfu-mcp", description="更夫（Gengfu）MCP Server"
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="传输方式（默认 stdio）",
    )
    parser.add_argument("--host", default="127.0.0.1", help="streamable-http 监听地址")
    parser.add_argument("--port", type=int, default=8765, help="streamable-http 端口")
    args = parser.parse_args(argv)

    try:
        mcp = create_server()
    except ImportError:
        print(MCP_INSTALL_HINT, file=sys.stderr)
        return 2

    if args.transport == "streamable-http":
        mcp.settings.host = args.host
        mcp.settings.port = args.port
        print(
            f"更夫 MCP Server (streamable-http) 监听 http://{args.host}:{args.port}/mcp",
            file=sys.stderr,
        )
        mcp.run(transport="streamable-http")
    else:
        mcp.run()  # 默认 stdio
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
