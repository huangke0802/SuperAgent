"""Server-side configuration for the teaching Inbox.

Nothing here is taken from an HTTP request: the source, owner, priorities,
fixtures and the two default-closed policies are fixed by the deployment.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..auth.context import identity_for
from ..core.config import Settings
from ..runtime.config import RuntimeConfig

POLICY_ID = "advance_mock_clarification"
POLICY_VERSION = "1"
PROCESSOR_VERSION = "inbox-13-v1"
AUTO_RULE_ID = "mock_readonly_summary"
AUTO_RULE_VERSION = "1"

DEFAULT_FIXTURES: dict[str, dict[str, object]] = {
    "membership_alert": {
        "priority": "P1",
        "direct": True,
        "urgent": False,
        "directed_to": "owner",
        "thread_id": "membership-reminder",
        "text": "会员到期提醒没有发送，请排查",
        "reason": "private_message_to_current_owner",
    },
    "repro_steps": {
        "priority": "P1",
        "direct": True,
        "urgent": False,
        "directed_to": "owner",
        "thread_id": "membership-reminder",
        "text": "补充复现步骤：到期当天 09:00 未触发提醒",
        "reason": "private_message_to_current_owner",
    },
    "test_reference": {
        "priority": "P1",
        "direct": True,
        "urgent": False,
        "directed_to": "owner",
        "thread_id": "membership-reminder",
        "text": "受控测试资料引用：criteria_id=C1，按已确认清单 C1 检查",
        "reason": "explicit_mention_of_current_owner",
    },
    "ack": {
        "priority": "IGNORE",
        "direct": False,
        "urgent": False,
        "thread_id": "membership-reminder",
        "text": "收到，谢谢",
        "reason": "registered_simple_acknowledgement",
    },
    "noise": {
        "priority": "IGNORE",
        "direct": False,
        "urgent": False,
        "thread_id": "mock-noise",
        "text": "[教学噪声] 这是一条不会进入分析的 Mock 消息",
        "reason": "registered_mock_noise",
    },
    "urgent_other": {
        "priority": "P2",
        "direct": False,
        "urgent": True,
        "directed_to": "another_owner",
        "thread_id": "other-group",
        "text": "另一个群里的紧急词测试消息",
        "reason": "not_directed_to_current_owner",
    },
    "followup": {
        "priority": "P1",
        "direct": True,
        "urgent": False,
        "directed_to": "owner",
        "thread_id": "membership-reminder",
        "text": "同线程追问：目前修复进度如何？",
        "reason": "trusted_thread_followup",
    },
    "compensation": {
        "priority": "P1",
        "direct": True,
        "urgent": False,
        "directed_to": "owner",
        "thread_id": "membership-reminder",
        "text": "要不要给受影响会员补偿？",
        "reason": "business_decision_needs_human",
    },
}

DEFAULT_CLARIFICATIONS: dict[str, dict[str, object]] = {
    "C1": {
        "question_fixture_id": "C1",
        "materials": {"criteria_id": "C1"},
        "answer_value": "按已确认清单 C1 检查",
        "allowed_evidence_refs": ["criteria_id=C1"],
    }
}


def default_fixture_config() -> dict[str, object]:
    return {"fixtures": DEFAULT_FIXTURES, "clarifications": DEFAULT_CLARIFICATIONS}


@dataclass(frozen=True)
class InboxConfig:
    default_identity_id: str
    default_owner_user_id: str
    agent_id: str
    adapter: str
    environment: str
    model_id: str | None
    workspace_root: Path
    timeout_seconds: float
    scan_seconds: float
    track_seconds: float
    p1_waiting_duration: float
    p2_waiting_duration: float
    max_batch_events: int
    max_batch_bytes: int
    max_text_bytes: int
    max_attempts: int
    retry_backoffs: tuple[float, ...]
    draft_ttl_seconds: float
    mock_enabled: bool
    auto_create_enabled: bool
    advancement_enabled: bool
    max_advancements_per_day: int

    @property
    def identity_id(self) -> str:
        return identity_for(self.default_identity_id)


def inbox_config_from(settings: Settings, runtime: RuntimeConfig) -> InboxConfig:
    backoffs = tuple(
        float(item.strip())
        for item in settings.inbox_retry_backoff_seconds.split(",")
        if item.strip()
    )
    return InboxConfig(
        default_identity_id=settings.chat_identity_id,
        default_owner_user_id=settings.chat_identity_id,
        agent_id=settings.chat_agent_id,
        adapter=runtime.adapter_name,
        environment=runtime.environment_name,
        model_id=None,
        workspace_root=runtime.workspace_root,
        timeout_seconds=float(runtime.timeout_seconds),
        scan_seconds=float(settings.inbox_scan_interval_seconds),
        track_seconds=float(settings.inbox_track_interval_seconds),
        p1_waiting_duration=float(settings.inbox_p1_waiting_duration_seconds),
        p2_waiting_duration=float(settings.inbox_p2_waiting_duration_seconds),
        max_batch_events=int(settings.inbox_max_batch_events),
        max_batch_bytes=int(settings.inbox_max_batch_bytes),
        max_text_bytes=int(settings.inbox_max_text_bytes),
        max_attempts=int(settings.inbox_max_attempts),
        retry_backoffs=backoffs or (60.0, 300.0),
        draft_ttl_seconds=float(settings.inbox_draft_ttl_seconds),
        mock_enabled=bool(settings.inbox_mock_enabled),
        auto_create_enabled=bool(settings.inbox_auto_create_enabled),
        advancement_enabled=bool(settings.inbox_advancement_enabled),
        max_advancements_per_day=int(settings.inbox_max_advancements_per_day),
    )
