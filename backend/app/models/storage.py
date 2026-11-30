from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select

from ..db.ids import new_id
from ..db.models import (
    ChatSession,
    CliEngine,
    CliInstallation,
    CliProviderBinding,
    ModelProvider,
    ProviderModel,
)
from .presets import CLI_ENGINE_SEEDS


# ----- CLI engines (global) ------------------------------------------------

def list_engines(db) -> list[CliEngine]:  # noqa: ANN001
    return list(db.scalars(select(CliEngine).order_by(CliEngine.key)))


def get_engine(db, key: str) -> CliEngine | None:  # noqa: ANN001
    return db.scalar(select(CliEngine).where(CliEngine.key == key))


def seed_engines(db, now: datetime) -> None:  # noqa: ANN001
    known = {row.key for row in list_engines(db)}
    for seed in CLI_ENGINE_SEEDS:
        if seed.key in known:
            continue
        db.add(
            CliEngine(
                id=new_id(),
                key=seed.key,
                label=seed.label,
                program=seed.program,
                install_command=seed.install_command,
                version_command=seed.version_command,
                config_home_env=seed.config_home_env,
                config_dir=seed.config_dir,
                headless_template=seed.headless_template,
                output_format=seed.output_format,
                supports_resume=seed.supports_resume,
                adapter=seed.adapter,
                active=True,
                created_at=now,
                updated_at=now,
            )
        )
    db.flush()


def get_installation(db, cli_key: str) -> CliInstallation | None:  # noqa: ANN001
    return db.scalar(select(CliInstallation).where(CliInstallation.cli_key == cli_key))


def set_installation(
    db,  # noqa: ANN001
    *,
    cli_key: str,
    installed: bool,
    version: str | None,
    checked_at: datetime,
    last_error: str | None = None,
) -> CliInstallation:
    row = get_installation(db, cli_key)
    if row is None:
        row = CliInstallation(id=new_id(), cli_key=cli_key)
        db.add(row)
    row.installed = installed
    row.version = version
    row.checked_at = checked_at
    row.last_error = last_error
    db.flush()
    return row


# ----- Providers (tenant scoped) -------------------------------------------

def list_providers(db, identity_id: str) -> list[ModelProvider]:  # noqa: ANN001
    return list(
        db.scalars(
            select(ModelProvider)
            .where(ModelProvider.identity_id == identity_id)
            .order_by(ModelProvider.created_at.desc(), ModelProvider.id.desc())
        )
    )


def get_provider(
    db, identity_id: str, provider_id: str  # noqa: ANN001
) -> ModelProvider | None:
    return db.scalar(
        select(ModelProvider).where(
            ModelProvider.id == provider_id,
            ModelProvider.identity_id == identity_id,
        )
    )


def provider_by_name(
    db, identity_id: str, name: str  # noqa: ANN001
) -> ModelProvider | None:
    return db.scalar(
        select(ModelProvider).where(
            ModelProvider.identity_id == identity_id,
            ModelProvider.name == name,
        )
    )


