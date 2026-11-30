from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_runs", sa.Column("request_id", sa.String(length=32), nullable=True))
    op.create_table(
        "chat_run_events",
        sa.Column("run_id", sa.String(length=32), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("stream", sa.String(length=16), nullable=True),
        sa.Column("error_category", sa.String(length=64), nullable=True),
        sa.Column("final_status", sa.String(length=16), nullable=True),
        sa.Column("trace", sa.JSON(), nullable=False),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"], ["chat_runs.id"], name="fk_chat_run_events_run"
        ),
        sa.PrimaryKeyConstraint("run_id", "sequence"),
        sa.UniqueConstraint("run_id", "sequence", name="uq_chat_run_events_run_sequence"),
    )
    op.create_index(
        "ix_chat_run_events_run_sequence", "chat_run_events", ["run_id", "sequence"]
    )


def downgrade() -> None:
    op.drop_index("ix_chat_run_events_run_sequence", table_name="chat_run_events")
    op.drop_table("chat_run_events")
    op.drop_column("chat_runs", "request_id")
