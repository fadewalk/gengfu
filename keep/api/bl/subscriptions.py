"""
个人告警订阅引擎业务逻辑。

- match_subscription_cel：CEL 条件与 AlertDto 的匹配（纯函数）
- is_within_quiet_hours：静默/免打扰时段判断（纯函数，支持跨午夜）
- validate_subscription_cel：CEL 语法校验（纯函数）
- dispatch_subscriptions_for_events：订阅分发器（查订阅 → 静默过滤 → CEL 匹配 →
  按渠道实例化租户已安装 Provider 并 notify），全过程防穿透，失败只计数不打断
  主告警链路。

CEL 求值口径与 keep/rulesengine/rulesengine.py 保持一致：
- preprocess_cel_expression 预处理（severity 字符串比较转数值 order）
- source 列表取第一个元素
- payload 先 sanitize 再 celpy.json_to_cel
"""

import datetime
import functools
import json
import logging
import re
from typing import Optional

import celpy
import celpy.evaluation
import pytz
from sqlmodel import Session, select

from keep.api.models.alert import AlertDto, AlertSeverity
from keep.api.models.db.provider import Provider
from keep.api.models.db.subscription import AlertSubscription
from keep.api.utils.cel_utils import preprocess_cel_expression

logger = logging.getLogger(__name__)

# 与 RulesEngine.sanitize_cel_payload 一致的禁用起始字符
_FORBIDDEN_KEY_STARTS = (
    "@", "-", "$", "#", " ", ":", ".", "/", "\\", "*", "&", "^", "%", "!",
)

_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

# 每次通知最多展示的事件条数，防止消息超长
MAX_EVENTS_PER_NOTIFICATION = 10

# 支持的订阅渠道（与已安装 Provider 的 type 一一对应）
SUBSCRIPTION_CHANNELS = ("dingtalk", "wecom", "feishu", "webhook")

# 飞书卡片头部分色（_HEADER_TEMPLATES 的子集）
_SEVERITY_COLOR_MAP = {
    "critical": "red",
    "high": "orange",
    "warning": "yellow",
}


# ---------------------------------------------------------------------------
# CEL：编译缓存 / 校验 / 匹配
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=512)
def _get_cel_program(cel_expr: str):
    """编译并缓存 CEL 程序（同一表达式只编译一次；求值按 activation 区分）。"""
    processed = preprocess_cel_expression(cel_expr)
    # 与 RulesEngine._check_if_rule_apply 相同的容错：
    # `xx != null` 会触发 celpy 类型错误，替换为空字符串比较
    if "null" in processed:
        processed = processed.replace("null", '""')
    env = celpy.Environment()
    ast = env.compile(processed)
    return env.program(ast)


def validate_subscription_cel(cel_expr: str) -> tuple[bool, Optional[str]]:
    """编译 CEL 验证语法合法性。

    Returns:
        (是否合法, 错误信息或 None)
    """
    if not cel_expr or not cel_expr.strip():
        return False, "CEL 表达式不能为空"
    try:
        processed = preprocess_cel_expression(cel_expr)
        if "null" in processed:
            processed = processed.replace("null", '""')
        env = celpy.Environment()
        ast = env.compile(processed)
        env.program(ast)
        return True, None
    except Exception as exc:  # 语法/编译错误统一容错
        return False, str(exc)


def _sanitize_cel_payload(payload: dict) -> dict:
    """递归移除以禁用字符开头的 key（口径同 RulesEngine.sanitize_cel_payload）。"""

    def _sanitize(value):
        if isinstance(value, dict):
            result = {}
            for k, v in value.items():
                if not k or k[0] in _FORBIDDEN_KEY_STARTS:
                    logger.warning(
                        f"Removed key '{k}' starting with forbidden character"
                    )
                    continue
                result[k] = _sanitize(v)
            return result
        if isinstance(value, list):
            return [_sanitize(i) for i in value]
        return value

    return _sanitize(payload)


def _status_value(event: AlertDto) -> str:
    status = getattr(event, "status", None)
    if status is None:
        return "unknown"
    return getattr(status, "value", str(status))


def _severity_value(event: AlertDto) -> Optional[str]:
    severity = getattr(event, "severity", None)
    if severity is None:
        return None
    return str(getattr(severity, "value", severity))


