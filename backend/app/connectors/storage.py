"""Synchronous storage for external connectors, credentials and test results.

The shared configuration lives in `connectors`; every employee's own token
lives in `connector_credentials` and only as ciphertext. This module never
commits: the caller owns the transaction boundary.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select, update

from ..chat.storage import iso
from ..db.ids import new_id
from ..db.models import Connector, ConnectorCredential, ConnectorTest, utc_now
from .errors import ConnectorError

# A connector that no longer exists still has to be recognisable in a task
# snapshot, so soft-deleted rows keep their identity and their history.
EMPTY_TOOLS: list[str] = []


def _row(db, identity_id: str, connector_id: str) -> Connector:  # noqa: ANN001
    row = db.scalar(
        select(Connector).where(
            Connector.id == connector_id,
            Connector.identity_id == identity_id,
            Connector.deleted_at.is_(None),
        )
    )
    if row is None:
        raise ConnectorError(404, "CONNECTOR_NOT_FOUND", "连接不存在")
    return row


def _credential_row(db, connector_id: str, owner: str) -> ConnectorCredential | None:  # noqa: ANN001
    return db.scalar(
        select(ConnectorCredential).where(
            ConnectorCredential.connector_id == connector_id,
            ConnectorCredential.owner == owner,
        )
    )


def create_connector(
    db,  # noqa: ANN001
    *,
    identity_id: str,
    actor: str,
    name: str,
    description: str,
    protocol: str,
    endpoint: str,
    auth_method: str,
    allowed_tools: list[str],
    now: datetime | None = None,
) -> Connector:
    """Insert one disabled connector. Enabling is always a separate step."""
    now = now or utc_now()
    row = Connector(
        id=new_id(),
        identity_id=identity_id,
        name=name,
        description=description,
        protocol=protocol,
        endpoint=endpoint,
        auth_method=auth_method,
        # A new connection never starts enabled.
        enabled=False,
        allowed_tools=list(allowed_tools),
        config_revision=1,
        created_by=actor[:64],
        updated_by=actor[:64],
        created_at=now,
        updated_at=now,
        deleted_at=None,
    )
    db.add(row)
    db.flush()
    return row


def update_connector(
    db,  # noqa: ANN001
    *,
    identity_id: str,
    connector_id: str,
    actor: str,
    name: str,
    description: str,
    endpoint: str,
    auth_method: str,
    allowed_tools: list[str],
    now: datetime | None = None,
) -> tuple[Connector, bool]:
    """Change the shared configuration. Returns the row and whether credentials died.

    Changing the address or the authentication method invalidates every stored
    credential of this connector: the old token must never be sent to a new
    service. Changing the name, the description or the tool list does not.
    """
    now = now or utc_now()
    row = _row(db, identity_id, connector_id)
    credentials_invalidated = (
        row.endpoint != endpoint or row.auth_method != auth_method
    )
    row.name = name
    row.description = description
    row.endpoint = endpoint
    row.auth_method = auth_method
    row.allowed_tools = list(allowed_tools)
    # Every change of the shared configuration makes the old test result stale.
    row.config_revision += 1
    row.updated_by = actor[:64]
    row.updated_at = now
    if credentials_invalidated:
        # The old ciphertext is deleted, not marked: it must never be usable.
        db.execute(
            update(ConnectorCredential)
            .where(
                ConnectorCredential.connector_id == connector_id,
                ConnectorCredential.revoked_at.is_(None),
            )
            .values(revoked_at=now, updated_at=now)
        )
    db.flush()
    return row, credentials_invalidated


def set_enabled(
    db,  # noqa: ANN001
    *,
    identity_id: str,
    connector_id: str,
    actor: str,
    enabled: bool,
    now: datetime | None = None,
) -> Connector:
    """Enable or disable one connector. Disabling stops new runs."""
    now = now or utc_now()
    row = _row(db, identity_id, connector_id)
    row.enabled = enabled
    row.updated_by = actor[:64]
    row.updated_at = now
    db.flush()
    return row


def delete_connector(
    db,  # noqa: ANN001
    *,
    identity_id: str,
    connector_id: str,
    actor: str,
    now: datetime | None = None,
) -> bool:
    """Soft delete. The first delete wins; history keeps its ownership."""
    now = now or utc_now()
    row = _row(db, identity_id, connector_id)
    if row.deleted_at is not None:
        return False
    row.deleted_at = now
    row.enabled = False
    row.updated_by = actor[:64]
    row.updated_at = now
    db.flush()
    return True


def list_connectors(db, identity_id: str) -> list[Connector]:  # noqa: ANN001
    return list(
        db.scalars(
            select(Connector)
            .where(
                Connector.identity_id == identity_id,
                Connector.deleted_at.is_(None),
            )
            .order_by(Connector.created_at, Connector.id)
        ).all()
    )


def get_connector(db, identity_id: str, connector_id: str) -> Connector:  # noqa: ANN001
    return _row(db, identity_id, connector_id)


def save_credential(
    db,  # noqa: ANN001
    *,
    connector_id: str,
    identity_id: str,
    owner: str,
    token_cipher: str,
    account_hint: str | None,
    now: datetime | None = None,
) -> tuple[ConnectorCredential, int]:
    """Store or replace the current identity's token for one connector.

    The version counter never repeats: a revoked version can never be reused.
    """
    now = now or utc_now()
    row = _credential_row(db, connector_id, owner)
    if row is None:
        row = ConnectorCredential(
            id=new_id(),
            connector_id=connector_id,
            owner=owner,
            identity_id=identity_id,
            token_cipher=token_cipher,
            account_hint=account_hint,
            credential_version=1,
            created_at=now,
            updated_at=now,
            revoked_at=None,
        )
        db.add(row)
        db.flush()
        return row, 1
    row.token_cipher = token_cipher
    row.account_hint = account_hint
    row.credential_version += 1
    row.identity_id = identity_id
    row.revoked_at = None
    row.updated_at = now
    db.flush()
    return row, row.credential_version


def revoke_credential(
    db,  # noqa: ANN001
    *,
    connector_id: str,
    owner: str,
    now: datetime | None = None,
) -> bool:
    """Delete the stored credential locally. This is not a remote revocation."""
    now = now or utc_now()
    row = _credential_row(db, connector_id, owner)
    if row is None or row.revoked_at is not None:
        return False
    row.token_cipher = ""
    row.account_hint = None
    # The version stays: a new credential gets a higher one.
    row.revoked_at = now
    row.updated_at = now
    db.flush()
    return True


def credential_for(db, connector_id: str, owner: str) -> ConnectorCredential | None:  # noqa: ANN001
    """The current identity's usable credential, or None."""
    row = _credential_row(db, connector_id, owner)
    if row is None or row.revoked_at is not None or not row.token_cipher:
        return None
    return row


