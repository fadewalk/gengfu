"""安全、确定性的「更夫通知工作流」YAML 生成器（仅依赖 pyyaml）。

严格对齐更夫（Keep）规范：
- 渠道 ``dingtalk`` / ``wecom`` / ``feishu``；
- ``wecom``：带 ``at_mobiles``/``at_all`` 或绑定值班人时会降级为纯文本消息
  （丢失 title 与 markdown），生成器显式输出 ``warnings`` 提示；
- ``feishu``：@ 使用 ``at_emails``（而非 at_mobiles！），卡片头部色用 ``color``；
- 值班组绑定注入 ``keep.oncall_current`` / ``keep.oncall_ack_link`` /
  ``keep.oncall_phone``（feishu 用 ``keep.oncall_email``）；
- 可选生成超时升级工作流：``interval`` 触发 + ``not keep.oncall_claimed(...)``
  + ``keep.oncall_escalation_phone/email``。

输出为纯文本 YAML（literal block 消息体、键序稳定），可直接投递
``POST /workflows/json``（raw YAML body）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

import yaml

__all__ = [
    "WorkflowBuildError",
    "CHANNELS",
    "SOURCE_PRESETS",
    "VALID_SEVERITIES",
    "cel_quote",
    "build_notification_workflow",
]

CHANNELS = ("dingtalk", "wecom", "feishu")
SOURCE_PRESETS = ("prometheus", "zabbix", "nightingale", "webhook", "all")
VALID_SEVERITIES = ("critical", "high", "warning", "info", "low")

# 各严重度在消息/卡片中的视觉分级（飞书 color / emoji 前缀）
_SEVERITY_TIER = {
    "critical": {"color": "red", "emoji": "🔴"},
    "high": {"color": "orange", "emoji": "🟠"},
    "warning": {"color": "orange", "emoji": "🟠"},
    "info": {"color": "blue", "emoji": "🔵"},
    "low": {"color": "blue", "emoji": "🔵"},
}
_SEVERITY_ORDER = ("critical", "high", "warning", "info", "low")

_CHANNEL_LABEL = {"dingtalk": "钉钉", "wecom": "企业微信", "feishu": "飞书"}

_SOURCE_CEL = {
    "prometheus": 'source.contains("prometheus")',
    "zabbix": 'source.contains("zabbix")',
    "nightingale": 'source.contains("nightingale")',
    "webhook": 'source.contains("webhook")',
    "all": None,
}

_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

WECOM_DEGRADE_WARNING = (
    "企业微信渠道：检测到 @ 需求（at_mobiles/at_all/绑定值班人），"
    "wecom 将降级为纯文本消息（text），title 与 markdown 排版会丢失，"
    "链接只能以裸文本展示。"
)


class WorkflowBuildError(ValueError):
    """工作流参数校验失败（中文错误信息）。"""


# ---------------------------------------------------------------------------
# YAML 确定性输出（literal block 消息体 + 保持键序）
# ---------------------------------------------------------------------------
class _LiteralStr(str):
    """标记用 literal block（``|``） dumped 的多行字符串。"""


def _literal_representer(dumper: yaml.Dumper, data: _LiteralStr):
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")


class _GengfuDumper(yaml.SafeDumper):
    pass


_GengfuDumper.add_representer(_LiteralStr, _literal_representer)


def dump_workflow(workflow: dict) -> str:
    """确定性 dump：不排序键、不折行、literal block 保留消息缩进。"""
    return yaml.dump(
        workflow,
        Dumper=_GengfuDumper,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=99999,
    )


# ---------------------------------------------------------------------------
# 校验与转义
# ---------------------------------------------------------------------------
def _validate_no_control(value: str, field_name: str, max_len: int) -> str:
    if not value or not value.strip():
        raise WorkflowBuildError(f"{field_name} 不能为空")
    if len(value) > max_len:
        raise WorkflowBuildError(f"{field_name} 长度超限（>{max_len} 字符）")
    if _CONTROL_CHARS_RE.search(value):
        raise WorkflowBuildError(f"{field_name} 含控制字符/换行，疑似注入，已拒绝")
    return value.strip()


def cel_quote(value: str) -> str:
    """把字符串转为 CEL 字面量（双引号），转义反斜杠与引号防注入。"""
    text = _validate_no_control(str(value), "CEL 字符串参数", 200)
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _top_tier(severities: list[str]) -> str:
    for sev in _SEVERITY_ORDER:
        if sev in severities:
            return sev
    return severities[0]


# ---------------------------------------------------------------------------
# 消息体构造
# ---------------------------------------------------------------------------
def _render_message(channel: str, schedule_name: str, include_ack_link: bool) -> str:
    lines = [
        "**{{ alert.name }}**",
        "",
        "- 严重度: {{ alert.severity }}",
        "- 环境: {{ alert.environment }}",
        "- 描述: {{ alert.description }}",
    ]
    if schedule_name:
        lines += [
            "",
            f"> 值班人: {{{{ keep.oncall_current({cel_quote(schedule_name)}) }}}}",
        ]
        if include_ack_link:
            # 注意：Jinja 定界符含花括号，用纯拼接避免 f-string 转义踩坑
            ack_expr = "".join(
                [
                    "{{ keep.oncall_ack_link(",
                    cel_quote(schedule_name),
                    ", alert.name) }}",
                ]
            )
            lines += ["", f"**[✓ 认领这条告警]({ack_expr})**"]
    return _LiteralStr("\n".join(lines) + "\n")


def _provider_action(
    channel: str,
    provider_name: str,
    title: str,
    message: str,
    *,
    schedule_name: str,
    at_all: bool,
    color: Optional[str] = None,
) -> dict:
    with_block: dict = {"title": title, "message": message}
    if channel == "feishu":
        if color:
            with_block["color"] = color
        if schedule_name:
            # 飞书只能按邮箱 @，绝不生成 at_mobiles
            with_block["at_emails"] = (
                f'{{{{ keep.oncall_email({cel_quote(schedule_name)}) }}}}'
            )
    else:
        # dingtalk / wecom 支持手机号 @（wecom 会降级为纯文本，见 warnings）
        if schedule_name:
            with_block["at_mobiles"] = (
                f'{{{{ keep.oncall_phone({cel_quote(schedule_name)}) }}}}'
            )
        if at_all:
            with_block["at_all"] = True
    return {
        "name": f"notify-{channel}",
        "provider": {
            "type": channel,
            "config": f"{{{{ providers.{provider_name} }}}}",
            "with": with_block,
        },
    }


def _build_trigger_cel(
    source_preset: str,
    severities: list[str],
    environment: str,
    service_group: str,
) -> str:
    parts: list[str] = []
    source_cel = _SOURCE_CEL.get(source_preset)
    if source_cel:
        parts.append(source_cel)
    if severities:
        sev_list = ", ".join(cel_quote(s) for s in severities)
        parts.append(f"severity in [{sev_list}]")
    if environment:
        parts.append(f"environment == {cel_quote(environment)}")
    if service_group:
        parts.append(f"service.contains({cel_quote(service_group)})")
    return " && ".join(parts) if parts else "true"


# ---------------------------------------------------------------------------
# 对外主接口
# ---------------------------------------------------------------------------
@dataclass
class BuildResult:
    workflow_yaml: str
    workflow_dict: dict
    escalation_yaml: Optional[str] = None
    escalation_dict: Optional[dict] = None
    warnings: list[str] = field(default_factory=list)
    summary: dict = field(default_factory=dict)


def build_notification_workflow(
    channel: str,
    workflow_id: str,
    workflow_name: str = "",
    description: str = "",
    source_preset: str = "all",
    severities: Optional[list[str]] = None,
    environment: str = "",
    service_group: str = "",
    provider_name: str = "",
    schedule_name: str = "",
    include_ack_link: bool = True,
    at_all: bool = False,
    with_escalation: bool = False,
    escalation_interval_minutes: int = 10,
    escalation_timeout_minutes: int = 30,
) -> BuildResult:
    """生成一条更夫告警通知工作流 YAML（可选配套升级工作流）。

    Args:
        channel: 通知渠道 ``dingtalk`` / ``wecom`` / ``feishu``。
        workflow_id: 工作流 ID（字母数字与 ``.-_``，不可含中文/空格）。
        workflow_name: 工作流名称，缺省自动生成中文默认名。
        description: 工作流描述，缺省自动生成。
        source_preset: 告警来源预设 ``prometheus`` / ``zabbix`` / ``nightingale``
            / ``webhook`` / ``all``。
        severities: 告警严重度多选（``critical`` / ``high`` / ``warning`` /
            ``info`` / ``low``），缺省 ``["critical", "warning"]``。
        environment: 按环境过滤（CEL ``environment == "..."``）。
        service_group: 按业务组/服务过滤（CEL ``service.contains(...)``）。
        provider_name: 已安装的通知渠道实例名，缺省与 channel 同名。
        schedule_name: 绑定值班组（自动注入 oncall 函数与认领链接）。
        include_ack_link: 消息中附带「认领这条告警」链接（需绑定值班组）。
        at_all: 是否 @ 全员（dingtalk/wecom；wecom 会降级纯文本）。
        with_escalation: 同时生成「超时未认领自动升级」工作流。
        escalation_interval_minutes: 升级工作流检查间隔（分钟，默认 10）。
        escalation_timeout_minutes: 升级判定窗口（分钟，默认 30）。

    Returns:
        BuildResult: 含 ``workflow_yaml`` / ``escalation_yaml`` / ``warnings`` /
        ``summary``；异常输入抛 :class:`WorkflowBuildError`。
    """
    channel = (channel or "").strip().lower()
    if channel not in CHANNELS:
        raise WorkflowBuildError(
            f"不支持的通知渠道 {channel!r}，仅支持 {list(CHANNELS)}"
        )
    workflow_id = (workflow_id or "").strip()
    if not _ID_RE.match(workflow_id):
        raise WorkflowBuildError(
            "workflow_id 只能包含字母/数字/点/横线/下划线且以字母数字开头，"
            f"当前值: {workflow_id!r}"
        )
    source_preset = (source_preset or "all").strip().lower()
    if source_preset not in SOURCE_PRESETS:
        raise WorkflowBuildError(
            f"不支持的来源预设 {source_preset!r}，仅支持 {list(SOURCE_PRESETS)}"
        )
    if severities is None or not severities:
        severities = ["critical", "warning"]
    severities = [str(s).strip().lower() for s in severities if str(s).strip()]
    invalid = [s for s in severities if s not in VALID_SEVERITIES]
    if invalid or not severities:
        raise WorkflowBuildError(
            f"非法严重度 {invalid or '（空）'}，合法值: {list(VALID_SEVERITIES)}"
        )
    # 去重并按规范排序，保证输出确定性
    severities = [s for s in _SEVERITY_ORDER if s in severities]

    provider_name = (provider_name or channel).strip()
    _validate_no_control(provider_name, "provider_name", 100)
    if schedule_name:
        _validate_no_control(schedule_name, "schedule_name", 100)
    if environment:
        _validate_no_control(environment, "environment", 100)
    if service_group:
        _validate_no_control(service_group, "service_group", 100)

    if not 1 <= int(escalation_interval_minutes) <= 1440:
        raise WorkflowBuildError("escalation_interval_minutes 须在 1~1440 分钟内")
    if not 1 <= int(escalation_timeout_minutes) <= 1440:
        raise WorkflowBuildError("escalation_timeout_minutes 须在 1~1440 分钟内")

    label = _CHANNEL_LABEL[channel]
    default_name = f"更夫 · {source_preset.capitalize()}告警{label}通知"
    if schedule_name:
        default_name = f"更夫 · 值班告警{label}通知（含认领）"
    name = _validate_no_control(workflow_name or default_name, "workflow_name", 120)
    if not description:
        source_desc = {
            "all": "全部来源",
            "prometheus": "Prometheus",
            "zabbix": "Zabbix",
            "nightingale": "夜莺",
            "webhook": "Webhook",
        }[source_preset]
        description = (
            f"{source_desc}告警推送到{label}"
            f"（实例名 {provider_name}），严重度 {severities[0]} 等。"
        )
        if schedule_name:
            description += (
                f"绑定值班组「{schedule_name}」，@ 当前值班人并附认领链接，"
                "认领状态供升级工作流检查。"
            )
    description = description.strip()[:500]

    warnings: list[str] = []
    trigger_cel = _build_trigger_cel(
        source_preset, severities, environment, service_group
    )

    top_tier = _top_tier(severities)
    title = f"{_SEVERITY_TIER[top_tier]['emoji']} {{{{ alert.name }}}}"
    message = _render_message(channel, schedule_name, include_ack_link)
    action = _provider_action(
        channel,
        provider_name,
        title,
        message,
        schedule_name=schedule_name,
        at_all=at_all,
        color=_SEVERITY_TIER[top_tier]["color"] if channel == "feishu" else None,
    )
    if channel == "wecom" and (schedule_name or at_all):
        warnings.append(WECOM_DEGRADE_WARNING)

    workflow = {
        "workflow": {
            "id": workflow_id,
            "name": name,
            "description": description,
            "triggers": [{"type": "alert", "cel": trigger_cel}],
            "actions": [action],
        }
    }

    escalation_yaml = None
    escalation_dict = None
    if with_escalation:
        if not schedule_name:
            raise WorkflowBuildError(
                "生成升级工作流需要先绑定值班组（schedule_name 不能为空）"
            )
        escalation_dict = _build_escalation(
            channel,
            f"{workflow_id}-escalation",
            provider_name,
            schedule_name,
            int(escalation_interval_minutes),
            int(escalation_timeout_minutes),
        )
        escalation_yaml = dump_workflow(escalation_dict)
        if channel == "wecom":
            warnings.append(
                "升级工作流同样包含 @（at_mobiles），企业微信会降级为纯文本消息。"
            )

    return BuildResult(
        workflow_yaml=dump_workflow(workflow),
        workflow_dict=workflow,
        escalation_yaml=escalation_yaml,
        escalation_dict=escalation_dict,
        warnings=warnings,
        summary={
            "channel": channel,
            "workflow_id": workflow_id,
            "provider_name": provider_name,
            "schedule_name": schedule_name or None,
            "trigger_cel": trigger_cel,
            "severities": severities,
            "source_preset": source_preset,
            "with_escalation": bool(escalation_yaml),
        },
    )


def _build_escalation(
    channel: str,
    escalation_id: str,
    provider_name: str,
    schedule_name: str,
    interval_minutes: int,
    timeout_minutes: int,
) -> dict:
    label = _CHANNEL_LABEL[channel]
    sched = cel_quote(schedule_name)
    message = _LiteralStr(
        "\n".join(
            [
                "**值班升级提醒**",
                "",
                f"值班组「{schedule_name}」最近 {timeout_minutes} 分钟内的告警通知"
                "**无人认领**，请应答人响应。",
                "",
                f"- 当前值班: {{{{ keep.oncall_current({sched}) }}}}",
                (
                    "- 升级应答: "
                    f"{{{{ keep.oncall_escalation_phone({sched}, {timeout_minutes}) }}}}"
                ),
                "- 检查时间: {{ now }}",
                "",
                "> 处理完成后请在原通知的认领链接点击认领。",
            ]
        )
        + "\n"
    )
    with_block: dict = {
        "title": "⚠️ 值班升级：告警超时无人认领",
        "message": message,
    }
    if channel == "feishu":
        with_block["color"] = "red"
        with_block["at_emails"] = (
            f"{{{{ keep.oncall_escalation_email({sched}, {timeout_minutes}) }}}}"
        )
    else:
        with_block["at_mobiles"] = (
            f"{{{{ keep.oncall_escalation_phone({sched}, {timeout_minutes}) }}}}"
        )
    return {
        "workflow": {
            "id": escalation_id,
            "name": f"更夫 · 值班升级{label}通知",
            "description": (
                f"每 {interval_minutes} 分钟检查一次：最近 {timeout_minutes} 分钟内的"
                f"值班通知若无人认领，@ 对象随超时时间逐级自动升级。"
                "需配合值班通知工作流使用。"
            ),
            "triggers": [
                {"type": "interval", "interval": f"{interval_minutes}m"}
            ],
            "actions": [
                {
                    "name": "escalate",
                    "if": f"not keep.oncall_claimed({sched}, {timeout_minutes})",
                    "provider": {
                        "type": channel,
                        "config": f"{{{{ providers.{provider_name} }}}}",
                        "with": with_block,
                    },
                }
            ],
        }
    }
