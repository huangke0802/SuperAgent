from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tasks",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("goal", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("acceptance_criteria", sa.JSON(), nullable=False),
        sa.Column("source_session_id", sa.String(length=32), nullable=True),
        sa.Column("input_template_id", sa.String(length=64), nullable=True),
        sa.Column("parent_task_id", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("stop_requested", sa.Boolean(), nullable=False),
        sa.Column("stop_reason", sa.String(length=32), nullable=True),
        sa.Column("stop_requested_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("timeout_requested", sa.Boolean(), nullable=False),
        sa.Column("review_status", sa.String(length=24), nullable=False),
        sa.Column("reviewer", sa.String(length=64), nullable=True),
        sa.Column("reviewed_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("review_comment", mysql.MEDIUMTEXT(), nullable=True),
        sa.Column("claimed_by", sa.String(length=64), nullable=True),
        sa.Column("claimed_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("finished_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.ForeignKeyConstraint(["parent_task_id"], ["tasks.id"], name="fk_tasks_parent"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_tasks_identity_created", "tasks", ["identity_id", "created_at", "id"])
    op.create_index("ix_tasks_status_created", "tasks", ["status", "created_at", "id"])

    op.create_table(
        "task_runs",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("task_id", sa.String(length=32), nullable=False),
        sa.Column("runtime_run_id", sa.String(length=32), nullable=True),
        sa.Column("cli_session_ref", sa.String(length=191), nullable=True),
        sa.Column("cli", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=True),
        sa.Column("environment", sa.String(length=32), nullable=False),
        sa.Column("workspace_ref", sa.String(length=512), nullable=False),
        sa.Column("config_snapshot", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("started_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("last_activity_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("stall_warned_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("finished_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("result", mysql.MEDIUMTEXT(), nullable=True),
        sa.Column("truncated", sa.Boolean(), nullable=False),
        sa.Column("error_category", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.String(length=255), nullable=True),
        sa.Column("cleanup_confirmed", sa.Boolean(), nullable=False),
        sa.Column("resource_ref", sa.String(length=191), nullable=True),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], name="fk_task_runs_task"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("task_id", name="uq_task_runs_task"),
    )

    op.create_table(
        "task_events",
        sa.Column("task_run_id", sa.String(length=32), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=True),
        sa.Column("content", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("truncated", sa.Boolean(), nullable=False),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["task_run_id"], ["task_runs.id"], name="fk_task_events_run"),
        sa.PrimaryKeyConstraint("task_run_id", "sequence"),
    )

    op.create_table(
        "task_usage",
        sa.Column("run_id", sa.String(length=32), nullable=False),
        sa.Column("cli", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=True),
        sa.Column("aggregation", sa.String(length=16), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("output_tokens", sa.BigInteger(), nullable=True),
        sa.Column("cache_read_tokens", sa.BigInteger(), nullable=True),
        sa.Column("cache_write_tokens", sa.BigInteger(), nullable=True),
        sa.Column("source", sa.String(length=64), nullable=True),
        sa.Column("cost", sa.Numeric(18, 8), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=True),
        sa.Column("cost_source", sa.String(length=64), nullable=True),
        sa.Column("is_estimated", sa.Boolean(), nullable=False),
        sa.Column("price_source", sa.String(length=120), nullable=True),
        sa.Column("price_version", sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["task_runs.id"], name="fk_task_usage_run"),
        sa.PrimaryKeyConstraint("run_id"),
    )

    op.create_table(
        "task_artifacts",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("task_run_id", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("storage_path", sa.String(length=512), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["task_run_id"], ["task_runs.id"], name="fk_task_artifacts_run"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_task_artifacts_run", "task_artifacts", ["task_run_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_task_artifacts_run", table_name="task_artifacts")
    op.drop_table("task_artifacts")
    op.drop_table("task_usage")
    op.drop_table("task_events")
    op.drop_table("task_runs")
    op.drop_index("ix_tasks_status_created", table_name="tasks")
    op.drop_index("ix_tasks_identity_created", table_name="tasks")
    op.drop_table("tasks")
