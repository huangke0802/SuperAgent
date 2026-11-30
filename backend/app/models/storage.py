from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select

from ..db.ids import new_id
from ..db.models import ModelCatalog, ModelSource


def list_sources(db, identity_id: str) -> list[ModelSource]:  # noqa: ANN001
    return list(
        db.scalars(
            select(ModelSource)
            .where(ModelSource.identity_id == identity_id)
            .order_by(ModelSource.created_at.desc(), ModelSource.id.desc())
        )
    )


def get_source(
    db, identity_id: str, source_id: str  # noqa: ANN001
) -> ModelSource | None:
    return db.scalar(
        select(ModelSource).where(
            ModelSource.id == source_id, ModelSource.identity_id == identity_id
        )
    )


def source_by_name(
    db, identity_id: str, name: str  # noqa: ANN001
) -> ModelSource | None:
    return db.scalar(
        select(ModelSource).where(
            ModelSource.identity_id == identity_id, ModelSource.name == name
        )
    )


def create_source(
    db,  # noqa: ANN001
    *,
    identity_id: str,
    name: str,
    preset: str,
    cli_label: str,
    base_url: str,
    models_url: str,
    api_key_encrypted: str,
    enabled: bool,
    now: datetime,
) -> ModelSource:
    row = ModelSource(
        id=new_id(),
        identity_id=identity_id,
        name=name,
        preset=preset,
        cli_label=cli_label,
        base_url=base_url,
        models_url=models_url,
        api_key_encrypted=api_key_encrypted,
        enabled=enabled,
        selected_model_id=None,
        last_fetched_at=None,
        last_error=None,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.flush()
    return row


def catalog_for_source(
    db, identity_id: str, source_id: str  # noqa: ANN001
) -> list[ModelCatalog]:
    return list(
        db.scalars(
            select(ModelCatalog)
            .where(
                ModelCatalog.identity_id == identity_id,
                ModelCatalog.source_id == source_id,
            )
            .order_by(ModelCatalog.model_id)
        )
    )


def replace_catalog(
    db,  # noqa: ANN001
    *,
    source: ModelSource,
    snapshots: list[dict[str, Any]],
    now: datetime,
) -> list[ModelCatalog]:
    for row in catalog_for_source(db, source.identity_id, source.id):
        db.delete(row)
    db.flush()
    rows: list[ModelCatalog] = []
    for item in snapshots:
        checked_at = item.get("checked_at")
        row = ModelCatalog(
            id=new_id(),
            identity_id=source.identity_id,
            source_id=source.id,
            model_id=item["id"],
            name=item["name"],
            description=item.get("description") or "",
            context_length=item.get("context_length"),
            supports_reasoning=item.get("supports_reasoning"),
            available=bool(item.get("available", True)),
            checked_at=(
                datetime.fromisoformat(str(checked_at).replace("Z", "+00:00")).replace(
                    tzinfo=None
                )
                if checked_at
                else None
            ),
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        rows.append(row)
    db.flush()
    return rows


def active_source(
    db, identity_id: str  # noqa: ANN001
) -> ModelSource | None:
    return db.scalar(
        select(ModelSource)
        .where(
            ModelSource.identity_id == identity_id,
            ModelSource.enabled.is_(True),
            ModelSource.selected_model_id.is_not(None),
            ModelSource.selected_model_id != "",
        )
        .order_by(ModelSource.created_at.desc(), ModelSource.id.desc())
        .limit(1)
    )


def delete_source(db, source: ModelSource) -> None:  # noqa: ANN001
    for row in catalog_for_source(db, source.identity_id, source.id):
        db.delete(row)
    db.delete(source)
