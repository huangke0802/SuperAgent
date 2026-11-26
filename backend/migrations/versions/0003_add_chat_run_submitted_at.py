from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing rows stay NULL. A row that is already `running` still counts as
    # handed over during startup recovery, whatever this column says.
    op.add_column(
        "chat_runs",
        sa.Column("submitted_at", mysql.DATETIME(fsp=6), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("chat_runs", "submitted_at")
