"""
告警降噪与 MTTA/MTTR 效能运营大盘路由。

对标 Flashcat/FlashDuty 的「效能分析 / Insights」页面后端：
- GET /analytics/summary：返回降噪、事件恢复（MTTR）、值班响应（MTTA）、
  每日趋势与高频噪源的完整大盘 JSON。
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, Header
from sqlmodel import Session

from keep.api.bl.analytics import get_operations_analytics
from keep.api.core.db import get_session
from keep.identitymanager.authenticatedentity import AuthenticatedEntity
from keep.identitymanager.identitymanagerfactory import IdentityManagerFactory

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/summary")
def get_analytics_summary(
    days: int = 7,
    group_id: Optional[str] = Header(None, alias="X-Keep-Group-Id"),
    authenticated_entity: AuthenticatedEntity = Depends(
        IdentityManagerFactory.get_auth_verifier(["read:alert"])
    ),
    session: Session = Depends(get_session),
):
    """
    效能大盘汇总。

    Query:
        days: 统计窗口天数（1..90，服务端钳制），默认 7。

    Header:
        X-Keep-Group-Id: 可选，选中组后只统计该组 + 租户级（group_id 为空）数据。
    """
    logger.info(
        "Fetching operations analytics summary",
        extra={
            "tenant_id": authenticated_entity.tenant_id,
            "days": days,
            "selected_group_id": group_id,
        },
    )
    return get_operations_analytics(
        session,
        authenticated_entity.tenant_id,
        days=days,
        authenticated_entity=authenticated_entity,
        selected_group_id=group_id,
    )
