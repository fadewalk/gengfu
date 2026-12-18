"""
告警降噪与 MTTA/MTTR 效能运营大盘（业务逻辑层）。

对标 Flashcat/FlashDuty 的「效能分析」能力，提供：

- 降噪指标：原始告警事件 -> 去重指纹（LastAlert）-> 收敛事件（Incident）的
  两级压缩率（dedup_compression_rate / overall_reduction_rate）。
- 事件恢复指标：已解决/未解决 Incident 数量与平均 MTTR（秒）。
- 值班响应指标（消费 AckRecord）：总通知数、已认领数、超时未认领数、
  认领率、平均 MTTA（秒），并按 schedule_name 分组排行。
- 每日趋势（最近 min(days, 30) 天）与高频噪源 Top 5 / 来源分布。

SQLite / MySQL 双兼容约定：
- 只使用 ANSI 聚合（func.count、group_by 简单列），不使用任何日期格式化函数；
  所有按日归桶均在 Python 端用 timestamp/created_at 完成，规避 SQLite DATE()
  与 MySQL DATE_FORMAT() 的方言差异。
- 时间统一使用 naive UTC（与既有模型 default_factory=datetime.utcnow 一致）。
"""

import logging
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func
from sqlmodel import Session

from keep.api.core.group_filter import apply_group_filter_with_selected
from keep.api.models.db.ack_record import AckRecord
from keep.api.models.db.alert import Alert, LastAlert
from keep.api.models.db.incident import Incident, IncidentStatus
from keep.identitymanager.authenticatedentity import AuthenticatedEntity

logger = logging.getLogger(__name__)

# 查询窗口限制
MIN_DAYS = 1
MAX_DAYS = 90
# 每日趋势最多展示天数
MAX_TREND_DAYS = 30
# 值班通知超时未认领阈值（分钟）
ACK_TIMEOUT_MINUTES = 30
# 高频噪源 Top N
TOP_NOISY_LIMIT = 5


def _apply_group_filters(
    query,
    model,
    authenticated_entity: Optional[AuthenticatedEntity],
    selected_group_id: Optional[str],
):
    """
    安全地套用组级数据隔离：

    - 模型没有 group_id 字段（如 AckRecord） -> 原样返回；
    - 没有任何组上下文（authenticated_entity 与 selected_group_id 均为空）
      -> 原样返回（租户级全量视图）；
    - 否则交给 apply_group_filter_with_selected（X-Keep-Group-Id 优先）。
    """
    if not hasattr(model, "group_id"):
        return query
    if authenticated_entity is None and not selected_group_id:
        return query
    return apply_group_filter_with_selected(
        query, model, authenticated_entity, selected_group_id
    )


def _safe_avg(values: list[float]) -> float:
    """求平均值，空列表与负值防护，保留 1 位小数。"""
    values = [v for v in values if v is not None and v >= 0]
    if not values:
        return 0.0
    return round(sum(values) / len(values), 1)


def compute_noise_reduction_metrics(
    raw_alerts: int, unique_alerts: int, incidents_count: int
) -> dict:
    """
    计算告警降噪指标（纯函数，无 DB 依赖）。

    Args:
        raw_alerts: 原始告警事件总数（Alert 行数）。
        unique_alerts: 去重后指纹告警数（LastAlert 行数）。
        incidents_count: 收敛后的事件（Incident）数。

    Returns:
        dict，包含：
        - dedup_saved: 去重省掉的事件数 = max(0, raw - unique)
        - noise_reduction_rate: 噪声降低率（incidents_count 为 0 时退化为去重口径）
        - dedup_compression_rate: 去重压缩率 = (raw - unique) / raw * 100
        - overall_reduction_rate: 综合事件收敛降噪率（incidents 相对 raw 的降幅）
    """
    raw_alerts = int(raw_alerts or 0)
    unique_alerts = int(unique_alerts or 0)
    incidents_count = int(incidents_count or 0)

    dedup_saved = max(0, raw_alerts - unique_alerts)

    if raw_alerts > 0:
        # incidents_count == 0（尚未做事件收敛）时退化为去重口径
        effective_count = unique_alerts if incidents_count == 0 else incidents_count
        noise_reduction_rate = round(
            max(0.0, (1 - effective_count / raw_alerts) * 100), 1
        )
        dedup_compression_rate = round(
            max(0.0, (dedup_saved / raw_alerts) * 100), 1
        )
        if incidents_count <= raw_alerts:
            overall_reduction_rate = round(
                max(0.0, (1 - incidents_count / raw_alerts) * 100), 1
            )
        else:
            # 收敛配置异常（事件数多于原始告警）时不给负率
            overall_reduction_rate = 0.0
    else:
        noise_reduction_rate = 0.0
        dedup_compression_rate = 0.0
        overall_reduction_rate = 0.0

    return {
        "raw_alerts": raw_alerts,
        "unique_alerts": unique_alerts,
        "incidents_count": incidents_count,
        "dedup_saved": dedup_saved,
        "noise_reduction_rate": noise_reduction_rate,
        "dedup_compression_rate": dedup_compression_rate,
        "overall_reduction_rate": overall_reduction_rate,
        "overall_reduction_rate_note": "综合事件收敛降噪率",
    }


