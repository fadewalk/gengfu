"""
值班排班管理 API（设置页「值班管理」）。

P1 轻量排班：值班组 CRUD + 有序成员列表，轮换规则见 docs/zh/oncall-roadmap.md。
P2 扩展：调班（Override）CRUD + 自定义升级策略（EscalationPolicy）CRUD。
"""

import datetime
import json
from typing import Optional

import pydantic
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from keep.api.bl.schedules import (
    apply_schedule_override,
    compute_current_member,
    resolve_member_with_override_for_time,
)
from keep.api.core.db import get_session
from keep.api.models.db.schedule import Schedule, ScheduleMember
from keep.api.models.db.schedule_override import EscalationPolicy, ScheduleOverride
from keep.identitymanager.authenticatedentity import AuthenticatedEntity
from keep.identitymanager.identitymanagerfactory import IdentityManagerFactory

router = APIRouter()

_OVERRIDE_TYPES = ("swap", "holiday")
_POLICY_TARGET_TYPES = ("rotation_next", "member", "all")


class MemberIn(pydantic.BaseModel):
    name: str
    phone: Optional[str] = None
    email: Optional[str] = None
    position: int = 0


class ScheduleIn(pydantic.BaseModel):
    name: str
    timezone: str = "Asia/Shanghai"
    rotation_type: str = "daily"
    rotation_starts_at: datetime.datetime
    members: list[MemberIn] = []


class OverrideIn(pydantic.BaseModel):
    start_at: datetime.datetime
    end_at: datetime.datetime
    substitute_name: str
    substitute_phone: Optional[str] = None
    substitute_email: Optional[str] = None
    override_type: str = "swap"
    reason: Optional[str] = None
    created_by: Optional[str] = None


class EscalationLevelIn(pydantic.BaseModel):
    level: int
    delay_minutes: int
    target_type: str = "rotation_next"
    target_name: str = ""
    target_phone: str = ""
    target_email: str = ""


class EscalationPolicyIn(pydantic.BaseModel):
    name: str = "默认升级策略"
    enabled: bool = True
    repeat_limit: int = 3
    levels: list[EscalationLevelIn] = []


def _override_summary(ov: ScheduleOverride | None) -> dict | None:
    if ov is None:
        return None
    return {
        "id": ov.id,
        "schedule_id": ov.schedule_id,
        "start_at": ov.start_at.isoformat() if ov.start_at else None,
        "end_at": ov.end_at.isoformat() if ov.end_at else None,
        "substitute_name": ov.substitute_name,
        "substitute_phone": ov.substitute_phone,
        "substitute_email": ov.substitute_email,
        "override_type": ov.override_type,
        "reason": ov.reason,
        "created_by": ov.created_by,
    }


def _policy_summary(policy: EscalationPolicy | None, schedule_id: int) -> dict:
    if policy is None:
        return {
            "schedule_id": schedule_id,
            "name": "默认升级策略",
            "enabled": True,
            "repeat_limit": 3,
            "levels": [],
            "exists": False,
        }
    try:
        levels = json.loads(policy.levels_json) if policy.levels_json else []
    except (ValueError, TypeError):
        levels = []
    return {
        "schedule_id": schedule_id,
        "name": policy.name,
        "enabled": policy.enabled,
        "repeat_limit": policy.repeat_limit,
        "levels": levels if isinstance(levels, list) else [],
        "exists": True,
    }


@router.get("", description="List all on-call schedules for the tenant")
def list_schedules(
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["read:settings"])
    ),
    session: Session = Depends(get_session),
):
    tenant_id = authenticated_entity.tenant_id
    schedules = (
        session.query(Schedule)
        .filter(Schedule.tenant_id == tenant_id)
        .order_by(Schedule.name)
        .all()
    )
    now = datetime.datetime.utcnow()
    result = []
    for s in schedules:
        current = compute_current_member(s, list(s.members), now=now)
        # 当前生效的调班 + 升级策略概要（查询异常时静默降级为空，不阻断列表）
        active_override = None
        try:
            overrides = (
                session.query(ScheduleOverride)
                .filter(ScheduleOverride.schedule_id == s.id)
                .all()
            )
            current, active_override = apply_schedule_override(current, list(overrides), now=now)
        except Exception:
            active_override = None
        policy = None
        try:
            policy = (
                session.query(EscalationPolicy)
                .filter(EscalationPolicy.schedule_id == s.id)
                .first()
            )
        except Exception:
            policy = None
        result.append(
            {
                "id": s.id,
                "name": s.name,
                "timezone": s.timezone,
                "rotation_type": s.rotation_type,
                "rotation_starts_at": s.rotation_starts_at.isoformat(),
                "current_oncall": current.name if current else "",
                "active_override": _override_summary(active_override),
                "escalation_policy": _policy_summary(policy, s.id),
                "members": sorted(
                    (
                        {
                            "id": m.id,
                            "name": m.name,
                            "phone": m.phone,
                            "email": m.email,
                            "position": m.position,
                        }
                        for m in s.members
                    ),
                    key=lambda m: m["position"],
                ),
            }
        )
    return {"schedules": result}


