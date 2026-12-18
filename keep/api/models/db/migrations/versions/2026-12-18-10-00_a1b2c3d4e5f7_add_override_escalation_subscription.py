"""feat: add schedule_override, escalation_policy and alert_subscription tables

Revision ID: a1b2c3d4e5f7
Revises: 9c0d1e2f3a4b
Create Date: 2026-12-18 10:00:00.000000

Note: 原定的 revision id a1b2c3d4e5f6 已被 2026-03-28-16-00_add_group_and_user_group
占用（b1c2d3e4f5g7 → ... → merge 466878c0f7b5 主链），故顺延一位用 a1b2c3d4e5f7。

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "a1b2c3d4e5f7"
down_revision = "9c0d1e2f3a4b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 排班调班：某时间段内由替班人顶班（swap 临时调班 / holiday 节假日值守）
    op.create_table(
        "schedule_override",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.String(length=256), nullable=False),
        sa.Column("schedule_id", sa.Integer(), nullable=False),
        sa.Column("start_at", sa.DateTime(), nullable=False),
        sa.Column("end_at", sa.DateTime(), nullable=False),
        sa.Column("substitute_name", sa.String(length=256), nullable=False),
        sa.Column("substitute_phone", sa.String(length=32), nullable=True),
        sa.Column("substitute_email", sa.String(length=256), nullable=True),
        sa.Column("override_type", sa.String(length=32), nullable=False, server_default="swap"),
        sa.Column("reason", sa.String(length=512), nullable=True),
        sa.Column("created_by", sa.String(length=256), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_schedule_override"),
        sa.ForeignKeyConstraint(
            ["schedule_id"], ["schedule.id"], name="fk_schedule_override_schedule", ondelete="CASCADE"
        ),
    )
    op.create_index("ix_schedule_override_schedule", "schedule_override", ["schedule_id"])
    op.create_index("ix_schedule_override_tenant_start", "schedule_override", ["tenant_id", "start_at"])

    # 自定义多级升级策略：一比一绑定值班组（schedule_id 唯一）
    op.create_table(
        "escalation_policy",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.String(length=256), nullable=False),
        sa.Column("schedule_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=256), nullable=False, server_default="默认升级策略"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("repeat_limit", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("levels_json", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_escalation_policy"),
        sa.ForeignKeyConstraint(
            ["schedule_id"], ["schedule.id"], name="fk_escalation_policy_schedule", ondelete="CASCADE"
        ),
        sa.UniqueConstraint("schedule_id", name="uq_escalation_policy_schedule"),
    )
    op.create_index("ix_escalation_policy_tenant", "escalation_policy", ["tenant_id"])

    # 告警订阅：CEL 条件 + 渠道推送（dingtalk/wecom/feishu/webhook）
    op.create_table(
        "alert_subscription",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.String(length=256), nullable=False),
        sa.Column("user_email", sa.String(length=256), nullable=False),
        sa.Column("name", sa.String(length=256), nullable=False),
        sa.Column("cel", sa.String(length=2000), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("provider_name", sa.String(length=256), nullable=False, server_default=""),
        sa.Column("at_mobiles", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("at_emails", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("quiet_hours_start", sa.String(length=8), nullable=True),
        sa.Column("quiet_hours_end", sa.String(length=8), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_alert_subscription"),
    )
    op.create_index("ix_alert_subscription_tenant_user", "alert_subscription", ["tenant_id", "user_email"])
    op.create_index("ix_alert_subscription_enabled", "alert_subscription", ["enabled"])


def downgrade() -> None:
    op.drop_index("ix_alert_subscription_enabled", table_name="alert_subscription")
    op.drop_index("ix_alert_subscription_tenant_user", table_name="alert_subscription")
    op.drop_table("alert_subscription")
    op.drop_index("ix_escalation_policy_tenant", table_name="escalation_policy")
    op.drop_table("escalation_policy")
    op.drop_index("ix_schedule_override_tenant_start", table_name="schedule_override")
    op.drop_index("ix_schedule_override_schedule", table_name="schedule_override")
    op.drop_table("schedule_override")
