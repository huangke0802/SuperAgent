from __future__ import annotations

from ..db import session as db_session
from . import storage
from .crypto import decrypt_api_key
from .presets import preset_for

_MODEL_KEYS = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
)


def active_env_for_identity(
    identity_id: str,
) -> tuple[dict[str, str], str | None, list[str]]:
    """Resolve the newest enabled source with a selected model for one tenant.

    Any decryption or configuration failure degrades to the original runtime
    behaviour: no environment injection, no model override, no allow-list.
    """
    empty: tuple[dict[str, str], str | None, list[str]] = ({}, None, [])
    if not identity_id:
        return empty
    try:
        with db_session.SessionLocal() as db:
            source = storage.active_source(db, identity_id)
            if source is None or not source.selected_model_id:
                return empty
            preset = preset_for(source.preset)
            if preset is None or not preset.supports_runtime:
                return empty
            api_key = decrypt_api_key(source.api_key_encrypted) if source.api_key_encrypted else ""
            if not api_key:
                return empty
            env: dict[str, str] = {}
            for key, template in preset.env_template.items():
                value = template.replace("{api_key}", api_key).replace(
                    "{base_url}", source.base_url
                )
                if value:
                    env[key] = value
            for key in _MODEL_KEYS:
                env[key] = source.selected_model_id
            model_ids = [
                row.model_id
                for row in storage.catalog_for_source(db, identity_id, source.id)
                if row.available
            ]
            return env, source.selected_model_id, model_ids
    except Exception:  # noqa: BLE001 - never break a run because of model config
        return empty
