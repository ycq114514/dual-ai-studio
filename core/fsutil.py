"""Filesystem helpers that are safe under macOS sandbox shims.

Some hosts (e.g. the WorkBuddy sandbox broker) implement a proxied ``mkdir`` that
ignores ``exist_ok=True`` and raises FileExistsError for an existing directory.
``ensure_dir`` is therefore idempotent by checking first and tolerating the race.
"""
from __future__ import annotations

from pathlib import Path


def ensure_dir(path: str | Path) -> Path:
    p = Path(path)
    if p.is_dir():
        return p
    try:
        p.mkdir(parents=True, exist_ok=True)
    except FileExistsError:
        if not p.is_dir():
            raise
    return p


def ensure_parent(path: str | Path) -> Path:
    p = Path(path)
    ensure_dir(p.parent)
    return p