def credential_version_for(db, connector_id: str, owner: str) -> int:
    """The current credential version, or 0 when there is none."""
    row = _credential_row(db, connector_id, owner)
    if row is None:
        return 0
    return row.credential_version


def record_test(
    db,  # noqa: ANN001
    *,
    connector_id: str,
    identity_id: str,
    actor: str,
    config_revision: int,
    credential_version: int,
    status: str,
    error_category: str | None,
    error_message: str | None,
    discovered_tools: list[dict[str, Any]],
    usable_tool_count: int,
    sdk_version: str | None,
    protocol_version: str | None,
    server_name: str | None,
    server_version: str | None,
    now: datetime | None = None,
) -> ConnectorTest:
    """Store the outcome of one test. Only a safe tool summary is kept."""
    now = now or utc_now()
    row = ConnectorTest(
        id=new_id(),
        connector_id=connector_id,
        identity_id=identity_id,
        actor=actor,
        config_revision=config_revision,
        credential_version=credential_version,
        status=status,
        error_category=error_category,
        error_message=error_message,
        discovered_tools=list(discovered_tools),
        usable_tool_count=usable_tool_count,
        sdk_version=sdk_version,
        protocol_version=protocol_version,
        server_name=server_name,
        server_version=server_version,
        checked_at=now,
        created_at=now,
    )
    db.add(row)
    db.flush()
    return row


def latest_test(
    db,  # noqa: ANN001
    connector_id: str,
    actor: str,
) -> ConnectorTest | None:
    """The most recent test of this connector by this actor.

    A result is never shared between people: the actor is part of the query.
    """
    return db.scalar(
        select(ConnectorTest)
        .where(ConnectorTest.connector_id == connector_id, ConnectorTest.actor == actor)
        .order_by(ConnectorTest.checked_at.desc(), ConnectorTest.id.desc())
        .limit(1)
    )


def connector_payload(
    row: Connector,
    *,
    authorized: bool,
    test_status: str,
    test_checked_at: str | None,
    available_tool_count: int,
    allowed_tools: list[str],
    usable_tools: list[str],
    include_discovered: bool,
) -> dict[str, Any]:
    """The safe summary of one connector. No token and no ciphertext."""
    return {
        "connector_id": row.id,
        "name": row.name,
        "description": row.description,
        "endpoint": row.endpoint,
        "protocol": row.protocol,
        "auth_method": row.auth_method,
        "enabled": row.enabled,
        "authorized": authorized,
        "config_revision": row.config_revision,
        "test_status": test_status,
        "test_checked_at": test_checked_at,
        "available_tool_count": available_tool_count,
        "allowed_tools": list(allowed_tools),
        "usable_tools": list(usable_tools),
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
        # The full discovery is only for the managing identity.
        "discovered_tools": list(usable_tools) if include_discovered else [],
    }
