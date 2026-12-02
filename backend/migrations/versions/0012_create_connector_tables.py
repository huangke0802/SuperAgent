from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

_DT = mysql.DATETIME(fsp=6)


def upgrade() -> None:
    op.create_table(
        "connectors",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.String(length=1000), nullable=False),
        sa.Column("protocol", sa.String(length=32), nullable=False),
        sa.Column("endpoint", sa.String(length=1000), nullable=False),
        sa.Column("auth_method", sa.String(length=32), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("allowed_tools", sa.JSON(), nullable=False),
        sa.Column("config_revision", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.Column("deleted_at", _DT, nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("identity_id", "name", name="uq_connectors_identity_name"),
    )
    op.create_index(
        "ix_connectors_identity_created", "connectors", ["identity_id", "created_at", "id"]
    )

    op.create_table(
        "connector_credentials",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("connector_id", sa.String(length=32), nullable=False),
        sa.Column("owner", sa.String(length=64), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("token_cipher", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("account_hint", sa.String(length=191), nullable=True),
        sa.Column("credential_version", sa.Integer(), nullable=False),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.Column("revoked_at", _DT, nullable=True),
        sa.ForeignKeyConstraint(
            ["connector_id"], ["connectors.id"], name="fk_connector_credentials_connector"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "connector_id", "owner", name="uq_connector_credentials_connector_owner"
        ),
    )
    op.create_index(
        "ix_connector_credentials_owner",
        "connector_credentials",
        ["identity_id", "owner"],
    )

    op.create_table(
        "connector_tests",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("connector_id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("actor", sa.String(length=64), nullable=False),
        sa.Column("config_revision", sa.Integer(), nullable=False),
        sa.Column("credential_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("error_category", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.String(length=255), nullable=True),
        sa.Column("discovered_tools", sa.JSON(), nullable=False),
        sa.Column("usable_tool_count", sa.Integer(), nullable=False),
        sa.Column("sdk_version", sa.String(length=64), nullable=True),
        sa.Column("protocol_version", sa.String(length=64), nullable=True),
        sa.Column("server_name", sa.String(length=191), nullable=True),
        sa.Column("server_version", sa.String(length=191), nullable=True),
        sa.Column("checked_at", _DT, nullable=False),
        sa.Column("created_at", _DT, nullable=False),
        sa.ForeignKeyConstraint(
            ["connector_id"], ["connectors.id"], name="fk_connector_tests_connector"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_connector_tests_connector_actor",
        "connector_tests",
        ["connector_id", "actor", "created_at"],
    )
    op.create_index(
        "ix_connector_tests_identity_created",
        "connector_tests",
        ["identity_id", "created_at", "id"],
    )


def downgrade() -> None:
    # MySQL will not drop an index that a foreign key needs. Drop the child
    # tables first, then the parent's indexes and the parent table.
    op.drop_table("connector_tests")
    op.drop_table("connector_credentials")
    op.drop_index("ix_connectors_identity_created", table_name="connectors")
    op.drop_table("connectors")
