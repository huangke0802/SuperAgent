from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("tasks", "task_drafts"):
        op.add_column(table, sa.Column("assignee_agent_id", sa.String(length=64), nullable=True))
        op.add_column(table, sa.Column("agent_snapshot", sa.JSON(), nullable=True))

    # Grants created before this field existed always authorized task drafts.
    op.add_column(
        "mcp_run_grants",
        sa.Column("draft_type", sa.String(length=16), nullable=False, server_default="task"),
    )
    op.alter_column("mcp_run_grants", "draft_type", server_default=None)


def downgrade() -> None:
    op.drop_column("mcp_run_grants", "draft_type")
    for table in ("task_drafts", "tasks"):
        op.drop_column(table, "agent_snapshot")
        op.drop_column(table, "assignee_agent_id")
