from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

_TS = mysql.TIMESTAMP(fsp=6)
_TEXT = sa.Text().with_variant(mysql.MEDIUMTEXT(), "mysql")


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
    )
    op.alter_column("organizations", "status", server_default=None)

    op.add_column("users", sa.Column("company_id", sa.String(length=32), nullable=True))
    op.add_column(
        "users", sa.Column("username_normalized", sa.String(length=64), nullable=True)
    )
    op.add_column("users", sa.Column("display_name", sa.String(length=100), nullable=True))
    op.add_column("users", sa.Column("email", sa.String(length=191), nullable=True))
    op.add_column(
        "users",
        sa.Column("company_role", sa.String(length=16), nullable=False, server_default="member"),
    )
    op.add_column(
        "users", sa.Column("status", sa.String(length=16), nullable=False, server_default="active")
    )
    op.add_column("users", sa.Column("auth_version", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("users", sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
    op.execute(
        "UPDATE users SET company_id = organization_id, "
        "username_normalized = LOWER(username), display_name = username "
        "WHERE company_id IS NULL OR company_id = ''"
    )
    op.execute("UPDATE users SET company_role = 'admin' WHERE is_admin = 1 AND company_role = 'member'")
    op.alter_column("users", "company_id", existing_type=sa.String(length=32), nullable=False)
    op.alter_column("users", "username_normalized", existing_type=sa.String(length=64), nullable=False)
    op.alter_column("users", "display_name", existing_type=sa.String(length=100), nullable=False)
    for column in ("company_role", "status", "auth_version", "version"):
        op.alter_column("users", column, server_default=None)
    op.create_unique_constraint(
        "uq_users_company_username", "users", ["company_id", "username_normalized"]
    )

    op.add_column("auth_sessions", sa.Column("token_digest", sa.String(length=64), nullable=True))
    op.add_column("auth_sessions", sa.Column("company_id", sa.String(length=32), nullable=True))
    op.add_column(
        "auth_sessions", sa.Column("auth_version", sa.Integer(), nullable=False, server_default="1")
    )
    op.add_column("auth_sessions", sa.Column("csrf_token", sa.String(length=64), nullable=True))
    op.add_column("auth_sessions", sa.Column("last_activity_at", _TS, nullable=True))
    op.execute(
        "UPDATE auth_sessions SET token_digest = token_hash, "
        "company_id = (SELECT company_id FROM users WHERE users.id = auth_sessions.user_id) "
        "WHERE token_digest IS NULL"
    )
    op.alter_column("auth_sessions", "token_digest", existing_type=sa.String(length=64), nullable=False)
    op.alter_column("auth_sessions", "company_id", existing_type=sa.String(length=32), nullable=False)
    op.alter_column("auth_sessions", "auth_version", server_default=None)

    for table in ("tasks",):
        op.add_column(table, sa.Column("company_id", sa.String(length=32), nullable=True))
        op.add_column(table, sa.Column("actor_id", sa.String(length=64), nullable=True))
        op.add_column(table, sa.Column("project_id", sa.String(length=32), nullable=True))
        op.add_column(table, sa.Column("workspace_ref", sa.String(length=191), nullable=True))
        op.add_column(table, sa.Column("auth_snapshot_version", sa.Integer(), nullable=True))

    op.create_table(
        "agents",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=32), nullable=False),
        sa.Column("owner_user_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False, server_default="standard"),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("role_description", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("persona", _TEXT, nullable=False),
        sa.Column("avatar_url", sa.String(length=500), nullable=True),
        sa.Column("model_mode", sa.String(length=16), nullable=False, server_default="default"),
        sa.Column("execution_config_ref", sa.String(length=191), nullable=True),
        sa.Column("agent_revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("skill_ids", sa.JSON(), nullable=False, default=list),
        sa.Column("connector_refs", sa.JSON(), nullable=False, default=list),
        sa.Column("current_session_id", sa.String(length=32), nullable=True),
        sa.Column("project_id", sa.String(length=32), nullable=True),
        sa.Column("lead_project_id", sa.String(length=32), nullable=True),
        sa.Column("scope_revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("personal_key", sa.String(length=191), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("deleted_at", _TS, nullable=True),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("personal_key", name="uq_agents_personal_key"),
        sa.UniqueConstraint("lead_project_id", name="uq_agents_lead_project"),
    )
    op.create_index("ix_agents_company_owner", "agents", ["company_id", "owner_user_id", "kind"])
    op.create_index("ix_agents_company_project", "agents", ["company_id", "project_id", "deleted_at"])

    op.create_table(
        "agent_members",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=32), nullable=False),
        sa.Column("agent_id", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("added_by", sa.String(length=64), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, default=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("joined_at", _TS, nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "agent_id", "user_id", name="uq_agent_members_scope"),
    )
    op.create_index("ix_agent_members_user", "agent_members", ["company_id", "user_id", "active"])

    op.create_table(
        "agent_invites",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=32), nullable=False),
        sa.Column("agent_id", sa.String(length=32), nullable=False),
        sa.Column("owner_user_id", sa.String(length=64), nullable=False),
        sa.Column("invitee_user_id", sa.String(length=64), nullable=False),
        sa.Column("scope_revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("active_key", sa.String(length=191), nullable=True),
        sa.Column("expires_at", _TS, nullable=False),
        sa.Column("owner_confirmed_at", _TS, nullable=True),
        sa.Column("accepted_at", _TS, nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("active_key", name="uq_agent_invites_active"),
    )
    op.create_index(
        "ix_agent_invites_agent_status", "agent_invites", ["company_id", "agent_id", "status"]
    )

    op.create_table(
        "projects",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=32), nullable=False),
        sa.Column("owner_user_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=1000), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("lead_agent_id", sa.String(length=32), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("archived_at", _TS, nullable=True),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("lead_agent_id", name="uq_projects_lead_agent"),
    )
    op.create_index(
        "ix_projects_company_owner_status", "projects", ["company_id", "owner_user_id", "status"]
    )

    op.create_table(
        "project_members",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=32), nullable=False),
        sa.Column("project_id", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("added_by", sa.String(length=64), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, default=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("joined_at", _TS, nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "project_id", "user_id", name="uq_project_members_scope"),
    )
    op.create_index("ix_project_members_user", "project_members", ["company_id", "user_id", "active"])

    op.create_table(
        "project_invites",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=32), nullable=False),
        sa.Column("project_id", sa.String(length=32), nullable=False),
        sa.Column("inviter_user_id", sa.String(length=64), nullable=False),
        sa.Column("invitee_user_id", sa.String(length=64), nullable=False),
        sa.Column("scope_revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("active_key", sa.String(length=191), nullable=True),
        sa.Column("expires_at", _TS, nullable=False),
        sa.Column("accepted_at", _TS, nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("active_key", name="uq_project_invites_active"),
    )
    op.create_index(
        "ix_project_invites_project_status", "project_invites", ["company_id", "project_id", "status"]
    )

    op.create_table(
        "project_agents",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=32), nullable=False),
        sa.Column("project_id", sa.String(length=32), nullable=False),
        sa.Column("agent_id", sa.String(length=32), nullable=False),
        sa.Column("added_by", sa.String(length=64), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, default=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "project_id", "agent_id", name="uq_project_agents_scope"),
        sa.UniqueConstraint("agent_id", name="uq_project_agents_agent"),
    )

    op.create_table(
        "project_briefs",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=32), nullable=False),
        sa.Column("project_id", sa.String(length=32), nullable=False),
        sa.Column("content", _TEXT, nullable=False),
        sa.Column("actor", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "project_id", name="uq_project_briefs_scope"),
    )

    # Text columns mirror the model: required text carries the model default
    # only to create the table, optional text stays nullable.
    for table, extra in (
        (
            "project_memories",
            [
                ("title", sa.String(length=200), ""),
                ("content", _TEXT, None),
                ("source", sa.String(length=191), "member"),
            ],
        ),
        (
            "project_repos",
            [
                ("name", sa.String(length=200), ""),
                ("url", sa.String(length=500), None),
                ("provider", sa.String(length=64), None),
                ("default_branch", sa.String(length=120), "main"),
                ("purpose", sa.String(length=500), ""),
            ],
        ),
        (
            "project_files",
            [
                ("path", sa.String(length=500), None),
                ("title", sa.String(length=200), ""),
                ("description", sa.String(length=1000), None),
            ],
        ),
    ):
        required = {"title", "name", "source", "url", "content", "path", "default_branch", "purpose"}
        columns = [
            sa.Column("id", sa.String(length=32), nullable=False),
            sa.Column("company_id", sa.String(length=32), nullable=False),
            sa.Column("project_id", sa.String(length=32), nullable=False),
        ]
        columns.extend(
            sa.Column(
                name,
                typ,
                nullable=name not in required,
                server_default=default if default is not None else None,
            )
            for name, typ, default in extra
        )
        if table == "project_files":
            columns.append(sa.Column("repo_id", sa.String(length=32), nullable=True))
        columns.extend(
            [
                sa.Column("actor", sa.String(length=64), nullable=False),
                sa.Column("created_at", _TS, nullable=False),
            ]
        )
        op.create_table(*([table] + columns + [sa.PrimaryKeyConstraint("id")]))
        for name, _, default in extra:
            if default is not None:
                op.alter_column(table, name, server_default=None)
        op.create_index(
            f"ix_{table}_project", table, ["company_id", "project_id", "created_at"]
        )

    op.create_table(
        "project_items",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=32), nullable=False),
        sa.Column("project_id", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("item_id", sa.String(length=64), nullable=False),
        sa.Column("actor", sa.String(length=64), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "company_id", "project_id", "kind", "item_id", name="uq_project_items_scope"
        ),
    )

    op.create_table(
        "workspace_refs",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=32), nullable=False),
        sa.Column("scope_type", sa.String(length=16), nullable=False),
        sa.Column("scope_id", sa.String(length=32), nullable=False),
        sa.Column("actor", sa.String(length=64), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("root_ref", sa.String(length=191), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_workspace_refs_scope", "workspace_refs", ["company_id", "scope_type", "scope_id"])

    op.create_table(
        "cli_state_bindings",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=32), nullable=False),
        sa.Column("agent_id", sa.String(length=32), nullable=False),
        sa.Column("session_id", sa.String(length=32), nullable=False),
        sa.Column("actor", sa.String(length=64), nullable=False),
        sa.Column("cli_key", sa.String(length=32), nullable=False),
        sa.Column("config_ref", sa.String(length=191), nullable=False, server_default=""),
        sa.Column("scope_revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("auth_digest", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("state_ref", sa.String(length=191), nullable=False, server_default=""),
        sa.Column("message_cursor", sa.String(length=191), nullable=False, server_default=""),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "company_id", "agent_id", "session_id", "actor", name="uq_cli_state_binding_scope"
        ),
    )

    op.create_table(
        "request_idempotency",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=32), nullable=False),
        sa.Column("actor_id", sa.String(length=64), nullable=False),
        sa.Column("scope", sa.String(length=64), nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("response", sa.JSON(), nullable=False, default=dict),
        sa.Column("created_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "company_id", "actor_id", "scope", "request_id", name="uq_request_idempotency_scope"
        ),
    )


