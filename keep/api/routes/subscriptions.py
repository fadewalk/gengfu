"""
个人告警订阅管理路由。

- GET    /subscriptions                ：列出当前用户订阅（admin 可 ?all_users=true 查全租户）
- POST   /subscriptions                ：创建订阅（校验渠道 / CEL / 静默时段）
- PUT    /subscriptions/{id}           ：更新订阅（仅创建人或 admin）
- DELETE /subscriptions/{id}           ：删除订阅（仅创建人或 admin）
- POST   /subscriptions/{id}/toggle    ：一键启用/停用
- POST   /subscriptions/validate-cel   ：校验 CEL 语法

权限：普通用户也能订阅，因此用 read:alert / write:alert。
Pydantic v1：一律使用 .dict()（不是 .model_dump()）。
"""

import datetime
import logging
import re
from typing import List, Optional, Union

import pydantic
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from keep.api.bl.subscriptions import (
    SUBSCRIPTION_CHANNELS,
    parse_hhmm,
    validate_subscription_cel,
)
from keep.api.core.db import get_session
from keep.api.models.db.subscription import AlertSubscription
from keep.identitymanager.authenticatedentity import AuthenticatedEntity
from keep.identitymanager.identitymanagerfactory import IdentityManagerFactory
from keep.identitymanager.rbac import Roles

router = APIRouter()
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# DTO（Pydantic v1）
# ---------------------------------------------------------------------------

# at_mobiles / at_emails 的分隔符（与 bl.subscriptions._split_at_list 口径一致）
_AT_SEPARATOR_RE = re.compile(r"[,，;；\s]+")


def _normalize_provider_name(value):
    """None → ""；字符串去首尾空白；其余类型原样交给字段校验。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return value


def _normalize_at_targets(value):
    """把 None / list[str] / str 统一规范为逗号分隔字符串。

    - None → ""
    - list/tuple/set → 逐项转字符串并 strip，空项丢弃，join 为逗号分隔字符串
    - str → 按分隔符拆分再重组，去掉全部空白（"138.., 139.." → "138..,139.."）
    其余类型原样返回，交由字段类型校验兜底（仍返回 422）。
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return ",".join(
            part for part in _AT_SEPARATOR_RE.split(value.strip()) if part
        )
    if isinstance(value, (list, tuple, set)):
        parts = []
        for item in value:
            if item is None:
                continue
            text = str(item).strip()
            if text:
                parts.append(text)
        return ",".join(parts)
    return value


class SubscriptionIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=256)
    cel: str = Field(..., min_length=1, max_length=2000)
    channel: str
    provider_name: Optional[str] = ""
    at_mobiles: Union[str, List[str], None] = ""
    at_emails: Union[str, List[str], None] = ""
    quiet_hours_start: Optional[str] = None
    quiet_hours_end: Optional[str] = None
    enabled: bool = True

    @pydantic.validator("provider_name", pre=True, allow_reuse=True)
    def _clean_provider_name(cls, value):
        # 前端/MCP 传 null 或带空白均不影响：None → ""，字符串去首尾空白
        return _normalize_provider_name(value)

    @pydantic.validator("at_mobiles", "at_emails", pre=True, allow_reuse=True)
    def _clean_at_targets(cls, value):
        # list → 逗号分隔字符串；None → ""；字符串去空白规范化
        return _normalize_at_targets(value)


class SubscriptionUpdate(BaseModel):
    name: Optional[str] = None
    cel: Optional[str] = None
    channel: Optional[str] = None
    provider_name: Optional[str] = ""
    at_mobiles: Union[str, List[str], None] = ""
    at_emails: Union[str, List[str], None] = ""
    quiet_hours_start: Optional[str] = None
    quiet_hours_end: Optional[str] = None
    enabled: Optional[bool] = None

    @pydantic.validator("provider_name", pre=True, allow_reuse=True)
    def _clean_provider_name(cls, value):
        # None → ""（显式传 null 表示清空实例名），字符串去首尾空白
        return _normalize_provider_name(value)

    @pydantic.validator("at_mobiles", "at_emails", pre=True, allow_reuse=True)
    def _clean_at_targets(cls, value):
        # list → 逗号分隔字符串（[] → ""）；None → ""；字符串去空白规范化
        return _normalize_at_targets(value)


