"""Files on disk: the result directory, controlled storage and previews.

Nothing here trusts a name that came from a request or from the CLI's output.
Only real regular files are registered; everything else is reported and skipped.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .config import RESULT_DIR

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")

CODE_EXTENSIONS = frozenset(
    ".py .js .jsx .ts .tsx .vue .java .kt .go .rs .c .h .cpp .hpp .cs .rb .php .swift "
    ".sh .sql .proto .gradle .vue".split()
)
MARKDOWN_EXTENSIONS = frozenset({".md", ".markdown", ".mdx"})
HTML_EXTENSIONS = frozenset({".html", ".htm"})
DATA_EXTENSIONS = frozenset({".json", "yaml", ".yml", "toml", "xml", "csv", ".ini"})
TEXT_EXTENSIONS = frozenset({".txt", ".log", ".rst"})


def artifact_type(name: str) -> str:
    """A coarse, safe category for display: code | markdown | text | data | html | binary."""
    extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if "." + extension in CODE_EXTENSIONS:
        return "code"
    if "." + extension in MARKDOWN_EXTENSIONS:
        return "markdown"
    if "." + extension in HTML_EXTENSIONS:
        return "html"
    if "." + extension in DATA_EXTENSIONS:
        return "data"
    if "." + extension in TEXT_EXTENSIONS:
        return "text"
    return "binary"


def safe_relative(path: str) -> str | None:
    """Normalise a relative path; None when it could leave its base directory."""
    if not path or path != path.strip() or "\\" in path or "\x00" in path:
        return None
    try:
        pure = PurePosixPath(path)
    except ValueError:
        return None
    if pure.is_absolute() or not pure.name:
        return None
    if any(part in ("", ".", "..") for part in pure.parts):
        return None
    return pure.as_posix()


@dataclass(frozen=True)
class FoundFile:
    path: str
    size: int
    source: Path


def collect_files(
    result_dir: Path, max_files: int, max_file_bytes: int
) -> tuple[list[FoundFile], list[str]]:
    """Regular files under the result directory, in a stable order.

    Symlinks, hidden entries and special files are never registered. Files that
    are too large, or arrive past the count limit, are reported instead of
    silently dropped.
    """
    found: list[FoundFile] = []
    skipped: list[str] = []
    if not result_dir.is_dir() or result_dir.is_symlink():
        return found, skipped
    base = result_dir.resolve()

    def walk(directory: Path) -> None:
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError:
            skipped.append(f"{directory.relative_to(result_dir).as_posix() or '.'}：目录无法读取")
            return
        for entry in entries:
            full = Path(entry.path)
            relative = full.relative_to(result_dir).as_posix()
            if entry.is_symlink():
                skipped.append(f"{relative}：符号链接不登记")
                continue
            if entry.is_dir(follow_symlinks=False):
                if not entry.name.startswith("."):
                    walk(full)
                continue
            if not entry.is_file(follow_symlinks=False) or entry.name.startswith("."):
                continue
            try:
                size = entry.stat(follow_symlinks=False).st_size
                inside = full.resolve().is_relative_to(base)
            except OSError:
                skipped.append(f"{relative}：文件无法读取")
                continue
            if not inside:
                skipped.append(f"{relative}：文件不在结果目录内")
            elif size > max_file_bytes:
                skipped.append(f"{relative}：文件超过大小上限")
            elif len(found) >= max_files:
                skipped.append(f"{relative}：文件数量超过上限")
            else:
                found.append(FoundFile(path=relative, size=size, source=full))

    walk(result_dir)
    return found, skipped


def store(root: Path, task_id: str, run_id: str, found: FoundFile, index: int) -> Path:
    """Copy one delivered file into controlled storage; return where it lives."""
    safe = _SAFE_NAME.sub("_", found.source.name).strip("._")[-80:] or "file"
    target = root / task_id / run_id / f"{index:02d}_{safe}"
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(found.source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as reader, open(target, "wb") as writer:
        shutil.copyfileobj(reader, writer)
    return target


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def resolve_stored(root: Path, storage_path: str | None, expected_size: int | None = None) -> Path | None:
    """Turn a stored relative path back into a file, or None if it is not a safe one.

    Re-checked at read time: the path stays inside the root, is not a symlink,
    is a regular file and is exactly as large as when it was registered.
    """
    relative = safe_relative(storage_path or "")
    if relative is None:
        return None
    target = root / relative
    try:
        # Every component must be a real directory or file, never a link.
        current = root
        for part in PurePosixPath(relative).parts:
            current = current / part
            if current.is_symlink():
                return None
        resolved = target.resolve(strict=True)
        if not resolved.is_relative_to(root.resolve()) or not resolved.is_file():
            return None
        if expected_size is not None and resolved.stat().st_size != expected_size:
            return None
    except OSError:
        return None
    return resolved


def read_preview(path: Path, max_bytes: int) -> tuple[str | None, bool, str | None]:
    """(text, truncated, reason). Text files only; anything else explains why."""
    try:
        size = path.stat().st_size
        if size == 0:
            return "", False, None
        with path.open("rb") as handle:
            head = handle.read(max_bytes + 1)
    except OSError:
        return None, False, "文件暂时无法读取"
    if b"\x00" in head[:8192]:
        return None, False, "二进制文件不提供预览"
    truncated = len(head) > max_bytes
    data = head[:max_bytes]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        if truncated:
            text = data.decode("utf-8", "ignore")
        else:
            return None, False, "不是 UTF-8 文本，不提供预览"
    if truncated:
        newline = text.rfind("\n")
        if newline > 0:
            text = text[: newline + 1]
    return text, truncated, None


def result_dir_of(workspace: Path) -> Path:
    return workspace / RESULT_DIR


__all__ = [
    "FoundFile",
    "artifact_type",
    "collect_files",
    "read_preview",
    "resolve_stored",
    "result_dir_of",
    "safe_relative",
    "sha256_of",
    "store",
]
