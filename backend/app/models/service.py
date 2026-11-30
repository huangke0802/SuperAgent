from __future__ import annotations

import logging
import subprocess
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..db import session as db_session
from ..db.models import ChatSession, CliProviderBinding, ModelProvider, ProviderModel, utc_now
from . import client as model_client
from . import storage
from .crypto import decrypt_api_key, encrypt_api_key, mask_api_key
from .errors import (
    ModelError,
    provider_exists,
    provider_not_found,
    validation_error,
)
from .presets import (
    CLI_KEYS,
    cli_seed,
    is_tianyi_url,
    static_models_for,
)

logger = logging.getLogger("superagent.models")

FETCH_ERROR_MESSAGE = "模型列表获取失败，请检查地址与 API Key"
_PROTOCOLS = {"anthropic", "openai", "openai_responses", "kimi"}
_KINDS = {"official", "relay"}
_MODEL_SOURCES = {"auto", "static"}


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value is not None else None


def engine_payload(engine: Any, installation: Any | None = None) -> dict[str, Any]:
    installed = bool(installation and installation.installed)
    status = "missing"
    if installation and installation.last_error:
        status = "error"
    elif installed:
        status = "ready"
    return {
        "key": engine.key,
        "label": engine.label,
        "program": engine.program,
        "install_command": engine.install_command,
        "version_command": engine.version_command,
        "installed": installed,
        "version": installation.version if installation is not None else None,
        "status": status,
        "config_dir": engine.config_dir,
        "config_home_env": engine.config_home_env,
        "supports_resume": bool(engine.supports_resume),
    }


def provider_payload(row: ModelProvider, model_count: int = 0) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "kind": row.kind,
        "vendor": row.vendor,
        "protocol": row.protocol,
        "base_url": row.base_url,
        "models_url": row.models_url,
        "api_key_masked": row.api_key_masked,
        "api_key_configured": bool(row.api_key_cipher),
        "model_source": row.model_source,
        "status": row.status,
        "last_checked_at": _iso(row.last_checked_at),
        "last_error": row.last_error,
        "model_count": model_count,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def model_payload(row: ProviderModel) -> dict[str, Any]:
    return {
        "id": row.id,
        "call_name": row.call_name,
        "call_id": row.call_id,
        "display_name": row.display_name,
        "context_size": row.context_size,
        # The browser only needs capability names; the raw JSON stays internal.
        "capabilities": sorted(str(key) for key in (row.capabilities_json or {})),
        "available": bool(row.available),
        "checked_at": _iso(row.checked_at),
    }


def binding_payload(
    binding: CliProviderBinding, provider: ModelProvider, models: list[ProviderModel]
) -> dict[str, Any]:
    return {
        "id": binding.id,
        "cli_key": binding.cli_key,
        "provider_id": provider.id,
        "provider_name": provider.name,
        "priority": binding.priority,
        "enabled": bool(binding.enabled),
        "default_model_id": binding.default_model_id,
        "status": binding.status,
        "models": [model_payload(model) for model in models],
    }


# ----- CLI engines ---------------------------------------------------------

def list_cli_engines() -> dict[str, Any]:
    with db_session.SessionLocal() as db, db.begin():
        storage.seed_engines(db, utc_now())
        engines = [
            engine_payload(engine, storage.get_installation(db, engine.key))
            for engine in storage.list_engines(db)
        ]
    return {"engines": engines}


