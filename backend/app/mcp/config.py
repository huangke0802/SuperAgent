from __future__ import annotations

from dataclasses import dataclass

from mcp.server.transport_security import TransportSecuritySettings

from ..core.config import Settings

DISCUSSION_TOOLS: tuple[str, ...] = ("prepare_task", "list_tasks", "get_task")
CONFIRM_TOOLS: tuple[str, ...] = ("create_task",)
ALL_TOOLS: tuple[str, ...] = DISCUSSION_TOOLS + CONFIRM_TOOLS


@dataclass(frozen=True)
class McpConfig:
    grant_ttl_seconds: float
    draft_ttl_seconds: float
    public_url: str
    transport_security: TransportSecuritySettings


def _csv(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


def mcp_config_from(settings: Settings) -> McpConfig:
    hosts = _csv(settings.mcp_allowed_hosts) or ("127.0.0.1:*", "localhost:*")
    origins = _csv(settings.mcp_allowed_origins) or ("http://127.0.0.1:*", "http://localhost:*")
    return McpConfig(
        grant_ttl_seconds=float(settings.mcp_grant_ttl_seconds),
        draft_ttl_seconds=float(settings.mcp_draft_ttl_seconds),
        public_url=settings.mcp_public_url.rstrip("/") + "/",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=list(hosts),
            allowed_origins=list(origins),
        ),
    )
