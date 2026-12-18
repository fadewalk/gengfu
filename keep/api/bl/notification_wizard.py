"""
通知向导（Notification Wizard）业务逻辑层。

把「告警源 + 严重度 + 国内 IM 渠道 + 值班组/升级」的向导配置编译成
更夫（Keep）工作流 YAML / dict。纯函数实现，无 IO 依赖，方便预览与单测。

生成物遵循 examples/workflows/gengfu-*.yml 的既定规范：
- 顶层仅一个 `workflow:` 键；
- 告警触发用 `triggers: [{type: alert, cel: ...}]`；
- 升级检查用 `triggers: [{type: interval, interval: Nm}]` + `if` 条件；
- provider 引用形如 `{{ providers.<instance> }}`；
- oncall 能力来自 keep.functions 的 oncall_* 系列（见 keep/functions/__init__.py）。
"""

import re
from typing import Literal, Optional

import pydantic
import yaml

from keep.api.i18n import t

NotificationSource = Literal["prometheus", "zabbix", "nightingale", "webhook", "all"]
NotificationChannel = Literal["dingtalk", "wecom", "feishu"]
NotificationSeverity = Literal["critical", "warning", "high", "info"]

WIZARD_ID_PREFIX = "gengfu-"

# 夜莺经通用 Webhook 推入更夫，来源自动映射为 webhook
_SOURCE_TO_CEL_SOURCE = {
    "prometheus": "prometheus",
    "zabbix": "zabbix",
    "nightingale": "webhook",
    "webhook": "webhook",
}

# 严重度 → 飞书卡片 header 颜色（见 feishu_provider._HEADER_TEMPLATES）
_FEISHU_VALID_COLORS = frozenset(
    {"blue", "wathet", "turquoise", "green", "yellow", "orange", "red", "carmine", "violet"}
)
_SEVERITY_ORDER = ("critical", "high", "warning", "info")
_SEVERITY_TO_FEISHU_COLOR = {
    "critical": "red",
    "high": "red",
    "warning": "orange",
    "info": "blue",
}

# 用户可见的中文提示（t() 无对应翻译时按原文返回，文本即最终输出）
WECOM_AT_DEGRADE_WARNING = "企业微信带 @ 时将自动降级为纯文本消息，不显示标题与 Markdown 排版"
FEISHU_AT_MOBILES_WARNING = "飞书机器人不支持手机号 @，请改用 at_emails 填写成员飞书邮箱"
FEISHU_INVALID_COLOR_WARNING = "飞书卡片颜色 {color} 不在支持枚举内，已回退为 {fallback}"
ESCALATION_REQUIRES_SCHEDULE_WARNING = "已启用升级通知但未绑定值班组（schedule_name），跳过升级工作流生成"


class NotificationWizardRequest(pydantic.BaseModel):
    """通知向导请求体（Pydantic v1 语法）。"""

    name: str = pydantic.Field(..., min_length=1)
    description: Optional[str] = None
    workflow_id: Optional[str] = None  # 缺省自动生成 gengfu-wizard-<slug>
    source: NotificationSource = "prometheus"
    severities: list[NotificationSeverity] = pydantic.Field(..., min_items=1)
    environment: Optional[str] = None
    busigroup: Optional[str] = None  # 夜莺业务组，匹配 labels.busigroup
    extra_cel: Optional[str] = None
    channel: NotificationChannel
    provider_name: Optional[str] = None  # 缺省与 channel 同名
    schedule_name: Optional[str] = None  # 绑定值班组
    enable_ack_link: bool = True
    at_all: bool = False
    at_mobiles: list[str] = []
    at_emails: list[str] = []
    link_url: Optional[str] = None  # 缺省 {{ alert.url }}
    feishu_color: Optional[str] = None  # 缺省按严重度自动 red/orange/blue
    enable_escalation: bool = False
    escalation_interval_minutes: int = 10  # 1..1440
    escalation_timeout_minutes: int = 30  # 5..1440

    @pydantic.validator("provider_name", always=True)
    def _default_provider_name(cls, v, values):
        """缺省时 provider 实例名与渠道同名（与 gengfu 示例工作流一致）。"""
        return v or values.get("channel")

    @pydantic.validator("escalation_interval_minutes")
    def _check_escalation_interval(cls, v):
        if not 1 <= v <= 1440:
            raise ValueError("escalation_interval_minutes must be between 1 and 1440")
        return v

    @pydantic.validator("escalation_timeout_minutes")
    def _check_escalation_timeout(cls, v):
        if not 5 <= v <= 1440:
            raise ValueError("escalation_timeout_minutes must be between 5 and 1440")
        return v


