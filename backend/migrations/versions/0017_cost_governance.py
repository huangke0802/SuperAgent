from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6, timezone=True), "mysql")
_TEXT = sa.Text().with_variant(mysql.MEDIUMTEXT(), "mysql")
_MONEY = sa.Numeric(24, 12)


def upgrade() -> None:
    op.create_table(
        "cost_model_candidates",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("cli_id", sa.String(length=32), nullable=False),
        sa.Column("model_id", sa.String(length=191), nullable=False),
        sa.Column("description", _TEXT, nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("tier", sa.String(length=16), nullable=False),
        sa.Column("task_types", sa.JSON(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("supports_model_selection", sa.Boolean(), nullable=False),
        sa.Column("data_scope", sa.String(length=32), nullable=False),
        sa.Column("compatibility", sa.JSON(), nullable=True),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "cli_id", "model_id", name="uq_cost_candidates_scope"),
    )
    op.create_index(
        "ix_cost_candidates_company", "cost_model_candidates", ["company_id", "enabled", "rank", "id"]
    )

    op.create_table(
        "cost_price_versions",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("candidate_id", sa.String(length=32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("unit", sa.String(length=16), nullable=False),
        sa.Column("input_price", _MONEY, nullable=True),
        sa.Column("output_price", _MONEY, nullable=True),
        sa.Column("cache_read_price", _MONEY, nullable=True),
        sa.Column("cache_write_price", _MONEY, nullable=True),
        sa.Column("cache_read_in_input", sa.Boolean(), nullable=True),
        sa.Column("cache_write_in_input", sa.Boolean(), nullable=True),
        sa.Column("reasoning_in_output", sa.Boolean(), nullable=True),
        sa.Column("field_version", sa.String(length=64), nullable=False),
        sa.Column("source", _TEXT, nullable=False),
        sa.Column("effective_at", _TS, nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "candidate_id", "version", name="uq_cost_prices_version"),
    )
    op.create_index(
        "ix_cost_prices_candidate", "cost_price_versions", ["company_id", "candidate_id", "effective_at"]
    )

    op.create_table(
        "cost_routing_rules",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("task_type", sa.String(length=32), nullable=False),
        sa.Column("default_tier", sa.String(length=16), nullable=False),
        sa.Column("allowed_tiers", sa.JSON(), nullable=False),
        sa.Column("default_chat_candidate_id", sa.String(length=32), nullable=True),
        sa.Column("allow_user_selection", sa.Boolean(), nullable=False),
        sa.Column("candidate_ids", sa.JSON(), nullable=False),
        sa.Column("strategy", sa.String(length=32), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("rule_version", sa.String(length=32), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "task_type", name="uq_cost_rules_task_type"),
    )

    op.create_table(
        "cost_routing_decisions",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=32), nullable=False),
        sa.Column("task_type", sa.String(length=32), nullable=False),
        sa.Column("candidate_snapshot", sa.JSON(), nullable=False),
        sa.Column("excluded", sa.JSON(), nullable=False),
        sa.Column("selected_cli", sa.String(length=32), nullable=True),
        sa.Column("selected_model", sa.String(length=191), nullable=True),
        sa.Column("tier", sa.String(length=16), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("reason_code", sa.String(length=64), nullable=False),
        sa.Column("rule_version", sa.String(length=32), nullable=False),
        sa.Column("decided_at", _TS, nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "run_id", name="uq_cost_decisions_run"),
    )

    op.create_table(
        "cost_employee_quotas",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("period_start", _TS, nullable=False),
        sa.Column("period_end", _TS, nullable=False),
        sa.Column("timezone_name", sa.String(length=64), nullable=False),
        sa.Column("monthly_limit", sa.BigInteger(), nullable=True),
        sa.Column("unlimited", sa.Boolean(), nullable=False),
        sa.Column("configured", sa.Boolean(), nullable=False),
        sa.Column("settled_tokens", sa.BigInteger(), nullable=False),
        sa.Column("reserved_tokens", sa.BigInteger(), nullable=False),
        sa.Column("unsettled_count", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "user_id", "period_start", name="uq_cost_quota_period"),
    )
    op.create_index(
        "ix_cost_quota_user", "cost_employee_quotas", ["company_id", "user_id", "period_start"]
    )

    op.create_table(
        "cost_reservations",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("run_kind", sa.String(length=24), nullable=False),
        sa.Column("platform_run_id", sa.String(length=64), nullable=False),
        sa.Column("period_start", _TS, nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("final_tokens", sa.BigInteger(), nullable=True),
        sa.Column("over_budget", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=True),
        sa.Column("reason", _TEXT, nullable=False),
        sa.Column("terminal_at", _TS, nullable=True),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "company_id", "run_kind", "platform_run_id", name="uq_cost_reservation_run"
        ),
    )
    op.create_index(
        "ix_cost_reservations_company", "cost_reservations", ["company_id", "status", "created_at"]
    )

    op.create_table(
        "cost_audit_logs",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("actor_user_id", sa.String(length=64), nullable=False),
        sa.Column("actor_kind", sa.String(length=16), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("object_type", sa.String(length=32), nullable=False),
        sa.Column("object_id", sa.String(length=64), nullable=False),
        sa.Column("result", sa.String(length=16), nullable=False),
        sa.Column("detail", _TEXT, nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_cost_audit_company", "cost_audit_logs", ["company_id", "created_at", "id"])

    op.create_table(
        "cost_usage_baselines",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("actor_user_id", sa.String(length=64), nullable=False),
        sa.Column("cli_key", sa.String(length=32), nullable=False),
        sa.Column("session_ref", sa.String(length=191), nullable=False),
        sa.Column("metric_version", sa.String(length=32), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("output_tokens", sa.BigInteger(), nullable=True),
        sa.Column("cache_read_tokens", sa.BigInteger(), nullable=True),
        sa.Column("cache_write_tokens", sa.BigInteger(), nullable=True),
        sa.Column("last_run_id", sa.String(length=32), nullable=True),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "company_id",
            "actor_user_id",
            "cli_key",
            "session_ref",
            "metric_version",
            name="uq_cost_baseline_scope",
        ),
    )

    op.create_table(
        "cost_usage_details",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=32), nullable=False),
        sa.Column("run_kind", sa.String(length=24), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=32), nullable=True),
        sa.Column("agent_id", sa.String(length=64), nullable=True),
        sa.Column("requested_model", sa.String(length=191), nullable=True),
        sa.Column("reported_model", sa.String(length=191), nullable=True),
        sa.Column("component", sa.String(length=32), nullable=False),
        sa.Column("coverage", sa.String(length=16), nullable=False),
        sa.Column("raw_input", sa.BigInteger(), nullable=True),
        sa.Column("raw_output", sa.BigInteger(), nullable=True),
        sa.Column("raw_cache_read", sa.BigInteger(), nullable=True),
        sa.Column("raw_cache_write", sa.BigInteger(), nullable=True),
        sa.Column("normalized_input", sa.BigInteger(), nullable=True),
        sa.Column("normalized_output", sa.BigInteger(), nullable=True),
        sa.Column("price_version", sa.String(length=64), nullable=True),
        sa.Column("estimated_cost", _MONEY, nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=True),
        sa.Column("source", sa.String(length=64), nullable=True),
        sa.Column("created_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "run_id", "component", name="uq_cost_usage_component"),
    )
    op.create_index(
        "ix_cost_usage_company", "cost_usage_details", ["company_id", "created_at", "reported_model"]
    )


def downgrade() -> None:
    op.drop_index("ix_cost_usage_company", table_name="cost_usage_details")
    op.drop_table("cost_usage_details")
    op.drop_table("cost_usage_baselines")
    op.drop_index("ix_cost_audit_company", table_name="cost_audit_logs")
    op.drop_table("cost_audit_logs")
    op.drop_index("ix_cost_reservations_company", table_name="cost_reservations")
    op.drop_table("cost_reservations")
    op.drop_index("ix_cost_quota_user", table_name="cost_employee_quotas")
    op.drop_table("cost_employee_quotas")
    op.drop_table("cost_routing_decisions")
    op.drop_table("cost_routing_rules")
    op.drop_index("ix_cost_prices_candidate", table_name="cost_price_versions")
    op.drop_table("cost_price_versions")
    op.drop_index("ix_cost_candidates_company", table_name="cost_model_candidates")
    op.drop_table("cost_model_candidates")
