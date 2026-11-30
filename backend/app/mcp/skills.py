"""Tenant-owned skill text. Nothing here executes or auto-loads a skill."""

from __future__ import annotations

from typing import Any

from ..db import session as db_session
from .errors import DraftError
from .storage import create_skill, delete_skill, get_skill, list_skills, update_skill

MAX_NAME_CHARS = 200
MAX_DESCRIPTION_CHARS = 1000
MAX_CONTENT_BYTES = 200 * 1024
FORBIDDEN_KEYS = frozenset(
    {"owner", "identity_id", "created_by", "updated_by", "deleted_at", "id"}
)


def _invalid(loc: list[str], kind: str) -> DraftError:
    return DraftError(
        422,
        "VALIDATION_ERROR",
        "技能信息不完整或格式不正确",
        {"errors": [{"loc": loc, "type": kind}]},
    )


def _payload(value: object, *, partial: bool) -> dict[str, str]:
    if not isinstance(value, dict):
        raise _invalid(["body"], "dict_type")
    rejected = FORBIDDEN_KEYS.intersection(value)
    if rejected:
        raise _invalid([sorted(rejected)[0]], "forbidden")
    result: dict[str, str] = {}
    if "name" in value or not partial:
        name = value.get("name")
        if not isinstance(name, str) or not name.strip():
            raise _invalid(["name"], "blank")
        if len(name.strip()) > MAX_NAME_CHARS:
            raise _invalid(["name"], "too_long")
        result["name"] = name.strip()
    if "description" in value:
        description = value.get("description")
        if not isinstance(description, str):
            raise _invalid(["description"], "string_type")
        if len(description) > MAX_DESCRIPTION_CHARS:
            raise _invalid(["description"], "too_long")
        result["description"] = description
    elif not partial:
        result["description"] = ""
    if "content" in value or not partial:
        content = value.get("content")
        if not isinstance(content, str) or not content.strip():
            raise _invalid(["content"], "blank")
        if len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
            raise _invalid(["content"], "too_long")
        result["content"] = content
    if partial and not result:
        raise _invalid(["body"], "empty")
    return result


def create(identity_id: str, payload: object) -> dict[str, Any]:
    data = _payload(payload, partial=False)
    with db_session.SessionLocal() as db, db.begin():
        return create_skill(
            db,
            identity_id=identity_id,
            actor=identity_id,
            name=data["name"],
            description=data["description"],
            content=data["content"],
        )


def listing(identity_id: str, include_content: bool = False) -> dict[str, Any]:
    with db_session.SessionLocal() as db:
        return {
            "skills": list_skills(db, identity_id, include_content=include_content)
        }


def detail(identity_id: str, skill_id: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db:
        return get_skill(db, identity_id, skill_id)


def update(identity_id: str, skill_id: str, payload: object) -> dict[str, Any]:
    data = _payload(payload, partial=True)
    with db_session.SessionLocal() as db, db.begin():
        return update_skill(
            db,
            identity_id=identity_id,
            actor=identity_id,
            skill_id=skill_id,
            changes=data,
        )


def remove(identity_id: str, skill_id: str) -> dict[str, Any]:
    with db_session.SessionLocal() as db, db.begin():
        deleted = delete_skill(db, identity_id, skill_id, identity_id)
    return {"skill_id": skill_id, "deleted": deleted}
