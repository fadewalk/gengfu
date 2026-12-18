"""
排班调班（Override）与自定义升级策略（EscalationPolicy）模型。

- ScheduleOverride：某值班组在 [start_at, end_at) 时间段内由替班人顶班
  （swap=临时调班 / holiday=节假日值守），命中时间段时优先于轮换结果。
- EscalationPolicy：一比一绑定值班组的多级升级规则（levels_json），
  支持按 delay_minutes 逐级升级到 轮换顺位 / 指定成员 / @all。

时间统一存 UTC naive（与 schedule/ackrecord 保持一致）。
"""

import datetime

from sqlalchemy import Column, Integer, Text
from sqlmodel import Field, SQLModel


class ScheduleOverride(SQLModel, table=True):
    __tablename__ = "schedule_override"

    id: int = Field(sa_column=Column(Integer, primary_key=True, autoincrement=True))
    tenant_id: str = Field(nullable=False, max_length=256)
    schedule_id: int = Field(nullable=False, foreign_key="schedule.id")
    # 调班时间段 [start_at, end_at)，UTC naive
    start_at: datetime.datetime = Field(nullable=False)
    end_at: datetime.datetime = Field(nullable=False)
    # 替班人快照（不引用 schedule_member，允许组外人员顶班）
    substitute_name: str = Field(nullable=False, max_length=256)
    substitute_phone: str | None = Field(default=None, max_length=32)
    substitute_email: str | None = Field(default=None, max_length=256)
    # swap=临时调班 | holiday=节假日值守
    override_type: str = Field(default="swap", nullable=False, max_length=32)
    reason: str | None = Field(default=None, max_length=512)
    created_by: str | None = Field(default=None, max_length=256)
    created_at: datetime.datetime = Field(default_factory=datetime.datetime.utcnow, nullable=False)


class EscalationPolicy(SQLModel, table=True):
    """自定义多级升级策略：一比一绑定值班组（schedule_id 唯一）。

    levels_json 示例：
    [{"level": 1, "delay_minutes": 15, "target_type": "rotation_next",
      "target_name": "", "target_phone": "", "target_email": ""}]
    target_type: rotation_next（轮换顺位）| member（指定成员）| all（@all）
    """

    __tablename__ = "escalation_policy"

    id: int = Field(sa_column=Column(Integer, primary_key=True, autoincrement=True))
    tenant_id: str = Field(nullable=False, max_length=256)
    schedule_id: int = Field(nullable=False, foreign_key="schedule.id", unique=True)
    name: str = Field(default="默认升级策略", nullable=False, max_length=256)
    enabled: bool = Field(default=True, nullable=False)
    # 升级链最多重复/深入的级数限制
    repeat_limit: int = Field(default=3, nullable=False)
    levels_json: str = Field(sa_column=Column(Text, nullable=False))
    updated_at: datetime.datetime = Field(default_factory=datetime.datetime.utcnow, nullable=False)
