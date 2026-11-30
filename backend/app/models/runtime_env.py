from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..db import session as db_session
from ..db.models import ChatSession, CliProviderBinding, ModelProvider, ProviderModel
from ..runtime.config_renderers import API_KEY_ENV, render_cli_config, write_cli_config
from . import storage
from .crypto import decrypt_api_key
from .presets import cli_seed


@dataclass(frozen=True, slots=True)
class RuntimeSelection:
    """Everything a run needs to launch a CLI, never sent by the browser."""

    cli_key: str
    adapter: str
    program: str = ""
    binding_id: str | None = None
    provider_id: str | None = None
    model_id: str | None = None
    allowed_model_ids: tuple[str, ...] = ()
    provider_env_ref: str = API_KEY_ENV
    config_home: Path | None = None
    extra_env: dict[str, str] = field(default_factory=dict)


def _default_selection() -> RuntimeSelection:
    seed = cli_seed("local")
    return RuntimeSelection(
        cli_key="local",
        adapter=seed.adapter if seed else "mock",
    )


def _session_binding(
    db, identity_id: str, session_id: str | None  # noqa: ANN001
) -> tuple[CliProviderBinding | None, str | None]:
    requested_model: str | None = None
    session: ChatSession | None = None
    if session_id:
        session = db.get(ChatSession, session_id)
        if session is None or session.identity_id != identity_id:
            return None, None
        requested_model = session.model_ref
        if session.binding_id:
            binding = storage.get_binding(db, identity_id, session.binding_id)
            if binding is not None and binding.enabled:
                return binding, requested_model
    bindings = storage.list_bindings(db, identity_id)
    preferred = session.cli_key if session is not None else None
    for binding in bindings:
        if (
            binding.enabled
            and binding.default_model_id
            and preferred
            and binding.cli_key == preferred
        ):
            return binding, requested_model
    for binding in bindings:
        if binding.enabled and binding.default_model_id:
            return binding, requested_model
    return None, None


def _resolve(
    db, identity_id: str, session_id: str | None, workspace: Path | None  # noqa: ANN001
) -> RuntimeSelection:
    binding, requested = _session_binding(db, identity_id, session_id)
    if binding is None:
        return _default_selection()
    provider = db.get(ModelProvider, binding.provider_id)
    if provider is None or provider.status == "error":
        return _default_selection()
    models = [
        row
        for row in storage.models_for_provider(db, identity_id, provider.id)
        if row.available
    ]
    if not models:
        return _default_selection()
    model: ProviderModel | None = None
    for candidate in (requested, binding.default_model_id):
        if not candidate:
            continue
        model = next(
            (
                row
                for row in models
                if row.id == candidate or row.call_name == candidate
            ),
            None,
        )
        if model is not None:
            break
    if model is None:
        return _default_selection()
    try:
        api_key = decrypt_api_key(provider.api_key_cipher) if provider.api_key_cipher else ""
    except ValueError:
        return _default_selection()
    if not api_key:
        return _default_selection()

    seed = cli_seed(binding.cli_key)
    if seed is None:
        return _default_selection()
    config_home = workspace / ".cli-home" / binding.cli_key if workspace else None
    call_name = model.call_name
    extra_env: dict[str, str] = {
        API_KEY_ENV: api_key,
        "SUPERAGENT_PROVIDER_BASE_URL": provider.base_url,
        "SUPERAGENT_PROTOCOL": provider.protocol,
        "SUPERAGENT_MODEL": call_name,
    }
    if provider.protocol == "anthropic":
        extra_env["ANTHROPIC_AUTH_TOKEN"] = api_key
        extra_env["ANTHROPIC_BASE_URL"] = provider.base_url
        extra_env["ANTHROPIC_MODEL"] = call_name
    elif provider.protocol == "openai":
        extra_env["OPENAI_API_KEY"] = api_key
        extra_env["OPENAI_BASE_URL"] = provider.base_url
    elif provider.protocol == "kimi":
        extra_env["MOONSHOT_API_KEY"] = api_key

    if config_home is not None:
        if seed.config_home_env:
            extra_env[seed.config_home_env] = str(config_home)
        if binding.cli_key == "zcode":
            # ZCode resolves all of its state under HOME.
            extra_env["HOME"] = str(config_home)
        files = render_cli_config(
            binding.cli_key,
            base_url=provider.base_url,
            selected={
                "call_name": model.call_name,
                "call_id": model.call_id,
                "display_name": model.display_name,
            },
            models=[
                {
                    "call_name": row.call_name,
                    "call_id": row.call_id,
                    "display_name": row.display_name,
                    "context_size": row.context_size,
                    "capabilities": dict(row.capabilities_json or {}),
                }
                for row in models
            ],
            api_key=api_key,
            protocol=provider.protocol,
        )
        write_cli_config(
            config_home,
            files,
            # Kimi supports api_key_env; the other CLIs have no equivalent and
            # receive a 0600 config file plus the injected env-file variable.
            secret_in_file=binding.cli_key != "kimi",
        )

    return RuntimeSelection(
        cli_key=binding.cli_key,
        adapter=seed.adapter,
        program=seed.program,
        binding_id=binding.id,
        provider_id=provider.id,
        model_id=call_name,
        allowed_model_ids=tuple(row.call_name for row in models),
        config_home=config_home,
        extra_env=extra_env,
    )


def resolve_runtime_selection(
    identity_id: str,
    *,
    session_id: str | None = None,
    workspace: Path | None = None,
) -> RuntimeSelection:
    """Resolve one CLI/provider/model binding. Failure degrades to Local mock."""
    if not identity_id:
        return _default_selection()
    try:
        with db_session.SessionLocal() as db:
            return _resolve(db, identity_id, session_id, workspace)
    except Exception:  # noqa: BLE001 - never break a run because of model config
        return _default_selection()


def active_env_for_identity(
    identity_id: str,
    *,
    session_id: str | None = None,
    workspace: Path | None = None,
) -> tuple[dict[str, str], str | None, list[str]]:
    """Compatibility view for callers that only need env/model allow-list."""
    selection = resolve_runtime_selection(
        identity_id, session_id=session_id, workspace=workspace
    )
    return (
        dict(selection.extra_env),
        selection.model_id,
        list(selection.allowed_model_ids),
    )