def check_cli_engine(key: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db, db.begin():
        storage.seed_engines(db, utc_now())
        engine = storage.get_engine(db, key)
        if engine is None or key not in CLI_KEYS:
            raise validation_error("未知的 CLI 引擎")
        now = utc_now()
        installed = False
        version: str | None = None
        last_error: str | None = None
        try:
            completed = subprocess.run(
                [engine.program, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if completed.returncode == 0:
                version = (completed.stdout or completed.stderr).strip().splitlines()[0][:120]
                installed = True
            else:
                last_error = "CLI 版本检查失败"
        except (OSError, subprocess.SubprocessError):
            # A missing program is not an API error; report installed=false.
            last_error = None
        installation = storage.set_installation(
            db,
            cli_key=key,
            installed=installed,
            version=version if installed else None,
            checked_at=now,
            last_error=last_error,
        )
        return {"engine": engine_payload(engine, installation)}


# ----- Provider validation and model refresh -------------------------------

def _clean_key(value: Any, *, required: bool) -> str:
    if not isinstance(value, str) or not value.strip():
        if required:
            raise validation_error("API Key 不能为空")
        return ""
    key = value.strip()
    if len(key) > 512:
        raise validation_error("API Key 不能超过 512 个字符")
    return key


def _text(value: Any, label: str, *, max_length: int, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise validation_error(f"{label}格式不正确")
    cleaned = value.strip()
    if required and not cleaned:
        raise validation_error(f"{label}不能为空")
    if len(cleaned) > max_length:
        raise validation_error(f"{label}不能超过 {max_length} 个字符")
    return cleaned


def _url(value: Any, label: str, *, required: bool = False) -> str:
    cleaned = _text(value, label, max_length=512, required=required)
    if not cleaned:
        return ""
    try:
        return model_client.validate_model_url(cleaned)
    except ModelError as exc:
        raise validation_error(exc.message) from None


def _decrypted(row: ModelProvider) -> str:
    try:
        return decrypt_api_key(row.api_key_cipher) if row.api_key_cipher else ""
    except ValueError:
        return ""


def _auto_snapshots(provider: ModelProvider, api_key: str) -> list[dict[str, Any]]:
    if not provider.models_url:
        return []
    try:
        models = model_client.fetch_model_list(provider.models_url, api_key)
    except Exception as exc:  # noqa: BLE001 - upstream data is never surfaced
        if not isinstance(exc, ModelError):
            logger.warning(
                "model fetch failed",
                extra={"event_type": "model_fetch", "error_type": type(exc).__name__},
            )
        raise ModelError(502) from None
    snapshots: list[dict[str, Any]] = []
    for item in models:
        capabilities: dict[str, Any] = {}
        if item.get("supports_reasoning") is not None:
            capabilities["reasoning"] = bool(item["supports_reasoning"])
        snapshots.append(
            {
                "call_name": item["id"],
                "call_id": item["id"],
                "display_name": item.get("name") or item["id"],
                "context_size": item.get("context_length"),
                "capabilities": capabilities,
                "available": item.get("available", True),
                "checked_at": item.get("checked_at"),
            }
        )
    return snapshots


def _static_snapshots(provider: ModelProvider) -> list[dict[str, Any]]:
    return static_models_for(
        base_url=provider.base_url,
        vendor=provider.vendor,
        protocol=provider.protocol,
    )


def _refresh(
    db, provider: ModelProvider, api_key: str, now: datetime  # noqa: ANN001
) -> list[ProviderModel]:
    if provider.model_source == "static":
        snapshots = _static_snapshots(provider)
        error = None
    else:
        try:
            snapshots = _auto_snapshots(provider, api_key)
            error = None
        except ModelError:
            snapshots = []
            error = FETCH_ERROR_MESSAGE
    rows = storage.replace_models(db, provider=provider, snapshots=snapshots, now=now)
    provider.last_checked_at = now
    provider.last_error = error
    provider.status = "error" if error else ("ready" if snapshots else "pending")
    provider.updated_at = now
    db.flush()
    return rows


def _provider_result(db, provider: ModelProvider) -> dict[str, Any]:  # noqa: ANN001
    rows = storage.models_for_provider(db, provider.identity_id, provider.id)
    return {
        "provider": provider_payload(provider, len(rows)),
        "models": [model_payload(row) for row in rows],
    }


# ----- Provider CRUD -------------------------------------------------------

def create_provider(identity_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    name = _text(payload.get("name"), "名称", max_length=64, required=True)
    kind = _text(payload.get("kind"), "类型", max_length=16, required=True) or "official"
    vendor = _text(payload.get("vendor"), "厂商", max_length=64)
    protocol = _text(payload.get("protocol"), "协议", max_length=32, required=True)
    if kind not in _KINDS:
        raise validation_error("服务类型只支持 official/relay")
    if protocol not in _PROTOCOLS:
        raise validation_error("不支持的协议类型")
    base_url = _url(payload.get("base_url"), "base_url", required=True)
    models_url = _url(payload.get("models_url"), "models_url")
    api_key = _clean_key(payload.get("api_key"), required=True)
    model_source = _text(payload.get("model_source"), "模型来源", max_length=16) or (
        "static" if is_tianyi_url(base_url) else "auto"
    )
    if model_source not in _MODEL_SOURCES:
        raise validation_error("模型来源只支持 auto/static")
    if model_source == "auto" and not models_url:
        raise validation_error("自动发现模型时必须提供 models_url")
    now = utc_now()
    encrypted = encrypt_api_key(api_key)
    masked = mask_api_key(api_key)
    with db_session.SessionLocal() as db, db.begin():
        if storage.provider_by_name(db, identity_id, name) is not None:
            raise provider_exists()
        try:
            provider = storage.create_provider(
                db,
                identity_id=identity_id,
                name=name,
                kind=kind,
                vendor=vendor,
                protocol=protocol,
                base_url=base_url,
                models_url=models_url,
                api_key_cipher=encrypted,
                api_key_masked=masked,
                model_source=model_source,
                now=now,
            )
            _refresh(db, provider, api_key, now)
        except IntegrityError:
            raise provider_exists() from None
        return _provider_result(db, provider)


def update_provider(
    identity_id: str, provider_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    with db_session.SessionLocal() as db, db.begin():
        provider = storage.get_provider(db, identity_id, provider_id)
        if provider is None:
            raise provider_not_found()
        api_key = _decrypted(provider)
        refresh = False
        if "name" in payload:
            name = _text(payload["name"], "名称", max_length=64, required=True)
            other = storage.provider_by_name(db, identity_id, name)
            if other is not None and other.id != provider.id:
                raise provider_exists()
            provider.name = name
        if "base_url" in payload:
            provider.base_url = _url(payload["base_url"], "base_url", required=True)
            refresh = True
        if "models_url" in payload:
            provider.models_url = _url(payload["models_url"], "models_url")
            refresh = True
        if "protocol" in payload:
            protocol = _text(payload["protocol"], "协议", max_length=32, required=True)
            if protocol not in _PROTOCOLS:
                raise validation_error("不支持的协议类型")
            provider.protocol = protocol
            refresh = True
        if "model_source" in payload:
            source = _text(payload["model_source"], "模型来源", max_length=16)
            if source not in _MODEL_SOURCES:
                raise validation_error("模型来源只支持 auto/static")
            provider.model_source = source
            refresh = True
        if "vendor" in payload:
            provider.vendor = _text(payload["vendor"], "厂商", max_length=64)
            refresh = True
        if "api_key" in payload:
            new_key = _clean_key(payload["api_key"], required=False)
            if new_key:
                api_key = new_key
                provider.api_key_cipher = encrypt_api_key(new_key)
                provider.api_key_masked = mask_api_key(new_key)
                refresh = True
        if provider.model_source == "auto" and not provider.models_url:
            raise validation_error("自动发现模型时必须提供 models_url")
        if refresh:
            _refresh(db, provider, api_key, utc_now())
        else:
            provider.updated_at = utc_now()
        try:
            db.flush()
        except IntegrityError:
            raise provider_exists() from None
        return _provider_result(db, provider)


def delete_provider(identity_id: str, provider_id: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db, db.begin():
        provider = storage.get_provider(db, identity_id, provider_id)
        if provider is None:
            raise provider_not_found()
        storage.delete_provider(db, provider)
    return {}


def refresh_provider(identity_id: str, provider_id: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db, db.begin():
        provider = storage.get_provider(db, identity_id, provider_id)
        if provider is None:
            raise provider_not_found()
        _refresh(db, provider, _decrypted(provider), utc_now())
        return _provider_result(db, provider)


def list_providers(identity_id: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db:
        providers = [
            provider_payload(row, len(storage.models_for_provider(db, identity_id, row.id)))
            for row in storage.list_providers(db, identity_id)
        ]
    return {"providers": providers}


def models_for_provider(identity_id: str, provider_id: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db:
        if storage.get_provider(db, identity_id, provider_id) is None:
            raise provider_not_found()
        rows = storage.models_for_provider(db, identity_id, provider_id)
    return {"models": [model_payload(row) for row in rows]}


# ----- Bindings ------------------------------------------------------------

def _binding_result(
    db, binding: CliProviderBinding  # noqa: ANN001
) -> dict[str, Any]:
    provider = db.get(ModelProvider, binding.provider_id)
    assert provider is not None
    models = storage.models_for_provider(db, binding.identity_id, provider.id)
    return {"binding": binding_payload(binding, provider, models)}


def list_bindings(identity_id: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db:
        bindings = [
            binding_payload(
                row,
                db.get(ModelProvider, row.provider_id),
                storage.models_for_provider(db, identity_id, row.provider_id),
            )
            for row in storage.list_bindings(db, identity_id)
        ]
    return {"bindings": bindings}


def create_binding(identity_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    cli_key = _text(payload.get("cli_key"), "CLI", max_length=32, required=True)
    if cli_key not in CLI_KEYS:
        raise validation_error("未知的 CLI 引擎")
    provider_id = _text(payload.get("provider_id"), "服务", max_length=32, required=True)
    priority = payload.get("priority", 0)
    if isinstance(priority, bool) or not isinstance(priority, int) or not -1000 <= priority <= 1000:
        raise validation_error("优先级必须是 -1000 到 1000 的整数")
    enabled = payload.get("enabled", True)
    if not isinstance(enabled, bool):
        raise validation_error("enabled 必须是布尔值")
    now = utc_now()
    with db_session.SessionLocal() as db, db.begin():
        provider = storage.get_provider(db, identity_id, provider_id)
        if provider is None:
            raise provider_not_found()
        try:
            binding = storage.create_binding(
                db,
                identity_id=identity_id,
                cli_key=cli_key,
                provider_id=provider_id,
                priority=priority,
                enabled=enabled,
                now=now,
            )
        except IntegrityError:
            raise validation_error("该 CLI 已绑定此服务") from None
        return _binding_result(db, binding)


def update_binding(
    identity_id: str, binding_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    with db_session.SessionLocal() as db, db.begin():
        binding = storage.get_binding(db, identity_id, binding_id)
        if binding is None:
            raise provider_not_found()
        if "priority" in payload:
            priority = payload["priority"]
            if (
                isinstance(priority, bool)
                or not isinstance(priority, int)
                or not -1000 <= priority <= 1000
            ):
                raise validation_error("优先级必须是 -1000 到 1000 的整数")
            binding.priority = priority
        if "enabled" in payload:
            if not isinstance(payload["enabled"], bool):
                raise validation_error("enabled 必须是布尔值")
            binding.enabled = payload["enabled"]
        if "default_model_id" in payload:
            raw = payload["default_model_id"]
            model_id = _text(raw, "模型", max_length=32)
            if model_id:
                model = storage.get_model(db, identity_id, model_id)
                if model is None or model.provider_id != binding.provider_id:
                    raise validation_error("所选模型不属于该服务")
            binding.default_model_id = model_id or None
        binding.updated_at = utc_now()
        db.flush()
        return _binding_result(db, binding)


def delete_binding(identity_id: str, binding_id: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db, db.begin():
        binding = storage.get_binding(db, identity_id, binding_id)
        if binding is None:
            raise provider_not_found()
        storage.delete_binding(db, binding)
    return {}


# ----- Session-level selection ---------------------------------------------

def _available_models(
    db, identity_id: str, binding: CliProviderBinding  # noqa: ANN001
) -> list[ProviderModel]:
    return [
        row
        for row in storage.models_for_provider(db, identity_id, binding.provider_id)
        if row.available
    ]


def select_session(db, identity_id: str, session_id: str) -> Any:  # noqa: ANN001
    """Look up one session within the caller's organization."""
    return db.scalar(
        select(ChatSession).where(
            ChatSession.id == session_id,
            ChatSession.identity_id == identity_id,
        )
    )


def list_selections(identity_id: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db:
        selections: list[dict[str, Any]] = []
        for binding in storage.list_bindings(db, identity_id):
            if not binding.enabled:
                continue
            provider = db.get(ModelProvider, binding.provider_id)
            if provider is None or provider.status != "ready":
                continue
            models = _available_models(db, identity_id, binding)
            if not models:
                continue
            seed = cli_seed(binding.cli_key)
            selections.append(
                {
                    "cli_key": binding.cli_key,
                    "cli_label": seed.label if seed else binding.cli_key,
                    "provider_id": provider.id,
                    "provider_name": provider.name,
                    "binding_id": binding.id,
                    "default_model_id": binding.default_model_id or models[0].id,
                    "models": [model_payload(row) for row in models],
                }
            )
    return {"selections": selections}


def set_selection(identity_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    cli_key = _text(payload.get("cli_key"), "CLI", max_length=32, required=True)
    binding_id = _text(payload.get("binding_id"), "绑定", max_length=32, required=True)
    model_ref = _text(payload.get("model_ref"), "模型", max_length=191, required=True)
    session_id = _text(payload.get("session_id"), "会话", max_length=32)
    now = utc_now()
    with db_session.SessionLocal() as db, db.begin():
        binding = storage.get_binding(db, identity_id, binding_id)
        if binding is None or binding.cli_key != cli_key:
            raise provider_not_found()
        model = storage.get_model(db, identity_id, model_ref)
        if model is None or model.provider_id != binding.provider_id or not model.available:
            # Accept the names a CLI may actually send: the relay may use
            # call_name, while other providers distinguish call_id from it.
            model = next(
                (
                    row
                    for row in storage.models_for_provider(db, identity_id, binding.provider_id)
                    if row.available and model_ref in {row.call_name, row.call_id}
                ),
                None,
            )
        if model is None:
            raise validation_error("所选模型不在该绑定中")
        if session_id:
            if not binding.enabled:
                raise provider_not_found()
            session = select_session(db, identity_id, session_id)
            if session is None:
                raise provider_not_found()
            session.cli_key = cli_key
            session.binding_id = binding.id
            session.model_ref = model.id
            session.updated_at = now
        else:
            binding.default_model_id = model.id
            binding.updated_at = now
        db.flush()
    return {"cli_key": cli_key, "binding_id": binding_id, "model_ref": model.id}


def select_session_model(identity_id: str, session_id: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db:
        session = select_session(db, identity_id, session_id)
        if session is None:
            raise provider_not_found()
        binding = storage.get_binding(db, identity_id, session.binding_id or "")
        if binding is None:
            raise provider_not_found()
        return _binding_result(db, binding)