class NotificationWizardPreview(pydantic.BaseModel):
    """向导编译产物：可直接落库的工作流 YAML/dict + 提示信息。"""

    workflow_id: str
    workflow_yaml: str
    workflow_dict: dict
    trigger_cel: str
    warnings: list[str] = []
    escalation_workflow_id: Optional[str] = None
    escalation_workflow_yaml: Optional[str] = None
    escalation_workflow_dict: Optional[dict] = None


class NotificationWizardCreateResult(NotificationWizardPreview):
    """落库结果：预览字段 + 创建状态。"""

    created: bool = False
    workflow_status: Optional[str] = None
    revision: Optional[int] = None
    escalation_created: bool = False
    escalation_workflow_status: Optional[str] = None
    escalation_revision: Optional[int] = None


# ---------------------------------------------------------------------------
# 转义与工具
# ---------------------------------------------------------------------------


def _cel_escape(value: str) -> str:
    """转义用户输入中的反斜杠与双引号，防 CEL 表达式注入。"""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _expr_escape(value: str) -> str:
    """转义 workflow `if` 表达式（单引号字符串）里的反斜杠与单引号。"""
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _jinja_escape(value: str) -> str:
    """转义嵌入 `"{{ keep.func(\"...\") }}"` 模板字符串内部的双引号。"""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _slugify(name: str) -> str:
    """把工作流名称压成 slug：非字母数字折叠为 -，小写。"""
    slug = re.sub(r"[^0-9a-zA-Z]+", "-", name or "").strip("-").lower()
    return slug or "workflow"


def _dump_yaml(workflow_dict: dict) -> str:
    return yaml.dump(
        workflow_dict,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=99999,
    )


# ---------------------------------------------------------------------------
# CEL 构造
# ---------------------------------------------------------------------------


def build_trigger_cel(req: NotificationWizardRequest) -> str:
    """按向导配置构造告警触发 CEL 表达式。

    - source != all 时生成 source.contains("<mapped>")（夜莺映射为 webhook）；
    - severities 生成 severity in [...]；
    - environment 生成 environment == "..."；
    - busigroup 生成 labels.busigroup.contains("...")；
    - extra_cel 用括号包裹后追加；
    - 所有用户输入严格转义双引号与反斜杠，防 CEL 注入。
    """
    conditions = []
    if req.source != "all":
        mapped = _SOURCE_TO_CEL_SOURCE.get(req.source, req.source)
        conditions.append(f'source.contains("{_cel_escape(mapped)}")')
    if req.severities:
        rendered = ", ".join(f'"{_cel_escape(s)}"' for s in req.severities)
        conditions.append(f"severity in [{rendered}]")
    if req.environment:
        conditions.append(f'environment == "{_cel_escape(req.environment)}"')
    if req.busigroup:
        conditions.append(f'labels.busigroup.contains("{_cel_escape(req.busigroup)}")')
    if req.extra_cel:
        conditions.append(f"({req.extra_cel.strip()})")
    if not conditions:
        return "true"
    return " && ".join(conditions)


# ---------------------------------------------------------------------------
# 消息模板
# ---------------------------------------------------------------------------


def _build_alert_message(req: NotificationWizardRequest) -> str:
    """主通知消息正文（Markdown），字段口径与 gengfu 示例工作流一致。"""
    lines = [
        "**{{ alert.name }}**",
        "",
        "- 严重度: {{ alert.severity }}",
        "- 环境: {{ alert.environment }}",
        "- 触发时间: {{ alert.lastReceived }}",
        "- 描述: {{ alert.description }}",
    ]
    if req.source == "nightingale":
        lines += ["", "> 来源: 夜莺 Nightingale"]
    if req.schedule_name:
        lines += ["", '> 值班人: {{ keep.oncall_current("%s") }}' % _jinja_escape(req.schedule_name)]
    message = "\n".join(lines)
    if req.enable_ack_link and req.schedule_name:
        ack = "**[✓ 认领这条告警]({{ keep.oncall_ack_link(\"%s\", alert.name) }})**" % (
            _jinja_escape(req.schedule_name),
        )
        message = f"{message}\n\n{ack}"
    return message