def _event_to_cel_activation(event: AlertDto):
    """AlertDto → celpy activation（口径同 RulesEngine.get_alerts_activation）。"""
    payload = event.dict()
    # source 是列表，CEL 里按单值比较：取第一个来源
    if isinstance(payload.get("source"), list):
        payload["source"] = payload["source"][0] if payload["source"] else ""
    # severity 统一转数值 order，与 preprocess_cel_expression 的改写配套
    if isinstance(payload.get("severity"), str):
        try:
            payload["severity"] = AlertSeverity(payload["severity"].lower()).order
        except ValueError:
            pass
    # status 归一为字符串值（firing/resolved/...），便于 `status == "firing"` 比较
    payload["status"] = _status_value(event)
    payload = _sanitize_cel_payload(payload)
    return celpy.json_to_cel(json.loads(json.dumps(payload, default=str)))


def match_subscription_cel(cel_expr: str, event: AlertDto) -> bool:
    """判断事件是否命中订阅的 CEL 条件。

    语法错误 / 求值异常 / 引用不存在字段时记录 warning 并返回 False，
    绝不抛出异常穿透主链路。
    """
    if not cel_expr or not cel_expr.strip():
        logger.warning("Empty subscription CEL expression, treated as not matched")
        return False
    try:
        prgm = _get_cel_program(cel_expr)
    except Exception as exc:
        logger.warning(
            "Failed to compile subscription CEL %s: %s", cel_expr, exc
        )
        return False
    try:
        activation = _event_to_cel_activation(event)
        result = prgm.evaluate(activation)
        return bool(result)
    except celpy.evaluation.CELEvalError as exc:
        if "no such member" in str(exc):
            # 引用了事件上不存在的字段：视为不命中
            logger.debug(
                "Subscription CEL references missing field: %s (%s)", cel_expr, exc
            )
            return False
        logger.warning(
            "Failed to evaluate subscription CEL %s: %s", cel_expr, exc
        )
        return False
    except Exception as exc:
        logger.warning(
            "Failed to evaluate subscription CEL %s: %s", cel_expr, exc
        )
        return False


# ---------------------------------------------------------------------------
# 静默时段（免打扰）
# ---------------------------------------------------------------------------


def parse_hhmm(hhmm: Optional[str]) -> Optional[int]:
    """解析 "HH:MM" 为当日分钟数；非法或为空返回 None。"""
    if not hhmm or not isinstance(hhmm, str):
        return None
    match = _HHMM_RE.match(hhmm.strip())
    if not match:
        return None
    return int(match.group(1)) * 60 + int(match.group(2))


def is_within_quiet_hours(
    start_hhmm: Optional[str],
    end_hhmm: Optional[str],
    now: Optional[datetime.datetime] = None,
    tz_name: str = "Asia/Shanghai",
) -> bool:
    """判断 now 是否处于 [start, end) 静默时段（按 tz_name 本地时间）。

    - 同日时段（如 09:00~18:00）：start <= 当前 < end
    - 跨午夜时段（如 23:00~08:00）：当前 >= start 或 当前 < end
    - 任一为空 / 格式非法 / start == end（零长时段）：返回 False（不静默）
    - now 为 None 时取 tz_name 时区当前时间；naive datetime 视为 tz_name 本地时间
    """
    start_minutes = parse_hhmm(start_hhmm)
    end_minutes = parse_hhmm(end_hhmm)
    if start_minutes is None or end_minutes is None:
        return False
    if start_minutes == end_minutes:
        # 零长时段视为未配置
        return False

    try:
        tz = pytz.timezone(tz_name)
    except Exception:
        logger.warning("Invalid timezone %s, falling back to Asia/Shanghai", tz_name)
        tz = pytz.timezone("Asia/Shanghai")

    if now is None:
        now_local = datetime.datetime.now(tz)
    elif now.tzinfo is None:
        now_local = tz.localize(now)
    else:
        now_local = now.astimezone(tz)

    current = now_local.hour * 60 + now_local.minute
    if start_minutes < end_minutes:
        return start_minutes <= current < end_minutes
    # 跨午夜
    return current >= start_minutes or current < end_minutes


# ---------------------------------------------------------------------------
# 分发器
# ---------------------------------------------------------------------------


def _split_at_list(raw: Optional[str]) -> list:
    """逗号/分号/空白（含中文逗号）分隔的目标列表。"""
    if not raw:
        return []
    return [item for item in re.split(r"[,，;；\s]+", raw.strip()) if item]


