from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "chat_sessions", sa.Column("archived_at", mysql.DATETIME(fsp=6), nullable=True)
    )
    op.add_column(
        "chat_sessions", sa.Column("deleted_at", mysql.DATETIME(fsp=6), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("chat_sessions", "deleted_at")
    op.drop_column("chat_sessions", "archived_at")
