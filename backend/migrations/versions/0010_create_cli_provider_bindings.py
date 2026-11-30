from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

from app.db.ids import new_id
from app.db.models import utc_now
from app.models.crypto import decrypt_api_key, mask_api_key
from app.models.presets import CLI_KEYS, CLI_ENGINE_SEEDS, PROVIDER_PRESETS, static_models_for

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

_DT = mysql.DATETIME(fsp=6)


def _tables():
    engines = sa.table(
        "cli_engines",
        *(sa.column(name, sa.String()) for name in (
            "id", "key", "label", "program", "version_command", "config_home_env",
            "config_dir", "headless_template", "output_format", "adapter",
        )),
        sa.column("install_command", sa.Text()),
        sa.column("supports_resume", sa.Boolean()),
        sa.column("active", sa.Boolean()),
        sa.column("created_at", _DT),
        sa.column("updated_at", _DT),
    )
    installations = sa.table(
        "cli_installations",
        sa.column("id", sa.String()),
        sa.column("cli_key", sa.String()),
        sa.column("installed", sa.Boolean()),
        sa.column("version", sa.String()),
        sa.column("checked_at", _DT),
        sa.column("last_error", sa.String()),
    )
    providers = sa.table(
        "model_providers",
        *(sa.column(name, sa.String()) for name in (
            "id", "identity_id", "name", "kind", "vendor", "protocol", "base_url",
            "models_url", "api_key_cipher", "api_key_masked", "model_source", "status",
            "last_error", "created_at", "updated_at",
        )),
        sa.column("last_checked_at", _DT),
    )
    models = sa.table(
        "provider_models",
        *(sa.column(name, sa.String()) for name in (
            "id", "provider_id", "identity_id", "call_name", "call_id", "display_name",
        )),
        sa.column("context_size", sa.Integer()),
        sa.column("capabilities_json", sa.JSON()),
        sa.column("available", sa.Boolean()),
        sa.column("checked_at", _DT),
    )
    bindings = sa.table(
        "cli_provider_bindings",
        *(sa.column(name, sa.String()) for name in (
            "id", "identity_id", "cli_key", "provider_id", "default_model_id", "status",
            "created_at", "updated_at",
        )),
        sa.column("priority", sa.Integer()),
        sa.column("enabled", sa.Boolean()),
    )
    sources = sa.table(
        "model_sources",
        *(sa.column(name, sa.String()) for name in (
            "id", "identity_id", "name", "preset", "cli_label", "base_url", "models_url",
            "api_key_encrypted", "selected_model_id", "last_error", "created_at", "updated_at",
        )),
        sa.column("enabled", sa.Boolean()),
        sa.column("last_fetched_at", _DT),
    )
    catalog = sa.table(
        "model_catalog",
        *(sa.column(name, sa.String()) for name in (
            "id", "identity_id", "source_id", "model_id", "name", "description",
        )),
        sa.column("context_length", sa.Integer()),
        sa.column("supports_reasoning", sa.Boolean()),
        sa.column("available", sa.Boolean()),
        sa.column("checked_at", _DT),
        sa.column("created_at", _DT),
        sa.column("updated_at", _DT),
    )
    sessions = sa.table(
        "chat_sessions",
        sa.column("id", sa.String()),
        sa.column("identity_id", sa.String()),
        sa.column("cli_type", sa.String()),
    )
    return engines, installations, providers, models, bindings, sources, catalog, sessions