@router.post("", description="Create an on-call schedule")
def create_schedule(
    body: ScheduleIn,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["write:settings"])
    ),
    session: Session = Depends(get_session),
):
    tenant_id = authenticated_entity.tenant_id
    if body.rotation_type not in ("daily", "weekly"):
        raise HTTPException(status_code=400, detail="rotation_type must be daily or weekly")
    exists = (
        session.query(Schedule)
        .filter(Schedule.tenant_id == tenant_id, Schedule.name == body.name)
        .first()
    )
    if exists:
        raise HTTPException(status_code=409, detail="Schedule with this name already exists")

    schedule = Schedule(
        tenant_id=tenant_id,
        name=body.name,
        timezone=body.timezone,
        rotation_type=body.rotation_type,
        rotation_starts_at=body.rotation_starts_at,
    )
    for i, member in enumerate(sorted(body.members, key=lambda m: m.position)):
        schedule.members.append(
            ScheduleMember(
                name=member.name,
                phone=member.phone,
                email=member.email,
                position=member.position if member.position else i,
            )
        )
    session.add(schedule)
    session.commit()
    return {"id": schedule.id, "name": schedule.name}


@router.get("/{schedule_id}/preview", description="Preview who is on-call for the next N days")
def preview_rotation(
    schedule_id: int,
    days: int = 7,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["read:settings"])
    ),
    session: Session = Depends(get_session),
):
    tenant_id = authenticated_entity.tenant_id
    schedule = (
        session.query(Schedule)
        .filter(Schedule.tenant_id == tenant_id, Schedule.id == schedule_id)
        .first()
    )
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    members = (
        session.query(ScheduleMember)
        .filter(ScheduleMember.schedule_id == schedule.id)
        .order_by(ScheduleMember.position)
        .all()
    )
    overrides = []
    try:
        overrides = (
            session.query(ScheduleOverride)
            .filter(ScheduleOverride.schedule_id == schedule.id)
            .all()
        )
    except Exception:
        overrides = []
    days = max(1, min(days, 62))
    now = datetime.datetime.utcnow()
    preview = []
    for offset in range(days):
        day = now + datetime.timedelta(days=offset)
        member, override = resolve_member_with_override_for_time(
            schedule, list(members), list(overrides), now=day
        )
        preview.append(
            {
                "date": day.date().isoformat(),
                "member": member.name if member else "",
                "is_override": override is not None,
                "override_reason": override.reason if override else None,
            }
        )
    return {
        "schedule": schedule.name,
        "rotation_type": schedule.rotation_type,
        "days": days,
        "rotation": preview,
    }


@router.delete("/{schedule_id}", description="Delete an on-call schedule")
def delete_schedule(
    schedule_id: int,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["write:settings"])
    ),
    session: Session = Depends(get_session),
):
    tenant_id = authenticated_entity.tenant_id
    schedule = (
        session.query(Schedule)
        .filter(Schedule.tenant_id == tenant_id, Schedule.id == schedule_id)
        .first()
    )
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    session.delete(schedule)
    session.commit()
    return {"deleted": schedule_id}


@router.put("/{schedule_id}", description="Update an on-call schedule (full replace)")
def update_schedule(
    schedule_id: int,
    body: ScheduleIn,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["write:settings"])
    ),
    session: Session = Depends(get_session),
):
    tenant_id = authenticated_entity.tenant_id
    schedule = (
        session.query(Schedule)
        .filter(Schedule.tenant_id == tenant_id, Schedule.id == schedule_id)
        .first()
    )
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    if body.rotation_type not in ("daily", "weekly"):
        raise HTTPException(status_code=400, detail="rotation_type must be daily or weekly")

    schedule.timezone = body.timezone
    schedule.rotation_type = body.rotation_type
    schedule.rotation_starts_at = body.rotation_starts_at
    schedule.updated_at = datetime.datetime.utcnow()

    # 成员全量替换（表单整体保存语义）
    session.query(ScheduleMember).filter(ScheduleMember.schedule_id == schedule.id).delete()
    for i, member in enumerate(sorted(body.members, key=lambda m: m.position)):
        session.add(
            ScheduleMember(
                schedule_id=schedule.id,
                name=member.name,
                phone=member.phone,
                email=member.email,
                position=member.position if member.position else i,
            )
        )
    session.commit()
    return {"id": schedule.id, "name": schedule.name}


# ---------------------------------------------------------------------------
# 调班（Override）管理
# ---------------------------------------------------------------------------


def _get_schedule_or_404(session: Session, tenant_id: str, schedule_id: int) -> Schedule:
    schedule = (
        session.query(Schedule)
        .filter(Schedule.tenant_id == tenant_id, Schedule.id == schedule_id)
        .first()
    )
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return schedule