def downgrade() -> None:
    op.drop_table("request_idempotency")
    op.drop_table("cli_state_bindings")
    op.drop_index("ix_workspace_refs_scope", table_name="workspace_refs")
    op.drop_table("workspace_refs")
    op.drop_table("project_items")
    for table in ("project_files", "project_repos", "project_memories"):
        op.drop_index(f"ix_{table}_project", table_name=table)
        op.drop_table(table)
    op.drop_table("project_briefs")
    op.drop_table("project_agents")
    op.drop_index("ix_project_invites_project_status", table_name="project_invites")
    op.drop_table("project_invites")
    op.drop_index("ix_project_members_user", table_name="project_members")
    op.drop_table("project_members")
    op.drop_index("ix_projects_company_owner_status", table_name="projects")
    op.drop_table("projects")
    op.drop_index("ix_agent_invites_agent_status", table_name="agent_invites")
    op.drop_table("agent_invites")
    op.drop_index("ix_agent_members_user", table_name="agent_members")
    op.drop_table("agent_members")
    op.drop_index("ix_agents_company_project", table_name="agents")
    op.drop_index("ix_agents_company_owner", table_name="agents")
    op.drop_table("agents")

    for table in ("tasks",):
        op.drop_column(table, "auth_snapshot_version")
        op.drop_column(table, "workspace_ref")
        op.drop_column(table, "project_id")
        op.drop_column(table, "actor_id")
        op.drop_column(table, "company_id")

    op.drop_column("auth_sessions", "last_activity_at")
    op.drop_column("auth_sessions", "csrf_token")
    op.drop_column("auth_sessions", "auth_version")
    op.drop_column("auth_sessions", "company_id")
    op.drop_column("auth_sessions", "token_digest")
    op.drop_constraint("uq_users_company_username", "users", type_="unique")
    op.drop_column("users", "version")
    op.drop_column("users", "auth_version")
    op.drop_column("users", "status")
    op.drop_column("users", "company_role")
    op.drop_column("users", "email")
    op.drop_column("users", "display_name")
    op.drop_column("users", "username_normalized")
    op.drop_column("users", "company_id")
    op.drop_column("organizations", "status")
