from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

_DT = mysql.DATETIME(fsp=6)
_TEXT = sa.Text().with_variant(mysql.MEDIUMTEXT(), "mysql")


def _scoped_index(name: str, table: str, columns: list[str]) -> None:
    op.create_index(name, table, ["identity_id", "owner_user_id", *columns])


def upgrade() -> None:
    # Task compatibility: one stable Inbox source and an optimistic version.
    op.add_column("tasks", sa.Column("source_proposal_id", sa.String(length=32), nullable=True))
    op.add_column("tasks", sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
    op.alter_column("tasks", "version", server_default=None)
    op.add_column("tasks", sa.Column("confirmation_request_id", sa.String(length=64), nullable=True))
    op.add_column("tasks", sa.Column("confirmation_type", sa.String(length=32), nullable=True))
    op.add_column("tasks", sa.Column("confirmation_question", _TEXT, nullable=True))
    op.add_column("tasks", sa.Column("confirmation_snapshot", sa.JSON(), nullable=True))
    op.add_column("tasks", sa.Column("confirmation_expected_version", sa.Integer(), nullable=True))
    op.add_column("tasks", sa.Column("confirmation_allowed_actions", sa.JSON(), nullable=True))
    op.add_column("tasks", sa.Column("confirmation_created_at", _DT, nullable=True))
    op.add_column("tasks", sa.Column("confirmation_answered_at", _DT, nullable=True))
    op.add_column("tasks", sa.Column("confirmation_answer", _TEXT, nullable=True))
    op.create_unique_constraint(
        "uq_tasks_source_proposal", "tasks", ["identity_id", "source_proposal_id"]
    )

    # Chat drafts keep their old behaviour. Inbox drafts have no chat session.
    op.add_column(
        "task_drafts",
        sa.Column("source_kind", sa.String(length=16), nullable=False, server_default="chat"),
    )
    op.add_column("task_drafts", sa.Column("owner_user_id", sa.String(length=64), nullable=True))
    op.add_column("task_drafts", sa.Column("batch_id", sa.String(length=32), nullable=True))
    op.add_column("task_drafts", sa.Column("proposal_id", sa.String(length=32), nullable=True))
    op.alter_column("task_drafts", "session_id", existing_type=sa.String(length=32), nullable=True)
    op.alter_column(
        "task_drafts", "source_chat_run_id", existing_type=sa.String(length=32), nullable=True
    )

    op.create_table(
        "inbox_sources",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("owner_user_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, default=True),
        sa.Column("fixture_config", sa.JSON(), nullable=False, default=dict),
        sa.Column("version", sa.Integer(), nullable=False, default=1),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "identity_id", "owner_user_id", "kind", "name", name="uq_inbox_sources_scope"
        ),
    )
    _scoped_index("ix_inbox_sources_owner", "inbox_sources", ["kind", "enabled"])

    op.create_table(
        "inbox_events",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("owner_user_id", sa.String(length=64), nullable=False),
        sa.Column("source_instance_id", sa.String(length=32), nullable=False),
        sa.Column("external_event_id", sa.String(length=191), nullable=False),
        sa.Column("chat_id", sa.String(length=191), nullable=False, default=""),
        sa.Column("thread_id", sa.String(length=191), nullable=False, default=""),
        sa.Column("sender_id", sa.String(length=191), nullable=False, default=""),
        sa.Column("text", _TEXT, nullable=False),
        sa.Column("text_bytes", sa.Integer(), nullable=False, default=0),
        sa.Column("priority", sa.String(length=8), nullable=False),
        sa.Column("triage_reason", sa.String(length=191), nullable=False),
        # pending | processing | processed | ignored | failed
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("batch_id", sa.String(length=32), nullable=True),
        sa.Column("truncated", sa.Boolean(), nullable=False, default=False),
        sa.Column("occurred_at", _DT, nullable=False),
        sa.Column("received_at", _DT, nullable=False),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "identity_id",
            "owner_user_id",
            "source_instance_id",
            "external_event_id",
            name="uq_inbox_events_external",
        ),
    )
    op.create_index(
        "ix_inbox_events_queue",
        "inbox_events",
        ["identity_id", "owner_user_id", "source_instance_id", "priority", "status", "received_at", "id"],
    )
    op.create_index("ix_inbox_events_batch", "inbox_events", ["identity_id", "batch_id"])

    op.create_table(
        "inbox_batches",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("owner_user_id", sa.String(length=64), nullable=False),
        sa.Column("source_instance_id", sa.String(length=32), nullable=False),
        sa.Column("priority", sa.String(length=8), nullable=False),
        sa.Column("thread_id", sa.String(length=191), nullable=False, default=""),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("active_attempt", sa.Integer(), nullable=False, default=1),
        sa.Column("attempt_count", sa.Integer(), nullable=False, default=1),
        sa.Column("next_retry_at", _DT, nullable=True),
        sa.Column("input_cutoff", _DT, nullable=False),
        sa.Column("processor_version", sa.String(length=64), nullable=False),
        sa.Column("input_digest", sa.String(length=64), nullable=False, default=""),
        sa.Column("started_at", _DT, nullable=False),
        sa.Column("finished_at", _DT, nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.String(length=255), nullable=True),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_inbox_batches_retry",
        "inbox_batches",
        ["identity_id", "owner_user_id", "status", "next_retry_at", "id"],
    )

    op.create_table(
        "inbox_batch_events",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("owner_user_id", sa.String(length=64), nullable=False),
        sa.Column("batch_id", sa.String(length=32), nullable=False),
        sa.Column("event_id", sa.String(length=32), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("created_at", _DT, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("identity_id", "event_id", name="uq_inbox_batch_events_event"),
        sa.UniqueConstraint("batch_id", "ordinal", name="uq_inbox_batch_events_ordinal"),
    )
    op.create_index("ix_inbox_batch_events_batch", "inbox_batch_events", ["identity_id", "batch_id", "ordinal"])

    op.create_table(
        "inbox_background_runs",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("owner_user_id", sa.String(length=64), nullable=False),
        sa.Column("purpose", sa.String(length=24), nullable=False),
        sa.Column("batch_id", sa.String(length=32), nullable=True),
        sa.Column("action_id", sa.String(length=32), nullable=True),
        sa.Column("attempt_no", sa.Integer(), nullable=False, default=1),
        sa.Column("runtime_ref", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("cli", sa.String(length=32), nullable=False, default="mock"),
        sa.Column("model", sa.String(length=120), nullable=True),
        sa.Column("environment", sa.String(length=32), nullable=False, default="local"),
        sa.Column("usage_aggregation", sa.String(length=16), nullable=False, default="unknown"),
        sa.Column("input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("output_tokens", sa.BigInteger(), nullable=True),
        sa.Column("cache_read_tokens", sa.BigInteger(), nullable=True),
        sa.Column("cache_write_tokens", sa.BigInteger(), nullable=True),
        sa.Column("usage_source", sa.String(length=64), nullable=True),
        sa.Column("cost", sa.Numeric(18, 8), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=True),
        sa.Column("cost_source", sa.String(length=64), nullable=True),
        sa.Column("is_estimated", sa.Boolean(), nullable=False, default=False),
        sa.Column("price_source", sa.String(length=120), nullable=True),
        sa.Column("price_version", sa.String(length=255), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("started_at", _DT, nullable=False),
        sa.Column("finished_at", _DT, nullable=True),
        sa.Column("cleanup_confirmed", sa.Boolean(), nullable=False, default=False),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("batch_id", "attempt_no", name="uq_inbox_runs_batch_attempt"),
    )
    op.create_index(
        "ix_inbox_runs_active",
        "inbox_background_runs",
        ["identity_id", "owner_user_id", "status", "finished_at"],
    )

    op.create_table(
        "inbox_proposals",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("owner_user_id", sa.String(length=64), nullable=False),
        sa.Column("batch_id", sa.String(length=32), nullable=False),
        sa.Column("proposal_key", sa.String(length=100), nullable=False),
        sa.Column("disposition", sa.String(length=24), nullable=False),
        sa.Column("source_refs", sa.JSON(), nullable=False, default=list),
        sa.Column("payload", sa.JSON(), nullable=False, default=dict),
        sa.Column("explanation", _TEXT, nullable=False),
        sa.Column("summary", _TEXT, nullable=False, default=""),
        sa.Column("validation_result", sa.JSON(), nullable=False, default=dict),
        sa.Column("draft_id", sa.String(length=32), nullable=True),
        sa.Column("task_id", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, default="accepted"),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("batch_id", "proposal_key", name="uq_inbox_proposals_batch_key"),
    )
    op.create_index("ix_inbox_proposals_owner", "inbox_proposals", ["identity_id", "owner_user_id", "created_at"])

    op.create_table(
        "inbox_actions",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("owner_user_id", sa.String(length=64), nullable=False),
        sa.Column("proposal_id", sa.String(length=32), nullable=True),
        sa.Column("task_id", sa.String(length=32), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("idempotency_key", sa.String(length=191), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("target_id", sa.String(length=64), nullable=True),
        sa.Column("expected_version", sa.Integer(), nullable=True),
        sa.Column("policy_id", sa.String(length=64), nullable=True),
        sa.Column("policy_version", sa.String(length=32), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "identity_id", "owner_user_id", "idempotency_key", name="uq_inbox_actions_idempotency"
        ),
    )
    op.create_index("ix_inbox_actions_owner", "inbox_actions", ["identity_id", "owner_user_id", "kind", "created_at"])

    op.create_table(
        "inbox_work_items",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("owner_user_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("detail", _TEXT, nullable=False, default=""),
        # inbox_analysis | inbox_task | inbox_tracking | inbox_rule | human
        sa.Column("source_kind", sa.String(length=24), nullable=False),
        sa.Column("source_proposal_id", sa.String(length=32), nullable=True),
        sa.Column("source_event_ids", sa.JSON(), nullable=False, default=list),
        sa.Column("task_id", sa.String(length=32), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("waiting_reason", _TEXT, nullable=True),
        sa.Column("evidence_refs", sa.JSON(), nullable=False, default=list),
        sa.Column("expected_version", sa.Integer(), nullable=False, default=1),
        sa.Column("resolved_request_id", sa.String(length=64), nullable=True),
        sa.Column("idem_key", sa.String(length=191), nullable=False),
        sa.Column("action_id", sa.String(length=32), nullable=True),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("identity_id", "owner_user_id", "idem_key", name="uq_inbox_work_items_idem"),
    )
    op.create_index(
        "ix_inbox_work_items_owner",
        "inbox_work_items",
        ["identity_id", "owner_user_id", "status", "kind", "created_at"],
    )

    op.create_table(
        "inbox_tracking",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("owner_user_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=32), nullable=False),
        sa.Column("source_proposal_id", sa.String(length=32), nullable=True),
        sa.Column("last_observed_version", sa.Integer(), nullable=False, default=1),
        sa.Column("current_request_id", sa.String(length=64), nullable=True),
        sa.Column("current_request_version", sa.Integer(), nullable=True),
        sa.Column("next_check_at", _DT, nullable=False),
        sa.Column("work_item_id", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, default="active"),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("identity_id", "owner_user_id", "task_id", name="uq_inbox_tracking_task"),
    )
    op.create_index(
        "ix_inbox_tracking_due",
        "inbox_tracking",
        ["identity_id", "owner_user_id", "status", "next_check_at"],
    )

    op.create_table(
        "inbox_advancements",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("owner_user_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=32), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("question_version", sa.Integer(), nullable=False),
        sa.Column("question_fixture_id", sa.String(length=64), nullable=True),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("reason", _TEXT, nullable=False, default=""),
        sa.Column("evidence_refs", sa.JSON(), nullable=False, default=list),
        sa.Column("answer", _TEXT, nullable=True),
        sa.Column("policy_id", sa.String(length=64), nullable=False),
        sa.Column("policy_version", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("action_id", sa.String(length=32), nullable=True),
        sa.Column("run_id", sa.String(length=32), nullable=True),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "identity_id", "owner_user_id", "action_id", name="uq_inbox_advancements_action"
        ),
    )
    op.create_index(
        "ix_inbox_advancements_task",
        "inbox_advancements",
        ["identity_id", "owner_user_id", "task_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_inbox_advancements_task", table_name="inbox_advancements")
    op.drop_table("inbox_advancements")
    op.drop_index("ix_inbox_tracking_due", table_name="inbox_tracking")
    op.drop_table("inbox_tracking")
    op.drop_index("ix_inbox_work_items_owner", table_name="inbox_work_items")
    op.drop_table("inbox_work_items")
    op.drop_index("ix_inbox_actions_owner", table_name="inbox_actions")
    op.drop_table("inbox_actions")
    op.drop_index("ix_inbox_proposals_owner", table_name="inbox_proposals")
    op.drop_table("inbox_proposals")
    op.drop_index("ix_inbox_runs_active", table_name="inbox_background_runs")
    op.drop_table("inbox_background_runs")
    op.drop_index("ix_inbox_batch_events_batch", table_name="inbox_batch_events")
    op.drop_table("inbox_batch_events")
    op.drop_index("ix_inbox_batches_retry", table_name="inbox_batches")
    op.drop_table("inbox_batches")
    op.drop_index("ix_inbox_events_batch", table_name="inbox_events")
    op.drop_index("ix_inbox_events_queue", table_name="inbox_events")
    op.drop_table("inbox_events")
    op.drop_index("ix_inbox_sources_owner", table_name="inbox_sources")
    op.drop_table("inbox_sources")

    op.alter_column(
        "task_drafts", "source_chat_run_id", existing_type=sa.String(length=32), nullable=False
    )
    op.alter_column("task_drafts", "session_id", existing_type=sa.String(length=32), nullable=False)
    op.drop_column("task_drafts", "proposal_id")
    op.drop_column("task_drafts", "batch_id")
    op.drop_column("task_drafts", "owner_user_id")
    op.drop_column("task_drafts", "source_kind")

    op.drop_constraint("uq_tasks_source_proposal", "tasks", type_="unique")
    op.drop_column("tasks", "confirmation_answer")
    op.drop_column("tasks", "confirmation_answered_at")
    op.drop_column("tasks", "confirmation_created_at")
    op.drop_column("tasks", "confirmation_allowed_actions")
    op.drop_column("tasks", "confirmation_expected_version")
    op.drop_column("tasks", "confirmation_snapshot")
    op.drop_column("tasks", "confirmation_question")
    op.drop_column("tasks", "confirmation_type")
    op.drop_column("tasks", "confirmation_request_id")
    op.drop_column("tasks", "version")
    op.drop_column("tasks", "source_proposal_id")