def _build_notification_content(
    subscription: AlertSubscription, events: list[AlertDto]
) -> tuple[str, str]:
    """构造通知标题与正文；正文逐条标注 firing/resolved。"""
    shown = events[:MAX_EVENTS_PER_NOTIFICATION]
    lines = []
    for event in shown:
        line = f"[{_status_value(event)}] {event.name}"
        meta = []
        severity = _severity_value(event)
        if severity:
            meta.append(f"severity={severity}")
        if event.service:
            meta.append(f"service={event.service}")
        if event.environment:
            meta.append(f"env={event.environment}")
        if meta:
            line = f"{line} ({', '.join(meta)})"
        description = (event.description or event.message or "").strip()
        if description:
            if len(description) > 160:
                description = description[:160] + "..."
            line = f"{line}: {description}"
        lines.append(line)
    if len(events) > MAX_EVENTS_PER_NOTIFICATION:
        lines.append(f"... 其余 {len(events) - MAX_EVENTS_PER_NOTIFICATION} 条省略")

    if len(events) == 1:
        title = f"[{_status_value(events[0])}] {events[0].name}"
    else:
        title = f"[{len(events)}条告警] {subscription.name}"
    return title, "\n".join(lines)


def _resolve_severity_color(events: list[AlertDto]) -> str:
    """按最高严重度映射飞书卡片头部分色。"""
    best_order, best_name = 0, None
    for event in events:
        severity = _severity_value(event)
        if not severity:
            continue
        try:
            severity_enum = AlertSeverity(severity.lower())
        except ValueError:
            continue
        if severity_enum.order > best_order:
            best_order, best_name = severity_enum.order, severity_enum.value
    return _SEVERITY_COLOR_MAP.get(best_name, "blue")


def _serialize_events(events: list[AlertDto]) -> list[dict]:
    return json.loads(json.dumps([event.dict() for event in events], default=str))


def _build_notify_kwargs(
    subscription: AlertSubscription, events: list[AlertDto]
) -> dict:
    """按渠道适配 notify 参数（口径见各 provider._notify）。"""
    title, message = _build_notification_content(subscription, events)
    at_mobiles = _split_at_list(subscription.at_mobiles)
    at_emails = _split_at_list(subscription.at_emails)

    if subscription.channel == "webhook":
        return {
            "body": {
                "title": title,
                "message": message,
                "subscription": subscription.name,
                "user_email": subscription.user_email,
                "events": _serialize_events(events),
            }
        }

    kwargs = {"title": title, "message": message}
    if subscription.channel == "feishu":
        # 飞书按邮箱 @（卡片 lark_md），无需手机号
        kwargs["color"] = _resolve_severity_color(events)
        if at_emails:
            kwargs["at_emails"] = at_emails
    else:
        # dingtalk / wecom 按手机号 @；wecom @ 时 provider 会降级纯文本
        if at_mobiles:
            kwargs["at_mobiles"] = at_mobiles
    return kwargs


def _find_provider_row(
    tenant_id: str, subscription: AlertSubscription, session: Session
) -> Optional[Provider]:
    """按 channel(type) + provider_name（实例名 name 或实例 ID）查找租户已安装 Provider。

    provider_name 非空时按 (Provider.name == provider_name) | (Provider.id ==
    provider_name) 精确匹配（限定 tenant_id 与 type == channel）；
    provider_name 为空或未命中时回退到该 channel 类型首个已安装实例。
    """
    provider_name = (subscription.provider_name or "").strip()
    if provider_name:
        matched = session.exec(
            select(Provider)
            .where(
                Provider.tenant_id == tenant_id,
                Provider.type == subscription.channel,
                (Provider.name == provider_name) | (Provider.id == provider_name),
            )
            .order_by(Provider.installation_time, Provider.name)
        ).first()
        if matched is not None:
            return matched
        logger.warning(
            "Provider %s of type %s not found for subscription %s, "
            "falling back to the first installed instance",
            provider_name,
            subscription.channel,
            subscription.id,
        )
    rows = session.exec(
        select(Provider)
        .where(Provider.tenant_id == tenant_id, Provider.type == subscription.channel)
        .order_by(Provider.installation_time, Provider.name)
    ).all()
    return rows[0] if rows else None


