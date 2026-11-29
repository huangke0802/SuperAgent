from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "automations",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("goal", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("acceptance_criteria", sa.JSON(), nullable=False),
        sa.Column("input_template_id", sa.String(length=64), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("run_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("cron", sa.String(length=120), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("next_run_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("overlap_policy", sa.String(length=16), nullable=False),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_automations_identity_created", "automations", ["identity_id", "created_at", "id"]
    )
    op.create_index("ix_automations_due", "automations", ["enabled", "next_run_at", "id"])

    op.create_table(
        "automations_runs",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("automation_id", sa.String(length=32), nullable=False),
        sa.Column("scheduled_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("fired_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("result", sa.String(length=16), nullable=False),
        sa.Column("task_id", sa.String(length=32), nullable=True),
        sa.Column("blocking_run_id", sa.String(length=32), nullable=True),
        sa.Column("reason", mysql.MEDIUMTEXT(), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("goal", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("acceptance_criteria", sa.JSON(), nullable=False),
        sa.Column("input_template_id", sa.String(length=64), nullable=True),
        sa.Column("overlap_resolved_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("resolved_by", sa.String(length=64), nullable=True),
        sa.Column("resolution_note", mysql.MEDIUMTEXT(), nullable=True),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(
            ["automation_id"], ["automations.id"], name="fk_automation_runs_automation"
        ),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], name="fk_automation_runs_task"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("automation_id", "scheduled_at", name="uq_automation_runs_point"),
    )
    op.create_index(
        "ix_automation_runs_history", "automations_runs", ["automation_id", "scheduled_at", "id"]
    )


def downgrade() -> None:
    op.drop_index("ix_automation_runs_history", table_name="automations_runs")
    op.drop_table("automations_runs")
    op.drop_index("ix_automations_due", table_name="automations")
    op.drop_index("ix_automations_identity_created", table_name="automations")
    op.drop_table("automations")