def upgrade() -> None:
    op.create_table(
        "cli_engines",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("key", sa.String(length=32), nullable=False),
        sa.Column("label", sa.String(length=64), nullable=False),
        sa.Column("program", sa.String(length=120), nullable=False),
        sa.Column("install_command", sa.Text(), nullable=False),
        sa.Column("version_command", sa.String(length=255), nullable=False),
        sa.Column("config_home_env", sa.String(length=64), nullable=False),
        sa.Column("config_dir", sa.String(length=120), nullable=False),
        sa.Column("headless_template", sa.Text(), nullable=False),
        sa.Column("output_format", sa.String(length=32), nullable=False),
        sa.Column("supports_resume", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("adapter", sa.String(length=32), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key", name="uq_cli_engines_key"),
    )
    op.create_table(
        "cli_installations",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("cli_key", sa.String(length=32), nullable=False),
        sa.Column("installed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("version", sa.String(length=255), nullable=True),
        sa.Column("checked_at", _DT, nullable=True),
        sa.Column("last_error", sa.String(length=255), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("cli_key", name="uq_cli_installations_cli_key"),
    )
    op.create_table(
        "model_providers",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("vendor", sa.String(length=64), nullable=False),
        sa.Column("protocol", sa.String(length=32), nullable=False),
        sa.Column("base_url", sa.String(length=512), nullable=False),
        sa.Column("models_url", sa.String(length=512), nullable=False),
        sa.Column("api_key_cipher", sa.Text(), nullable=False),
        sa.Column("api_key_masked", sa.String(length=64), nullable=False),
        sa.Column("model_source", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("last_checked_at", _DT, nullable=True),
        sa.Column("last_error", sa.String(length=255), nullable=True),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "identity_id", "name", name="uq_model_providers_identity_name"
        ),
    )
    op.create_index(
        "ix_model_providers_identity_created",
        "model_providers",
        ["identity_id", "created_at", "id"],
    )
    op.create_table(
        "provider_models",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("provider_id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("call_name", sa.String(length=191), nullable=False),
        sa.Column("call_id", sa.String(length=191), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("context_size", sa.Integer(), nullable=True),
        sa.Column("capabilities_json", sa.JSON(), nullable=False),
        sa.Column("available", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("checked_at", _DT, nullable=True),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["model_providers.id"],
            name="fk_provider_models_provider",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "provider_id", "call_name", name="uq_provider_models_provider_call"
        ),
    )
    op.create_index(
        "ix_provider_models_identity_provider",
        "provider_models",
        ["identity_id", "provider_id"],
    )
    op.create_table(
        "cli_provider_bindings",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("cli_key", sa.String(length=32), nullable=False),
        sa.Column("provider_id", sa.String(length=32), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("default_model_id", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", _DT, nullable=False),
        sa.Column("updated_at", _DT, nullable=False),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["model_providers.id"],
            name="fk_cli_provider_bindings_provider",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "identity_id", "cli_key", "provider_id", name="uq_cli_provider_bindings_scope"
        ),
    )
    op.create_index(
        "ix_cli_provider_bindings_identity_cli",
        "cli_provider_bindings",
        ["identity_id", "cli_key"],
    )
    op.add_column(
        "chat_sessions",
        sa.Column(
            "cli_key",
            sa.String(length=32),
            nullable=False,
            server_default="local",
        ),
    )
    op.add_column("chat_sessions", sa.Column("binding_id", sa.String(length=32), nullable=True))
    op.add_column("chat_sessions", sa.Column("model_ref", sa.String(length=191), nullable=True))

    engines, installations, providers, models, bindings, sources, catalog, sessions = _tables()
    bind = op.get_bind()
    now = utc_now()
    for seed in CLI_ENGINE_SEEDS:
        bind.execute(
            engines.insert().values(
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
        bind.execute(
            installations.insert().values(
                id=new_id(),
                cli_key=seed.key,
                installed=False,
                version=None,
                checked_at=None,
                last_error=None,
            )
        )

    # Legacy sources stay in place for one version; data is copied forward.
    for source in bind.execute(sa.select(sources)).mappings():
        preset_key = source["preset"]
        preset = PROVIDER_PRESETS.get(preset_key)
        is_tianyi = preset_key == "tianyi"
        base_url = (source["base_url"] or (preset.base_url if preset else "")) or ""
        models_url = (
            "" if is_tianyi else (source["models_url"] or (preset.models_url if preset else ""))
        )
        protocol = (
            "openai" if base_url.rstrip("/").endswith("/v1") else "anthropic"
            if is_tianyi
            else (preset.protocol if preset else "anthropic")
        )
        model_source = "static" if is_tianyi else ("auto" if models_url else "static")
        cipher = source["api_key_encrypted"] or ""
        try:
            masked = mask_api_key(decrypt_api_key(cipher)) if cipher else ""
        except ValueError:
            masked = ""
        provider_id = new_id()
        provider_name = (source["name"] or (preset.label if preset else "模型服务"))[:64]
        duplicate = bind.execute(
            sa.select(sa.func.count())
            .select_from(providers)
            .where(
                providers.c.identity_id == source["identity_id"],
                providers.c.name == provider_name,
            )
        ).scalar_one()
        if duplicate:
            provider_name = f"{provider_name[:56]}-{provider_id[:6]}"
        if is_tianyi:
            snapshots = static_models_for(
                base_url=base_url, vendor="ctyun", protocol=protocol
            )
        else:
            snapshots = []
            for row in bind.execute(
                sa.select(catalog).where(catalog.c.source_id == source["id"])
            ).mappings():
                capabilities = {}
                if row["supports_reasoning"] is not None:
                    capabilities["reasoning"] = bool(row["supports_reasoning"])
                snapshots.append(
                    {
                        "call_name": row["model_id"],
                        "call_id": row["model_id"],
                        "display_name": row["name"],
                        "context_size": row["context_length"],
                        "capabilities": capabilities,
                        "available": bool(row["available"]),
                        "checked_at": row["checked_at"],
                    }
                )
        status = (
            "error" if source["last_error"]
            else "ready" if snapshots
            else "pending"
        )
        bind.execute(
            providers.insert().values(
                id=provider_id,
                identity_id=source["identity_id"],
                name=provider_name,
                kind=preset.kind if preset else "official",
                vendor=preset.vendor if preset else "",
                protocol=protocol,
                base_url=base_url,
                models_url=models_url,
                api_key_cipher=cipher,
                api_key_masked=masked,
                model_source=model_source,
                status=status,
                last_checked_at=source["last_fetched_at"],
                last_error=source["last_error"],
                created_at=source["created_at"] or now,
                updated_at=source["updated_at"] or now,
            )
        )
        selected_id = None
        seen: set[str] = set()
        for item in snapshots:
            if item["call_name"] in seen:
                continue
            seen.add(item["call_name"])
            model_id = new_id()
            if source["selected_model_id"] == item["call_name"]:
                selected_id = model_id
            bind.execute(
                models.insert().values(
                    id=model_id,
                    provider_id=provider_id,
                    identity_id=source["identity_id"],
                    call_name=item["call_name"],
                    call_id=item.get("call_id") or "",
                    display_name=item.get("display_name") or item["call_name"],
                    context_size=item.get("context_size"),
                    capabilities_json=item.get("capabilities") or {},
                    available=bool(item.get("available", True)),
                    checked_at=item.get("checked_at") or now,
                )
            )
        cli_key = preset.cli_key if preset and preset.cli_key in CLI_KEYS else "claude"
        bind.execute(
            bindings.insert().values(
                id=new_id(),
                identity_id=source["identity_id"],
                cli_key=cli_key,
                provider_id=provider_id,
                priority=1,
                enabled=bool(source["enabled"]),
                default_model_id=selected_id,
                status=status,
                created_at=source["created_at"] or now,
                updated_at=source["updated_at"] or now,
            )
        )

    for session in bind.execute(sa.select(sessions)).mappings():
        cli_key = session["cli_type"] if session["cli_type"] in CLI_KEYS else "local"
        binding_id = None
        model_ref = None
        if cli_key != "local":
            binding = bind.execute(
                sa.select(bindings)
                .where(
                    bindings.c.identity_id == session["identity_id"],
                    bindings.c.cli_key == cli_key,
                    bindings.c.enabled.is_(True),
                )
                .order_by(bindings.c.priority.desc())
                .limit(1)
            ).mappings().first()
            if binding is not None:
                binding_id = binding["id"]
                model_ref = binding["default_model_id"]
        bind.execute(
            sa.text(
                "UPDATE chat_sessions SET cli_key=:cli_key, binding_id=:binding_id, "
                "model_ref=:model_ref WHERE id=:session_id"
            ),
            {
                "cli_key": cli_key,
                "binding_id": binding_id,
                "model_ref": model_ref,
                "session_id": session["id"],
            },
        )


def downgrade() -> None:
    op.drop_column("chat_sessions", "model_ref")
    op.drop_column("chat_sessions", "binding_id")
    op.drop_column("chat_sessions", "cli_key")
    op.drop_index("ix_cli_provider_bindings_identity_cli", table_name="cli_provider_bindings")
    op.drop_table("cli_provider_bindings")
    op.drop_index("ix_provider_models_identity_provider", table_name="provider_models")
    op.drop_table("provider_models")
    op.drop_index("ix_model_providers_identity_created", table_name="model_providers")
    op.drop_table("model_providers")
    op.drop_table("cli_installations")
    op.drop_table("cli_engines")
