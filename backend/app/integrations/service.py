"""Company-wide integration settings and their read-only connector rows.

Administrators save the company's app once under System Settings. The matching
row on the Connectors page is generated from that setting and can only be
turned on or off; an employee's own authorization lives in the existing
`connector_credentials` table and is never stored here.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from ..connectors.crypto import encrypt_token
from ..connectors.errors import ConnectorError
from ..core.config import Settings, settings as default_settings
from ..db import session as db_session
from ..db.models import Connector, Integration, utc_now
from .definitions import (
    BUILTIN_CONNECTOR_DEFINITIONS,
    DEFINITIONS,
    DEFINITIONS_BY_KEY,
    Definition,
    field_options,
    secret_fields,
    system_connector_id,
)


class IntegrationService:
    """Application settings behind `/api/v1/admin/integrations`."""

    def __init__(self, app_settings: Settings | None = None) -> None:
        self.app_settings = app_settings or default_settings

    @staticmethod
    def _invalid(message: str) -> ConnectorError:
        return ConnectorError(422, "VALIDATION_ERROR", message)

    def ensure(self, identity_id: str, actor: str | None = None) -> None:
        """Create the definition rows and their system connectors on first use."""
        actor = actor or identity_id
        with db_session.SessionLocal() as db, db.begin():
            self._ensure_integrations(db, identity_id, actor)
            self._ensure_connectors(db, identity_id, actor)

    def _ensure_integrations(self, db, identity_id: str, actor: str) -> None:  # noqa: ANN001
        existing = set(
            db.scalars(
                select(Integration.key).where(Integration.identity_id == identity_id)
            ).all()
        )
        now = utc_now()
        for definition in DEFINITIONS:
            if definition.key in existing:
                continue
            db.add(
                Integration(
                    id=f"int_{identity_id[:12]}_{definition.key}"[:32],
                    identity_id=identity_id,
                    key=definition.key,
                    name=definition.name,
                    enabled=False,
                    values={},
                    created_by=actor[:64],
                    updated_by=actor[:64],
                    created_at=now,
                    updated_at=now,
                )
            )
        db.flush()

    def _ensure_connectors(self, db, identity_id: str, actor: str) -> None:  # noqa: ANN001
        now = utc_now()
        for key, definition in BUILTIN_CONNECTOR_DEFINITIONS.items():
            if db.get(Connector, key) is not None:
                continue
            endpoint = self.app_settings.mcp_public_url if key == "sys_superagent" else ""
            db.add(
                Connector(
                    id=key,
                    identity_id=identity_id,
                    name=definition.name,
                    description=definition.description,
                    protocol="streamable_http",
                    endpoint=endpoint,
                    auth_method=definition.auth_method,
                    enabled=definition.enabled_by_default,
                    allowed_tools=[],
                    config_revision=1,
                    created_by=actor[:64],
                    updated_by=actor[:64],
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                )
            )
        for definition in DEFINITIONS:
            connector_id = system_connector_id(definition.key)
            if db.get(Connector, connector_id) is not None:
                continue
            db.add(
                Connector(
                    id=connector_id,
                    identity_id=identity_id,
                    name=definition.name,
                    description=definition.description,
                    protocol="streamable_http",
                    endpoint="",
                    auth_method=definition.auth_method,
                    enabled=False,
                    allowed_tools=[],
                    config_revision=1,
                    created_by=actor[:64],
                    updated_by=actor[:64],
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                )
            )
        db.flush()

    def list(self, identity_id: str, base_url: str) -> dict[str, Any]:
        self.ensure(identity_id)
        with db_session.SessionLocal() as db:
            rows = {
                row.key: row
                for row in db.scalars(
                    select(Integration).where(Integration.identity_id == identity_id)
                ).all()
            }
            return {
                "integrations": [
                    self._payload(definition, rows.get(definition.key), base_url)
                    for definition in DEFINITIONS
                ]
            }

    def update(
        self,
        identity_id: str,
        actor: str,
        key: str,
        payload: Any,
        base_url: str,
    ) -> dict[str, Any]:
        definition = DEFINITIONS_BY_KEY.get(key)
        if definition is None:
            raise ConnectorError(404, "INTEGRATION_NOT_FOUND", "连接配置不存在")
        body = payload if isinstance(payload, dict) else {}
        values = body.get("values") if isinstance(body.get("values"), dict) else {}
        if "enabled" in body and not isinstance(body["enabled"], bool):
            raise self._invalid("启用状态必须是布尔值")
        enabled = bool(body.get("enabled", False))

        with db_session.SessionLocal() as db, db.begin():
            self._ensure_integrations(db, identity_id, actor)
            row = db.scalar(
                select(Integration).where(
                    Integration.identity_id == identity_id, Integration.key == key
                )
            )
            assert row is not None
            current = dict(row.values or {})
            next_values: dict[str, str | None] = {}
            for spec in definition.fields:
                raw = values.get(spec.key)
                text = raw.strip() if isinstance(raw, str) else ""
                if spec.secret:
                    if text:
                        next_values[spec.key] = encrypt_token(text)
                    elif current.get(spec.key):
                        # A blank secret in the browser keeps the stored one.
                        next_values[spec.key] = current[spec.key]
                    else:
                        next_values[spec.key] = None
                    continue
                if spec.options and text and text not in {
                    option.value for option in spec.options
                }:
                    raise self._invalid(f"{spec.label} 不在允许的选项中")
                if definition.key == "confluence" and spec.key == "url" and text:
                    if not (
                        text.lower().startswith("https://")
                        or text.lower().startswith("http://")
                    ):
                        raise self._invalid("站点地址要以 http:// 或 https:// 开头")
                    text = text.rstrip("/")
                next_values[spec.key] = text or None

            if enabled:
                for spec in definition.fields:
                    if not next_values.get(spec.key) and spec.default is None:
                        raise self._invalid(f"{spec.label} 未填写，不能启用 {definition.name}")

            now = utc_now()
            row.enabled = enabled
            row.values = next_values
            row.updated_by = actor[:64]
            row.updated_at = now
            self._sync_connector(db, identity_id, actor, definition, row, next_values, enabled)
            return self._payload(definition, row, base_url)

    def _sync_connector(
        self,
        db,  # noqa: ANN001
        identity_id: str,
        actor: str,
        definition: Definition,
        integration: Integration,
        values: dict[str, str | None],
        enabled: bool,
    ) -> None:
        connector_id = system_connector_id(definition.key)
        row = db.get(Connector, connector_id)
        endpoint = values.get("url") or "" if definition.site else ""
        now = utc_now()
        if row is None:
            db.add(
                Connector(
                    id=connector_id,
                    identity_id=identity_id,
                    name=definition.name,
                    description=definition.description,
                    protocol="streamable_http",
                    endpoint=endpoint,
                    auth_method=definition.auth_method,
                    enabled=enabled,
                    allowed_tools=[],
                    config_revision=1,
                    created_by=actor[:64],
                    updated_by=actor[:64],
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                )
            )
            return
        if row.endpoint != endpoint:
            row.endpoint = endpoint
            row.config_revision += 1
        row.name = definition.name
        row.description = definition.description
        row.auth_method = definition.auth_method
        row.enabled = enabled
        row.updated_by = actor[:64]
        row.updated_at = now

    def _payload(
        self,
        definition: Definition,
        row: Integration | None,
        base_url: str,
    ) -> dict[str, Any]:
        values = dict((row.values or {}) if row is not None else {})
        fields: list[dict[str, Any]] = []
        for spec in definition.fields:
            stored = values.get(spec.key)
            shown = None if spec.secret else (stored or spec.default)
            fields.append(
                {
                    "key": spec.key,
                    "label": spec.label,
                    "secret": spec.secret,
                    "value": shown,
                    "set": bool(stored or spec.default),
                    "options": [
                        {"value": option.value, "label": option.label}
                        for option in spec.options
                    ],
                }
            )
        configured = all(item["set"] for item in fields)
        enabled = bool(row.enabled) if row is not None else False
        callback_url = (
            base_url.rstrip("/") + definition.callback_path
            if definition.callback_path
            else None
        )
        return {
            "key": definition.key,
            "name": definition.name,
            "enabled": enabled,
            "configured": configured,
            "callback_url": callback_url,
            # Live long-connection status is not implemented in this Python
            # teaching project; never invent a connected state.
            "status": None,
            "last_error": None,
            "fields": fields,
            "usage": definition.usage,
            "description": definition.description,
        }

    def ready(self, identity_id: str, key: str) -> bool:
        definition = DEFINITIONS_BY_KEY.get(key)
        if definition is None:
            return False
        with db_session.SessionLocal() as db:
            row = db.scalar(
                select(Integration).where(
                    Integration.identity_id == identity_id, Integration.key == key
                )
            )
            return bool(row and row.enabled and self._configured(definition, row))

    def _configured(self, definition: Definition, row: Integration) -> bool:
        values = dict(row.values or {})
        for spec in definition.fields:
            if not values.get(spec.key) and spec.default is None:
                return False
        return True

    def company_secret_set(self, identity_id: str, key: str) -> bool:
        definition = DEFINITIONS_BY_KEY.get(key)
        if definition is None:
            return False
        with db_session.SessionLocal() as db:
            row = db.scalar(
                select(Integration).where(
                    Integration.identity_id == identity_id, Integration.key == key
                )
            )
            if row is None:
                return False
            values = dict(row.values or {})
            return any(values.get(name) for name in secret_fields(definition))

    def site_value(self, identity_id: str, key: str) -> str | None:
        with db_session.SessionLocal() as db:
            row = db.scalar(
                select(Integration).where(
                    Integration.identity_id == identity_id, Integration.key == key
                )
            )
            if row is None:
                return None
            value = dict(row.values or {}).get("url")
            return value if isinstance(value, str) and value else None

    def integration_options(self, key: str) -> dict[str, list[dict[str, str]]]:
        definition = DEFINITIONS_BY_KEY.get(key)
        return field_options(definition) if definition else {}


__all__ = ["IntegrationService"]
