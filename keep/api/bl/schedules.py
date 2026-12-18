"""
值班排班解析服务：给定值班组名，按轮换规则解析出当前值班人。

供两处消费：
- keep.functions 里的 keep.oncall_mobiles / keep.oncall_emails / keep.oncall_current
  （工作流 with/if 中的 keep.* 调用）
- keep/api/routes/schedules.py（管理 CRUD）

P2 扩展：
- apply_schedule_override：调班（Override）命中时用替班人顶替轮换结果
- compute_policy_escalation_target：自定义多级升级策略（EscalationPolicy）解析
"""

import datetime
import json
import logging

import pytz
from sqlmodel import select

from keep.api.models.db.schedule import Schedule, ScheduleMember
from keep.api.models.db.schedule_override import EscalationPolicy, ScheduleOverride

logger = logging.getLogger(__name__)

_ROTATION_INTERVALS = {
    "daily": datetime.timedelta(days=1),
    "weekly": datetime.timedelta(weeks=1),
}


def _to_utc_naive(value: datetime.datetime | None) -> datetime.datetime | None:
    """naive 视作 UTC，aware 归一化成 UTC naive（DB 统一存 UTC naive）。"""
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def _get_session():
    # 延迟导入避免循环依赖（functions 模块加载早于 db 初始化）
    from keep.api.core.db import get_session_sync

    return get_session_sync()


def get_schedules_with_members(tenant_id: str) -> list[tuple[Schedule, list[ScheduleMember]]]:
    session = _get_session()
    try:
        schedules = session.exec(
            select(Schedule).where(Schedule.tenant_id == tenant_id).order_by(Schedule.name)
        ).all()
        result = []
        for schedule in schedules:
            members = session.exec(
                select(ScheduleMember)
                .where(ScheduleMember.schedule_id == schedule.id)
                .order_by(ScheduleMember.position)
            ).all()
            result.append((schedule, list(members)))
        return result
    finally:
        session.close()


