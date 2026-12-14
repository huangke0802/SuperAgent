"""Normal Agent CRUD, sessions and the two-step share flow."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import or_, select, update

from ..authz.guard import (
    DIRECT_MEMBER,
    OWNER,
    PROJECT_MEMBER,
    ResourceRef,
    authorize,
    resource_roles,
)
from ..db import session as db_session
from ..db.models import (
    Agent,
    AgentInvite,
    AgentMember,
    ChatSession,
    Connector,
    Organization,
    ProjectAgent,
    ProjectMember,
    Skill,
    User,
)
from .common import (
    body_object,
    check_version,
    conflict,
    idempotent,
    invalid,
    iso_tz,
    is_expired,
    new_id,
    not_found,
    principal_for,
    text_field,
)

_CREATE_FIELDS = {
    "request_id",
    "name",
    "role_description",
    "persona",
    "avatar_url",
    "model_mode",
    "execution_config_ref",
    "skill_ids",
    "connectors",
}
_UPDATE_FIELDS = _CREATE_FIELDS | {"expected_version"}
_INVITE_FIELDS = {"request_id", "user_id", "username", "role"}
_ACTION_FIELDS = {"request_id"}


def _actor(db, principal, user_id: str) -> User:  # noqa: ANN001
    value = user_id.strip()
    row = db.scalar(
        select(User).where(
            User.company_id == principal.company_id,
            User.status == "active",
            or_(
                User.id == value,
                User.username_normalized == value.lower(),
                User.username == value,
            ),
        )
    )
    if row is None:
        raise invalid("user_id", "受邀人不属于当前公司或已停用")
    return row


def _agent(db, principal, agent_id: str) -> Agent:  # noqa: ANN001
    row = db.scalar(
        select(Agent).where(
            Agent.id == agent_id,
            Agent.company_id == principal.company_id,
            Agent.deleted_at.is_(None),
        )
    )
    if row is None:
        raise not_found("Agent")
    return row


def _roles(db, principal, agent: Agent) -> frozenset[str]:  # noqa: ANN001
    direct = db.scalar(
        select(AgentMember.id).where(
            AgentMember.company_id == principal.company_id,
            AgentMember.agent_id == agent.id,
            AgentMember.user_id == principal.user_id,
            AgentMember.active.is_(True),
        )
    )
    project_member = False
    if agent.project_id:
        project_member = (
            db.scalar(
                select(ProjectMember.id).where(
                    ProjectMember.company_id == principal.company_id,
                    ProjectMember.project_id == agent.project_id,
                    ProjectMember.user_id == principal.user_id,
                    ProjectMember.active.is_(True),
                )
            )
            is not None
        )
    return resource_roles(
        principal,
        owner_user_id=agent.owner_user_id,
        direct_member=direct is not None,
        project_member=project_member,
    )


def _authorized_agent(db, principal, agent_id: str, action: str, allowed: set[str]) -> tuple[Agent, frozenset[str]]:  # noqa: ANN001
    row = _agent(db, principal, agent_id)
    roles = _roles(db, principal, row)
    authorize(
        principal=principal,
        resource=ResourceRef("agent", row.id, row.company_id, row.owner_user_id),
        action=action,
        roles=roles,
        allowed_roles=allowed,
    )
    return row, roles


def _identity_id(db, principal) -> str:  # noqa: ANN001
    org = db.get(Organization, principal.company_id)
    return org.identity_id if org else principal.company_id


def _session_payload(row: ChatSession, current_session_id: str | None) -> dict[str, Any]:
    return {
        "session_id": row.id,
        "title": row.title,
        "status": row.status,
        "archived_at": iso_tz(row.archived_at),
        "current": current_session_id == row.id,
        "updated_at": iso_tz(row.updated_at),
        "created_at": iso_tz(row.created_at),
    }


def _agent_payload(db, row: Agent, roles: frozenset[str]) -> dict[str, Any]:  # noqa: ANN001
    organization = db.get(Organization, row.company_id)
    identity_id = organization.identity_id if organization else row.company_id
    skills = db.scalars(
        select(Skill).where(Skill.identity_id == identity_id, Skill.id.in_(row.skill_ids or []))
    ).all()
    connectors = db.scalars(
        select(Connector).where(
            Connector.identity_id == identity_id, Connector.id.in_(row.connector_refs or [])
        )
    ).all()
    current = db.get(ChatSession, row.current_session_id) if row.current_session_id else None
    owner = db.get(User, row.owner_user_id)
    can_invite = OWNER in roles and row.kind == "standard" and row.project_id is None
    return {
        "agent_id": row.id,
        "id": row.id,
        "kind": row.kind,
        "name": row.name,
        "role_description": row.role_description,
        "persona": row.persona,
        "avatar_url": row.avatar_url,
        "model_mode": row.model_mode,
        "execution_config_ref": row.execution_config_ref,
        "agent_revision": int(row.agent_revision or 1),
        "version": int(row.version or 1),
        "expected_version": int(row.version or 1),
        "deleted_at": iso_tz(row.deleted_at),
        "created_at": iso_tz(row.created_at),
        "updated_at": iso_tz(row.updated_at),
        "skills": [
            {
                "skill_id": item.id,
                "title": item.name,
                "description": item.description,
                "position": index,
                "available": item.deleted_at is None,
            }
            for index, item in enumerate(skills)
        ],
        "connectors": [
            {"connector_id": item.id, "name": item.name, "allowed_tools": list(item.allowed_tools or [])}
            for item in connectors
        ],
        "current_session": _session_payload(current, row.current_session_id) if current else None,
        "is_personal": row.kind == "super",
        "personal": row.kind == "super",
        "scope": "project" if row.project_id else "personal",
        "owner_user_id": row.owner_user_id,
        "owner_username": owner.username if owner else None,
        "project_id": row.project_id,
        "my_role": "owner" if OWNER in roles else ("member" if roles else None),
        "can_invite": can_invite,
        "can_edit": OWNER in roles,
        "can_delete": OWNER in roles and row.kind == "standard",
        "actions": sorted(roles) + (["invite", "edit", "delete"] if OWNER in roles else []),
    }


def ensure_personal_agent(db, principal, now: datetime | None = None) -> Agent:  # noqa: ANN001
    """One private SuperAgent per company/user, created idempotently."""
    now = now or datetime.now(timezone.utc)
    personal_key = f"{principal.company_id}:{principal.user_id}"
    row = db.scalar(
        select(Agent).where(Agent.personal_key == personal_key, Agent.deleted_at.is_(None))
    )
    if row is not None:
        return row
    row = Agent(
        id=new_id(),
        company_id=principal.company_id,
        owner_user_id=principal.user_id,
        kind="super",
        name="我的 SuperAgent",
        role_description="当前员工的个人助理",
        persona="只在当前员工私域工作",
        model_mode="default",
        agent_revision=1,
        version=1,
        scope_revision=1,
        personal_key=personal_key,
        status="active",
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.flush()
    return row


def list_agents(request) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db, db.begin():
        personal = ensure_personal_agent(db, principal)
        rows = db.scalars(
            select(Agent).where(
                Agent.company_id == principal.company_id,
                Agent.deleted_at.is_(None),
            )
        ).all()
        visible: list[dict[str, Any]] = []
        for row in rows:
            if row.kind == "super" and row.owner_user_id != principal.user_id:
                continue
            roles = _roles(db, principal, row)
            if not roles:
                continue
            visible.append(_agent_payload(db, row, roles))
        current = {item["agent_id"]: item["current_session"] for item in visible}
        return {"agents": visible, "current_sessions": current, "personal_agent_id": personal.id}


def get_agent(request, agent_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db:
        row, roles = _authorized_agent(
            db, principal, agent_id, "read", {OWNER, DIRECT_MEMBER, PROJECT_MEMBER}
        )
        sessions = db.scalars(
            select(ChatSession).where(
                ChatSession.identity_id == principal.company_id,
                ChatSession.agent_id == row.id,
            ).order_by(ChatSession.created_at, ChatSession.id)
        ).all()
        payload = _agent_payload(db, row, roles)
        return {
            "agent": payload,
            "sessions": [_session_payload(item, row.current_session_id) for item in sessions],
        }


def _validate_refs(db, principal, body: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:  # noqa: ANN001
    identity_id = _identity_id(db, principal)
    skill_ids = body.get("skill_ids") or []
    connectors = body.get("connectors") or []
    if not isinstance(skill_ids, list) or any(not isinstance(item, str) for item in skill_ids):
        raise invalid("skill_ids")
    if not isinstance(connectors, list):
        raise invalid("connectors")
    refs: list[dict[str, Any]] = []
    for item in connectors:
        if not isinstance(item, dict):
            raise invalid("connectors")
        connector_id = item.get("connector_id")
        tools = item.get("allowed_tools") or []
        if not isinstance(connector_id, str) or not isinstance(tools, list):
            raise invalid("connectors")
        connector = db.scalar(
            select(Connector).where(
                Connector.id == connector_id,
                Connector.identity_id == identity_id,
                Connector.enabled.is_(True),
                Connector.deleted_at.is_(None),
            )
        )
        if connector is None:
            raise invalid("connectors")
        allowed = set(connector.allowed_tools or [])
        if any(not isinstance(tool, str) or tool not in allowed for tool in tools):
            raise invalid("connectors")
        refs.append({"connector_id": connector_id, "allowed_tools": list(tools)})
    for skill_id in skill_ids:
        skill = db.scalar(
            select(Skill).where(
                Skill.id == skill_id,
                Skill.identity_id == identity_id,
                Skill.deleted_at.is_(None),
            )
        )
        if skill is None:
            raise invalid("skill_ids")
    return list(dict.fromkeys(skill_ids)), refs


def create_agent(request, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _CREATE_FIELDS)
    name = text_field(body.get("name"), "name", min_len=1, max_len=120)
    role_description = text_field(body.get("role_description"), "role_description", min_len=1, max_len=500)
    persona = text_field(body.get("persona"), "persona", min_len=1, max_len=20000)
    model_mode = body.get("model_mode", "default")
    if model_mode not in {"default", "pinned"}:
        raise invalid("model_mode")
    avatar_url = body.get("avatar_url")
    config_ref = body.get("execution_config_ref")
    if avatar_url is not None and not isinstance(avatar_url, str):
        raise invalid("avatar_url")
    if config_ref is not None and not isinstance(config_ref, str):
        raise invalid("execution_config_ref")
    now = datetime.now(timezone.utc)

    def produce() -> dict[str, Any]:
        skill_ids, connector_refs = _validate_refs(db, principal, body)
        agent = Agent(
            id=new_id(),
            company_id=principal.company_id,
            owner_user_id=principal.user_id,
            kind="standard",
            name=str(name),
            role_description=str(role_description),
            persona=str(persona),
            avatar_url=avatar_url or None,
            model_mode=str(model_mode),
            execution_config_ref=config_ref or None,
            agent_revision=1,
            version=1,
            scope_revision=1,
            skill_ids=skill_ids,
            connector_refs=connector_refs,
            status="active",
            created_at=now,
            updated_at=now,
        )
        db.add(agent)
        db.flush()
        session = ChatSession(
            id=new_id(),
            identity_id=_identity_id(db, principal),
            agent_id=agent.id,
            title="新对话",
            workspace_ref=f"agents/{agent.id}",
            status="idle",
            created_at=now.replace(tzinfo=None),
            updated_at=now.replace(tzinfo=None),
        )
        db.add(session)
        db.flush()
        agent.current_session_id = session.id
        db.flush()
        return {"agent": _agent_payload(db, agent, frozenset({OWNER})), "session": _session_payload(session, session.id)}

    with db_session.SessionLocal() as db, db.begin():
        return idempotent(
            db,
            principal=principal,
            scope="agent:create",
            payload=body,
            produce=produce,
            now=now,
        )


def update_agent(request, agent_id: str, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _UPDATE_FIELDS)
    now = datetime.now(timezone.utc)

    def produce() -> dict[str, Any]:
        row, _ = _authorized_agent(db, principal, agent_id, "edit", {OWNER})
        check_version(int(row.version or 1), body.get("expected_version"))
        if "name" in body:
            row.name = str(text_field(body["name"], "name", min_len=1, max_len=120))
        if "role_description" in body:
            row.role_description = str(text_field(body["role_description"], "role_description", min_len=1, max_len=500))
        if "persona" in body:
            row.persona = str(text_field(body["persona"], "persona", min_len=1, max_len=20000))
        if "model_mode" in body:
            if body["model_mode"] not in {"default", "pinned"}:
                raise invalid("model_mode")
            row.model_mode = str(body["model_mode"])
        for key in ("avatar_url", "execution_config_ref"):
            if key in body:
                if body[key] is not None and not isinstance(body[key], str):
                    raise invalid(key)
                setattr(row, "execution_config_ref" if key == "execution_config_ref" else key, body[key])
        if "skill_ids" in body or "connectors" in body:
            merged = {
                "skill_ids": body.get("skill_ids", row.skill_ids),
                "connectors": body.get("connectors", row.connector_refs),
            }
            row.skill_ids, row.connector_refs = _validate_refs(db, principal, merged)
        row.version = int(row.version or 1) + 1
        row.scope_revision = int(row.scope_revision or 1) + 1
        row.agent_revision = int(row.agent_revision or 1) + 1
        row.updated_at = now
        db.flush()
        return {"agent": _agent_payload(db, row, frozenset({OWNER}))}

    with db_session.SessionLocal() as db, db.begin():
        return idempotent(
            db,
            principal=principal,
            scope=f"agent:{agent_id}:update",
            payload=body,
            produce=produce,
            now=now,
        )


def delete_agent(request, agent_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db, db.begin():
        row, _ = _authorized_agent(db, principal, agent_id, "delete", {OWNER})
        if row.kind == "super":
            raise conflict("personal_agent", "个人 SuperAgent 不可删除或共享")
        row.deleted_at = datetime.now(timezone.utc)
        row.version = int(row.version or 1) + 1
        row.status = "deleted"
        row.updated_at = row.deleted_at
        db.flush()
        return {"agent_id": row.id, "deleted_at": iso_tz(row.deleted_at)}


def list_sessions(request, agent_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db:
        row, _ = _authorized_agent(
            db, principal, agent_id, "read", {OWNER, DIRECT_MEMBER, PROJECT_MEMBER}
        )
        sessions = db.scalars(
            select(ChatSession).where(
                ChatSession.identity_id == principal.company_id,
                ChatSession.agent_id == row.id,
            ).order_by(ChatSession.created_at, ChatSession.id)
        ).all()
        return {"sessions": [_session_payload(item, row.current_session_id) for item in sessions]}


def create_session(request, agent_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db, db.begin():
        row, _ = _authorized_agent(
            db, principal, agent_id, "use", {OWNER, DIRECT_MEMBER, PROJECT_MEMBER}
        )
        now = datetime.now(timezone.utc)
        session = ChatSession(
            id=new_id(),
            identity_id=_identity_id(db, principal),
            agent_id=row.id,
            title="新对话",
            workspace_ref=f"agents/{row.id}",
            status="idle",
            created_at=now.replace(tzinfo=None),
            updated_at=now.replace(tzinfo=None),
        )
        db.add(session)
        db.flush()
        return {"session": _session_payload(session, row.current_session_id)}


def select_session(request, agent_id: str, session_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db, db.begin():
        row, _ = _authorized_agent(
            db, principal, agent_id, "use", {OWNER, DIRECT_MEMBER, PROJECT_MEMBER}
        )
        session = db.scalar(
            select(ChatSession).where(
                ChatSession.id == session_id,
                ChatSession.agent_id == row.id,
                ChatSession.identity_id == principal.company_id,
            )
        )
        if session is None:
            raise not_found("会话")
        row.current_session_id = session.id
        row.updated_at = datetime.now(timezone.utc)
        db.flush()
        return {"session": _session_payload(session, session.id)}


def _invite_payload(db, row: AgentInvite, actor: Any) -> dict[str, Any]:  # noqa: ANN001
    invitee = db.get(User, row.invitee_user_id)
    status = row.status
    return {
        "invite_id": row.id,
        "agent_id": row.agent_id,
        "owner_user_id": row.owner_user_id,
        "invitee_user_id": row.invitee_user_id,
        "invitee_username": invitee.username if invitee else None,
        "status": status,
        "scope_revision": int(row.scope_revision or 1),
        "version": int(row.version or 1),
        "created_at": iso_tz(row.created_at),
        "updated_at": iso_tz(row.updated_at),
        "can_confirm": status == "pending_owner" and actor == row.owner_user_id,
        "can_accept": status == "pending_invitee" and actor == row.invitee_user_id,
        "can_decline": status == "pending_invitee" and actor == row.invitee_user_id,
        "can_cancel": status in {"pending_owner", "pending_invitee"} and actor == row.owner_user_id,
        "actions": ["confirm", "cancel"] if actor == row.owner_user_id else ["accept", "decline"],
    }


def create_invite(request, agent_id: str, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _INVITE_FIELDS)
    user_id = body.get("user_id") or body.get("username")
    if not isinstance(user_id, str) or not user_id:
        raise invalid("user_id")
    now = datetime.now(timezone.utc)

    def produce() -> dict[str, Any]:
        agent, _ = _authorized_agent(db, principal, agent_id, "invite", {OWNER})
        if agent.kind == "super":
            raise conflict("personal_agent", "个人 SuperAgent 不可共享")
        invitee = _actor(db, principal, user_id)
        if invitee.id == principal.user_id:
            raise conflict("invite_self", "不能邀请自己")
        active = db.scalar(
            select(AgentInvite).where(
                AgentInvite.company_id == principal.company_id,
                AgentInvite.agent_id == agent.id,
                AgentInvite.invitee_user_id == invitee.id,
                AgentInvite.status.in_(("pending_owner", "pending_invitee")),
            )
        )
        if active is not None:
            raise conflict("invite_exists", "已有未完成的邀请")
        row = AgentInvite(
            id=new_id(),
            company_id=principal.company_id,
            agent_id=agent.id,
            owner_user_id=principal.user_id,
            invitee_user_id=invitee.id,
            scope_revision=int(agent.scope_revision or 1),
            status="pending_owner",
            active_key=f"{principal.company_id}:{agent.id}:{invitee.id}",
            expires_at=now + timedelta(hours=24),
            version=1,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        db.flush()
        return {"invite": _invite_payload(db, row, principal.user_id)}

    with db_session.SessionLocal() as db, db.begin():
        return idempotent(
            db,
            principal=principal,
            scope=f"agent:{agent_id}:invite",
            payload=body,
            produce=produce,
            now=now,
        )


def _invite(db, principal, invite_id: str) -> AgentInvite:  # noqa: ANN001
    row = db.scalar(
        select(AgentInvite).where(
            AgentInvite.id == invite_id, AgentInvite.company_id == principal.company_id
        )
    )
    if row is None:
        raise not_found("邀请")
    return row


def invite_action(request, invite_id: str, action: str, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _ACTION_FIELDS)
    now = datetime.now(timezone.utc)

    def produce() -> dict[str, Any]:
        row = _invite(db, principal, invite_id)
        agent = _agent(db, principal, row.agent_id)
        expected_status = {
            "confirm": "pending_owner",
            "accept": "pending_invitee",
            "decline": "pending_invitee",
            "cancel": None,
        }[action]
        if row.status == "accepted" and action == "accept":
            member = db.scalar(
                select(AgentMember).where(
                    AgentMember.company_id == principal.company_id,
                    AgentMember.agent_id == row.agent_id,
                    AgentMember.user_id == row.invitee_user_id,
                    AgentMember.active.is_(True),
                )
            )
            return {
                "invite": _invite_payload(db, row, principal.user_id),
                "member": {
                    "user_id": row.invitee_user_id,
                    "status": "active" if member else "removed",
                },
                "status": row.status,
                "reused": True,
            }
        if expected_status is not None and row.status != expected_status:
            raise conflict("invite_state", "邀请状态不匹配")
        if is_expired(row.expires_at, now) and row.status in {"pending_owner", "pending_invitee"}:
            row.status = "expired"
            row.active_key = None
            row.version += 1
            row.updated_at = now
            db.flush()
            raise conflict("invite_expired", "邀请已过期")
        if action == "confirm":
            if principal.user_id != row.owner_user_id:
                raise conflict("actor_mismatch", "只有所有者可以确认共享范围")
            if row.scope_revision != agent.scope_revision:
                raise conflict("scope_changed", "共享范围已变化，需要重新确认")
            changed = db.execute(
                update(AgentInvite)
                .where(
                    AgentInvite.id == row.id,
                    AgentInvite.company_id == principal.company_id,
                    AgentInvite.status == "pending_owner",
                    AgentInvite.version == row.version,
                )
                .values(
                    status="pending_invitee",
                    owner_confirmed_at=now,
                    version=AgentInvite.version + 1,
                    updated_at=now,
                )
            ).rowcount
            if changed != 1:
                raise conflict("version_conflict", "邀请版本已变化")
            db.refresh(row)
            return {"invite": _invite_payload(db, row, principal.user_id)}
        if action == "accept":
            if principal.user_id != row.invitee_user_id:
                raise conflict("actor_mismatch", "只有受邀人可以接受")
            if row.scope_revision != agent.scope_revision:
                raise conflict("scope_changed", "共享范围已变化，需要重新确认")
            member = db.scalar(
                select(AgentMember).where(
                    AgentMember.company_id == principal.company_id,
                    AgentMember.agent_id == agent.id,
                    AgentMember.user_id == principal.user_id,
                )
            )
            if member is None:
                member = AgentMember(
                    id=new_id(),
                    company_id=principal.company_id,
                    agent_id=agent.id,
                    user_id=principal.user_id,
                    added_by=row.owner_user_id,
                    active=True,
                    version=1,
                    joined_at=now,
                    created_at=now,
                    updated_at=now,
                )
                db.add(member)
            else:
                member.active = True
                member.version = int(member.version or 1) + 1
                member.updated_at = now
            changed = db.execute(
                update(AgentInvite)
                .where(
                    AgentInvite.id == row.id,
                    AgentInvite.company_id == principal.company_id,
                    AgentInvite.status == "pending_invitee",
                    AgentInvite.version == row.version,
                )
                .values(
                    status="accepted",
                    accepted_at=now,
                    active_key=None,
                    version=AgentInvite.version + 1,
                    updated_at=now,
                )
            ).rowcount
            if changed != 1:
                raise conflict("version_conflict", "邀请版本已变化")
            db.flush()
            db.refresh(row)
            return {
                "invite": _invite_payload(db, row, principal.user_id),
                "member": {"user_id": member.user_id, "status": "active"},
                "status": "accepted",
            }
        allowed_actor = row.owner_user_id if action == "cancel" else row.invitee_user_id
        if principal.user_id != allowed_actor:
            raise conflict("actor_mismatch", "当前员工不能执行该邀请动作")
        changed = db.execute(
            update(AgentInvite)
            .where(
                AgentInvite.id == row.id,
                AgentInvite.company_id == principal.company_id,
                AgentInvite.status == expected_status,
                AgentInvite.version == row.version,
            )
            .values(
                status="cancelled" if action == "cancel" else "declined",
                active_key=None,
                version=AgentInvite.version + 1,
                updated_at=now,
            )
        ).rowcount
        if changed != 1:
            raise conflict("version_conflict", "邀请版本已变化")
        db.refresh(row)
        return {"invite": _invite_payload(db, row, principal.user_id), "status": row.status}

    with db_session.SessionLocal() as db, db.begin():
        return idempotent(
            db,
            principal=principal,
            scope=f"agent-invite:{invite_id}:{action}",
            payload=body,
            produce=produce,
            now=now,
        )


def list_members(request, agent_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db:
        row, roles = _authorized_agent(
            db, principal, agent_id, "read", {OWNER, DIRECT_MEMBER, PROJECT_MEMBER}
        )
        members = db.scalars(
            select(AgentMember).where(
                AgentMember.company_id == principal.company_id,
                AgentMember.agent_id == row.id,
                AgentMember.active.is_(True),
            )
        ).all()
        owner = db.get(User, row.owner_user_id)
        items = [
            {
                "user_id": item.user_id,
                "username": (db.get(User, item.user_id).username if db.get(User, item.user_id) else None),
                "role": "member",
                "joined_at": iso_tz(item.joined_at),
                "can_remove": OWNER in roles,
                "can_leave": item.user_id == principal.user_id,
                "actions": ["remove"] if OWNER in roles else [],
            }
            for item in members
        ]
        items.insert(
            0,
            {
                "user_id": row.owner_user_id,
                "username": owner.username if owner else None,
                "role": "owner",
                "joined_at": iso_tz(row.created_at),
                "can_remove": False,
                "can_leave": False,
                "actions": [],
            },
        )
        invites = []
        if OWNER in roles:
            invites = [
                _invite_payload(db, item, principal.user_id)
                for item in db.scalars(
                    select(AgentInvite).where(
                        AgentInvite.company_id == principal.company_id, AgentInvite.agent_id == row.id
                    )
                ).all()
            ]
        return {"members": items, "invites": invites, "can_invite": OWNER in roles and row.kind == "standard"}


def remove_member(request, agent_id: str, user_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db, db.begin():
        row, roles = _authorized_agent(db, principal, agent_id, "edit", {OWNER, DIRECT_MEMBER})
        if user_id == row.owner_user_id:
            raise conflict("owner_member", "Agent 所有者不能被移除")
        if principal.user_id != user_id and OWNER not in roles:
            raise conflict("actor_mismatch", "只能退出自己")
        member = db.scalar(
            select(AgentMember).where(
                AgentMember.company_id == principal.company_id,
                AgentMember.agent_id == row.id,
                AgentMember.user_id == user_id,
                AgentMember.active.is_(True),
            )
        )
        if member is None:
            raise not_found("成员")
        changed = db.execute(
            update(AgentMember)
            .where(
                AgentMember.id == member.id,
                AgentMember.company_id == principal.company_id,
                AgentMember.active.is_(True),
                AgentMember.version == member.version,
            )
            .values(active=False, version=AgentMember.version + 1, updated_at=datetime.now(timezone.utc))
        ).rowcount
        if changed != 1:
            raise conflict("version_conflict", "成员版本已变化")
        return {"user_id": user_id, "status": "removed", "agent_id": row.id}