def _notify_subscription(
    tenant_id: str,
    subscription: AlertSubscription,
    matched_events: list[AlertDto],
    session: Session,
) -> bool:
    """实例化渠道 Provider 并发送通知；任何异常由上层统一计数。"""
    from keep.contextmanager.contextmanager import ContextManager
    from keep.providers.providers_factory import ProvidersFactory

    provider_row = _find_provider_row(tenant_id, subscription, session)
    if provider_row is None:
        logger.warning(
            "No installed provider of type %s for subscription %s (tenant %s)",
            subscription.channel,
            subscription.id,
            tenant_id,
        )
        return False

    context_manager = ContextManager(tenant_id=tenant_id)
    provider_config = ProvidersFactory.get_provider_config(
        tenant_id=tenant_id,
        provider_id=provider_row.id,
        provider_type=provider_row.type,
        context_manager=context_manager,
    )
    provider = ProvidersFactory.get_provider(
        context_manager=context_manager,
        provider_id=provider_row.id,
        provider_type=provider_row.type,
        provider_config=provider_config,
    )
    notify_kwargs = _build_notify_kwargs(subscription, matched_events)
    logger.info(
        "Notifying subscription %s via %s provider %s",
        subscription.id,
        subscription.channel,
        provider_row.id,
        extra={
            "tenant_id": tenant_id,
            "subscription_id": subscription.id,
            "provider_id": provider_row.id,
            "matched_events": len(matched_events),
        },
    )
    provider.notify(**notify_kwargs)
    return True


def _dispatch_with_session(
    tenant_id: str,
    events: list[AlertDto],
    session: Session,
    now: Optional[datetime.datetime],
    stats: dict,
) -> dict:
    subscriptions = session.exec(
        select(AlertSubscription).where(
            AlertSubscription.tenant_id == tenant_id,
            AlertSubscription.enabled == True,  # noqa: E712
        )
    ).all()
    if not subscriptions:
        # 无订阅：快速返回，避免不必要开销
        logger.debug(
            "No enabled alert subscriptions for tenant %s", tenant_id
        )
        return stats

    for subscription in subscriptions:
        try:
            if is_within_quiet_hours(
                subscription.quiet_hours_start,
                subscription.quiet_hours_end,
                now=now,
            ):
                stats["skipped_quiet"] += 1
                logger.info(
                    "Subscription %s is within quiet hours, skipped",
                    subscription.id,
                )
                continue

            matched_events = [
                event
                for event in events
                if match_subscription_cel(subscription.cel, event)
            ]
            if not matched_events:
                continue
            stats["matched"] += 1

            if _notify_subscription(tenant_id, subscription, matched_events, session):
                stats["sent"] += 1
            else:
                stats["errors"] += 1
        except Exception:
            # 单条订阅失败绝不穿透主告警链路
            stats["errors"] += 1
            logger.exception(
                "Failed to dispatch subscription %s",
                getattr(subscription, "id", None),
                extra={"tenant_id": tenant_id},
            )
    return stats


def dispatch_subscriptions_for_events(
    tenant_id: str,
    events: list[AlertDto],
    session: Optional[Session] = None,
    now: Optional[datetime.datetime] = None,
) -> dict:
    """对一批事件执行个人告警订阅分发。

    Args:
        tenant_id: 租户 ID
        events: 已富化的事件（AlertDto 列表）
        session: 可选 DB 会话；为 None 时内部自建
        now: 静默时段判断基准时间；None 取东八区当前时间

    Returns:
        {"matched": 命中订阅数, "sent": 成功发送数,
         "skipped_quiet": 静默跳过数, "errors": 失败数}

    全过程防穿透：任何异常都不会抛给调用方（主告警链路）。
    """
    stats = {"matched": 0, "sent": 0, "skipped_quiet": 0, "errors": 0}
    try:
        valid_events = [
            event for event in (events or []) if isinstance(event, AlertDto)
        ]
        if not valid_events:
            return stats

        if session is not None:
            return _dispatch_with_session(tenant_id, valid_events, session, now, stats)

        from keep.api.core.db import engine as db_engine

        with Session(db_engine) as own_session:
            return _dispatch_with_session(
                tenant_id, valid_events, own_session, now, stats
            )
    except Exception:
        # 最终兜底：订阅引擎绝不打断主告警链路
        stats["errors"] += 1
        logger.exception(
            "Failed to dispatch alert subscriptions",
            extra={"tenant_id": tenant_id},
        )
        return stats