class SubscriptionTestCelIn(BaseModel):
    cel: str = Field(..., min_length=1)


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _is_admin(authenticated_entity: AuthenticatedEntity) -> bool:
    return (getattr(authenticated_entity, "role", None) or "").lower() == (
        Roles.ADMIN.value
    )


def _ensure_admin(authenticated_entity: AuthenticatedEntity) -> None:
    if not _is_admin(authenticated_entity):
        raise HTTPException(
            status_code=403, detail="仅 admin 角色可查看全租户订阅"
        )


def _ensure_can_modify(
    subscription: AlertSubscription, authenticated_entity: AuthenticatedEntity
) -> None:
    if subscription.user_email != authenticated_entity.email and not _is_admin(
        authenticated_entity
    ):
        raise HTTPException(status_code=403, detail="仅订阅创建人或 admin 可操作该订阅")


def _get_subscription_or_404(
    subscription_id: int, tenant_id: str, session: Session
) -> AlertSubscription:
    subscription = session.exec(
        select(AlertSubscription).where(
            AlertSubscription.id == subscription_id,
            AlertSubscription.tenant_id == tenant_id,
        )
    ).first()
    if not subscription:
        raise HTTPException(status_code=404, detail="订阅不存在")
    return subscription


def _validate_channel(channel: Optional[str]) -> None:
    if channel not in SUBSCRIPTION_CHANNELS:
        raise HTTPException(
            status_code=400,
            detail=f"channel 必须是 {list(SUBSCRIPTION_CHANNELS)} 之一",
        )


def _validate_cel(cel: Optional[str]) -> None:
    valid, error = validate_subscription_cel(cel or "")
    if not valid:
        raise HTTPException(status_code=400, detail=f"无效的 CEL 表达式: {error}")


def _validate_quiet_hours(
    quiet_hours_start: Optional[str], quiet_hours_end: Optional[str]
) -> None:
    if (quiet_hours_start is None) != (quiet_hours_end is None):
        raise HTTPException(
            status_code=400, detail="静默时段必须同时提供 quiet_hours_start 与 quiet_hours_end"
        )
    if quiet_hours_start is None:
        return
    if (
        parse_hhmm(quiet_hours_start) is None
        or parse_hhmm(quiet_hours_end) is None
    ):
        raise HTTPException(
            status_code=400, detail="静默时段格式必须为 HH:MM（如 23:00 / 08:00）"
        )


def _subscription_to_dict(subscription: AlertSubscription) -> dict:
    return {
        "id": subscription.id,
        "tenant_id": subscription.tenant_id,
        "user_email": subscription.user_email,
        "name": subscription.name,
        "cel": subscription.cel,
        "channel": subscription.channel,
        "provider_name": subscription.provider_name,
        "at_mobiles": subscription.at_mobiles,
        "at_emails": subscription.at_emails,
        "quiet_hours_start": subscription.quiet_hours_start,
        "quiet_hours_end": subscription.quiet_hours_end,
        "enabled": subscription.enabled,
        "created_at": subscription.created_at,
        "updated_at": subscription.updated_at,
    }


# ---------------------------------------------------------------------------
# 端点
# ---------------------------------------------------------------------------


@router.get("")
def list_subscriptions(
    all_users: bool = False,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["read:alert"])
    ),
    session: Session = Depends(get_session),
):
    """列出订阅：默认当前用户自己的；admin 可 ?all_users=true 查全租户。"""
    tenant_id = authenticated_entity.tenant_id
    if all_users:
        _ensure_admin(authenticated_entity)
    statement = select(AlertSubscription).where(
        AlertSubscription.tenant_id == tenant_id
    )
    if not all_users:
        statement = statement.where(
            AlertSubscription.user_email == authenticated_entity.email
        )
    subscriptions = session.exec(statement.order_by(AlertSubscription.id)).all()
    return [_subscription_to_dict(subscription) for subscription in subscriptions]


@router.post("/validate-cel")
def validate_cel(
    payload: SubscriptionTestCelIn,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["read:alert"])
    ),
):
    """校验 CEL 语法，返回是否合法及错误信息。"""
    valid, error = validate_subscription_cel(payload.cel)
    return {"valid": valid, "error": error}


