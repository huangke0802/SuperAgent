from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

_DT = mysql.DATETIME(fsp=6)


def upgrade() -> None:
    op.create_table(
        "task_drafts",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.String(length=32), nullable=False),
        sa.Column("source_chat_run_id", sa.String(length=32), nullable=False),
        sa.Column("consuming_chat_run_id", sa.String(length=32), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("goal", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("acceptance_criteria", sa.JSON(), nullable=False),
        sa.Column("input_template_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("task_id", sa.String(length=32), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("confirmed_by", sa.String(length=64), nullable=True),
        sa.Column("confirmed_at", _DT, nullable=True),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.Column("expires_at", _DT, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("task_id", name="uq_task_drafts_task"),
    )
    op.create_index(
        "ix_task_drafts_identity_created", "task_drafts", ["identity_id", "created_at", "id"]
    )
    op.create_index(
        "ix_task_drafts_session", "task_drafts", ["identity_id", "session_id", "created_at"]
    )

    op.create_table(
        "mcp_run_grants",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.String(length=32), nullable=False),
        sa.Column("chat_run_id", sa.String(length=32), nullable=False),
        sa.Column("allowed_tools", sa.JSON(), nullable=False),
        sa.Column("draft_id", sa.String(length=32), nullable=True),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("expires_at", _DT, nullable=False),
        sa.Column("revoked_at", _DT, nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="uq_mcp_run_grants_token_hash"),
    )
    op.create_index(
        "ix_mcp_run_grants_run", "mcp_run_grants", ["chat_run_id", "created_at"]
    )

    op.create_table(
        "skills",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.String(length=1000), nullable=False),
        sa.Column("content", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.Column("deleted_at", _DT, nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_skills_identity_created", "skills", ["identity_id", "created_at", "id"])

    op.create_table(
        "mcp_audit_logs",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("tool_name", sa.String(length=64), nullable=False),
        sa.Column("chat_run_id", sa.String(length=32), nullable=True),
        sa.Column("draft_id", sa.String(length=32), nullable=True),
        sa.Column("task_id", sa.String(length=32), nullable=True),
        sa.Column("result_category", sa.String(length=32), nullable=False),
        sa.Column("created_at", _DT, nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_mcp_audit_logs_identity_created",
        "mcp_audit_logs",
        ["identity_id", "created_at", "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_mcp_audit_logs_identity_created", table_name="mcp_audit_logs")
    op.drop_table("mcp_audit_logs")
    op.drop_index("ix_skills_identity_created", table_name="skills")
    op.drop_table("skills")
    op.drop_index("ix_mcp_run_grants_run", table_name="mcp_run_grants")
    op.drop_table("mcp_run_grants")
    op.drop_index("ix_task_drafts_session", table_name="task_drafts")
    op.drop_index("ix_task_drafts_identity_created", table_name="task_drafts")
    op.drop_table("task_drafts")
