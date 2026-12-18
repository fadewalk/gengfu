"""
告警订阅模型（AlertSubscription）：用户按 CEL 条件订阅告警推送。

- cel：告警匹配条件（CEL 表达式，如 `alert.severity == "critical"`）
- channel：推送渠道 dingtalk | wecom | feishu | webhook
- provider_name：渠道对应的已配置 provider 实例名
- at_mobiles / at_emails：IM @ 提及目标（逗号分隔）
- quiet_hours_start/end：免打扰时段（如 "23:00" / "08:00"），该时段内不推送

供订阅引擎（告警事件 → 匹配订阅 → 渠道推送）与设置页订阅管理消费。
"""

import datetime

from sqlalchemy import Column, Integer
from sqlmodel import Field, SQLModel


class AlertSubscription(SQLModel, table=True):
    __tablename__ = "alert_subscription"

    id: int = Field(sa_column=Column(Integer, primary_key=True, autoincrement=True))
    tenant_id: str = Field(nullable=False, max_length=256)
    user_email: str = Field(nullable=False, max_length=256)
    name: str = Field(nullable=False, max_length=256)
    # CEL 匹配表达式
    cel: str = Field(nullable=False, max_length=2000)
    # dingtalk | wecom | feishu | webhook
    channel: str = Field(nullable=False, max_length=32)
    provider_name: str = Field(default="", nullable=False, max_length=256)
    # 逗号分隔的手机号/邮箱（IM @ 提及）
    at_mobiles: str = Field(default="", nullable=False, max_length=512)
    at_emails: str = Field(default="", nullable=False, max_length=512)
    # 免打扰时段（"HH:MM"），为 None 表示不启用
    quiet_hours_start: str | None = Field(default=None, max_length=8)
    quiet_hours_end: str | None = Field(default=None, max_length=8)
    enabled: bool = Field(default=True, nullable=False)
    created_at: datetime.datetime = Field(default_factory=datetime.datetime.utcnow, nullable=False)
    updated_at: datetime.datetime = Field(default_factory=datetime.datetime.utcnow, nullable=False)
