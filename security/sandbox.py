"""Filesystem jail: every task may only touch its own workspace directory."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Optional

from core.errors import PermissionDenied

# Text-ish formats we are willing to inline into a prompt. Everything else must
# be transferred as a file, never converted to chat text.
TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".json", ".jsonl", ".csv", ".tsv", ".yaml", ".yml",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs", ".c", ".h", ".cpp",
    ".sh", ".sql", ".html", ".css", ".xml", ".toml", ".ini", ".log",
}
BINARY_EXTENSIONS = {
    ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".zip", ".gz",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".mp3", ".mp4", ".mov",
}
ALLOWED_EXTENSIONS = TEXT_EXTENSIONS | BINARY_EXTENSIONS

MAX_INLINE_BYTES = 200_000        # never inline more than this into a prompt
MAX_FILE_BYTES = 512 * 1024 * 1024


def safe_join(root: str | Path, *parts: str) -> Path:
    """Join and verify the result stays inside root. Blocks traversal + symlink escape."""
    root_path = Path(root).expanduser().resolve()
    candidate = root_path
    for p in parts:
        if p in ("", "."):
            continue
        if os.path.isabs(p):
            raise PermissionDenied(f"absolute path not allowed: {p}")
        candidate = candidate / p
    resolved = candidate.resolve() if candidate.exists() else Path(os.path.normpath(str(candidate)))
    if not is_within(resolved, root_path):
        raise PermissionDenied(f"path escapes workspace: {candidate}")
    return resolved


def is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except Exception:
        return False


def validate_path(path: str | Path, root: Optional[str | Path] = None) -> Path:
    p = Path(path).expanduser()
    if root is not None and not is_within(p, Path(root)):
        raise PermissionDenied(f"path outside allowed root: {p}")
    return p.resolve()


def check_extension(path: str | Path, allowed: Optional[Iterable[str]] = None) -> None:
    ext = Path(path).suffix.lower()
    allowed_set = set(allowed) if allowed else ALLOWED_EXTENSIONS
    if ext and ext not in allowed_set:
        raise PermissionDenied(f"file type not allowed: {ext}")


def check_size(path: str | Path, limit: int = MAX_FILE_BYTES) -> int:
    size = Path(path).stat().st_size
    if size > limit:
        raise PermissionDenied(f"file too large: {size} bytes > {limit}")
    return size


def read_text_for_prompt(path: str | Path, limit: int = MAX_INLINE_BYTES) -> str:
    """Read a text file for prompt inlining, with size + type guards."""
    p = Path(path)
    check_extension(p, TEXT_EXTENSIONS)
    size = check_size(p, limit)
    if size > limit:
        raise PermissionDenied("file too large to inline; transfer it as a file instead")
    return p.read_text(encoding="utf-8", errors="replace")


def is_text_file(path: str | Path) -> bool:
    return Path(path).suffix.lower() in TEXT_EXTENSIONS
