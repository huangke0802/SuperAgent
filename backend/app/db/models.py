from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.mysql import DATETIME as MYSQL_DATETIME
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.dialects.mysql import TIMESTAMP as MYSQL_TIMESTAMP
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

# MySQL DATETIME has no time zone: values are always written as naive UTC.
_TIMESTAMP = DateTime().with_variant(MYSQL_DATETIME(fsp=6), "mysql")
# Section 14 tenant rows use timezone-aware values. MySQL TIMESTAMP stores UTC
# and converts on read, while SQLite keeps the original aware datetime.
_TZ_TIMESTAMP = DateTime(timezone=True).with_variant(MYSQL_TIMESTAMP(fsp=6), "mysql")
_LONG_TEXT = Text().with_variant(MEDIUMTEXT(), "mysql")


def utc_now() -> datetime:
    """Naive UTC timestamp, matching what MySQL stores."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utc_now_tz() -> datetime:
    """Aware UTC timestamp for section 14 tenant rows."""
    return datetime.now(timezone.utc)


class SystemMetadata(Base):
    __tablename__ = "system_metadata"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(191), nullable=False, unique=True)
    value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


class ChatSession(Base):
    """One chat. Owns its messages, its CLI session reference and its workspace."""

    __tablename__ = "chat_sessions"
    __table_args__ = (
        Index("ix_chat_sessions_identity_created", "identity_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    workspace_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    # idle | running | save_failed | blocked
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="idle")
    current_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    blocked_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    blocked_message: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # CLI session association: CLI type, optional CLI session id, and the
    # environment identity a later turn must match to resume.
    cli_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cli_session_id: Mapped[str | None] = mapped_column(String(191), nullable=True)
    cli_env_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # None | "started": once a CLI has been launched for this chat, later turns
    # must resume it instead of silently starting a second CLI session.
    cli_launch_state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    # Soft lifecycle markers, appended by migration 0007. `status` stays a
    # runtime state and is never overloaded for archive/delete.
    archived_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    # Session-level CLI/provider/model selection, added by migration 0010.
    cli_key: Mapped[str] = mapped_column(String(32), nullable=False, default="local")
    binding_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    model_ref: Mapped[str | None] = mapped_column(String(191), nullable=True)


class ChatRun(Base):
    """One send: a user message, the assistant reply, and one Runtime run."""

    __tablename__ = "chat_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(32), nullable=False, index=True
    )
    user_message_id: Mapped[str] = mapped_column(String(32), nullable=False)
    assistant_message_id: Mapped[str] = mapped_column(String(32), nullable=False)
    config_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)
    runtime_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # pending | running | succeeded | failed | cancelled | timed_out
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Process or container reference. Internal only; never sent to the browser.
    resource_ref: Mapped[str | None] = mapped_column(String(191), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    # Written before the run is handed to the Runtime, and only then. NULL
    # means no CLI can have been started for this run. Appended by migration
    # 0003, so it follows the three lifecycle timestamps.
    submitted_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    # Request identifier from the HTTP turn that created this run. Appended by
    # migration 0006, so it stays last in the model column order.
    request_id: Mapped[str | None] = mapped_column(String(32), nullable=True)


class ChatRunEvent(Base):
    """Normalized trace events of one chat run.

    Only structured metadata is stored: no raw CLI records, tool arguments,
    tool output or model context text.
    """

    __tablename__ = "chat_run_events"
    __table_args__ = (
        UniqueConstraint("run_id", "sequence", name="uq_chat_run_events_run_sequence"),
        Index("ix_chat_run_events_run_sequence", "run_id", "sequence"),
    )

    run_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("chat_runs.id", name="fk_chat_run_events_run"), primary_key=True
    )
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    stream: Mapped[str | None] = mapped_column(String(16), nullable=True)
    error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    final_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    trace: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (
        Index("ix_chat_messages_session_created", "session_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(32), nullable=False)
    run_id: Mapped[str] = mapped_column(String(32), nullable=False)
    # user | assistant
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False, default="")
    # pending | streaming | succeeded | failed | cancelled | timed_out
    # (null for user messages)
    status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
class ChatUsage(Base):
    """Usage of one chat run. Missing values stay null; they are never 0."""

    __tablename__ = "chat_usage"

    run_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    cli: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # cumulative | delta
    aggregation: Mapped[str] = mapped_column(String(16), nullable=False)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cache_read_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cache_write_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cost: Mapped[float | None] = mapped_column(Numeric(18, 8), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    cost_source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    price_source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    price_version: Mapped[str | None] = mapped_column(String(255), nullable=True)


class Task(Base):
    """One queued unit of work. `running` only means it was claimed, never that the CLI runs."""

    __tablename__ = "tasks"
    __table_args__ = (
        Index("ix_tasks_identity_created", "identity_id", "created_at", "id"),
        Index("ix_tasks_status_created", "status", "created_at", "id"),
        UniqueConstraint("identity_id", "source_proposal_id", name="uq_tasks_source_proposal"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    goal: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False)
    acceptance_criteria: Mapped[list[Any]] = mapped_column(JSON, nullable=False)
    # Where the task came from and what it was given. Associations only.
    source_session_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    input_template_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    parent_task_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("tasks.id", name="fk_tasks_parent"), nullable=True
    )
    # queued | running | succeeded | failed | cancelled | interrupted
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # A stop was asked for. The Task stays `running` until the exit is confirmed.
    stop_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # user_cancelled | timeout. The first reason registered is the one kept.
    stop_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    stop_requested_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    # Set once by the Watchdog when the total time limit was reached.
    timeout_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # pending | accepted | changes_requested. Independent of the execution status.
    review_status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    reviewer: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    review_comment: Mapped[str | None] = mapped_column(_LONG_TEXT, nullable=True)
    # Internal: which Worker slot of this instance claimed the task.
    claimed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    # The execution employee frozen at confirmation time. NULL keeps the
    # original platform-default execution path.
    assignee_agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Safe summary of the frozen role/skill/connector/model inputs. The full
    # skill text lives in the task draft snapshot, not in ordinary API output.
    agent_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    source_proposal_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Version and the optional single Inbox proposal that created this Task.
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # Pending clarification of the original Harness. Inbox only reads/answers it
    # through the Task transaction helper; it never starts a second engine.
    confirmation_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    confirmation_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    confirmation_question: Mapped[str | None] = mapped_column(_LONG_TEXT, nullable=True)
    confirmation_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    confirmation_expected_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    confirmation_allowed_actions: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    confirmation_created_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    confirmation_answered_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    confirmation_answer: Mapped[str | None] = mapped_column(_LONG_TEXT, nullable=True)
    # Section 14 project execution provenance. All are server-derived.
    company_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    project_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    workspace_ref: Mapped[str | None] = mapped_column(String(191), nullable=True)
    auth_snapshot_version: Mapped[int | None] = mapped_column(Integer, nullable=True)


class TaskRun(Base):
    """The single execution of a task: exactly one Runtime run, read by one Worker."""

    __tablename__ = "task_runs"
    __table_args__ = (UniqueConstraint("task_id", name="uq_task_runs_task"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tasks.id", name="fk_task_runs_task"), nullable=False
    )
    runtime_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # What the CLI actually returned. Stored as a fact, not as a promise to resume.
    cli_session_ref: Mapped[str | None] = mapped_column(String(191), nullable=True)
    cli: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    environment: Mapped[str] = mapped_column(String(32), nullable=False)
    # Internal only; never sent to the browser.
    workspace_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    config_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    # running | stopping | succeeded | failed | cancelled | interrupted
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    # Set when the Runtime reported `started`: the CLI was launched.
    started_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    # Moved only by new Runtime events. Reminders and polling are not activity.
    last_activity_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    stall_warned_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    result: Mapped[str | None] = mapped_column(_LONG_TEXT, nullable=True)
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # False until the Runtime confirmed the process or container is gone.
    cleanup_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Internal only: the resource to check when cleanup was not confirmed.
    resource_ref: Mapped[str | None] = mapped_column(String(191), nullable=True)


class TaskEvent(Base):
    """Saved output of one run. Worker events and Watchdog reminders share the sequence."""

    __tablename__ = "task_events"
    __table_args__ = (
        UniqueConstraint("task_run_id", "sequence", name="uq_task_events_run_sequence"),
    )

    task_run_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("task_runs.id", name="fk_task_events_run"), primary_key=True
    )
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    # started | output | warning | error | finished
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    content: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False, default="")
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class TaskUsage(Base):
    """Usage of one task run. Missing values stay null; they are never 0."""

    __tablename__ = "task_usage"

    run_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("task_runs.id", name="fk_task_usage_run"), primary_key=True
    )
    cli: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # cumulative | delta | unknown
    aggregation: Mapped[str] = mapped_column(String(16), nullable=False)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cache_read_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cache_write_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cost: Mapped[float | None] = mapped_column(Numeric(18, 8), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    cost_source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    price_source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    price_version: Mapped[str | None] = mapped_column(String(255), nullable=True)


class TaskArtifact(Base):
    """A real regular file the CLI delivered, copied into controlled storage."""

    __tablename__ = "task_artifacts"
    __table_args__ = (Index("ix_task_artifacts_run", "task_run_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    task_run_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("task_runs.id", name="fk_task_artifacts_run"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # code | markdown | text | data | html | binary
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    # Controlled path relative to the artifact root. Internal only.
    storage_path: Mapped[str] = mapped_column(String(512), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class Automation(Base):
    """A saved schedule. It creates ordinary Tasks; it never launches a CLI."""

    __tablename__ = "automations"
    __table_args__ = (
        Index("ix_automations_identity_created", "identity_id", "created_at", "id"),
        Index("ix_automations_due", "enabled", "next_run_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    goal: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False)
    acceptance_criteria: Mapped[list[Any]] = mapped_column(JSON, nullable=False)
    input_template_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    # once | recurring
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    run_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    cron: Mapped[str | None] = mapped_column(String(120), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    next_run_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    overlap_policy: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class AutomationRun(Base):
    """One scheduled point's decision. Created records may point at one Task."""

    __tablename__ = "automations_runs"
    __table_args__ = (
        UniqueConstraint("automation_id", "scheduled_at", name="uq_automation_runs_point"),
        Index("ix_automation_runs_history", "automation_id", "scheduled_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    automation_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("automations.id", name="fk_automation_runs_automation"), nullable=False
    )
    scheduled_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    fired_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    # created | skipped
    result: Mapped[str] = mapped_column(String(16), nullable=False)
    task_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("tasks.id", name="fk_automation_runs_task"), nullable=True
    )
    # A skipped run points at the created record that blocked it. Resolution
    # must target that created record, never the skipped record itself.
    blocking_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reason: Mapped[str | None] = mapped_column(_LONG_TEXT, nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    # Snapshot of what was in force at this scheduled point.
    goal: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False)
    acceptance_criteria: Mapped[list[Any]] = mapped_column(JSON, nullable=False)
    input_template_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    overlap_resolved_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(_LONG_TEXT, nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class Organization(Base):
    """A tenant. Its identity_id is the scope used by all existing data rows."""

    __tablename__ = "organizations"
    __table_args__ = (
        UniqueConstraint("identity_id", name="uq_organizations_identity"),
        UniqueConstraint("slug", name="uq_organizations_slug"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    slug: Mapped[str] = mapped_column(String(32), nullable=False)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    # Section 14 company lifecycle, appended by migration 0016. Legacy rows are active.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")


class User(Base):
    """A login inside one organization. Password hashes are never returned."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("organization_id", "username", name="uq_users_org_username"),
        UniqueConstraint(
            "company_id", "username_normalized", name="uq_users_company_username"
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    organization_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("organizations.id", name="fk_users_organization"),
        nullable=False,
    )
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    # Section 14 columns appended by migration 0016. company_id is explicit on
    # every tenant row; the old organization_id column is kept and backfilled.
    company_id: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    username_normalized: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    display_name: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    email: Mapped[str | None] = mapped_column(String(191), nullable=True)
    company_role: Mapped[str] = mapped_column(String(16), nullable=False, default="member")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    auth_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class AuthSession(Base):
    """A login session. Only the SHA-256 hash of the bearer token is stored."""

    __tablename__ = "auth_sessions"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_auth_sessions_token_hash"),
        Index("ix_auth_sessions_user_expires", "user_id", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("users.id", name="fk_auth_sessions_user"),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    # Section 14 columns appended by migration 0016. The digest mirrors
    # token_hash; legacy rows were backfilled, so it is never NULL.
    token_digest: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    company_id: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    auth_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    csrf_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_activity_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)


class ModelSource(Base):
    """One tenant's model provider configuration. The key is Fernet ciphertext."""

    __tablename__ = "model_sources"
    __table_args__ = (
        UniqueConstraint("identity_id", "name", name="uq_model_sources_identity_name"),
        Index("ix_model_sources_identity_created", "identity_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    preset: Mapped[str] = mapped_column(String(32), nullable=False)
    cli_label: Mapped[str] = mapped_column(String(64), nullable=False)
    base_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    models_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    # Fernet token only. Plaintext keys are never persisted or logged.
    api_key_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    selected_model_id: Mapped[str | None] = mapped_column(String(191), nullable=True)
    last_fetched_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    # A fixed, sanitized message. Upstream bodies are never stored.
    last_error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class ModelCatalog(Base):
    """The last successful model-list snapshot of one source."""

    __tablename__ = "model_catalog"
    __table_args__ = (
        UniqueConstraint("source_id", "model_id", name="uq_model_catalog_source_model"),
        Index("ix_model_catalog_source_model", "source_id", "model_id"),
        Index("ix_model_catalog_identity_source", "identity_id", "source_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("model_sources.id", name="fk_model_catalog_source", ondelete="CASCADE"),
        nullable=False,
    )
    model_id: Mapped[str] = mapped_column(String(191), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    context_length: Mapped[int | None] = mapped_column(Integer, nullable=True)
    supports_reasoning: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    checked_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class CliEngine(Base):
    """A globally installed CLI program. Relay APIs are never CLI engines."""

    __tablename__ = "cli_engines"
    __table_args__ = (UniqueConstraint("key", name="uq_cli_engines_key"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    key: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str] = mapped_column(String(64), nullable=False)
    program: Mapped[str] = mapped_column(String(120), nullable=False)
    install_command: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False, default="")
    version_command: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    config_home_env: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    config_dir: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    headless_template: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False, default="")
    output_format: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    supports_resume: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    adapter: Mapped[str] = mapped_column(String(32), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class CliInstallation(Base):
    """Last installation check for one CLI engine, global to the deployment."""

    __tablename__ = "cli_installations"
    __table_args__ = (UniqueConstraint("cli_key", name="uq_cli_installations_cli_key"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    cli_key: Mapped[str] = mapped_column(String(32), nullable=False)
    installed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    version: Mapped[str | None] = mapped_column(String(255), nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(255), nullable=True)


class ModelProvider(Base):
    """An official API or a relay endpoint. Not a CLI program."""

    __tablename__ = "model_providers"
    __table_args__ = (
        UniqueConstraint("identity_id", "name", name="uq_model_providers_identity_name"),
        Index("ix_model_providers_identity_created", "identity_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    vendor: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    protocol: Mapped[str] = mapped_column(String(32), nullable=False)
    base_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    models_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    # Fernet ciphertext only; the mask is derived before persistence.
    api_key_cipher: Mapped[str] = mapped_column(Text, nullable=False)
    api_key_masked: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    model_source: Mapped[str] = mapped_column(String(16), nullable=False, default="auto")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    last_checked_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class ProviderModel(Base):
    """One callable model of a provider. `call_id` may be blank for relays."""

    __tablename__ = "provider_models"
    __table_args__ = (
        UniqueConstraint("provider_id", "call_name", name="uq_provider_models_provider_call"),
        Index("ix_provider_models_identity_provider", "identity_id", "provider_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    provider_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("model_providers.id", name="fk_provider_models_provider", ondelete="CASCADE"),
        nullable=False,
    )
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    call_name: Mapped[str] = mapped_column(String(191), nullable=False)
    call_id: Mapped[str] = mapped_column(String(191), nullable=False, default="")
    display_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    context_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    capabilities_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    checked_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)


class CliProviderBinding(Base):
    """Which provider a CLI uses, and which model it defaults to."""

    __tablename__ = "cli_provider_bindings"
    __table_args__ = (
        UniqueConstraint(
            "identity_id", "cli_key", "provider_id", name="uq_cli_provider_bindings_scope"
        ),
        Index("ix_cli_provider_bindings_identity_cli", "identity_id", "cli_key"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    cli_key: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("model_providers.id", name="fk_cli_provider_bindings_provider", ondelete="CASCADE"),
        nullable=False,
    )
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    default_model_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class TaskDraftRecord(Base):
    """A confirmed-then-consumed task proposal produced by one chat run."""

    __tablename__ = "task_drafts"
    __table_args__ = (
        Index("ix_task_drafts_identity_created", "identity_id", "created_at", "id"),
        Index("ix_task_drafts_session", "identity_id", "session_id", "created_at"),
        UniqueConstraint("task_id", name="uq_task_drafts_task"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    session_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_chat_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    consuming_chat_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    goal: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False)
    acceptance_criteria: Mapped[list[Any]] = mapped_column(JSON, nullable=False)
    input_template_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # pending | confirmed | consumed | cancelled | expired
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    task_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # SHA-256 of the validated draft fields; never a credential.
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    confirmed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    # Appended by migration 0013: the optional execution agent frozen when the
    # SuperAgent proposes the task, and a safe role/skill/connector summary.
    assignee_agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agent_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Appended by migration 0015. chat keeps the original required-session
    # contract; inbox has no chat run and carries its own owner and batch.
    source_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="chat")
    owner_user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    batch_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    proposal_id: Mapped[str | None] = mapped_column(String(32), nullable=True)


class McpRunGrant(Base):
    """One short-lived MCP credential for one chat run. Only its hash is stored."""

    __tablename__ = "mcp_run_grants"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_mcp_run_grants_token_hash"),
        Index("ix_mcp_run_grants_run", "chat_run_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    session_id: Mapped[str] = mapped_column(String(32), nullable=False)
    chat_run_id: Mapped[str] = mapped_column(String(32), nullable=False)
    allowed_tools: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    draft_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    # task | agent. The type is fixed by the server-side continuation, never by
    # a tool argument; it decides which single confirm tool may be used.
    # Appended by migration 0011, so it stays last in the model column order.
    draft_type: Mapped[str] = mapped_column(String(16), nullable=False, default="task")


class Skill(Base):
    """A tenant's stored skill text. Never executed or loaded automatically."""

    __tablename__ = "skills"
    __table_args__ = (
        Index("ix_skills_identity_created", "identity_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    content: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)


class McpAuditLog(Base):
    """Metadata only: no prompt text, draft body, tool output or credential."""

    __tablename__ = "mcp_audit_logs"
    __table_args__ = (
        Index("ix_mcp_audit_logs_identity_created", "identity_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    chat_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    draft_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    task_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    result_category: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class Integration(Base):
    """Company-wide settings for one outside application.

    Secret values are Fernet ciphertext produced by the connector crypto
    module; the browser only ever receives `set=true`, never the plaintext or
    the ciphertext. System connector rows are generated from these settings.
    """

    __tablename__ = "integrations"
    __table_args__ = (
        UniqueConstraint("identity_id", "key", name="uq_integrations_identity_key"),
        Index("ix_integrations_identity", "identity_id", "key"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    values: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class Connector(Base):
    """An external MCP server definition. No credential is stored in this table.

    The service address, the enabled state and the tool allow-list are shared
    by the whole tenant; each employee's own token lives in
    `connector_credentials`. `config_revision` increases on every change of the
    shared configuration so that a stale test result can be recognised.
    """

    __tablename__ = "connectors"
    __table_args__ = (
        Index("ix_connectors_identity_created", "identity_id", "created_at", "id"),
        UniqueConstraint("identity_id", "name", name="uq_connectors_identity_name"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    # Only `streamable_http` is implemented in this course.
    protocol: Mapped[str] = mapped_column(String(32), nullable=False)
    endpoint: Mapped[str] = mapped_column(String(1000), nullable=False)
    # none | personal_token
    auth_method: Mapped[str] = mapped_column(String(32), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Tool names this connector may ever expose. Empty means "not chosen yet".
    allowed_tools: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    # Monotonic. Bumped by every change of the shared configuration.
    config_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)


class ConnectorCredential(Base):
    """One employee's credential for one connector. Only ciphertext is stored.

    The row is unique per (connector, owner). `credential_version` increases on
    every replacement and never repeats, so a revoked version can never be
    reused. Revocation deletes the ciphertext; the version counter stays.
    """

    __tablename__ = "connector_credentials"
    __table_args__ = (
        UniqueConstraint(
            "connector_id", "owner", name="uq_connector_credentials_connector_owner"
        ),
        Index("ix_connector_credentials_owner", "identity_id", "owner"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    connector_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("connectors.id", name="fk_connector_credentials_connector"), nullable=False
    )
    # The owner is a tenant identity, never a value taken from the request body.
    owner: Mapped[str] = mapped_column(String(64), nullable=False)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # Fernet ciphertext. Never returned by any endpoint.
    token_cipher: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False)
    # A masked hint for the page, never a reversible part of the token.
    account_hint: Mapped[str | None] = mapped_column(String(191), nullable=True)
    credential_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)


class ConnectorTest(Base):
    """The outcome of one connection test for one (actor, revision) pair.

    Only a safe tool summary is stored: names, descriptions and input schemas.
    No token, no tool arguments and no tool output ever reaches this table.
    """

    __tablename__ = "connector_tests"
    __table_args__ = (
        Index("ix_connector_tests_connector_actor", "connector_id", "actor", "created_at"),
        Index("ix_connector_tests_identity_created", "identity_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    connector_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("connectors.id", name="fk_connector_tests_connector"), nullable=False
    )
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # The identity that ran the test. Results are never shared between people.
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    # The configuration version and the credential version this test was made against.
    config_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    credential_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # untested | available | authorization_required | unreachable | protocol_error
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    # A safe, code-like category. Never the third party's response body.
    error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Names, descriptions and input schemas of the discovered tools.
    discovered_tools: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    # How many of the allowed tools are actually callable.
    usable_tool_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # SDK, protocol and server versions. Useful to explain a protocol mismatch.
    sdk_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    protocol_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    server_name: Mapped[str | None] = mapped_column(String(191), nullable=True)
    server_version: Mapped[str | None] = mapped_column(String(191), nullable=True)
    checked_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class InboxSource(Base):
    """A server-registered source instance. The browser never registers one."""

    __tablename__ = "inbox_sources"
    __table_args__ = (
        UniqueConstraint(
            "identity_id", "owner_user_id", "kind", "name", name="uq_inbox_sources_scope"
        ),
        Index("ix_inbox_sources_owner", "identity_id", "owner_user_id", "kind", "enabled"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    fixture_config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class InboxEvent(Base):
    """One normalized, tenant-scoped message. Raw text is only shown to its owner."""

    __tablename__ = "inbox_events"
    __table_args__ = (
        UniqueConstraint(
            "identity_id",
            "owner_user_id",
            "source_instance_id",
            "external_event_id",
            name="uq_inbox_events_external",
        ),
        Index(
            "ix_inbox_events_queue",
            "identity_id",
            "owner_user_id",
            "source_instance_id",
            "priority",
            "status",
            "received_at",
            "id",
        ),
        Index("ix_inbox_events_batch", "identity_id", "batch_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_instance_id: Mapped[str] = mapped_column(String(32), nullable=False)
    external_event_id: Mapped[str] = mapped_column(String(191), nullable=False)
    chat_id: Mapped[str] = mapped_column(String(191), nullable=False, default="")
    thread_id: Mapped[str] = mapped_column(String(191), nullable=False, default="")
    sender_id: Mapped[str] = mapped_column(String(191), nullable=False, default="")
    text: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False)
    text_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    priority: Mapped[str] = mapped_column(String(8), nullable=False)
    triage_reason: Mapped[str] = mapped_column(String(191), nullable=False)
    # pending | processing | processed | ignored | failed
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    batch_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    occurred_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    received_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class InboxBatch(Base):
    """A fixed set of events; retries never change its membership."""

    __tablename__ = "inbox_batches"
    __table_args__ = (
        Index(
            "ix_inbox_batches_retry",
            "identity_id",
            "owner_user_id",
            "status",
            "next_retry_at",
            "id",
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_instance_id: Mapped[str] = mapped_column(String(32), nullable=False)
    priority: Mapped[str] = mapped_column(String(8), nullable=False)
    thread_id: Mapped[str] = mapped_column(String(191), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    active_attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    next_retry_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    input_cutoff: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    processor_version: Mapped[str] = mapped_column(String(64), nullable=False)
    input_digest: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    started_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class InboxBatchEvent(Base):
    __tablename__ = "inbox_batch_events"
    __table_args__ = (
        UniqueConstraint("identity_id", "event_id", name="uq_inbox_batch_events_event"),
        UniqueConstraint("batch_id", "ordinal", name="uq_inbox_batch_events_ordinal"),
        Index("ix_inbox_batch_events_batch", "identity_id", "batch_id", "ordinal"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    batch_id: Mapped[str] = mapped_column(String(32), nullable=False)
    event_id: Mapped[str] = mapped_column(String(32), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class InboxBackgroundRun(Base):
    """A purpose-scoped Runtime run. Internal references are never returned to the API."""

    __tablename__ = "inbox_background_runs"
    __table_args__ = (
        UniqueConstraint("batch_id", "attempt_no", name="uq_inbox_runs_batch_attempt"),
        Index(
            "ix_inbox_runs_active",
            "identity_id",
            "owner_user_id",
            "status",
            "finished_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    purpose: Mapped[str] = mapped_column(String(24), nullable=False)
    batch_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    action_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    runtime_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    cli: Mapped[str] = mapped_column(String(32), nullable=False, default="mock")
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    environment: Mapped[str] = mapped_column(String(32), nullable=False, default="local")
    usage_aggregation: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    input_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cache_read_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cache_write_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    usage_source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cost: Mapped[float | None] = mapped_column(Numeric(18, 8), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    cost_source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    price_source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    price_version: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    cleanup_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class InboxProposal(Base):
    __tablename__ = "inbox_proposals"
    __table_args__ = (
        UniqueConstraint("batch_id", "proposal_key", name="uq_inbox_proposals_batch_key"),
        Index("ix_inbox_proposals_owner", "identity_id", "owner_user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    batch_id: Mapped[str] = mapped_column(String(32), nullable=False)
    proposal_key: Mapped[str] = mapped_column(String(100), nullable=False)
    disposition: Mapped[str] = mapped_column(String(24), nullable=False)
    source_refs: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    explanation: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False)
    summary: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False, default="")
    validation_result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    draft_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    task_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="accepted")
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class InboxAction(Base):
    __tablename__ = "inbox_actions"
    __table_args__ = (
        UniqueConstraint(
            "identity_id", "owner_user_id", "idempotency_key", name="uq_inbox_actions_idempotency"
        ),
        Index("ix_inbox_actions_owner", "identity_id", "owner_user_id", "kind", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    proposal_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    task_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(191), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expected_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    policy_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    policy_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class InboxWorkItem(Base):
    __tablename__ = "inbox_work_items"
    __table_args__ = (
        UniqueConstraint(
            "identity_id", "owner_user_id", "idem_key", name="uq_inbox_work_items_idem"
        ),
        Index(
            "ix_inbox_work_items_owner",
            "identity_id",
            "owner_user_id",
            "status",
            "kind",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    detail: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False, default="")
    source_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    source_proposal_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_event_ids: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    task_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    waiting_reason: Mapped[str | None] = mapped_column(_LONG_TEXT, nullable=True)
    evidence_refs: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    expected_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    resolved_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idem_key: Mapped[str] = mapped_column(String(191), nullable=False)
    action_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class InboxTracking(Base):
    __tablename__ = "inbox_tracking"
    __table_args__ = (
        UniqueConstraint("identity_id", "owner_user_id", "task_id", name="uq_inbox_tracking_task"),
        Index(
            "ix_inbox_tracking_due",
            "identity_id",
            "owner_user_id",
            "status",
            "next_check_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    task_id: Mapped[str] = mapped_column(String(32), nullable=False)
    source_proposal_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_observed_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    current_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    current_request_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    next_check_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    work_item_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class InboxAdvancement(Base):
    """One deterministic advancement attempt and its auditable decision."""

    __tablename__ = "inbox_advancements"
    __table_args__ = (
        UniqueConstraint(
            "identity_id", "owner_user_id", "action_id", name="uq_inbox_advancements_action"
        ),
        Index(
            "ix_inbox_advancements_task",
            "identity_id",
            "owner_user_id",
            "task_id",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    identity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    task_id: Mapped[str] = mapped_column(String(32), nullable=False)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    question_version: Mapped[int] = mapped_column(Integer, nullable=False)
    question_fixture_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False, default="")
    evidence_refs: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    answer: Mapped[str | None] = mapped_column(_LONG_TEXT, nullable=True)
    policy_id: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    action_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIMESTAMP, nullable=False)


class Agent(Base):
    """A collaboration resource. Personal SuperAgents are private by design."""

    __tablename__ = "agents"
    __table_args__ = (
        UniqueConstraint("personal_key", name="uq_agents_personal_key"),
        UniqueConstraint("lead_project_id", name="uq_agents_lead_project"),
        Index("ix_agents_company_owner", "company_id", "owner_user_id", "kind"),
        Index("ix_agents_company_project", "company_id", "project_id", "deleted_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="standard")
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    role_description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    persona: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False, default="")
    avatar_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    model_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="default")
    execution_config_ref: Mapped[str | None] = mapped_column(String(191), nullable=True)
    agent_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    skill_ids: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    connector_refs: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    current_session_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    project_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lead_project_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    scope_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    personal_key: Mapped[str | None] = mapped_column(String(191), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    deleted_at: Mapped[datetime | None] = mapped_column(_TZ_TIMESTAMP, nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


class AgentMember(Base):
    __tablename__ = "agent_members"
    __table_args__ = (
        UniqueConstraint("company_id", "agent_id", "user_id", name="uq_agent_members_scope"),
        Index("ix_agent_members_user", "company_id", "user_id", "active"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(32), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    added_by: Mapped[str] = mapped_column(String(64), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    joined_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


class AgentInvite(Base):
    __tablename__ = "agent_invites"
    __table_args__ = (
        UniqueConstraint("active_key", name="uq_agent_invites_active"),
        Index("ix_agent_invites_agent_status", "company_id", "agent_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(32), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    invitee_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    scope_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    active_key: Mapped[str | None] = mapped_column(String(191), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)
    owner_confirmed_at: Mapped[datetime | None] = mapped_column(_TZ_TIMESTAMP, nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(_TZ_TIMESTAMP, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint("lead_agent_id", name="uq_projects_lead_agent"),
        Index("ix_projects_company_owner_status", "company_id", "owner_user_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    lead_agent_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    archived_at: Mapped[datetime | None] = mapped_column(_TZ_TIMESTAMP, nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


class ProjectMember(Base):
    __tablename__ = "project_members"
    __table_args__ = (
        UniqueConstraint("company_id", "project_id", "user_id", name="uq_project_members_scope"),
        Index("ix_project_members_user", "company_id", "user_id", "active"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    project_id: Mapped[str] = mapped_column(String(32), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    added_by: Mapped[str] = mapped_column(String(64), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    joined_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


class ProjectInvite(Base):
    __tablename__ = "project_invites"
    __table_args__ = (
        UniqueConstraint("active_key", name="uq_project_invites_active"),
        Index("ix_project_invites_project_status", "company_id", "project_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    project_id: Mapped[str] = mapped_column(String(32), nullable=False)
    inviter_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    invitee_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    scope_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    active_key: Mapped[str | None] = mapped_column(String(191), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(_TZ_TIMESTAMP, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


class ProjectAgent(Base):
    __tablename__ = "project_agents"
    __table_args__ = (
        UniqueConstraint("company_id", "project_id", "agent_id", name="uq_project_agents_scope"),
        UniqueConstraint("agent_id", name="uq_project_agents_agent"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    project_id: Mapped[str] = mapped_column(String(32), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(32), nullable=False)
    added_by: Mapped[str] = mapped_column(String(64), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


class ProjectBrief(Base):
    __tablename__ = "project_briefs"
    __table_args__ = (UniqueConstraint("company_id", "project_id", name="uq_project_briefs_scope"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    project_id: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False, default="")
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


class ProjectMemory(Base):
    __tablename__ = "project_memories"
    __table_args__ = (Index("ix_project_memories_project", "company_id", "project_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    project_id: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    content: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False)
    source: Mapped[str] = mapped_column(String(191), nullable=False, default="member")
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


class ProjectRepo(Base):
    __tablename__ = "project_repos"
    __table_args__ = (Index("ix_project_repos_project", "company_id", "project_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    project_id: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    default_branch: Mapped[str] = mapped_column(String(120), nullable=False, default="main")
    purpose: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


class ProjectFile(Base):
    __tablename__ = "project_files"
    __table_args__ = (Index("ix_project_files_project", "company_id", "project_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    project_id: Mapped[str] = mapped_column(String(32), nullable=False)
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    description: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    repo_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


class ProjectItem(Base):
    __tablename__ = "project_items"
    __table_args__ = (
        UniqueConstraint(
            "company_id", "project_id", "kind", "item_id", name="uq_project_items_scope"
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    project_id: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    item_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


class WorkspaceRef(Base):
    __tablename__ = "workspace_refs"
    __table_args__ = (
        Index("ix_workspace_refs_scope", "company_id", "scope_type", "scope_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(32), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    root_ref: Mapped[str] = mapped_column(String(191), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


class CliStateBinding(Base):
    __tablename__ = "cli_state_bindings"
    __table_args__ = (
        UniqueConstraint(
            "company_id", "agent_id", "session_id", "actor", name="uq_cli_state_binding_scope"
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(32), nullable=False)
    session_id: Mapped[str] = mapped_column(String(32), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    cli_key: Mapped[str] = mapped_column(String(32), nullable=False)
    config_ref: Mapped[str] = mapped_column(String(191), nullable=False, default="")
    scope_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    auth_digest: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    state_ref: Mapped[str] = mapped_column(String(191), nullable=False, default="")
    message_cursor: Mapped[str] = mapped_column(String(191), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


class RequestIdempotency(Base):
    __tablename__ = "request_idempotency"
    __table_args__ = (
        UniqueConstraint(
            "company_id", "actor_id", "scope", "request_id", name="uq_request_idempotency_scope"
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    scope: Mapped[str] = mapped_column(String(64), nullable=False)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(_TZ_TIMESTAMP, nullable=False)