def get_operations_analytics(
    session: Session,
    tenant_id: str,
    days: int = 7,
    authenticated_entity: Optional[AuthenticatedEntity] = None,
    selected_group_id: Optional[str] = None,
) -> dict:
    """
    生成效能运营大盘全量数据。

    Args:
        session: SQLModel/SQLAlchemy 会话。
        tenant_id: 租户 ID。
        days: 统计窗口天数，限制在 1..90。
        authenticated_entity: 认证实体（用于组级数据隔离，可为 None）。
        selected_group_id: X-Keep-Group-Id 选中的组（优先于 authenticated_entity）。
    """
    days = int(days) if days is not None else 7
    days = max(MIN_DAYS, min(MAX_DAYS, days))
    now = datetime.utcnow()
    since = now - timedelta(days=days)

    # ------------------------------------------------------------------
    # 1) 降噪指标：Alert 原始事件 / LastAlert 指纹 / Incident 收敛事件
    # ------------------------------------------------------------------
    raw_alerts_count = (
        _apply_group_filters(
            session.query(func.count())
            .select_from(Alert)
            .filter(Alert.tenant_id == tenant_id, Alert.timestamp >= since),
            Alert,
            authenticated_entity,
            selected_group_id,
        ).scalar()
        or 0
    )

    unique_alerts_count = (
        _apply_group_filters(
            session.query(func.count())
            .select_from(LastAlert)
            .filter(LastAlert.tenant_id == tenant_id, LastAlert.timestamp >= since),
            LastAlert,
            authenticated_entity,
            selected_group_id,
        ).scalar()
        or 0
    )

    # Alert 行明细（时间戳 + 来源 + 事件体），供每日趋势与噪源分析共用，
    # 避免 SQL 日期方言问题：按日归桶全部在 Python 端完成。
    alert_rows = (
        _apply_group_filters(
            session.query(Alert.timestamp, Alert.provider_type, Alert.event).filter(
                Alert.tenant_id == tenant_id, Alert.timestamp >= since
            ),
            Alert,
            authenticated_entity,
            selected_group_id,
        ).all()
    )

    # ------------------------------------------------------------------
    # 2) 事件指标：总数 / 已解决 / 未解决 / 平均 MTTR
    # ------------------------------------------------------------------
    incident_rows = (
        _apply_group_filters(
            session.query(
                Incident.creation_time,
                Incident.status,
                Incident.start_time,
                Incident.end_time,
            ).filter(Incident.tenant_id == tenant_id, Incident.creation_time >= since),
            Incident,
            authenticated_entity,
            selected_group_id,
        ).all()
    )

    incidents_count = len(incident_rows)
    # 口径：closed = resolved/merged/deleted；active = firing/acknowledged
    active_statuses = set(IncidentStatus.get_active(return_values=True))

    resolved_incidents = [
        row for row in incident_rows if row.status == IncidentStatus.RESOLVED.value
    ]
    unresolved_incidents = [
        row for row in incident_rows if row.status in active_statuses
    ]

    mttr_values = []
    for row in resolved_incidents:
        end_time = row.end_time
        start_time = row.start_time or row.creation_time
        if end_time and start_time and end_time >= start_time:
            mttr_values.append((end_time - start_time).total_seconds())
    avg_mttr_seconds = _safe_avg(mttr_values)

    # ------------------------------------------------------------------
    # 3) 值班响应指标（AckRecord）：认领率 / MTTA / 超时未认领 / 按班次排行
    # ------------------------------------------------------------------
    ack_rows = (
        session.query(
            AckRecord.created_at, AckRecord.acked_at, AckRecord.schedule_name
        )
        .filter(AckRecord.tenant_id == tenant_id, AckRecord.created_at >= since)
        .all()
    )

    timeout_threshold = timedelta(minutes=ACK_TIMEOUT_MINUTES)
    acked_rows = [row for row in ack_rows if row.acked_at is not None]
    timed_out_rows = [
        row
        for row in ack_rows
        if row.acked_at is None and (now - row.created_at) > timeout_threshold
    ]

    def _mtta_seconds(row) -> float:
        if row.acked_at and row.acked_at >= row.created_at:
            return (row.acked_at - row.created_at).total_seconds()
        return -1.0  # 由 _safe_avg 过滤

    global_mtta = _safe_avg([_mtta_seconds(row) for row in acked_rows])
    ack_rate = (
        round(len(acked_rows) / len(ack_rows) * 100, 1) if ack_rows else 0.0
    )

    schedules_stats: dict[str, dict] = defaultdict(
        lambda: {
            "schedule_name": "",
            "total_notifications": 0,
            "acked": 0,
            "timed_out_unacked": 0,
            "ack_rate": 0.0,
            "avg_mtta_seconds": 0.0,
        }
    )
    for row in ack_rows:
        stats = schedules_stats[row.schedule_name]
        stats["schedule_name"] = row.schedule_name
        stats["total_notifications"] += 1
        if row.acked_at is not None:
            stats["acked"] += 1
        elif (now - row.created_at) > timeout_threshold:
            stats["timed_out_unacked"] += 1
    for schedule_name, stats in schedules_stats.items():
        schedule_acked = [
            row for row in ack_rows if row.schedule_name == schedule_name and row.acked_at
        ]
        stats["avg_mtta_seconds"] = _safe_avg(
            [_mtta_seconds(row) for row in schedule_acked]
        )
        stats["ack_rate"] = (
            round(stats["acked"] / stats["total_notifications"] * 100, 1)
            if stats["total_notifications"]
            else 0.0
        )

    # 排行：认领率高者优先，其次 MTTA 短者优先
    by_schedule = sorted(
        schedules_stats.values(),
        key=lambda s: (-s["ack_rate"], s["avg_mtta_seconds"], s["schedule_name"]),
    )

    # ------------------------------------------------------------------
    # 4) 每日趋势（最近 min(days, 30) 天，Python 端按日归桶）
    # ------------------------------------------------------------------
    trend_days = min(days, MAX_TREND_DAYS)
    daily_trend = []
    day_buckets: dict[str, dict] = {}
    for offset in range(trend_days - 1, -1, -1):
        day_key = (now - timedelta(days=offset)).strftime("%Y-%m-%d")
        bucket = {
            "date": day_key,
            "alerts_count": 0,
            "incidents_count": 0,
            "acked_count": 0,
            "mtta_seconds": 0.0,
        }
        day_buckets[day_key] = bucket
        daily_trend.append(bucket)

    for timestamp, _provider_type, _event in alert_rows:
        day_key = timestamp.strftime("%Y-%m-%d")
        if day_key in day_buckets:
            day_buckets[day_key]["alerts_count"] += 1

    for row in incident_rows:
        day_key = row.creation_time.strftime("%Y-%m-%d")
        if day_key in day_buckets:
            day_buckets[day_key]["incidents_count"] += 1

    day_mttas: dict[str, list[float]] = defaultdict(list)
    for row in acked_rows:
        day_key = row.created_at.strftime("%Y-%m-%d")
        if day_key in day_buckets:
            day_buckets[day_key]["acked_count"] += 1
            day_mttas[day_key].append(_mtta_seconds(row))
    for day_key, mtta_list in day_mttas.items():
        day_buckets[day_key]["mtta_seconds"] = _safe_avg(mtta_list)

    # ------------------------------------------------------------------
    # 5) 高频噪源 Top 5 & 来源（provider_type）分布
    # ------------------------------------------------------------------
    name_counter: dict[str, int] = defaultdict(int)
    provider_counter: dict[str, int] = defaultdict(int)
    for _timestamp, provider_type, event in alert_rows:
        provider_counter[provider_type or "unknown"] += 1
        alert_name = None
        if isinstance(event, dict):
            alert_name = event.get("name")
        # 告警名缺失时退化为来源标识，保证噪源榜可解释
        name_counter[alert_name or f"[{provider_type or 'unknown'}]"] += 1

    total_for_share = len(alert_rows)
    top_noisy_alerts = [
        {
            "name": name,
            "count": count,
            "percentage": (
                round(count / total_for_share * 100, 1) if total_for_share else 0.0
            ),
        }
        for name, count in sorted(
            name_counter.items(), key=lambda item: (-item[1], item[0])
        )[:TOP_NOISY_LIMIT]
    ]
    provider_distribution = [
        {
            "provider_type": provider_type,
            "count": count,
            "percentage": (
                round(count / total_for_share * 100, 1) if total_for_share else 0.0
            ),
        }
        for provider_type, count in sorted(
            provider_counter.items(), key=lambda item: (-item[1], item[0])
        )
    ]

    # ------------------------------------------------------------------
    # 汇总
    # ------------------------------------------------------------------
    noise_metrics = compute_noise_reduction_metrics(
        raw_alerts_count, unique_alerts_count, incidents_count
    )

    return {
        "tenant_id": tenant_id,
        "days": days,
        "since": since.isoformat(),
        "generated_at": now.isoformat(),
        "noise_reduction": noise_metrics,
        "alerts": {
            "total": raw_alerts_count,
            "unique_fingerprints": unique_alerts_count,
        },
        "incidents": {
            "total": incidents_count,
            "resolved": len(resolved_incidents),
            "unresolved": len(unresolved_incidents),
            "avg_mttr_seconds": avg_mttr_seconds,
        },
        "oncall": {
            "total_notifications": len(ack_rows),
            "acked": len(acked_rows),
            "timed_out_unacked": len(timed_out_rows),
            "ack_rate": ack_rate,
            "avg_mtta_seconds": global_mtta,
            "ack_timeout_minutes": ACK_TIMEOUT_MINUTES,
            "by_schedule": by_schedule,
        },
        "daily_trend": daily_trend,
        "top_noisy_alerts": top_noisy_alerts,
        "provider_distribution": provider_distribution,
    }