@router.post("")
def create_subscription(
    payload: SubscriptionIn,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["write:alert"])
    ),
    session: Session = Depends(get_session),
):
    """创建个人告警订阅。"""
    tenant_id = authenticated_entity.tenant_id
    _validate_channel(payload.channel)
    _validate_cel(payload.cel)
    quiet_start = payload.quiet_hours_start or None
    quiet_end = payload.quiet_hours_end or None
    _validate_quiet_hours(quiet_start, quiet_end)

    now = datetime.datetime.utcnow()
    subscription_kwargs = payload.dict()
    subscription_kwargs.update(
        quiet_hours_start=quiet_start,
        quiet_hours_end=quiet_end,
        tenant_id=tenant_id,
        user_email=authenticated_entity.email,
        created_at=now,
        updated_at=now,
    )
    subscription = AlertSubscription(**subscription_kwargs)
    session.add(subscription)
    session.commit()
    session.refresh(subscription)
    logger.info(
        "Created alert subscription",
        extra={
            "tenant_id": tenant_id,
            "subscription_id": subscription.id,
            "user_email": subscription.user_email,
            "channel": subscription.channel,
        },
    )
    return _subscription_to_dict(subscription)


@router.put("/{subscription_id}")
def update_subscription(
    subscription_id: int,
    payload: SubscriptionUpdate,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["write:alert"])
    ),
    session: Session = Depends(get_session),
):
    """更新订阅（仅创建人或 admin）。"""
    tenant_id = authenticated_entity.tenant_id
    subscription = _get_subscription_or_404(subscription_id, tenant_id, session)
    _ensure_can_modify(subscription, authenticated_entity)

    update_data = payload.dict(exclude_unset=True)
    if not update_data:
        raise HTTPException(status_code=400, detail="没有需要更新的字段")

    if "channel" in update_data:
        _validate_channel(update_data["channel"])
    if "cel" in update_data:
        _validate_cel(update_data["cel"])
    if "name" in update_data and not (update_data["name"] or "").strip():
        raise HTTPException(status_code=400, detail="订阅名称不能为空")
    if "quiet_hours_start" in update_data:
        update_data["quiet_hours_start"] = update_data["quiet_hours_start"] or None
    if "quiet_hours_end" in update_data:
        update_data["quiet_hours_end"] = update_data["quiet_hours_end"] or None
    effective_start = update_data.get(
        "quiet_hours_start", subscription.quiet_hours_start
    )
    effective_end = update_data.get("quiet_hours_end", subscription.quiet_hours_end)
    _validate_quiet_hours(effective_start, effective_end)

    for field, value in update_data.items():
        setattr(subscription, field, value)
    subscription.updated_at = datetime.datetime.utcnow()
    session.add(subscription)
    session.commit()
    session.refresh(subscription)
    return _subscription_to_dict(subscription)


@router.delete("/{subscription_id}")
def delete_subscription(
    subscription_id: int,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["write:alert"])
    ),
    session: Session = Depends(get_session),
):
    """删除订阅（仅创建人或 admin）。"""
    tenant_id = authenticated_entity.tenant_id
    subscription = _get_subscription_or_404(subscription_id, tenant_id, session)
    _ensure_can_modify(subscription, authenticated_entity)
    session.delete(subscription)
    session.commit()
    logger.info(
        "Deleted alert subscription",
        extra={"tenant_id": tenant_id, "subscription_id": subscription_id},
    )
    return {"deleted": True, "id": subscription_id}


@router.post("/{subscription_id}/toggle")
def toggle_subscription(
    subscription_id: int,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["write:alert"])
    ),
    session: Session = Depends(get_session),
):
    """一键启用/停用订阅（仅创建人或 admin）。"""
    tenant_id = authenticated_entity.tenant_id
    subscription = _get_subscription_or_404(subscription_id, tenant_id, session)
    _ensure_can_modify(subscription, authenticated_entity)
    subscription.enabled = not subscription.enabled
    subscription.updated_at = datetime.datetime.utcnow()
    session.add(subscription)
    session.commit()
    session.refresh(subscription)
    return _subscription_to_dict(subscription)