def _build_escalation_message(req: NotificationWizardRequest) -> str:
    """升级通知消息正文。"""
    schedule = _jinja_escape(req.schedule_name or "")
    timeout = req.escalation_timeout_minutes
    contact = (
        '{{ keep.oncall_escalation_email("%s", %d) }}'
        % (schedule, timeout)
        if req.channel == "feishu"
        else '{{ keep.oncall_escalation_phone("%s", %d) }}' % (schedule, timeout)
    )
    return "\n".join(
        [
            "**值班升级提醒**",
            "",
            f"「{req.schedule_name or ''}」最近 {timeout} 分钟内的告警通知**无人认领**，请当前应答人响应。",
            "",
            '- 当前值班: {{ keep.oncall_current("%s") }}' % schedule,
            f"- 升级应答: {contact}",
            "- 检查时间: {{ now }}",
            "",
            "> 处理完成后请在原通知的认领链接点击认领。",
        ]
    )


def _auto_feishu_color(severities) -> str:
    for severity in _SEVERITY_ORDER:
        if severity in (severities or []):
            return _SEVERITY_TO_FEISHU_COLOR[severity]
    return "blue"


def _resolve_feishu_color(req: NotificationWizardRequest, warnings: list) -> str:
    """解析飞书卡片颜色：显式值校验枚举，非法回退；缺省按严重度自动。"""
    if req.feishu_color:
        if req.feishu_color in _FEISHU_VALID_COLORS:
            return req.feishu_color
        fallback = _auto_feishu_color(req.severities)
        warnings.append(
            t(
                FEISHU_INVALID_COLOR_WARNING,
                color=req.feishu_color,
                fallback=fallback,
            )
        )
        return fallback
    return _auto_feishu_color(req.severities)


# ---------------------------------------------------------------------------
# 工作流编译
# ---------------------------------------------------------------------------


def _provider_ref(req: NotificationWizardRequest) -> dict:
    return {
        "type": req.channel,
        "config": "{{ providers.%s }}" % (req.provider_name or req.channel),
    }


def _build_main_with_params(req: NotificationWizardRequest, warnings: list) -> dict:
    """按渠道构造主通知 action 的 with 参数（口径见各 provider._notify）。"""
    with_params = {
        "title": "{{ alert.name }}",
        "message": _build_alert_message(req),
        "link_url": req.link_url or "{{ alert.url }}",
    }
    at_mobiles = list(req.at_mobiles or [])

    if req.channel == "feishu":
        with_params["color"] = _resolve_feishu_color(req, warnings)
        if at_mobiles:
            warnings.append(t(FEISHU_AT_MOBILES_WARNING))
        if req.schedule_name:
            with_params["at_emails"] = '{{ keep.oncall_email("%s") }}' % _jinja_escape(
                req.schedule_name
            )
        elif req.at_emails:
            with_params["at_emails"] = list(req.at_emails)
        if req.at_all:
            with_params["at_all"] = True
        return with_params

    # dingtalk / wecom：@ 用手机号
    if req.schedule_name and not at_mobiles:
        with_params["at_mobiles"] = '{{ keep.oncall_phone("%s") }}' % _jinja_escape(
            req.schedule_name
        )
    elif at_mobiles:
        with_params["at_mobiles"] = at_mobiles
    if req.at_all:
        with_params["at_all"] = True
    if req.channel == "wecom" and (at_mobiles or req.at_all or req.schedule_name):
        warnings.append(t(WECOM_AT_DEGRADE_WARNING))
    return with_params


