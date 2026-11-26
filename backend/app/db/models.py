from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
DateTime,
    Index,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.mysql import DATETIME as MYSQL_DATETIME
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

# MySQL DATETIME has no time zone: values are always written as naive UTC.
_TIMESTAMP = DateTime().with_variant(MYSQL_DATETIME(fsp=6), "mysql")
_LONG_TEXT = Text().with_variant(MEDIUMTEXT(), "mysql")


def utc_now() -> datetime:
    """Naive UTC timestamp, matching what MySQL stores."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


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
    # Written before the run is handed to the Runtime, and only then. NULL
    # means no CLI can have been started for this run.
    submitted_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(_TIMESTAMP, nullable=True)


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
