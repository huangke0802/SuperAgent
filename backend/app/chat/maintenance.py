"""Operator tool for blocked chats.

A session is blocked when a run ended with cleanup unconfirmed, or when the
service restarted after a run had been handed to the Runtime. Unblocking is only
allowed after this tool has confirmed that the old process or container is gone;
changing the row by hand bypasses that check and must not be done.

With no resource recorded for the run the tool cannot confirm anything. It then
refuses, also with its exit code, and the chat stays blocked: its history remains
readable, and continuing needs a new chat.

    uv run python -m app.chat.maintenance list
    uv run python -m app.chat.maintenance check <session_id>
    uv run python -m app.chat.maintenance unblock <session_id>
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

from sqlalchemy import select

from ..db import session as db_session
from ..db.models import ChatRun, ChatSession
from .storage import blocked_message


def _last_run_resource(session_id: str) -> tuple[str | None, str | None]:
    statement = (
        select(ChatRun)
        .where(ChatRun.session_id == session_id)
        .order_by(ChatRun.created_at.desc(), ChatRun.id.desc())
        .limit(1)
    )
    with db_session.SessionLocal() as db:
        run = db.scalars(statement).first()
        if run is None:
            return None, None
        return run.resource_ref, run.status


def resource_state(resource_ref: str | None) -> tuple[str, str]:
    """Return ("gone" | "running" | "unknown", detail).

    `gone` is only ever returned from positive evidence that the process or
    container no longer exists. With nothing recorded there is no such evidence,
    so the answer is `unknown`, never `gone`.
    """
    if not resource_ref:
        return (
            "unknown",
            "no process or container was recorded for the last run, so the tool "
            "cannot confirm that the old CLI has exited",
        )
    kind, _, name = resource_ref.partition(":")
    if kind == "pid":
        if not name.isdigit():
            return "unknown", f"unreadable process reference: {resource_ref}"
        if not os.path.exists("/proc") and sys.platform != "linux":
            return "unknown", "process check is only implemented on Linux"
        try:
            os.kill(int(name), 0)
        except ProcessLookupError:
            return "gone", f"process {name} is not running"
        except PermissionError:
            return "running", f"process {name} exists but belongs to another user"
        return "running", f"process {name} is still running"
    if kind == "container":
        try:
            completed = subprocess.run(
                ["docker", "inspect", "--format", "{{.State.Running}}", name],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return "unknown", "docker is not available to verify the container"
        if completed.returncode != 0:
            return "unknown", "docker inspect failed; confirm the container by hand"
        return ("running" if completed.stdout.strip() == "true" else "gone"), f"container {name}"
    return "unknown", f"unreadable resource reference: {resource_ref}"


def list_blocked() -> list[tuple[str, str, str | None]]:
    with db_session.SessionLocal() as db:
        rows = db.scalars(
            select(ChatSession).where(ChatSession.status == "blocked").order_by(ChatSession.id)
        )
        return [(row.id, row.blocked_code or "blocked", row.blocked_message) for row in rows]


def unblock(session_id: str) -> str:
    resource_ref, _ = _last_run_resource(session_id)
    state, detail = resource_state(resource_ref)
    if state != "gone":
        if state == "unknown":
            return (
                f"REFUSED: {detail}. Verify it by hand outside this tool; if the old "
                "CLI may still be running, leave the chat blocked and start a new one."
            )
        return f"REFUSED: {detail}. Stop the old resource first, then retry."
    with db_session.SessionLocal() as db, db.begin():
        session = db.get(ChatSession, session_id)
        if session is None:
            return "REFUSED: session not found"
        if session.status != "blocked":
            return f"REFUSED: session status is {session.status}, not blocked"
        if session.current_run_id is not None:
            return "REFUSED: a run is still recorded as current"
        session.status = "idle"
        session.blocked_code = None
        session.blocked_message = None
    return (
        "UNBLOCKED: the session can accept sends again. Its history is kept; "
        "start a new chat if the CLI context was lost."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="superagent-chat-maintenance")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="list blocked sessions")
    check = sub.add_parser("check", help="show whether the old resource of a session is gone")
    check.add_argument("session_id")
    release = sub.add_parser(
        "unblock", help="unblock a session after confirming its resource is gone"
    )
    release.add_argument("session_id")
    args = parser.parse_args(argv)

    if args.command == "list":
        rows = list_blocked()
        if not rows:
            print("No blocked sessions.")
        for session_id, code, message in rows:
            print(f"{session_id}  {code}  {message or blocked_message(code)}")
        return 0

    resource_ref, run_status = _last_run_resource(args.session_id)
    state, detail = resource_state(resource_ref)
    print(
        f"last run: {run_status or 'none'}  resource: {resource_ref or 'none'}"
        f"  -> {state}: {detail}"
    )
    if args.command == "check":
        return 0
    result = unblock(args.session_id)
    print(result)
    # A refusal must fail the command: a script must not read it as a success.
    return 1 if result.startswith("REFUSED") else 0


if __name__ == "__main__":
    raise SystemExit(main())