def _build_escalation_workflow_dict(
    req: NotificationWizardRequest, workflow_id: str
) -> dict:
    schedule = _expr_escape(req.schedule_name or "")
    timeout = req.escalation_timeout_minutes
    esc_with = {
        "title": "⚠️ 值班升级：告警超时无人认领",
        "message": _build_escalation_message(req),
    }
    if req.channel == "feishu":
        esc_with["color"] = "red"
        esc_with["at_emails"] = '{{ keep.oncall_escalation_email("%s", %d) }}' % (
            _jinja_escape(req.schedule_name or ""),
            timeout,
        )
    else:
        esc_with["at_mobiles"] = '{{ keep.oncall_escalation_phone("%s", %d) }}' % (
            _jinja_escape(req.schedule_name or ""),
            timeout,
        )
    return {
        "workflow": {
            "id": f"{workflow_id}-escalation",
            "name": f"{req.name} · 值班升级",
            "description": t(
                "由通知向导生成：每 {interval} 分钟检查一次，最近 {timeout} 分钟内无人认领则逐级升级通知。",
                interval=req.escalation_interval_minutes,
                timeout=timeout,
            ),
            "triggers": [
                {
                    "type": "interval",
                    "interval": f"{req.escalation_interval_minutes}m",
                }
            ],
            "actions": [
                {
                    "name": "escalate",
                    "if": f"not keep.oncall_claimed('{schedule}', {timeout})",
                    "provider": _provider_ref(req),
                    "with": esc_with,
                }
            ],
        }
    }


def build_notification_workflow(req: NotificationWizardRequest) -> NotificationWizardPreview:
    """把向导请求编译为主工作流 +（可选）升级工作流。

    纯函数：不落库、不查库、不发网络请求。
    """
    warnings: list = []
    workflow_id = req.workflow_id or f"gengfu-wizard-{_slugify(req.name)}"
    trigger_cel = build_trigger_cel(req)

    workflow_dict = {
        "workflow": {
            "id": workflow_id,
            "name": req.name,
            "description": req.description
            or t("由通知向导生成：{source} 告警经 {channel} 通知。", source=req.source, channel=req.channel),
            "triggers": [{"type": "alert", "cel": trigger_cel}],
            "actions": [
                {
                    "name": f"notify-{req.channel}",
                    "provider": _provider_ref(req),
                    "with": _build_main_with_params(req, warnings),
                }
            ],
        }
    }

    escalation_dict = None
    if req.enable_escalation:
        if req.schedule_name:
            escalation_dict = _build_escalation_workflow_dict(req, workflow_id)
        else:
            warnings.append(t(ESCALATION_REQUIRES_SCHEDULE_WARNING))

    return NotificationWizardPreview(
        workflow_id=workflow_id,
        workflow_yaml=_dump_yaml(workflow_dict),
        workflow_dict=workflow_dict,
        trigger_cel=trigger_cel,
        warnings=warnings,
        escalation_workflow_id=escalation_dict["workflow"]["id"] if escalation_dict else None,
        escalation_workflow_yaml=_dump_yaml(escalation_dict) if escalation_dict else None,
        escalation_workflow_dict=escalation_dict,
    )


# ---------------------------------------------------------------------------
# 模板置顶排序
# ---------------------------------------------------------------------------


def _template_raw_id(template) -> str:
    """提取模板的 workflow id：优先 workflow_raw_id，其次 workflow.id。"""
    if not isinstance(template, dict):
        return ""
    raw_id = template.get("workflow_raw_id")
    if raw_id is None:
        workflow = template.get("workflow")
        if isinstance(workflow, dict):
            raw_id = workflow.get("id")
    return str(raw_id or "")


def sort_workflow_templates(
    templates: list, pinned_prefix: str = WIZARD_ID_PREFIX
) -> list:
    """模板置顶排序（稳定）。

    - `workflow_raw_id` 或 `workflow.id` 以 pinned_prefix（默认 gengfu-）开头的排前面；
    - 组内保持原始相对顺序（稳定排序），其余模板按原顺序跟在后面；
    - 为每个模板附加 `is_recommended: bool` 与 `origin: "gengfu" | "upstream"` 元数据。
    """
    indexed = []
    for index, template in enumerate(templates):
        raw_id = _template_raw_id(template)
        is_gengfu = raw_id.startswith(pinned_prefix)
        enriched = dict(template) if isinstance(template, dict) else template
        if isinstance(enriched, dict):
            enriched["is_recommended"] = is_gengfu
            enriched["origin"] = "gengfu" if is_gengfu else "upstream"
        indexed.append(((0 if is_gengfu else 1, index), enriched))
    indexed.sort(key=lambda pair: pair[0])
    return [template for _, template in indexed]
