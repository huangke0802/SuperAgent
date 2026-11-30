from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_sources",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("preset", sa.String(length=32), nullable=False),
        sa.Column("cli_label", sa.String(length=64), nullable=False),
        sa.Column("base_url", sa.String(length=512), nullable=False),
        sa.Column("models_url", sa.String(length=512), nullable=False),
        sa.Column("api_key_encrypted", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("selected_model_id", sa.String(length=191), nullable=True),
        sa.Column("last_fetched_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("last_error", sa.String(length=255), nullable=True),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "identity_id", "name", name="uq_model_sources_identity_name"
        ),
    )
    op.create_index(
        "ix_model_sources_identity_created",
        "model_sources",
        ["identity_id", "created_at", "id"],
    )
    op.create_table(
        "model_catalog",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("source_id", sa.String(length=32), nullable=False),
        sa.Column("model_id", sa.String(length=191), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.String(length=512), nullable=False),
        sa.Column("context_length", sa.Integer(), nullable=True),
        sa.Column("supports_reasoning", sa.Boolean(), nullable=True),
        sa.Column("available", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("checked_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["model_sources.id"],
            name="fk_model_catalog_source",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_id", "model_id", name="uq_model_catalog_source_model"
        ),
    )
    op.create_index(
        "ix_model_catalog_source_model", "model_catalog", ["source_id", "model_id"]
    )
    op.create_index(
        "ix_model_catalog_identity_source",
        "model_catalog",
        ["identity_id", "source_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_model_catalog_identity_source", table_name="model_catalog")
    op.drop_index("ix_model_catalog_source_model", table_name="model_catalog")
    op.drop_table("model_catalog")
    op.drop_index("ix_model_sources_identity_created", table_name="model_sources")
    op.drop_table("model_sources")
