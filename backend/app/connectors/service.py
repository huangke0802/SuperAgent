"""The connector service: configuration, personal authorization and testing.

Reading, managing and using a connector are three different checks. The
managing identity may configure and test; the running identity may only use a
connector that is enabled, authorised and allowed for this run.

No token ever leaves this module in plaintext except the single value handed
to one run's process environment.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select

from ..core.config import Settings, settings as default_settings
from ..db import session as db_session
from ..db.models import Connector, utc_now
from . import storage
from .config import (
    AUTH_METHODS,
    AUTH_NONE,
    AUTH_PERSONAL_TOKEN,
    MAX_ALLOWED_TOOLS,
    MAX_DESCRIPTION_CHARS,
    MAX_NAME_CHARS,
    PROTOCOL_STREAMABLE_HTTP,
    RESERVED_NAMES,
    ConnectorConfig,
    check_endpoint,
    connector_config_from,
    resolves_to_forbidden_address,
    valid_tool_name,
)
from .crypto import account_hint, decrypt_token, encrypt_token
from .discovery import (
    STATUS_AVAILABLE,
    STATUS_AUTHORIZATION_REQUIRED,
    DiscoveryResult,
    discover_tools,
    tool_summaries,
)
from .errors import ConnectorError

# The status a connector shows before it was ever tested.
STATUS_UNTESTED = "untested"
# The status shown when the configuration or the credential changed since the
# last test.
STATUS_STALE = "stale"
# The status shown for a disabled connector.
STATUS_DISABLED = "disabled"


@dataclass(frozen=True)
class ConnectorSelection:
    """One connector that may be used by one run."""

    connector_id: str
    name: str
    endpoint: str
    # The token is only ever put into the run's environment.
    token: str | None
    credential_version: int
    config_revision: int
    # The tool names of this connector, already prefixed for the CLI.
    allowed_tools: tuple[str, ...]
    # The raw tool names, as the external server knows them.
    remote_tools: tuple[str, ...]


def _invalid(message: str, errors: list[dict[str, str]] | None = None) -> ConnectorError:
    return ConnectorError(
        422,
        "VALIDATION_ERROR",
        message,
        {"errors": errors or []},
    )


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = value.split(",")
    elif isinstance(value, list):
        items = [str(item) for item in value]
    else:
        raise _invalid("工具列表格式不正确")
    result: list[str] = []
    for item in items:
        name = item.strip()
        if not name:
            continue
        if not valid_tool_name(name):
            raise _invalid(f"工具名「{name}」格式不正确")
        result.append(name)
    # Keep the order but remove the duplicates.
    return list(dict.fromkeys(result))


def _name(value: Any) -> str:
    name = _text(value)
    if not name:
        raise _invalid("连接名称不能为空")
    if len(name) > MAX_NAME_CHARS:
        raise _invalid(f"连接名称最多 {MAX_NAME_CHARS} 个字符")
    if name.lower() in RESERVED_NAMES:
        raise _invalid("该名称为系统保留，不能用于外部连接")
    return name


def _description(value: Any) -> str:
    text = value if isinstance(value, str) else ""
    if len(text) > MAX_DESCRIPTION_CHARS:
        raise _invalid(f"连接描述最多 {MAX_DESCRIPTION_CHARS} 个字符")
    return text.strip()


def _auth_method(value: Any) -> str:
    method = _text(value) or AUTH_NONE
    if method not in AUTH_METHODS:
        raise _invalid("认证方式只支持 none 或 personal_token")
    return method


def _allowed_tools(value: Any) -> list[str]:
    tools = _string_list(value)
    if len(tools) > MAX_ALLOWED_TOOLS:
        raise _invalid(f"工具允许列表最多 {MAX_ALLOWED_TOOLS} 项")
    return tools


class ConnectorService:
    """Everything a connector does for one deployment."""

    def __init__(self, cfg: ConnectorConfig | None = None, app_settings: Settings | None = None) -> None:
        self.app_settings = app_settings or default_settings
        self._cfg = cfg

    @property
    def cfg(self) -> ConnectorConfig:
        """The address policy and the limits, read when they are needed.

        The configuration is not snapshotted at import time: a deployment
        change must take effect without rebuilding the service.
        """
        if self._cfg is not None:
            return self._cfg
        return connector_config_from(self.app_settings)

    # ----- configuration --------------------------------------------------

    def create(self, identity_id: str, actor: str, payload: Any) -> dict[str, Any]:
        """Create one disabled connector."""
        body = payload if isinstance(payload, dict) else {}
        name = _name(body.get("name"))
        description = _description(body.get("description"))
        protocol = _text(body.get("protocol")) or PROTOCOL_STREAMABLE_HTTP
        if protocol != PROTOCOL_STREAMABLE_HTTP:
            raise _invalid("本课只支持 streamable_http 协议")
        auth_method = _auth_method(body.get("auth_method"))
        endpoint = check_endpoint(self.cfg, _text(body.get("endpoint")))
        allowed_tools = _allowed_tools(body.get("allowed_tools"))
        with db_session.SessionLocal() as db, db.begin():
            existing = self._name_taken(db, identity_id, name)
            if existing:
                raise ConnectorError(409, "CONNECTOR_NAME_TAKEN", "同名连接已存在")
            row = storage.create_connector(
                db,
                identity_id=identity_id,
                actor=actor,
                name=name,
                description=description,
                protocol=protocol,
                endpoint=endpoint,
                auth_method=auth_method,
                allowed_tools=allowed_tools,
            )
            return self._summary(db, row, identity_id, actor, include_discovered=True)

    def _name_taken(self, db, identity_id: str, name: str) -> bool:  # noqa: ANN001
        from sqlalchemy import select

        from ..db.models import Connector

        row = db.scalar(
            select(Connector).where(
                Connector.identity_id == identity_id,
                Connector.name == name,
                Connector.deleted_at.is_(None),
            )
        )
        return row is not None

    def update(self, identity_id: str, actor: str, connector_id: str, payload: Any) -> dict[str, Any]:
        """Change the shared configuration. Old test results become stale."""
        body = payload if isinstance(payload, dict) else {}
        name = _name(body.get("name"))
        description = _description(body.get("description"))
        auth_method = _auth_method(body.get("auth_method"))
        endpoint = check_endpoint(self.cfg, _text(body.get("endpoint")))
        allowed_tools = _allowed_tools(body.get("allowed_tools"))
        with db_session.SessionLocal() as db, db.begin():
            if self._name_taken(db, identity_id, name) and name != storage.get_connector(
                db, identity_id, connector_id
            ).name:
                raise ConnectorError(409, "CONNECTOR_NAME_TAKEN", "同名连接已存在")
            row, invalidated = storage.update_connector(
                db,
                identity_id=identity_id,
                connector_id=connector_id,
                actor=actor,
                name=name,
                description=description,
                endpoint=endpoint,
                auth_method=auth_method,
                allowed_tools=allowed_tools,
            )
            payload_out = self._summary(db, row, identity_id, actor, include_discovered=True)
        if invalidated:
            # The old token was deleted: the page must say so.
            payload_out["credentials_invalidated"] = True
        return payload_out

    def set_enabled(self, identity_id: str, actor: str, connector_id: str, enabled: bool) -> dict[str, Any]:
        with db_session.SessionLocal() as db, db.begin():
            row = storage.set_enabled(
                db,
                identity_id=identity_id,
                connector_id=connector_id,
                actor=actor,
                enabled=enabled,
            )
            return self._summary(db, row, identity_id, actor, include_discovered=True)

    def remove(self, identity_id: str, actor: str, connector_id: str) -> dict[str, Any]:
        """Soft delete. The history keeps its ownership."""
        with db_session.SessionLocal() as db, db.begin():
            deleted = storage.delete_connector(
                db, identity_id=identity_id, connector_id=connector_id, actor=actor
            )
            return {"connector_id": connector_id, "deleted": deleted}

    def listing(self, identity_id: str, actor: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            rows = storage.list_connectors(db, identity_id)
            return {
                "connectors": [
                    self._summary(db, row, identity_id, actor, include_discovered=False)
                    for row in rows
                ]
            }

    def detail(self, identity_id: str, actor: str, connector_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            row = storage.get_connector(db, identity_id, connector_id)
            return self._summary(db, row, identity_id, actor, include_discovered=True)

    # ----- personal credential -------------------------------------------

    def save_credential(self, identity_id: str, actor: str, connector_id: str, payload: Any) -> dict[str, Any]:
        """Store or replace the current identity's token. Never returns it."""
        body = payload if isinstance(payload, dict) else {}
        token = _text(body.get("token"))
        if not token:
            raise _invalid("个人令牌不能为空")
        with db_session.SessionLocal() as db, db.begin():
            row = storage.get_connector(db, identity_id, connector_id)
            if row.auth_method == AUTH_NONE:
                raise ConnectorError(
                    422, "CREDENTIAL_NOT_ALLOWED", "该连接使用 none 认证，不需要个人令牌"
                )
            cipher = encrypt_token(token)
            credential, version = storage.save_credential(
                db,
                connector_id=connector_id,
                identity_id=identity_id,
                owner=actor,
                token_cipher=cipher,
                account_hint=account_hint(token),
            )
            return {
                "connector_id": connector_id,
                # "Configured" is not "accepted by the remote": the test decides that.
                "authorized": True,
                "credential_version": version,
                "account_hint": credential.account_hint,
                "message": "已配置，待验证",
            }

    def revoke_credential(self, identity_id: str, actor: str, connector_id: str) -> dict[str, Any]:
        """Delete the stored credential locally. Not a remote revocation."""
        with db_session.SessionLocal() as db, db.begin():
            storage.get_connector(db, identity_id, connector_id)
            revoked = storage.revoke_credential(db, connector_id=connector_id, owner=actor)
            return {
                "connector_id": connector_id,
                "revoked": revoked,
                "authorized": False,
                "message": "已在本地撤销；第三方令牌可能仍然有效",
            }

    # ----- connection test ------------------------------------------------

    async def test(self, identity_id: str, actor: str, connector_id: str) -> dict[str, Any]:
        """Initialize the protocol, discover the tools and record the result.

        No business tool is called. A disabled connector is refused before any
        external connection is made.
        """
        with db_session.SessionLocal() as db:
            row = storage.get_connector(db, identity_id, connector_id)
            if not row.enabled:
                raise ConnectorError(409, "CONNECTOR_DISABLED", "连接已停用，未发起外连")
            endpoint = row.endpoint
            auth_method = row.auth_method
            config_revision = row.config_revision
            allowed_tools = list(row.allowed_tools)
            credential = storage.credential_for(db, connector_id, actor)
            credential_version = credential.credential_version if credential else 0
            cipher = credential.token_cipher if credential else ""

        token: str | None = None
        if auth_method == AUTH_PERSONAL_TOKEN:
            if credential is None:
                raise ConnectorError(
                    409, "AUTHORIZATION_REQUIRED", "尚未提交个人令牌，请先授权"
                )
            # A decryption failure is a safe error; there is no plaintext fallback.
            token = decrypt_token(cipher)

        result = await self._run_discovery(endpoint, token)
        summaries = tool_summaries(result.tools)
        # The allowed list is the server's boundary; the discovery is the fact.
        usable = [item for item in summaries if item["name"] in allowed_tools]
        with db_session.SessionLocal() as db, db.begin():
            # The versions are re-checked: a change during the test discards it.
            current = storage.get_connector(db, identity_id, connector_id)
            current_version = storage.credential_version_for(db, connector_id, actor)
            stale = (
                current.config_revision != config_revision
                or current_version != credential_version
            )
            if not stale:
                storage.record_test(
                    db,
                    connector_id=connector_id,
                    identity_id=identity_id,
                    actor=actor,
                    config_revision=config_revision,
                    credential_version=credential_version,
                    status=result.status,
                    error_category=result.error_category,
                    error_message=result.error_message,
                    discovered_tools=summaries,
                    usable_tool_count=len(usable),
                    sdk_version=result.sdk_version,
                    protocol_version=result.protocol_version,
                    server_name=result.server_name,
                    server_version=result.server_version,
                )
        with db_session.SessionLocal() as db:
            current = storage.get_connector(db, identity_id, connector_id)
            payload = self._summary(
                db, current, identity_id, actor, include_discovered=True
            )
        payload["test_status"] = STATUS_STALE if stale else result.status
        payload["discovered_tools"] = summaries
        payload["usable_tool_count"] = len(usable)
        payload["error_category"] = result.error_category
        payload["error_message"] = result.error_message
        payload["sdk_version"] = result.sdk_version
        payload["protocol_version"] = result.protocol_version
        payload["server_name"] = result.server_name
        payload["server_version"] = result.server_version
        return payload

    async def _run_discovery(self, endpoint: str, token: str | None) -> DiscoveryResult:
        """Run the protocol handshake under the address policy."""
        # The same address policy as the configuration check is applied here.
        if resolves_to_forbidden_address(self.cfg, endpoint):
            from .errors import AddressNotAllowed

            raise AddressNotAllowed(
                422, "ENDPOINT_RESOLVED_PRIVATE", "该服务地址解析到不允许访问的地址"
            )
        return await discover_tools(endpoint, token, self.cfg)

    # ----- runtime selection ---------------------------------------------

    def select_for_run(
        self,
        identity_id: str,
        actor: str,
        allowed_ids: tuple[str, ...],
    ) -> list[ConnectorSelection]:
        """Resolve the connectors this run may use.

        Every condition must hold: the connection is enabled, the credential
        is usable, the address is allowed and the tool list is not empty. A
        connector that fails one condition is not injected; the run never
        falls back to another identity or to an anonymous connection.
        """
        if not allowed_ids:
            return []
        selections: list[ConnectorSelection] = []
        with db_session.SessionLocal() as db:
            for connector_id in allowed_ids:
                row = db.scalar(
                    select(Connector).where(
                        Connector.id == connector_id,
                        Connector.identity_id == identity_id,
                        Connector.deleted_at.is_(None),
                    )
                )
                if row is None or not row.enabled:
                    continue
                credential = storage.credential_for(db, connector_id, actor)
                if row.auth_method == AUTH_PERSONAL_TOKEN and credential is None:
                    continue
                if not row.allowed_tools:
                    continue
                token: str | None = None
                if credential is not None:
                    try:
                        token = decrypt_token(credential.token_cipher)
                    except ConnectorError:
                        # An undecryptable credential stops this connector; it
                        # never falls back to an anonymous connection.
                        continue
                remote = tuple(row.allowed_tools)
                selections.append(
                    ConnectorSelection(
                        connector_id=row.id,
                        name=row.name,
                        endpoint=row.endpoint,
                        token=token,
                        credential_version=credential.credential_version if credential else 0,
                        config_revision=row.config_revision,
                        allowed_tools=tuple(
                            _qualified(row.id, name) for name in remote
                        ),
                        remote_tools=remote,
                    )
                )
        return selections

    # ----- summaries ------------------------------------------------------

    def _summary(
        self,
        db,  # noqa: ANN001
        row,  # noqa: ANN001
        identity_id: str,
        actor: str,
        *,
        include_discovered: bool,
    ) -> dict[str, Any]:
        credential = storage.credential_for(db, row.id, actor)
        version = credential.credential_version if credential else 0
        test = storage.latest_test(db, row.id, actor)
        status, checked_at = self._test_status(row, test, version)
        usable = self._usable_tools(row, test)
        return storage.connector_payload(
            row,
            authorized=credential is not None,
            test_status=status,
            test_checked_at=checked_at,
            available_tool_count=len(usable),
            allowed_tools=list(row.allowed_tools),
            usable_tools=usable,
            include_discovered=include_discovered,
        )

    def _test_status(
        self,
        row,  # noqa: ANN001
        test,  # noqa: ANN001
        credential_version: int,
    ) -> tuple[str, str | None]:
        """The status the page shows: disabled, stale, untested or the result."""
        if not row.enabled:
            return STATUS_DISABLED, None
        if test is None:
            return STATUS_UNTESTED, None
        checked_at = _iso(test.checked_at)
        if test.config_revision != row.config_revision:
            return STATUS_STALE, checked_at
        if test.credential_version != credential_version:
            return STATUS_STALE, checked_at
        return test.status, checked_at

    def _usable_tools(self, row, test) -> list[dict[str, Any]]:  # noqa: ANN001
        """The allowed tools that were actually discovered."""
        if test is None:
            return []
        allowed = set(row.allowed_tools)
        return [
            item
            for item in (test.discovered_tools or [])
            if isinstance(item, dict) and item.get("name") in allowed
        ]


def _qualified(connector_id: str, tool_name: str) -> str:
    from .config import qualified_tool_name

    return qualified_tool_name(connector_id, tool_name)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat(timespec="microseconds") + "Z"


__all__ = [
    "ConnectorSelection",
    "ConnectorService",
    "STATUS_AUTHORIZATION_REQUIRED",
    "STATUS_AVAILABLE",
    "STATUS_DISABLED",
    "STATUS_STALE",
    "STATUS_UNTESTED",
]
