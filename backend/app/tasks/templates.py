"""Input templates: read-only directories the deployer allows.

The browser only chooses an `input_template_id`; the server decides which
directory that is. Copying never follows a symlink and never copies credentials,
dependency caches or what an earlier run left behind.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from .config import MAX_TEMPLATE_ID, RESULT_DIR

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
MANIFEST = "template.json"

EXCLUDED_DIRS = frozenset(
    {
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".git",
        ".cache",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        "dist",
        "build",
        ".idea",
        ".vscode",
    }
)
CREDENTIAL_NAMES = frozenset(
    {
        ".env",
        ".npmrc",
        ".netrc",
        ".git-credentials",
        ".htpasswd",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
    }
)
CREDENTIAL_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore", ".kdbx")


class TemplateError(Exception):
    """The chosen template cannot be used. The run is reported as failed, never switched."""

    def __init__(self, code: str, note: str) -> None:
        super().__init__(code)
        self.code = code
        self.note = note


def valid_template_id(template_id: str | None) -> bool:
    return bool(template_id) and len(template_id) <= MAX_TEMPLATE_ID and _ID.match(template_id) is not None


def is_credential(name: str) -> bool:
    lower = name.lower()
    return (
        lower.startswith(".env")
        or lower in CREDENTIAL_NAMES
        or lower.endswith(CREDENTIAL_SUFFIXES)
        or "credential" in lower
    )


def template_dir(root: Path | None, template_id: str | None) -> Path | None:
    """The directory of one allowed template, or None when there is no such template."""
    if root is None or not valid_template_id(template_id):
        return None
    directory = root / str(template_id)
    try:
        if directory.is_symlink() or not directory.is_dir():
            return None
    except OSError:
        return None
    return directory


def _manifest(directory: Path) -> tuple[str, str]:
    path = directory / MANIFEST
    try:
        if path.is_symlink() or not path.is_file():
            return directory.name, ""
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return directory.name, ""
    if not isinstance(data, dict):
        return directory.name, ""
    return (
        str(data.get("name") or directory.name)[:80],
        str(data.get("description") or "")[:500],
    )


def list_templates(root: Path | None) -> list[dict[str, Any]]:
    """Every allowed template: id, name and description. Nothing else is exposed."""
    if root is None:
        return []
    try:
        entries = list(os.scandir(root))
    except OSError:
        return []
    templates: list[dict[str, Any]] = []
    for entry in sorted(entries, key=lambda item: item.name):
        if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
            continue
        if not valid_template_id(entry.name):
            continue
        name, description = _manifest(Path(entry.path))
        templates.append({"id": entry.name, "name": name, "description": description})
    return templates


def copy_template(directory: Path, destination: Path, max_bytes: int) -> list[str]:
    """Copy the template's regular files into a new, empty task workspace.

    Symlinks, special files, credentials, caches and results of earlier runs are
    skipped and reported. A template over the total size limit fails the run:
    half an input would silently change what the CLI works on.
    """
    notes: list[str] = []
    total = 0
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    for current, dirnames, filenames in os.walk(directory, followlinks=False):
        here = Path(current)
        kept: list[str] = []
        for name in sorted(dirnames):
            relative = (here / name).relative_to(directory).as_posix()
            if (here / name).is_symlink():
                notes.append(f"跳过符号链接：{relative}")
            elif name in EXCLUDED_DIRS:
                continue
            elif current == str(directory) and name == RESULT_DIR:
                # What another task delivered is not input.
                continue
            else:
                kept.append(name)
        dirnames[:] = kept
        for name in sorted(filenames):
            source = here / name
            relative = source.relative_to(directory).as_posix()
            if source.is_symlink():
                notes.append(f"跳过符号链接：{relative}")
                continue
            if not source.is_file():
                notes.append(f"跳过特殊文件：{relative}")
                continue
            if current == str(directory) and name == MANIFEST:
                continue
            if is_credential(name) or name.startswith(".superagent-"):
                notes.append(f"跳过凭据或上次运行留下的文件：{relative}")
                continue
            try:
                size = source.stat().st_size
                total += size
                if total > max_bytes:
                    raise TemplateError(
                        "template_too_large", f"模板 {directory.name} 超过总大小上限"
                    )
                target = destination / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                descriptor = os.open(source, os.O_RDONLY | nofollow)
                with os.fdopen(descriptor, "rb") as reader, open(target, "wb") as writer:
                    shutil.copyfileobj(reader, writer)
            except TemplateError:
                raise
            except OSError as exc:
                raise TemplateError(
                    "template_invalid", f"模板文件无法复制：{relative}（{type(exc).__name__}）"
                ) from exc
    return notes
