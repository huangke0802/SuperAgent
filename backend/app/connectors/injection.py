"""Runtime injection of external connectors.

The run preparation stage resolves the connectors the server allows for this
kind of run. A connector is only injected when every condition holds: the
configuration is enabled, the current identity's credential is usable, the
address is allowed and the tool list is not empty.

Nothing here widens the access on its own: there is no fallback to another
identity's credential, to an anonymous connection or to an address that was
not allowed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core.config import Settings, settings as default_settings
from ..mcp.cli import (
    RunCliConfig,
    connector_env,
    connector_server_spec,
    prepare_cli_config,
)
from .config import tool_prefix
from .service import ConnectorSelection, ConnectorService


@dataclass(frozen=True)
class ConnectorInjection:
    """What one run gets: the config file, the env and the granted scope."""

    config: RunCliConfig
    env: dict[str, str]
    # The connector ids and the tool limit this run was granted.
    scope: tuple[dict[str, Any], ...]


def allowed_connector_ids(settings: Settings, kind: str) -> tuple[str, ...]:
    """The server's fixed allow-list for one kind of run.

    An empty list means no connector enters the run at all. The browser never
    chooses this list.
    """
    raw = (
        settings.connector_chat_allowed
        if kind == "chat"
        else settings.connector_task_allowed
    )
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def build_injection(
    workspace: Path,
    identity_id: str,
    actor: str,
    allowed_ids: tuple[str, ...],
    *,
    public_url: str,
    internal_server_name: str = "superagent",
    settings: Settings | None = None,
    service: ConnectorService | None = None,
) -> ConnectorInjection:
    """Resolve the connectors of one run and write their CLI configuration.

    The internal MCP server of lesson 10 keeps its own entry and its own
    namespace; the external connectors are added beside it.
    """
    app_settings = settings or default_settings
    connector_service = service or ConnectorService(app_settings=app_settings)
    selections: list[ConnectorSelection] = connector_service.select_for_run(
        identity_id, actor, allowed_ids
    )
    extra_servers: dict[str, dict[str, object]] = {}
    env: dict[str, str] = {}
    scope: list[dict[str, Any]] = []
    for selection in selections:
        server_key = tool_prefix(selection.connector_id)
        extra_servers[server_key] = connector_server_spec(
            server_key,
            selection.endpoint,
            with_auth=selection.token is not None,
        )
        env.update(
            connector_env(
                server_key,
                selection.token,
                selection.endpoint,
                selection.allowed_tools,
            )
        )
        scope.append(
            {
                "connector_id": selection.connector_id,
                "name": selection.name,
                "config_revision": selection.config_revision,
                "credential_version": selection.credential_version,
                "allowed_tools": list(selection.allowed_tools),
                "remote_tools": list(selection.remote_tools),
            }
        )
    config = prepare_cli_config(
        workspace,
        public_url,
        server_name=internal_server_name,
        extra_servers=extra_servers,
    )
    return ConnectorInjection(config=config, env=env, scope=tuple(scope))
