"""
通知向导 API：元数据、预览、创建。

把「告警源 + 严重度 + 国内 IM 渠道 + 值班组/升级」配置编译为更夫工作流。
核心编译逻辑见 keep/api/bl/notification_wizard.py（纯函数，可单测）。
"""

import datetime
import logging
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session

from keep.api.bl.notification_wizard import (
    ESCALATION_REQUIRES_SCHEDULE_WARNING,
    FEISHU_AT_MOBILES_WARNING,
    WECOM_AT_DEGRADE_WARNING,
    NotificationWizardCreateResult,
    NotificationWizardPreview,
    NotificationWizardRequest,
    build_notification_workflow,
)
from keep.api.bl.schedules import apply_schedule_override, compute_current_member
from keep.api.core.db import get_session
from keep.api.i18n import t
from keep.api.models.db.schedule import Schedule
from keep.api.models.db.schedule_override import ScheduleOverride
from keep.identitymanager.authenticatedentity import AuthenticatedEntity
from keep.identitymanager.identitymanagerfactory import IdentityManagerFactory
from keep.providers.providers_service import ProvidersService
from keep.workflowmanager.workflowstore import WorkflowStore

logger = logging.getLogger(__name__)

router = APIRouter()

# 向导支持的国内 IM 渠道（与 NotificationChannel 对应）
_WIZARD_IM_PROVIDER_TYPES = ("dingtalk", "wecom", "feishu")


@router.get(
    "/meta",
    description="Notification wizard metadata: sources, channels, installed IM providers and on-call schedules",
)
def get_notification_wizard_meta(
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["read:workflows"])
    ),
    session: Session = Depends(get_session),
):
    tenant_id = authenticated_entity.tenant_id

    # 已安装的国内 IM provider 实例（按 tenant_id）
    try:
        installed = ProvidersService.get_installed_providers(
            tenant_id, include_details=False
        )
    except Exception:
        logger.exception(
            "Failed to list installed providers for notification wizard",
            extra={"tenant_id": tenant_id},
        )
        installed = []
    im_providers = [
        {"id": p.id, "name": p.display_name or p.id, "type": p.type}
        for p in installed
        if p.type in _WIZARD_IM_PROVIDER_TYPES
    ]

    # 当前租户值班组及当前值班人
    schedules = (
        session.query(Schedule)
        .filter(Schedule.tenant_id == tenant_id)
        .order_by(Schedule.name)
        .all()
    )
    now = datetime.datetime.utcnow()
    schedule_items = []
    for schedule in schedules:
        current = compute_current_member(schedule, list(schedule.members), now=now)
        # Bug 修复：应用当前生效的调班（ScheduleOverride），确保 current_oncall
        # 与实际替班人一致（与 /schedules 列表口径相同）；
        # 查询异常时静默回退纯轮换结果，不阻断 meta。
        active_override = None
        try:
            overrides = (
                session.query(ScheduleOverride)
                .filter(ScheduleOverride.schedule_id == schedule.id)
                .all()
            )
            current, active_override = apply_schedule_override(
                current, list(overrides), now=now
            )
        except Exception:
            logger.exception(
                "Failed to apply schedule overrides for wizard meta, fallback to rotation",
                extra={"tenant_id": tenant_id, "schedule_id": schedule.id},
            )
            active_override = None
        schedule_items.append(
            {
                "id": schedule.id,
                "name": schedule.name,
                "current_oncall": current.name if current else "",
                "has_active_override": active_override is not None,
            }
        )

    return {
        "sources": [
            {
                "value": "prometheus",
                "label": t("Prometheus"),
                "cel_hint": 'source.contains("prometheus")',
            },
            {
                "value": "zabbix",
                "label": t("Zabbix"),
                "cel_hint": 'source.contains("zabbix")',
            },
            {
                "value": "nightingale",
                "label": t("夜莺 Nightingale（经 Webhook 接入，自动匹配 webhook 来源）"),
                "cel_hint": 'source.contains("webhook")',
            },
            {
                "value": "webhook",
                "label": t("Webhook 通用"),
                "cel_hint": 'source.contains("webhook")',
            },
            {"value": "all", "label": t("全部来源"), "cel_hint": ""},
        ],
        "channels": [
            {
                "value": "dingtalk",
                "label": t("钉钉"),
                "capabilities": {
                    "message_type": "markdown",
                    "at": "mobile",
                    "note": "",
                },
            },
            {
                "value": "wecom",
                "label": t("企业微信"),
                "capabilities": {
                    "message_type": "markdown",
                    "at": "mobile",
                    "note": t(WECOM_AT_DEGRADE_WARNING),
                },
            },
            {
                "value": "feishu",
                "label": t("飞书"),
                "capabilities": {
                    "message_type": "card",
                    "at": "email",
                    "note": t(FEISHU_AT_MOBILES_WARNING),
                },
            },
        ],
        "severities": ["critical", "warning", "high", "info"],
        "providers": im_providers,
        "schedules": schedule_items,
        "notes": [t(ESCALATION_REQUIRES_SCHEDULE_WARNING)],
    }


@router.post(
    "/preview",
    response_model=NotificationWizardPreview,
    description="Preview the workflow YAML generated by the notification wizard (no persistence)",
)
def preview_notification_workflow(
    body: NotificationWizardRequest,
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["read:workflows"])
    ),
):
    try:
        return build_notification_workflow(body)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post(
    "/create",
    response_model=NotificationWizardCreateResult,
    description="Create the main workflow (and optional escalation workflow) from the notification wizard",
)
def create_notification_workflow(
    body: NotificationWizardRequest,
    group_id: Optional[str] = Header(None, alias="X-Keep-Group-Id"),
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["write:workflows"])
    ),
):
    tenant_id = authenticated_entity.tenant_id

    try:
        preview = build_notification_workflow(body)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    workflow_store = WorkflowStore()

    def _create(workflow_dict: dict) -> object:
        try:
            # create_workflow 接收内层 workflow dict（id/name/triggers/actions），
            # 与 workflows.py 上传接口剥掉 `workflow:` 包装后的口径一致。
            return workflow_store.create_workflow(
                tenant_id=tenant_id,
                created_by=authenticated_entity.email,
                workflow=workflow_dict["workflow"],
                group_id=group_id,
            )
        except Exception:
            logger.exception(
                "Failed to create workflow from notification wizard",
                extra={"tenant_id": tenant_id, "workflow_dict": workflow_dict},
            )
            raise HTTPException(
                status_code=500,
                detail=t(
                    "Failed to create workflow {workflow_id}",
                    workflow_id=workflow_dict.get("workflow", {}).get("id", ""),
                ),
            )

    workflow_db = _create(preview.workflow_dict)
    result = NotificationWizardCreateResult(
        **preview.dict(),
        created=True,
        workflow_status="disabled" if workflow_db.is_disabled else "active",
        revision=workflow_db.revision,
    )

    if preview.escalation_workflow_dict:
        escalation_db = _create(preview.escalation_workflow_dict)
        result.escalation_created = True
        result.escalation_workflow_status = (
            "disabled" if escalation_db.is_disabled else "active"
        )
        result.escalation_revision = escalation_db.revision

    return result