def create_provider(
    db,  # noqa: ANN001
    *,
    identity_id: str,
    name: str,
    kind: str,
    vendor: str,
    protocol: str,
    base_url: str,
    models_url: str,
    api_key_cipher: str,
    api_key_masked: str,
    model_source: str,
    now: datetime,
) -> ModelProvider:
    row = ModelProvider(
        id=new_id(),
        identity_id=identity_id,
        name=name,
        kind=kind,
        vendor=vendor,
        protocol=protocol,
        base_url=base_url,
        models_url=models_url,
        api_key_cipher=api_key_cipher,
        api_key_masked=api_key_masked,
        model_source=model_source,
        status="pending",
        last_checked_at=None,
        last_error=None,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.flush()
    return row


def models_for_provider(
    db, identity_id: str, provider_id: str  # noqa: ANN001
) -> list[ProviderModel]:
    return list(
        db.scalars(
            select(ProviderModel)
            .where(
                ProviderModel.identity_id == identity_id,
                ProviderModel.provider_id == provider_id,
            )
            .order_by(ProviderModel.call_name)
        )
    )


def get_model(
    db, identity_id: str, model_id: str  # noqa: ANN001
) -> ProviderModel | None:
    return db.scalar(
        select(ProviderModel).where(
            ProviderModel.id == model_id, ProviderModel.identity_id == identity_id
        )
    )


def replace_models(
    db,  # noqa: ANN001
    *,
    provider: ModelProvider,
    snapshots: list[dict[str, Any]],
    now: datetime,
) -> list[ProviderModel]:
    for row in models_for_provider(db, provider.identity_id, provider.id):
        db.delete(row)
    db.flush()
    rows: list[ProviderModel] = []
    for item in snapshots:
        checked_at = item.get("checked_at")
        row = ProviderModel(
            id=new_id(),
            provider_id=provider.id,
            identity_id=provider.identity_id,
            call_name=item["call_name"],
            call_id=item.get("call_id") or "",
            display_name=item.get("display_name") or item["call_name"],
            context_size=item.get("context_size"),
            capabilities_json=dict(item.get("capabilities") or {}),
            available=bool(item.get("available", True)),
            checked_at=(
                datetime.fromisoformat(str(checked_at).replace("Z", "+00:00")).replace(tzinfo=None)
                if checked_at
                else now
            ),
        )
        db.add(row)
        rows.append(row)
    db.flush()
    # A default pointing at a retired model must not survive a refresh.
    for binding in bindings_for_provider(db, provider.identity_id, provider.id):
        if binding.default_model_id and binding.default_model_id not in {row.id for row in rows}:
            binding.default_model_id = None
    db.flush()
    return rows


def delete_provider(db, provider: ModelProvider) -> None:  # noqa: ANN001
    for binding in bindings_for_provider(db, provider.identity_id, provider.id):
        for session in db.scalars(
            select(ChatSession).where(ChatSession.binding_id == binding.id)
        ):
            session.binding_id = None
            session.model_ref = None
        db.delete(binding)
    for row in models_for_provider(db, provider.identity_id, provider.id):
        db.delete(row)
    db.delete(provider)
    db.flush()


# ----- Bindings -------------------------------------------------------------

def list_bindings(db, identity_id: str) -> list[CliProviderBinding]:  # noqa: ANN001
    return list(
        db.scalars(
            select(CliProviderBinding)
            .where(CliProviderBinding.identity_id == identity_id)
            .order_by(
                CliProviderBinding.cli_key,
                CliProviderBinding.priority.desc(),
                CliProviderBinding.id,
            )
        )
    )


def bindings_for_provider(
    db, identity_id: str, provider_id: str  # noqa: ANN001
) -> list[CliProviderBinding]:
    return list(
        db.scalars(
            select(CliProviderBinding).where(
                CliProviderBinding.identity_id == identity_id,
                CliProviderBinding.provider_id == provider_id,
            )
        )
    )


def get_binding(
    db, identity_id: str, binding_id: str  # noqa: ANN001
) -> CliProviderBinding | None:
    return db.scalar(
        select(CliProviderBinding).where(
            CliProviderBinding.id == binding_id,
            CliProviderBinding.identity_id == identity_id,
        )
    )


def create_binding(
    db,  # noqa: ANN001
    *,
    identity_id: str,
    cli_key: str,
    provider_id: str,
    priority: int,
    enabled: bool,
    now: datetime,
) -> CliProviderBinding:
    row = CliProviderBinding(
        id=new_id(),
        identity_id=identity_id,
        cli_key=cli_key,
        provider_id=provider_id,
        priority=priority,
        enabled=enabled,
        default_model_id=None,
        status="pending",
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.flush()
    return row


def delete_binding(db, binding: CliProviderBinding) -> None:  # noqa: ANN001
    for session in db.scalars(select(ChatSession).where(ChatSession.binding_id == binding.id)):
        session.binding_id = None
        session.model_ref = None
    db.delete(binding)
    db.flush()
