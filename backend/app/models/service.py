from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy.exc import IntegrityError

from ..db import session as db_session
from ..db.models import ModelCatalog, ModelSource, utc_now
from . import client as model_client
from . import storage
from .crypto import decrypt_api_key, encrypt_api_key, mask_api_key
from .errors import ModelError, fetch_failed, source_exists, source_not_found, validation_error
from .presets import preset_for

logger = logging.getLogger("superagent.models")

FETCH_ERROR_MESSAGE = "模型列表获取失败，请检查地址与 API Key"


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat() + "Z"


def _status(row: ModelSource) -> str:
    if not row.enabled:
        return "disabled"
    if row.last_error:
        return "error"
    if row.last_fetched_at:
        return "ready"
    return "pending"


def model_payload(row: ModelCatalog) -> dict[str, Any]:
    return {
        "id": row.model_id,
        "name": row.name,
        "description": row.description,
        "context_length": row.context_length,
        "supports_reasoning": row.supports_reasoning,
        "available": bool(row.available),
        "checked_at": _iso(row.checked_at),
    }


def source_payload(
    row: ModelSource, model_count: int, api_key: str | None = None
) -> dict[str, Any]:
    if api_key is None:
        try:
            api_key = decrypt_api_key(row.api_key_encrypted) if row.api_key_encrypted else ""
        except ValueError:
            api_key = ""
    return {
        "id": row.id,
        "name": row.name,
        "preset": row.preset,
        "cli_label": row.cli_label,
        "base_url": row.base_url,
        "models_url": row.models_url,
        "api_key_masked": mask_api_key(api_key),
        "api_key_configured": bool(row.api_key_encrypted),
        "enabled": bool(row.enabled),
        "selected_model_id": row.selected_model_id,
        "model_count": model_count,
        "last_fetched_at": _iso(row.last_fetched_at),
        "last_error": row.last_error,
        "status": _status(row),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _source_result(db, source: ModelSource, api_key: str | None = None) -> dict[str, Any]:  # noqa: ANN001
    models = storage.catalog_for_source(db, source.identity_id, source.id)
    return {
        "source": source_payload(source, len(models), api_key),
        "models": [model_payload(model) for model in models],
    }


def _remember_fetch_failure(
    db, source: ModelSource, now: datetime, exc: BaseException | None = None  # noqa: ANN001
) -> None:
    if exc is not None and not isinstance(exc, ModelError):
        # Never log upstream bodies, URLs with credentials, or the exception text.
        logger.warning(
            "model fetch failed",
            extra={"event_type": "model_fetch", "error_type": type(exc).__name__},
        )
    # Keep one fixed, sanitized message for every upstream failure.
    storage.replace_catalog(db, source=source, snapshots=[], now=now)
    source.last_error = FETCH_ERROR_MESSAGE
    source.last_fetched_at = None
    source.selected_model_id = None
    source.updated_at = now


def _download_and_store(db, source: ModelSource, api_key: str) -> None:  # noqa: ANN001
    now = utc_now()
    if not source.models_url:
        storage.replace_catalog(db, source=source, snapshots=[], now=now)
        source.last_error = None
        source.last_fetched_at = None
        source.selected_model_id = None
        source.updated_at = now
        return
    try:
        snapshots = model_client.fetch_model_list(source.models_url, api_key)
    except ModelError as exc:
        _remember_fetch_failure(db, source, now, exc)
        return
    except Exception as exc:  # noqa: BLE001 - sanitize everything from upstream
        _remember_fetch_failure(db, source, now, exc)
        return
    storage.replace_catalog(db, source=source, snapshots=snapshots, now=now)
    source.last_error = None
    source.last_fetched_at = now
    available = {item["id"] for item in snapshots if item.get("available", True)}
    if source.selected_model_id and source.selected_model_id not in available:
        source.selected_model_id = None
    source.updated_at = now


def _validate_url(value: str, label: str) -> str:
    try:
        return model_client.validate_model_url(value)
    except ModelError as exc:
        raise validation_error(exc.message) from None


def _clean_key(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    key = value.strip()
    if len(key) > 512:
        raise validation_error("API Key 不能超过 512 个字符")
    return key


def create_source(identity_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    preset_key = payload.get("preset")
    preset = preset_for(preset_key) if isinstance(preset_key, str) else None
    if preset is None:
        raise validation_error("未知的预设类型")
    name = payload.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64:
        raise validation_error("名称必须是 1-64 个字符")
    name = name.strip()
    api_key = _clean_key(payload.get("api_key"))
    if not api_key:
        raise validation_error("API Key 不能为空")
    base_url = (
        _validate_url(str(payload.get("base_url") or "").strip(), "base_url")
        if "base_url" in payload
        else preset.base_url
    )
    models_url = (
        _validate_url(str(payload.get("models_url") or "").strip(), "models_url")
        if "models_url" in payload
        else preset.models_url
    )
    encrypted = encrypt_api_key(api_key)
    now = utc_now()
    with db_session.SessionLocal() as db, db.begin():
        if storage.source_by_name(db, identity_id, name) is not None:
            raise source_exists()
        try:
            source = storage.create_source(
                db,
                identity_id=identity_id,
                name=name,
                preset=preset.key,
                cli_label=preset.label,
                base_url=base_url,
                models_url=models_url,
                api_key_encrypted=encrypted,
                enabled=bool(payload.get("enabled", False)),
                now=now,
            )
            _download_and_store(db, source, api_key)
        except IntegrityError:
            raise source_exists() from None
        return _source_result(db, source, api_key)


def update_source(
    identity_id: str, source_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    with db_session.SessionLocal() as db, db.begin():
        source = storage.get_source(db, identity_id, source_id)
        if source is None:
            raise source_not_found()
        api_key = ""
        try:
            api_key = decrypt_api_key(source.api_key_encrypted)
        except ValueError:
            api_key = ""
        if "name" in payload:
            name = payload["name"]
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64:
                raise validation_error("名称必须是 1-64 个字符")
            name = name.strip()
            other = storage.source_by_name(db, identity_id, name)
            if other is not None and other.id != source.id:
                raise source_exists()
            source.name = name
        if "base_url" in payload:
            source.base_url = _validate_url(str(payload.get("base_url") or "").strip(), "base_url")
        if "models_url" in payload:
            source.models_url = _validate_url(
                str(payload.get("models_url") or "").strip(), "models_url"
            )
        if "enabled" in payload:
            source.enabled = bool(payload["enabled"])
        new_key = _clean_key(payload.get("api_key")) if "api_key" in payload else ""
        if new_key:
            api_key = new_key
            source.api_key_encrypted = encrypt_api_key(new_key)
        if "selected_model_id" in payload:
            selected = payload.get("selected_model_id")
            selected = selected.strip() if isinstance(selected, str) else ""
            if selected:
                model_ids = {
                    row.model_id
                    for row in storage.catalog_for_source(db, identity_id, source.id)
                }
                if selected not in model_ids:
                    raise validation_error("所选模型不在该来源的模型列表中")
            source.selected_model_id = selected or None
        source.updated_at = utc_now()
        try:
            db.flush()
        except IntegrityError:
            raise source_exists() from None
        return _source_result(db, source, api_key)


def delete_source(identity_id: str, source_id: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db, db.begin():
        source = storage.get_source(db, identity_id, source_id)
        if source is None:
            raise source_not_found()
        storage.delete_source(db, source)
    return {}


def refresh_source(identity_id: str, source_id: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db, db.begin():
        source = storage.get_source(db, identity_id, source_id)
        if source is None:
            raise source_not_found()
        try:
            api_key = decrypt_api_key(source.api_key_encrypted)
        except ValueError:
            api_key = ""
        if not api_key:
            _remember_fetch_failure(db, source, utc_now(), fetch_failed())
        else:
            _download_and_store(db, source, api_key)
        return _source_result(db, source, api_key)


def list_sources(identity_id: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db:
        sources = storage.list_sources(db, identity_id)
        return {
            "sources": [
                source_payload(source, len(storage.catalog_for_source(db, identity_id, source.id)))
                for source in sources
            ]
        }


def models_for_source(identity_id: str, source_id: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db:
        source = storage.get_source(db, identity_id, source_id)
        if source is None:
            raise source_not_found()
        rows = storage.catalog_for_source(db, identity_id, source_id)
        return {"models": [model_payload(row) for row in rows]}
