"""Project collaboration: leads, membership, invites and controlled context."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import delete, func, or_, select, update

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
    ChatSession,
    Organization,
    Project,
    ProjectAgent,
    ProjectBrief,
    ProjectFile,
    ProjectInvite,
    ProjectItem,
    ProjectMember,
    ProjectMemory,
    ProjectRepo,
    Task,
    User,
    WorkspaceRef,
)
from ..tasks.storage import TaskDraft, create_task as create_task_row, task_payload
from .common import (
    body_object,
    check_version,
    conflict,
    forbidden,
    idempotent,
    invalid,
    iso_tz,
    is_expired,
    new_id,
    not_found,
    principal_for,
    text_field,
)

_CREATE_FIELDS = {"request_id", "name", "description"}
_PATCH_FIELDS = {"request_id", "expected_version", "name", "description", "lead_user_id", "status"}
_INVITE_FIELDS = {"request_id", "user_id", "username", "role"}
_ACTION_FIELDS = {"request_id"}
_BRIEF_FIELDS = {"request_id", "content", "expected_version"}
_MEMORY_FIELDS = {"request_id", "title", "content"}
_REPO_FIELDS = {"request_id", "url", "name", "provider", "default_branch"}
_FILE_FIELDS = {"request_id", "path", "title", "description", "repo_id"}
_TASK_FIELDS = {"request_id", "goal", "title", "acceptance_criteria", "agent_id"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _company(db, principal) -> Organization:  # noqa: ANN001
    row = db.scalar(
        select(Organization).where(
            Organization.id == principal.company_id, Organization.status == "active"
        )
    )
    if row is None:
        raise invalid("company_id", "公司不可用")
    return row


def _identity_id(db, principal) -> str:  # noqa: ANN001
    return _company(db, principal).identity_id


def _user(db, principal, user_id: str) -> User:  # noqa: ANN001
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


def _project(db, principal, project_id: str, *, write: bool = False) -> Project:  # noqa: ANN001
    row = db.scalar(
        select(Project).where(
            Project.id == project_id, Project.company_id == principal.company_id
        )
    )
    if row is None:
        raise not_found("项目")
    if write and row.status != "active":
        raise conflict("project_archived", "项目已归档，不能继续写入")
    return row


def _is_member(db, principal, project: Project) -> bool:  # noqa: ANN001
    return (
        db.scalar(
            select(ProjectAgent.id).where(
                ProjectAgent.company_id == principal.company_id,
                ProjectAgent.project_id == project.id,
                ProjectAgent.active.is_(True),
            )
        )
        is not None
    )


def _roles(db, principal, project: Project) -> frozenset[str]:  # noqa: ANN001
    member = db.scalar(
        select(ProjectMember.id).where(
            ProjectMember.company_id == principal.company_id,
            ProjectMember.project_id == project.id,
            ProjectMember.user_id == principal.user_id,
            ProjectMember.active.is_(True),
        )
    )
    return resource_roles(
        principal,
        owner_user_id=project.owner_user_id,
        project_member=member is not None,
    )


def _authorized_project(  # noqa: ANN001
    db,
    principal,
    project_id: str,
    action: str,
    allowed: set[str],
    *,
    write: bool = False,
) -> tuple[Project, frozenset[str]]:
    row = _project(db, principal, project_id, write=write)
    roles = _roles(db, principal, row)
    authorize(
        principal=principal,
        resource=ResourceRef("project", row.id, row.company_id, row.owner_user_id),
        action=action,
        roles=roles,
        allowed_roles=allowed,
    )
    return row, roles


def _session_payload(row: ChatSession | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "session_id": row.id,
        "title": row.title,
        "status": row.status,
        "created_at": iso_tz(row.created_at),
        "updated_at": iso_tz(row.updated_at),
    }


def _agent_payload(db, row: Agent, *, can_remove: bool = False) -> dict[str, Any]:  # noqa: ANN001
    owner = db.get(User, row.owner_user_id)
    session = db.get(ChatSession, row.current_session_id) if row.current_session_id else None
    role = "lead" if row.lead_project_id else "member"
    return {
        "agent_id": row.id,
        "name": row.name,
        "role": role,
        "kind": row.kind,
        "owner_user_id": row.owner_user_id,
        "owner_username": owner.username if owner else None,
        "scope_revision": int(row.scope_revision or 1),
        "current_session": _session_payload(session),
        "added_at": iso_tz(row.created_at),
        "can_remove": can_remove,
        "actions": ["remove"] if can_remove else [],
    }


def _agents_payload(db, project: Project, roles: frozenset[str]) -> list[dict[str, Any]]:  # noqa: ANN001
    rows = db.scalars(
        select(Agent).where(
            Agent.company_id == project.company_id,
            Agent.project_id == project.id,
            Agent.deleted_at.is_(None),
        ).order_by(Agent.created_at, Agent.id)
    ).all()
    return [
        _agent_payload(db, row, can_remove=OWNER in roles and row.lead_project_id != project.id)
        for row in rows
    ]


def _member_payload(  # noqa: ANN001
    db,
    project: Project,
    user_id: str,
    *,
    active: bool,
    joined_at: datetime | None,
    roles: frozenset[str],
) -> dict[str, Any]:
    user = db.get(User, user_id)
    lead = project.owner_user_id == user_id
    if not lead and project.lead_agent_id:
        lead_agent = db.get(Agent, project.lead_agent_id)
        lead = bool(lead_agent and lead_agent.owner_user_id == user_id)
    return {
        "user_id": user_id,
        "username": user.username if user else None,
        "display_name": (user.display_name or user.username) if user else None,
        "role": "lead" if lead else "member",
        "status": "active" if active else "removed",
        "joined_at": iso_tz(joined_at),
        "can_remove": OWNER in roles and active and user_id != project.owner_user_id,
        "can_leave": active and user_id != project.owner_user_id,
        "actions": (["remove"] if OWNER in roles and active and user_id != project.owner_user_id else [])
        + (["leave"] if active and user_id != project.owner_user_id else []),
    }


def _members_payload(db, project: Project, roles: frozenset[str]) -> list[dict[str, Any]]:  # noqa: ANN001
    rows = db.scalars(
        select(ProjectMember).where(
            ProjectMember.company_id == project.company_id,
            ProjectMember.project_id == project.id,
            ProjectMember.active.is_(True),
        ).order_by(ProjectMember.joined_at, ProjectMember.id)
    ).all()
    items = [
        _member_payload(
            db,
            project,
            row.user_id,
            active=True,
            joined_at=row.joined_at,
            roles=roles,
        )
        for row in rows
    ]
    if not any(item["user_id"] == project.owner_user_id for item in items):
        items.insert(
            0,
            _member_payload(
                db,
                project,
                project.owner_user_id,
                active=True,
                joined_at=project.created_at,
                roles=roles,
            ),
        )
    return sorted(items, key=lambda item: (item["role"] != "lead", str(item["joined_at"] or "")))


def _invite_payload(db, row: ProjectInvite, actor: str) -> dict[str, Any]:  # noqa: ANN001
    invitee = db.get(User, row.invitee_user_id)
    inviter = db.get(User, row.inviter_user_id)
    return {
        "invite_id": row.id,
        "project_id": row.project_id,
        "inviter_user_id": row.inviter_user_id,
        "inviter_username": inviter.username if inviter else None,
        "invitee_user_id": row.invitee_user_id,
        "invitee_username": invitee.username if invitee else None,
        "status": row.status,
        "role": "member",
        "scope_revision": int(row.scope_revision or 1),
        "version": int(row.version or 1),
        "created_at": iso_tz(row.created_at),
        "updated_at": iso_tz(row.updated_at),
        "can_accept": row.status == "pending" and actor == row.invitee_user_id,
        "can_decline": row.status == "pending" and actor == row.invitee_user_id,
        "can_cancel": row.status == "pending" and actor == row.inviter_user_id,
        "actions": ["cancel"] if actor == row.inviter_user_id else ["accept", "decline"],
    }


def _invites_payload(db, project: Project, actor: str) -> list[dict[str, Any]]:  # noqa: ANN001
    rows = db.scalars(
        select(ProjectInvite)
        .where(
            ProjectInvite.company_id == project.company_id,
            ProjectInvite.project_id == project.id,
        )
        .order_by(ProjectInvite.created_at, ProjectInvite.id)
    ).all()
    return [_invite_payload(db, row, actor) for row in rows]


def _payload(db, project: Project, roles: frozenset[str], principal) -> dict[str, Any]:  # noqa: ANN001
    lead_agent = db.get(Agent, project.lead_agent_id) if project.lead_agent_id else None
    lead_owner = db.get(User, lead_agent.owner_user_id) if lead_agent else None
    member_count = db.scalar(
        select(func.count(ProjectMember.id)).where(
            ProjectMember.company_id == project.company_id,
            ProjectMember.project_id == project.id,
            ProjectMember.active.is_(True),
        )
    )
    agent_count = db.scalar(
        select(func.count(ProjectAgent.id)).where(
            ProjectAgent.company_id == project.company_id,
            ProjectAgent.project_id == project.id,
            ProjectAgent.active.is_(True),
        )
    )
    mine = "owner" if OWNER in roles else ("member" if roles else None)
    if mine == "member" and lead_agent and lead_agent.owner_user_id == principal.user_id:
        mine = "lead"
    actions = set(roles)
    if OWNER in roles:
        actions.update({"invite", "edit", "archive", "reopen", "add_agent"})
    if roles:
        actions.add("read")
    return {
        "project_id": project.id,
        "id": project.id,
        "name": project.name,
        "description": project.description,
        "status": project.status,
        "owner_user_id": project.owner_user_id,
        "lead_user_id": lead_agent.owner_user_id if lead_agent else project.owner_user_id,
        "lead": lead_owner.username if lead_owner else None,
        "lead_agent_id": project.lead_agent_id,
        "version": int(project.version or 1),
        "expected_version": int(project.version or 1),
        "created_at": iso_tz(project.created_at),
        "updated_at": iso_tz(project.updated_at),
        "archived_at": iso_tz(project.archived_at),
        "member_count": int(member_count or 0),
        "agent_count": int(agent_count or 0),
        "my_role": mine,
        "can_read": bool(roles),
        "can_write": bool(roles),
        "can_edit": OWNER in roles,
        "can_invite": OWNER in roles,
        "can_add_agent": OWNER in roles,
        "can_archive": OWNER in roles and project.status == "active",
        "can_reopen": OWNER in roles and project.status == "archived",
        "actions": sorted(actions),
        "members": _members_payload(db, project, roles),
        "agents": _agents_payload(db, project, roles),
        "invites": _invites_payload(db, project, principal.user_id) if OWNER in roles else [],
    }


def _create_session(db, principal, agent: Agent, project_id: str, now: datetime) -> ChatSession:
    session = ChatSession(
        id=new_id(),
        identity_id=_identity_id(db, principal),
        agent_id=agent.id,
        title="新对话",
        workspace_ref=f"projects/{project_id}/agents/{agent.id}",
        status="idle",
        created_at=now.replace(tzinfo=None),
        updated_at=now.replace(tzinfo=None),
    )
    db.add(session)
    db.flush()
    agent.current_session_id = session.id
    return session


def _set_lead(db, principal, project: Project, user_id: str, now: datetime) -> Agent:  # noqa: ANN001
    user = _user(db, principal, user_id)
    candidate = None
    for attached in (True, False):
        candidate = db.scalar(
            select(Agent).where(
                Agent.company_id == principal.company_id,
                Agent.owner_user_id == user.id,
                Agent.kind == "standard",
                Agent.deleted_at.is_(None),
                or_(Agent.lead_project_id.is_(None), Agent.lead_project_id == project.id),
                or_(
                    Agent.project_id == project.id,
                    Agent.project_id.is_(None) if not attached else Agent.project_id == project.id,
                ),
            ).order_by(Agent.created_at, Agent.id)
        )
        if candidate is not None:
            break
    if candidate is None:
        raise invalid("lead_user_id", "该员工没有可担任负责人的普通 Agent")
    if project.lead_agent_id == candidate.id:
        return candidate
    if project.lead_agent_id:
        old = db.get(Agent, project.lead_agent_id)
        if old is not None:
            old.lead_project_id = None
            if old.project_id == project.id:
                old.project_id = None
                old.scope_revision = int(old.scope_revision or 1) + 1
                old.updated_at = now
            link = db.scalar(
                select(ProjectAgent).where(
                    ProjectAgent.company_id == project.company_id,
                    ProjectAgent.project_id == project.id,
                    ProjectAgent.agent_id == old.id,
                    ProjectAgent.active.is_(True),
                )
            )
            if link is not None:
                link.active = False
                link.version = int(link.version or 1) + 1
                link.updated_at = now
    candidate.lead_project_id = project.id
    candidate.project_id = project.id
    candidate.scope_revision = int(candidate.scope_revision or 1) + 1
    candidate.status = "active"
    candidate.updated_at = now
    db.execute(
        delete(ProjectItem).where(
            ProjectItem.company_id == project.company_id,
            ProjectItem.project_id == project.id,
            ProjectItem.kind == "lead",
        )
    )
    db.add(
        ProjectItem(
            id=new_id(),
            company_id=project.company_id,
            project_id=project.id,
            kind="lead",
            item_id=candidate.id,
            actor=principal.user_id,
            created_at=now,
        )
    )
    link = db.scalar(
        select(ProjectAgent).where(
            ProjectAgent.company_id == project.company_id,
            ProjectAgent.project_id == project.id,
            ProjectAgent.agent_id == candidate.id,
        )
    )
    if link is None:
        db.add(
            ProjectAgent(
                id=new_id(),
                company_id=project.company_id,
                project_id=project.id,
                agent_id=candidate.id,
                added_by=principal.user_id,
                active=True,
                version=1,
                created_at=now,
                updated_at=now,
            )
        )
    else:
        link.active = True
        link.version = int(link.version or 1) + 1
        link.updated_at = now
    project.lead_agent_id = candidate.id
    return candidate


def list_projects(request) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db:
        _company(db, principal)
        rows = db.scalars(
            select(Project)
            .where(Project.company_id == principal.company_id)
            .order_by(Project.created_at, Project.id)
        ).all()
        visible = []
        for row in rows:
            roles = _roles(db, principal, row)
            if not roles:
                continue
            visible.append(_payload(db, row, roles, principal))
        return {"projects": visible}


def create_project(request, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _CREATE_FIELDS)
    name = text_field(body.get("name"), "name", min_len=1, max_len=120)
    description = text_field(body.get("description") or "", "description", min_len=0, max_len=1000)
    now = _now()

    def produce() -> dict[str, Any]:
        _company(db, principal)
        project = Project(
            id=new_id(),
            company_id=principal.company_id,
            owner_user_id=principal.user_id,
            name=str(name),
            description=str(description or ""),
            status="active",
            version=1,
            created_at=now,
            updated_at=now,
        )
        db.add(project)
        db.flush()
        db.add(
            ProjectMember(
                id=new_id(),
                company_id=principal.company_id,
                project_id=project.id,
                user_id=principal.user_id,
                added_by=principal.user_id,
                active=True,
                version=1,
                joined_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        lead = Agent(
            id=new_id(),
            company_id=principal.company_id,
            owner_user_id=principal.user_id,
            kind="standard",
            name=f"{name} · Lead",
            role_description="项目负责人 Agent",
            persona="仅在项目授权范围内工作",
            model_mode="default",
            agent_revision=1,
            version=1,
            skill_ids=[],
            connector_refs=[],
            project_id=project.id,
            lead_project_id=project.id,
            scope_revision=1,
            status="active",
            created_at=now,
            updated_at=now,
        )
        db.add(lead)
        db.flush()
        _create_session(db, principal, lead, project.id, now)
        db.add(
            ProjectAgent(
                id=new_id(),
                company_id=principal.company_id,
                project_id=project.id,
                agent_id=lead.id,
                added_by=principal.user_id,
                active=True,
                version=1,
                created_at=now,
                updated_at=now,
            )
        )
        db.add(
            ProjectItem(
                id=new_id(),
                company_id=principal.company_id,
                project_id=project.id,
                kind="lead",
                item_id=lead.id,
                actor=principal.user_id,
                created_at=now,
            )
        )
        db.add(
            WorkspaceRef(
                id=new_id(),
                company_id=principal.company_id,
                scope_type="project",
                scope_id=project.id,
                actor=principal.user_id,
                revision=1,
                root_ref=f"projects/{project.id}",
                status="active",
                created_at=now,
                updated_at=now,
            )
        )
        project.lead_agent_id = lead.id
        db.flush()
        return {"project": _payload(db, project, frozenset({OWNER}), principal)}

    with db_session.SessionLocal() as db, db.begin():
        return idempotent(
            db,
            principal=principal,
            scope="project:create",
            payload=body,
            produce=produce,
            now=now,
        )


def get_project(request, project_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db:
        row, roles = _authorized_project(
            db, principal, project_id, "read", {OWNER, PROJECT_MEMBER}
        )
        return {"project": _payload(db, row, roles, principal)}


def patch_project(request, project_id: str, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _PATCH_FIELDS)
    if "expected_version" not in body:
        raise invalid("expected_version")
    expected = body["expected_version"]
    if not isinstance(expected, int) or isinstance(expected, bool):
        raise invalid("expected_version")
    if "status" in body and body["status"] not in {"active", "archived"}:
        raise invalid("status")
    now = _now()

    def produce() -> dict[str, Any]:
        row, roles = _authorized_project(
            db, principal, project_id, "edit", {OWNER}, write=True
        )
        check_version(int(row.version or 1), expected)
        if "name" in body:
            row.name = str(text_field(body["name"], "name", min_len=1, max_len=120))
        if "description" in body:
            row.description = str(
                text_field(body["description"], "description", min_len=0, max_len=1000) or ""
            )
        if "status" in body and body["status"] != row.status:
            raise conflict("invalid_transition", "请使用归档或恢复接口改变项目状态")
        if "lead_user_id" in body:
            if not isinstance(body["lead_user_id"], str) or not body["lead_user_id"].strip():
                raise invalid("lead_user_id")
            _set_lead(db, principal, row, body["lead_user_id"], now)
        row.version = int(row.version or 1) + 1
        row.updated_at = now
        db.flush()
        return {"project": _payload(db, row, roles, principal)}

    with db_session.SessionLocal() as db, db.begin():
        return idempotent(
            db,
            principal=principal,
            scope=f"project:{project_id}:patch",
            payload=body,
            produce=produce,
            now=now,
        )


def _invite(db, principal, invite_id: str) -> ProjectInvite:  # noqa: ANN001
    row = db.scalar(
        select(ProjectInvite).where(
            ProjectInvite.id == invite_id, ProjectInvite.company_id == principal.company_id
        )
    )
    if row is None:
        raise not_found("邀请")
    return row


def create_invite(request, project_id: str, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _INVITE_FIELDS)
    value = body.get("user_id") or body.get("username")
    if not isinstance(value, str) or not value.strip():
        raise invalid("user_id")
    role = body.get("role", "member")
    if role not in {"member", "lead"}:
        raise invalid("role")
    now = _now()

    def produce() -> dict[str, Any]:
        project, _ = _authorized_project(
            db, principal, project_id, "invite", {OWNER}, write=True
        )
        invitee = _user(db, principal, value)
        if invitee.id == principal.user_id:
            raise conflict("invite_self", "项目负责人已在项目中")
        active = db.scalar(
            select(ProjectInvite).where(
                ProjectInvite.company_id == principal.company_id,
                ProjectInvite.project_id == project.id,
                ProjectInvite.invitee_user_id == invitee.id,
                ProjectInvite.status == "pending",
            )
        )
        if active is not None:
            raise conflict("invite_exists", "已有未完成的邀请")
        row = ProjectInvite(
            id=new_id(),
            company_id=principal.company_id,
            project_id=project.id,
            inviter_user_id=principal.user_id,
            invitee_user_id=invitee.id,
            scope_revision=int(project.version or 1),
            status="pending",
            active_key=f"{principal.company_id}:{project.id}:{invitee.id}",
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
            scope=f"project:{project_id}:invite",
            payload=body,
            produce=produce,
            now=now,
        )


def invite_action(request, invite_id: str, action: str, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _ACTION_FIELDS)
    now = _now()

    def produce() -> dict[str, Any]:
        row = _invite(db, principal, invite_id)
        project = _project(db, principal, row.project_id, write=action == "accept")
        expected_status = {"accept": "pending", "decline": "pending", "cancel": "pending"}[action]
        if row.status == "accepted" and action == "accept":
            member = db.scalar(
                select(ProjectMember).where(
                    ProjectMember.company_id == principal.company_id,
                    ProjectMember.project_id == project.id,
                    ProjectMember.user_id == row.invitee_user_id,
                )
            )
            return {
                "invite": _invite_payload(db, row, principal.user_id),
                "member": {
                    "user_id": row.invitee_user_id,
                    "status": "active" if member is not None and member.active else "removed",
                },
                "status": row.status,
                "reused": True,
            }
        if row.status != expected_status:
            raise conflict("invite_state", "邀请状态不匹配")
        if is_expired(row.expires_at, now):
            changed = db.execute(
                update(ProjectInvite)
                .where(
                    ProjectInvite.id == row.id,
                    ProjectInvite.status == "pending",
                    ProjectInvite.version == row.version,
                )
                .values(status="expired", active_key=None, version=ProjectInvite.version + 1, updated_at=now)
            ).rowcount
            if changed != 1:
                raise conflict("version_conflict", "邀请版本已变化")
            db.refresh(row)
            raise conflict("invite_expired", "邀请已过期")
        allowed_actor = row.inviter_user_id if action == "cancel" else row.invitee_user_id
        if principal.user_id != allowed_actor:
            raise forbidden("当前员工不能执行该邀请动作")
        if action == "accept":
            if int(row.scope_revision or 0) != int(project.version or 1):
                raise conflict("scope_changed", "项目范围已变化，需要重新邀请")
            member = db.scalar(
                select(ProjectMember).where(
                    ProjectMember.company_id == principal.company_id,
                    ProjectMember.project_id == project.id,
                    ProjectMember.user_id == row.invitee_user_id,
                )
            )
            member_status = "active"
            if member is None:
                member = ProjectMember(
                    id=new_id(),
                    company_id=principal.company_id,
                    project_id=project.id,
                    user_id=row.invitee_user_id,
                    added_by=row.inviter_user_id,
                    active=True,
                    version=1,
                    joined_at=now,
                    created_at=now,
                    updated_at=now,
                )
                db.add(member)
                db.flush()
            elif not member.active:
                # A removed employee does not get membership back by replaying an old invite.
                member_status = "removed"
        changed = db.execute(
            update(ProjectInvite)
            .where(
                ProjectInvite.id == row.id,
                ProjectInvite.company_id == principal.company_id,
                ProjectInvite.status == "pending",
                ProjectInvite.version == row.version,
            )
            .values(
                status="accepted" if action == "accept" else ("declined" if action == "decline" else "cancelled"),
                active_key=None,
                accepted_at=now if action == "accept" else None,
                version=ProjectInvite.version + 1,
                updated_at=now,
            )
        ).rowcount
        if changed != 1:
            raise conflict("version_conflict", "邀请版本已变化")
        db.refresh(row)
        result: dict[str, Any] = {
            "invite": _invite_payload(db, row, principal.user_id),
            "status": row.status,
        }
        if action == "accept":
            result["member"] = {"user_id": row.invitee_user_id, "status": member_status}
        return result

    with db_session.SessionLocal() as db, db.begin():
        return idempotent(
            db,
            principal=principal,
            scope=f"project-invite:{invite_id}:{action}",
            payload=body,
            produce=produce,
            now=now,
        )


def list_members(request, project_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db:
        row, roles = _authorized_project(
            db, principal, project_id, "read", {OWNER, PROJECT_MEMBER}
        )
        return {
            "members": _members_payload(db, row, roles),
            "invites": _invites_payload(db, row, principal.user_id) if OWNER in roles else [],
        }


def get_member(request, project_id: str, user_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db:
        row, roles = _authorized_project(
            db, principal, project_id, "read", {OWNER, PROJECT_MEMBER}
        )
        member = next(
            (
                item
                for item in _members_payload(db, row, roles)
                if item["user_id"] == user_id
            ),
            None,
        )
        if member is None:
            raise not_found("成员")
        return {"member": member}


def remove_member(request, project_id: str, user_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db, db.begin():
        row, roles = _authorized_project(
            db, principal, project_id, "edit", {OWNER, PROJECT_MEMBER}, write=True
        )
        if user_id == row.owner_user_id:
            raise conflict("owner_member", "项目负责人不能被移除")
        if principal.user_id != user_id and OWNER not in roles:
            raise forbidden("只能退出自己")
        member = db.scalar(
            select(ProjectMember).where(
                ProjectMember.company_id == principal.company_id,
                ProjectMember.project_id == row.id,
                ProjectMember.user_id == user_id,
                ProjectMember.active.is_(True),
            )
        )
        if member is None:
            raise not_found("成员")
        changed = db.execute(
            update(ProjectMember)
            .where(
                ProjectMember.id == member.id,
                ProjectMember.company_id == principal.company_id,
                ProjectMember.active.is_(True),
                ProjectMember.version == member.version,
            )
            .values(active=False, version=ProjectMember.version + 1, updated_at=_now())
        ).rowcount
        if changed != 1:
            raise conflict("version_conflict", "成员版本已变化")
        return {"user_id": user_id, "status": "removed", "project_id": row.id}


def _project_agent(db, principal, project: Project, agent_id: str) -> Agent:  # noqa: ANN001
    agent = db.scalar(
        select(Agent).where(
            Agent.id == agent_id,
            Agent.company_id == principal.company_id,
            Agent.deleted_at.is_(None),
        )
    )
    if agent is None:
        raise not_found("Agent")
    if agent.kind == "super":
        raise conflict("personal_agent", "个人 SuperAgent 不可加入项目")
    return agent


def add_agent(request, project_id: str, agent_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db, db.begin():
        row, roles = _authorized_project(
            db, principal, project_id, "add_agent", {OWNER}, write=True
        )
        agent = _project_agent(db, principal, row, agent_id)
        if agent.owner_user_id != principal.user_id:
            raise forbidden("只能将本人拥有管理权限的普通 Agent 加入项目")
        if agent.lead_project_id not in (None, row.id):
            raise conflict("agent_lead", "项目负责人 Agent 不能加入其他项目")
        if agent.project_id not in (None, row.id):
            raise conflict("agent_project", "一个 Agent 同时只能属于一个项目")
        other = db.scalar(
            select(ProjectAgent).where(
                ProjectAgent.company_id == principal.company_id,
                ProjectAgent.agent_id == agent.id,
                ProjectAgent.active.is_(True),
                ProjectAgent.project_id != row.id,
            )
        )
        if other is not None:
            raise conflict("agent_project", "一个 Agent 同时只能属于一个项目")
        now = _now()
        link = db.scalar(
            select(ProjectAgent).where(
                ProjectAgent.company_id == principal.company_id,
                ProjectAgent.project_id == row.id,
                ProjectAgent.agent_id == agent.id,
            )
        )
        if link is None:
            db.add(
                ProjectAgent(
                    id=new_id(),
                    company_id=principal.company_id,
                    project_id=row.id,
                    agent_id=agent.id,
                    added_by=principal.user_id,
                    active=True,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
        else:
            link.active = True
            link.version = int(link.version or 1) + 1
            link.updated_at = now
        agent.project_id = row.id
        agent.scope_revision = int(agent.scope_revision or 1) + 1
        agent.status = "active"
        agent.updated_at = now
        row.version = int(row.version or 1) + 1
        row.updated_at = now
        db.flush()
        return {"agent": _agent_payload(db, agent, can_remove=True)}


def remove_agent(request, project_id: str, agent_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db, db.begin():
        row, roles = _authorized_project(
            db, principal, project_id, "add_agent", {OWNER}, write=True
        )
        agent = _project_agent(db, principal, row, agent_id)
        if agent.lead_project_id == row.id:
            raise conflict("lead_agent", "项目负责人 Agent 不能移出项目")
        link = db.scalar(
            select(ProjectAgent).where(
                ProjectAgent.company_id == principal.company_id,
                ProjectAgent.project_id == row.id,
                ProjectAgent.agent_id == agent.id,
                ProjectAgent.active.is_(True),
            )
        )
        if link is None:
            raise not_found("Agent")
        now = _now()
        link.active = False
        link.version = int(link.version or 1) + 1
        link.updated_at = now
        agent.project_id = None
        agent.scope_revision = int(agent.scope_revision or 1) + 1
        agent.updated_at = now
        row.version = int(row.version or 1) + 1
        row.updated_at = now
        return {"agent_id": agent.id, "status": "removed", "project_id": row.id}


def get_brief(request, project_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db:
        row, _ = _authorized_project(
            db, principal, project_id, "read", {OWNER, PROJECT_MEMBER}
        )
        brief = db.scalar(
            select(ProjectBrief).where(
                ProjectBrief.company_id == principal.company_id,
                ProjectBrief.project_id == row.id,
            )
        )
        if brief is None:
            return {
                "brief": {
                    "project_id": row.id,
                    "content": "",
                    "version": 0,
                    "expected_version": 0,
                    "updated_at": None,
                }
            }
        return {
            "brief": {
                "project_id": row.id,
                "content": brief.content,
                "version": int(brief.version or 1),
                "expected_version": int(brief.version or 1),
                "actor": brief.actor,
                "created_at": iso_tz(brief.created_at),
                "updated_at": iso_tz(brief.updated_at),
                "actions": ["edit"],
            }
        }


def patch_brief(request, project_id: str, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _BRIEF_FIELDS, {"content"})
    content = text_field(body["content"], "content", min_len=0, max_len=60000)
    now = _now()

    def produce() -> dict[str, Any]:
        row, _ = _authorized_project(
            db, principal, project_id, "edit", {OWNER, PROJECT_MEMBER}, write=True
        )
        brief = db.scalar(
            select(ProjectBrief).where(
                ProjectBrief.company_id == principal.company_id,
                ProjectBrief.project_id == row.id,
            )
        )
        if brief is None:
            check_version(0, body.get("expected_version"))
            brief = ProjectBrief(
                id=new_id(),
                company_id=principal.company_id,
                project_id=row.id,
                content=str(content or ""),
                actor=principal.user_id,
                version=1,
                created_at=now,
                updated_at=now,
            )
            db.add(brief)
        else:
            changed = db.execute(
                update(ProjectBrief)
                .where(
                    ProjectBrief.id == brief.id,
                    ProjectBrief.company_id == principal.company_id,
                    ProjectBrief.version == body.get("expected_version", brief.version),
                )
                .values(
                    content=str(content or ""),
                    actor=principal.user_id,
                    version=ProjectBrief.version + 1,
                    updated_at=now,
                )
            ).rowcount
            if changed != 1:
                raise conflict("version_conflict", "简报版本已变化")
            db.refresh(brief)
        return {
            "brief": {
                "project_id": row.id,
                "content": brief.content,
                "version": int(brief.version or 1),
                "expected_version": int(brief.version or 1),
                "actor": brief.actor,
                "created_at": iso_tz(brief.created_at),
                "updated_at": iso_tz(brief.updated_at),
            }
        }

    with db_session.SessionLocal() as db, db.begin():
        return idempotent(
            db,
            principal=principal,
            scope=f"project:{project_id}:brief",
            payload=body,
            produce=produce,
            now=now,
        )


def list_memory(request, project_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db:
        row, _ = _authorized_project(
            db, principal, project_id, "read", {OWNER, PROJECT_MEMBER}
        )
        rows = db.scalars(
            select(ProjectMemory)
            .where(
                ProjectMemory.company_id == principal.company_id,
                ProjectMemory.project_id == row.id,
            )
            .order_by(ProjectMemory.created_at, ProjectMemory.id)
        ).all()
        return {
            "memory": [
                {
                    "memory_id": item.id,
                    "title": item.title,
                    "content": item.content,
                    "source": item.source,
                    "actor": item.actor,
                    "created_at": iso_tz(item.created_at),
                }
                for item in rows
            ]
        }


def create_memory(request, project_id: str, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _MEMORY_FIELDS, {"content"})
    content = text_field(body["content"], "content", min_len=1, max_len=60000)
    title = text_field(body.get("title") or "", "title", min_len=0, max_len=200)
    now = _now()

    def produce() -> dict[str, Any]:
        row, _ = _authorized_project(
            db, principal, project_id, "edit", {OWNER, PROJECT_MEMBER}, write=True
        )
        item = ProjectMemory(
            id=new_id(),
            company_id=principal.company_id,
            project_id=row.id,
            title=str(title or ""),
            content=str(content),
            source="member",
            actor=principal.user_id,
            created_at=now,
        )
        db.add(item)
        db.flush()
        return {
            "memory": {
                "memory_id": item.id,
                "title": item.title,
                "content": item.content,
                "source": item.source,
                "actor": item.actor,
                "created_at": iso_tz(item.created_at),
            }
        }

    with db_session.SessionLocal() as db, db.begin():
        return idempotent(
            db,
            principal=principal,
            scope=f"project:{project_id}:memory",
            payload=body,
            produce=produce,
            now=now,
        )


def _repo_payload(row: ProjectRepo) -> dict[str, Any]:
    return {
        "repo_id": row.id,
        "name": row.name,
        "url": row.url,
        "provider": row.provider,
        "default_branch": row.default_branch,
        "purpose": row.purpose,
        "actor": row.actor,
        "created_at": iso_tz(row.created_at),
    }


def list_repos(request, project_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db:
        row, _ = _authorized_project(
            db, principal, project_id, "read", {OWNER, PROJECT_MEMBER}
        )
        rows = db.scalars(
            select(ProjectRepo)
            .where(
                ProjectRepo.company_id == principal.company_id,
                ProjectRepo.project_id == row.id,
            )
            .order_by(ProjectRepo.created_at, ProjectRepo.id)
        ).all()
        return {"repos": [_repo_payload(item) for item in rows]}


def create_repo(request, project_id: str, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _REPO_FIELDS, {"url"})
    url = text_field(body["url"], "url", min_len=1, max_len=500)
    parsed = urlparse(str(url))
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise invalid("url", "仅接受受控的 http/https 仓库地址")
    name = text_field(body.get("name") or "", "name", min_len=0, max_len=200)
    provider = body.get("provider")
    if provider is not None and not isinstance(provider, str):
        raise invalid("provider")
    branch = text_field(body.get("default_branch") or "main", "default_branch", min_len=1, max_len=120)
    now = _now()

    def produce() -> dict[str, Any]:
        row, _ = _authorized_project(db, principal, project_id, "edit", {OWNER}, write=True)
        item = ProjectRepo(
            id=new_id(),
            company_id=principal.company_id,
            project_id=row.id,
            name=str(name or parsed.netloc),
            url=str(url),
            provider=provider or None,
            default_branch=str(branch),
            purpose="",
            actor=principal.user_id,
            created_at=now,
        )
        db.add(item)
        db.flush()
        return {"repo": _repo_payload(item)}

    with db_session.SessionLocal() as db, db.begin():
        return idempotent(
            db,
            principal=principal,
            scope=f"project:{project_id}:repo",
            payload=body,
            produce=produce,
            now=now,
        )


def _file_payload(row: ProjectFile) -> dict[str, Any]:
    return {
        "file_id": row.id,
        "path": row.path,
        "title": row.title,
        "description": row.description,
        "repo_id": row.repo_id,
        "actor": row.actor,
        "created_at": iso_tz(row.created_at),
    }


def list_files(request, project_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db:
        row, _ = _authorized_project(
            db, principal, project_id, "read", {OWNER, PROJECT_MEMBER}
        )
        rows = db.scalars(
            select(ProjectFile)
            .where(
                ProjectFile.company_id == principal.company_id,
                ProjectFile.project_id == row.id,
            )
            .order_by(ProjectFile.created_at, ProjectFile.id)
        ).all()
        return {"files": [_file_payload(item) for item in rows]}


def create_file(request, project_id: str, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _FILE_FIELDS, {"path"})
    path = text_field(body["path"], "path", min_len=1, max_len=500)
    value = str(path)
    if (
        value.startswith(("/", "\\"))
        or ".." in value.replace("\\", "/").split("/")
        or "\x00" in value
        or ":" in value
    ):
        raise invalid("path", "只接受项目内的相对路径")
    title = text_field(body.get("title") or "", "title", min_len=0, max_len=200)
    description = body.get("description")
    if description is not None and not isinstance(description, str):
        raise invalid("description")
    repo_id = body.get("repo_id")
    if repo_id is not None and not isinstance(repo_id, str):
        raise invalid("repo_id")
    now = _now()

    def produce() -> dict[str, Any]:
        row, _ = _authorized_project(
            db, principal, project_id, "edit", {OWNER, PROJECT_MEMBER}, write=True
        )
        if repo_id:
            repo = db.scalar(
                select(ProjectRepo.id).where(
                    ProjectRepo.id == repo_id,
                    ProjectRepo.company_id == principal.company_id,
                    ProjectRepo.project_id == row.id,
                )
            )
            if repo is None:
                raise invalid("repo_id", "仓库不属于当前项目")
        item = ProjectFile(
            id=new_id(),
            company_id=principal.company_id,
            project_id=row.id,
            path=value,
            title=str(title or ""),
            description=description or None,
            repo_id=repo_id or None,
            actor=principal.user_id,
            created_at=now,
        )
        db.add(item)
        db.flush()
        return {"file": _file_payload(item)}

    with db_session.SessionLocal() as db, db.begin():
        return idempotent(
            db,
            principal=principal,
            scope=f"project:{project_id}:file",
            payload=body,
            produce=produce,
            now=now,
        )


def _task_payload(row: Task) -> dict[str, Any]:
    data = task_payload(row)
    data.update(
        {
            "company_id": row.company_id,
            "actor_id": row.actor_id,
            "project_id": row.project_id,
            "workspace_ref": row.workspace_ref,
            "auth_snapshot_version": row.auth_snapshot_version,
            "assignee_agent_id": row.assignee_agent_id,
        }
    )
    return data


def list_tasks(request, project_id: str) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db:
        row, _ = _authorized_project(
            db, principal, project_id, "read", {OWNER, PROJECT_MEMBER}
        )
        rows = db.scalars(
            select(Task)
            .where(
                Task.company_id == principal.company_id,
                Task.project_id == row.id,
            )
            .order_by(Task.created_at, Task.id)
        ).all()
        return {"tasks": [_task_payload(item) for item in rows]}


def create_task(request, project_id: str, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _TASK_FIELDS, {"goal"})
    goal = text_field(body["goal"], "goal", min_len=1, max_len=20000)
    title = text_field(body.get("title") or "", "title", min_len=0, max_len=200)
    agent_id = body.get("agent_id")
    if agent_id is not None and not isinstance(agent_id, str):
        raise invalid("agent_id")
    criteria = body.get("acceptance_criteria") or []
    if not isinstance(criteria, list) or any(not isinstance(item, str) for item in criteria):
        raise invalid("acceptance_criteria")
    criteria = tuple(dict.fromkeys(item.strip() for item in criteria if item.strip()))
    now = _now()

    def produce() -> dict[str, Any]:
        row, _ = _authorized_project(
            db, principal, project_id, "edit", {OWNER, PROJECT_MEMBER}, write=True
        )
        if agent_id:
            linked = db.scalar(
                select(ProjectAgent.id).where(
                    ProjectAgent.company_id == principal.company_id,
                    ProjectAgent.project_id == row.id,
                    ProjectAgent.agent_id == agent_id,
                    ProjectAgent.active.is_(True),
                )
            )
            if linked is None:
                raise invalid("agent_id", "执行 Agent 不属于当前项目")
            agent = db.get(Agent, agent_id)
        else:
            agent = db.get(Agent, row.lead_agent_id)
        if agent is None or agent.company_id != principal.company_id or agent.kind == "super":
            raise invalid("agent_id", "项目没有可用的普通执行 Agent")
        identity_id = _identity_id(db, principal)
        draft = TaskDraft(
            title=str(title or goal).strip()[:200],
            goal=str(goal),
            acceptance_criteria=criteria,
        )
        task = create_task_row(db, identity_id, draft, now)
        task.company_id = principal.company_id
        task.actor_id = principal.user_id
        task.project_id = row.id
        task.workspace_ref = f"projects/{row.id}/tasks/{task.id}"
        task.auth_snapshot_version = int(principal.auth_version or 1)
        task.assignee_agent_id = agent.id
        task.agent_snapshot = {
            "agent_id": agent.id,
            "name": agent.name,
            "scope_revision": int(agent.scope_revision or 1),
            "agent_revision": int(agent.agent_revision or 1),
        }
        db.add(
            ProjectItem(
                id=new_id(),
                company_id=principal.company_id,
                project_id=row.id,
                kind="task",
                item_id=task.id,
                actor=principal.user_id,
                created_at=now,
            )
        )
        db.flush()
        return {
            "task_id": task.id,
            "status": task.status,
            "created_at": iso_tz(task.created_at),
            "project_id": row.id,
            "actor_id": principal.user_id,
            "agent_id": agent.id,
        }

    with db_session.SessionLocal() as db, db.begin():
        return idempotent(
            db,
            principal=principal,
            scope=f"project:{project_id}:task",
            payload=body,
            produce=produce,
            now=now,
        )


def _change_status(  # noqa: ANN001
    request, project_id: str, status: str, payload: object
) -> dict[str, Any]:
    principal = principal_for(request)
    body = body_object(payload, {"request_id"})
    now = _now()

    def produce() -> dict[str, Any]:
        row, roles = _authorized_project(db, principal, project_id, "edit", {OWNER})
        if status == "archived" and row.status == "archived":
            return {"project": _payload(db, row, roles, principal), "reused": True}
        if status == "active" and row.status == "active":
            return {"project": _payload(db, row, roles, principal), "reused": True}
        row.status = status
        row.archived_at = now if status == "archived" else None
        row.version = int(row.version or 1) + 1
        row.updated_at = now
        db.flush()
        return {"project": _payload(db, row, roles, principal)}

    with db_session.SessionLocal() as db, db.begin():
        return idempotent(
            db,
            principal=principal,
            scope=f"project:{project_id}:{status}",
            payload=body,
            produce=produce,
            now=now,
        )


def archive_project(request, project_id: str, payload: object) -> dict[str, Any]:  # noqa: ANN001
    return _change_status(request, project_id, "archived", payload)


def reopen_project(request, project_id: str, payload: object) -> dict[str, Any]:  # noqa: ANN001
    return _change_status(request, project_id, "active", payload)