@router.get("/{schedule_id}/overrides", description="List overrides for a schedule")
def list_overrides(
    schedule_id: int,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["read:settings"])
    ),
    session: Session = Depends(get_session),
):
    tenant_id = authenticated_entity.tenant_id
    _get_schedule_or_404(session, tenant_id, schedule_id)
    overrides = (
        session.query(ScheduleOverride)
        .filter(
            ScheduleOverride.tenant_id == tenant_id,
            ScheduleOverride.schedule_id == schedule_id,
        )
        .order_by(ScheduleOverride.start_at)
        .all()
    )
    return {"overrides": [_override_summary(ov) for ov in overrides]}


@router.post("/{schedule_id}/overrides", description="Create a schedule override (swap/holiday)")
def create_override(
    schedule_id: int,
    body: OverrideIn,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["write:settings"])
    ),
    session: Session = Depends(get_session),
):
    tenant_id = authenticated_entity.tenant_id
    _get_schedule_or_404(session, tenant_id, schedule_id)
    if body.end_at <= body.start_at:
        raise HTTPException(status_code=400, detail="end_at must be after start_at")
    if body.override_type not in _OVERRIDE_TYPES:
        raise HTTPException(
            status_code=400, detail=f"override_type must be one of {', '.join(_OVERRIDE_TYPES)}"
        )
    override = ScheduleOverride(
        tenant_id=tenant_id,
        schedule_id=schedule_id,
        start_at=body.start_at,
        end_at=body.end_at,
        substitute_name=body.substitute_name,
        substitute_phone=body.substitute_phone,
        substitute_email=body.substitute_email,
        override_type=body.override_type,
        reason=body.reason,
        created_by=body.created_by or authenticated_entity.email,
    )
    session.add(override)
    session.commit()
    return {"id": override.id, "override": _override_summary(override)}


@router.delete("/{schedule_id}/overrides/{override_id}", description="Delete a schedule override")
def delete_override(
    schedule_id: int,
    override_id: int,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["write:settings"])
    ),
    session: Session = Depends(get_session),
):
    tenant_id = authenticated_entity.tenant_id
    _get_schedule_or_404(session, tenant_id, schedule_id)
    override = (
        session.query(ScheduleOverride)
        .filter(
            ScheduleOverride.tenant_id == tenant_id,
            ScheduleOverride.schedule_id == schedule_id,
            ScheduleOverride.id == override_id,
        )
        .first()
    )
    if override is None:
        raise HTTPException(status_code=404, detail="Override not found")
    session.delete(override)
    session.commit()
    return {"deleted": override_id}


# ---------------------------------------------------------------------------
# 自定义升级策略（EscalationPolicy）管理
# ---------------------------------------------------------------------------


@router.get("/{schedule_id}/escalation-policy", description="Get escalation policy for a schedule")
def get_escalation_policy(
    schedule_id: int,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["read:settings"])
    ),
    session: Session = Depends(get_session),
):
    tenant_id = authenticated_entity.tenant_id
    _get_schedule_or_404(session, tenant_id, schedule_id)
    policy = (
        session.query(EscalationPolicy)
        .filter(
            EscalationPolicy.tenant_id == tenant_id,
            EscalationPolicy.schedule_id == schedule_id,
        )
        .first()
    )
    return _policy_summary(policy, schedule_id)


@router.put("/{schedule_id}/escalation-policy", description="Upsert escalation policy for a schedule")
def put_escalation_policy(
    schedule_id: int,
    body: EscalationPolicyIn,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["write:settings"])
    ),
    session: Session = Depends(get_session),
):
    tenant_id = authenticated_entity.tenant_id
    _get_schedule_or_404(session, tenant_id, schedule_id)
    for level in body.levels:
        if level.target_type not in _POLICY_TARGET_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"target_type must be one of {', '.join(_POLICY_TARGET_TYPES)}",
            )
        if level.delay_minutes < 0:
            raise HTTPException(status_code=400, detail="delay_minutes must be >= 0")
        if level.target_type == "member" and not level.target_name:
            raise HTTPException(
                status_code=400, detail="target_name is required when target_type is member"
            )
    if body.repeat_limit < 1:
        raise HTTPException(status_code=400, detail="repeat_limit must be >= 1")

    levels_json = json.dumps(
        [level.dict() for level in body.levels], ensure_ascii=False
    )
    if len(levels_json) > 4096:
        raise HTTPException(status_code=400, detail="levels too large (max 4096 chars)")

    policy = (
        session.query(EscalationPolicy)
        .filter(
            EscalationPolicy.tenant_id == tenant_id,
            EscalationPolicy.schedule_id == schedule_id,
        )
        .first()
    )
    if policy is None:
        policy = EscalationPolicy(
            tenant_id=tenant_id,
            schedule_id=schedule_id,
            name=body.name,
            enabled=body.enabled,
            repeat_limit=body.repeat_limit,
            levels_json=levels_json,
        )
    else:
        policy.name = body.name
        policy.enabled = body.enabled
        policy.repeat_limit = body.repeat_limit
        policy.levels_json = levels_json
        policy.updated_at = datetime.datetime.utcnow()
    session.add(policy)
    session.commit()
    return _policy_summary(policy, schedule_id)