def compute_current_member(schedule: Schedule, members: list[ScheduleMember], now: datetime.datetime | None = None) -> ScheduleMember | None:
    """纯轮换算法：给定值班组与有序成员，计算当前值班人。"""
    if schedule is None or not members:
        return None
    interval = _ROTATION_INTERVALS.get(schedule.rotation_type)
    if interval is None:
        logger.warning("Unknown rotation type: %s", schedule.rotation_type)
        return None

    tz = pytz.timezone(schedule.timezone)
    now = now or datetime.datetime.utcnow()
    if now.tzinfo is None:
        now = tz.localize(now)
    else:
        now = now.astimezone(tz)
    starts_at = schedule.rotation_starts_at
    if starts_at.tzinfo is None:
        starts_at = tz.localize(starts_at)
    else:
        starts_at = starts_at.astimezone(tz)

    elapsed = (now - starts_at).total_seconds()
    if elapsed < 0:
        # 基准时间在未来：取首位
        return members[0]
    index = int(elapsed // interval.total_seconds()) % len(members)
    return members[index]


def apply_schedule_override(
    base_member: ScheduleMember | None,
    overrides: list[ScheduleOverride],
    now: datetime.datetime | None = None,
) -> tuple[ScheduleMember | None, ScheduleOverride | None]:
    """纯函数：调班命中判定，命中则用替班人顶替轮换结果。

    - 时间统一归一化成 UTC naive 后比对 start_at <= now_utc < end_at；
    - 多条命中时取 created_at 最新的一条（并列时取 id 更大者）；
    - 命中返回 (临时 ScheduleMember(position=-1), 命中的 override)，
      未命中返回 (base_member, None)。不读写 DB。
    """
    now_utc = _to_utc_naive(now) or datetime.datetime.utcnow()
    active = [
        ov
        for ov in (overrides or [])
        if (_to_utc_naive(ov.start_at) or datetime.datetime.min)
        <= now_utc
        < (_to_utc_naive(ov.end_at) or datetime.datetime.min)
    ]
    if not active:
        return base_member, None
    latest = max(
        active,
        key=lambda ov: (
            _to_utc_naive(ov.created_at) or datetime.datetime.min,
            ov.id or 0,
        ),
    )
    substitute = ScheduleMember(
        name=latest.substitute_name,
        phone=latest.substitute_phone,
        email=latest.substitute_email,
        position=-1,
    )
    return substitute, latest


def resolve_member_with_override_for_time(
    schedule: Schedule,
    members: list[ScheduleMember],
    overrides: list[ScheduleOverride],
    now: datetime.datetime | None = None,
) -> tuple[ScheduleMember | None, ScheduleOverride | None]:
    """给定时间点的值班人（轮换结果 + 调班覆盖），供 preview 等场景复用。"""
    base = compute_current_member(schedule, members, now=now)
    return apply_schedule_override(base, overrides, now=now)


def resolve_current_member(tenant_id: str, schedule_name: str, now: datetime.datetime | None = None) -> ScheduleMember | None:
    """按轮换规则解析指定值班组的当前值班人。

    无该组 / 无成员 / 轮换类型未知时返回 None（调用方降级，不抛异常——值班解析
    失败不应该阻断告警通知）。
    """
    session = None
    try:
        session = _get_session()
        schedule = session.exec(
            select(Schedule).where(Schedule.tenant_id == tenant_id, Schedule.name == schedule_name)
        ).first()
        if schedule is None:
            logger.warning("Schedule not found: %s", schedule_name)
            return None
        members = session.exec(
            select(ScheduleMember)
            .where(ScheduleMember.schedule_id == schedule.id)
            .order_by(ScheduleMember.position)
        ).all()
        base = compute_current_member(schedule, list(members), now=now)
        # 调班覆盖：schedule_override 查询异常时静默降级回轮换结果（不阻断告警通知）
        try:
            overrides = session.exec(
                select(ScheduleOverride).where(ScheduleOverride.schedule_id == schedule.id)
            ).all()
            member, _override = apply_schedule_override(base, list(overrides), now=now)
            return member
        except Exception:
            logger.exception(
                "Failed to apply schedule overrides for %s, fallback to rotation", schedule_name
            )
            return base
    except Exception:
        logger.exception("Failed to resolve on-call for schedule %s", schedule_name)
        return None
    finally:
        if session is not None:
            session.close()


def resolve_oncall_for_context(tenant_id: str, schedule_name: str) -> dict:
    """供 keep.functions 调用的统一入口，返回 dict 便于渲染。"""
    member = resolve_current_member(tenant_id, schedule_name)
    if member is None:
        return {"name": "", "phone": "", "email": ""}
    return {
        "name": member.name or "",
        "phone": member.phone or "",
        "email": member.email or "",
    }


def create_ack_record(tenant_id: str, schedule_name: str, alert_name: str) -> tuple[str, ScheduleMember | None]:
    """创建待认领记录，返回 (认领 token, 通知时的当前值班人)。"""
    from keep.api.models.db.ack_record import AckRecord

    member = resolve_current_member(tenant_id, schedule_name)
    token = __import__("uuid").uuid4().hex
    session = None
    try:
        session = _get_session()
        session.add(
            AckRecord(
                tenant_id=tenant_id,
                schedule_name=schedule_name,
                alert_name=alert_name or "",
                notified_member_name=(member.name if member else ""),
                notified_phone=(member.phone if member else "") or "",
                notified_email=(member.email if member else "") or "",
                ack_token=token,
            )
        )
        session.commit()
    finally:
        if session is not None:
            session.close()
    return token, member


def has_claim(tenant_id: str, schedule_name: str, within_minutes: int) -> bool:
    """最近 N 分钟内该值班组的通知是否已有人认领。失败返回 False。"""
    from keep.api.models.db.ack_record import AckRecord

    since = datetime.datetime.utcnow() - datetime.timedelta(minutes=int(within_minutes))
    session = None
    try:
        session = _get_session()
        records = session.exec(
            select(AckRecord).where(
                AckRecord.tenant_id == tenant_id,
                AckRecord.schedule_name == schedule_name,
                AckRecord.created_at >= since,
            )
        ).all()
        return any(r.acked_at is not None for r in records)
    except Exception:
        logger.exception("Failed to check claim status for schedule %s", schedule_name)
        return False
    finally:
        if session is not None:
            session.close()


def compute_escalation_target(
    schedule: Schedule,
    members: list[ScheduleMember],
    notified_since: datetime.datetime | None,
    timeout_minutes: int,
    now: datetime.datetime | None = None,
) -> ScheduleMember | None:
    """多级升级纯函数：通知发出后超时未认领，按成员顺位逐级升级。

    level = floor(通知发出后经过的分钟数 / timeout_minutes)；
    level 0 = 当前值班人（首位），level 1 = 第二顺位，以此类推，循环回绕。
    无通知记录或已认领时返回首位（正常通知对象）。
    """
    if schedule is None or not members:
        return None
    if notified_since is None:
        return members[0]

    tz = pytz.timezone(schedule.timezone)
    current = now or datetime.datetime.utcnow()
    if current.tzinfo is None:
        current = tz.localize(current)
    else:
        current = current.astimezone(tz)
    since = notified_since
    if since.tzinfo is None:
        since = tz.localize(since)

    elapsed_minutes = (current - since).total_seconds() / 60
    level = int(elapsed_minutes // max(1, timeout_minutes))
    return members[level % len(members)]


def compute_policy_escalation_target(
    policy_levels: list[dict],
    members: list[ScheduleMember],
    notified_since: datetime.datetime | None,
    now: datetime.datetime | None = None,
    repeat_limit: int | None = None,
) -> dict:
    """自定义升级策略纯函数：按各级 delay_minutes 逐级匹配升级目标。

    policy_levels 形如：
    [{"level": 1, "delay_minutes": 15, "target_type": "rotation_next|member|all",
      "target_name": "", "target_phone": "", "target_email": ""}, ...]

    规则：
    - 无通知记录（notified_since=None）或未到第一级 delay → 当前值班人（level 0）；
    - elapsed >= 某级 delay_minutes 则该级生效，取满足条件的最高一级；
    - target_type=rotation_next → 按轮换顺位取 members[level % len(members)]；
    - target_type=member → 取该级配置的 target_name/phone/email；
    - target_type=all → 返回 @all 标记（调用方据此 @ 所有人）；
    - repeat_limit 限制升级链最多深入到第 N 级（默认不限制）。
    返回 dict（name/phone/email + level/target_type），无可用目标时字段为空串。
    """
    empty = {"name": "", "phone": "", "email": "", "level": 0, "target_type": "current"}

    def _member_dict(member: ScheduleMember | None, level: int, target_type: str) -> dict:
        if member is None:
            return {**empty, "level": level, "target_type": target_type}
        return {
            "name": member.name or "",
            "phone": member.phone or "",
            "email": member.email or "",
            "level": level,
            "target_type": target_type,
        }

    levels = sorted(
        (
            lv
            for lv in (policy_levels or [])
            if isinstance(lv, dict) and isinstance(lv.get("delay_minutes"), (int, float))
        ),
        key=lambda lv: lv["delay_minutes"],
    )
    if not members:
        return dict(empty)
    # 无通知记录（或已认领重置）→ 正常通知对象 = 当前值班人
    if notified_since is None:
        return _member_dict(members[0], 0, "current")

    now_utc = _to_utc_naive(now) or datetime.datetime.utcnow()
    since_utc = _to_utc_naive(notified_since) or now_utc
    elapsed_minutes = (now_utc - since_utc).total_seconds() / 60

    eligible = [lv for lv in levels if elapsed_minutes >= lv["delay_minutes"]]
    if not eligible:
        # 还没到第一级升级时间 → 仍是当前值班人
        return _member_dict(members[0], 0, "current")

    index = len(eligible) - 1
    if repeat_limit is not None and repeat_limit >= 1:
        index = min(index, repeat_limit - 1)
    matched = eligible[index]
    level_number = int(matched.get("level") or (index + 1))
    target_type = str(matched.get("target_type") or "rotation_next")

    if target_type == "all":
        return {
            "name": "@all",
            "phone": "",
            "email": "",
            "level": level_number,
            "target_type": "all",
        }
    if target_type == "member":
        member = ScheduleMember(
            name=str(matched.get("target_name") or ""),
            phone=str(matched.get("target_phone") or "") or None,
            email=str(matched.get("target_email") or "") or None,
            position=-1,
        )
        if not member.name:
            return _member_dict(members[0], 0, "current")
        return _member_dict(member, level_number, "member")
    # rotation_next（默认）：按轮换顺位取第 level 位成员
    member = members[level_number % len(members)]
    return _member_dict(member, level_number, "rotation_next")


def _load_policy_levels(session, schedule_id: int) -> tuple[list[dict], int | None]:
    """加载并解析某值班组的升级策略，返回 (levels, repeat_limit)。

    无策略 / 策略停用 / levels_json 解析失败 → ([], None)（调用方回落默认升级）。
    查询异常向上抛出，由调用方决定降级方式。
    """
    policy = session.exec(
        select(EscalationPolicy).where(EscalationPolicy.schedule_id == schedule_id)
    ).first()
    if policy is None or not policy.enabled:
        return [], None
    if not isinstance(policy.levels_json, str) or not policy.levels_json.strip():
        return [], None
    try:
        levels = json.loads(policy.levels_json)
    except (ValueError, TypeError):
        logger.warning("Invalid escalation policy levels_json for schedule %s", schedule_id)
        return [], None
    if not isinstance(levels, list) or not levels:
        return [], None
    return levels, policy.repeat_limit


def resolve_escalation_target(tenant_id: str, schedule_name: str, timeout_minutes: int = 30, now: datetime.datetime | None = None) -> dict:
    """供 keep.functions 调用：按「最近一次通知超时未认领」解析应升级到的成员。

    优先消费值班组的自定义升级策略（EscalationPolicy）：
    无策略 / 策略停用 / 加载异常时平滑回落默认的按成员顺位升级。

    锚点是该值班组最近一条认领记录：未认领 → 按超时时长逐级升级；
    已认领或无记录 → 首位（当前值班人）。
    """
    from keep.api.models.db.ack_record import AckRecord

    schedule, members = None, []
    session = _get_session()
    try:
        schedule = session.exec(
            select(Schedule).where(Schedule.tenant_id == tenant_id, Schedule.name == schedule_name)
        ).first()
        if schedule is not None:
            members = list(
                session.exec(
                    select(ScheduleMember)
                    .where(ScheduleMember.schedule_id == schedule.id)
                    .order_by(ScheduleMember.position)
                ).all()
            )
        last_record = session.exec(
            select(AckRecord)
            .where(AckRecord.tenant_id == tenant_id, AckRecord.schedule_name == schedule_name)
            .order_by(AckRecord.created_at.desc())
        ).first()
    except Exception:
        logger.exception("Failed to load escalation context for schedule %s", schedule_name)
        return {"name": "", "phone": "", "email": ""}
    finally:
        session.close()

    if schedule is None:
        return {"name": "", "phone": "", "email": ""}

    notified_since = last_record.created_at if last_record else None
    claimed = last_record.acked_at is not None if last_record else False
    if claimed:
        # 已有人认领：升级链重置，回到当前值班人
        notified_since = None

    # 自定义升级策略优先；策略查询/解析异常时回落默认升级，不阻断通知
    policy_levels: list[dict] = []
    repeat_limit = None
    if notified_since is not None:
        try:
            policy_session = _get_session()
            try:
                policy_levels, repeat_limit = _load_policy_levels(policy_session, schedule.id)
            finally:
                policy_session.close()
        except Exception:
            logger.exception(
                "Failed to load escalation policy for schedule %s, fallback to default", schedule_name
            )
            policy_levels, repeat_limit = [], None

    if policy_levels:
        return compute_policy_escalation_target(
            policy_levels, members, notified_since, now=now, repeat_limit=repeat_limit
        )

    target = compute_escalation_target(schedule, members, notified_since, timeout_minutes, now=now)
    member = target or (members[0] if members else None)
    if member is None:
        return {"name": "", "phone": "", "email": ""}
    return {
        "name": member.name or "",
        "phone": member.phone or "",
        "email": member.email or "",
    }
