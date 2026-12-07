"""Pytest configuration.

The macOS sandbox used during development brokers ``mkdir`` and ignores
``exist_ok=True``, which breaks pytest's default ``tmp_path`` fixture once the
base temp directory already exists. We therefore provide an idempotent tmp_path
inside the project so the suite runs in both sandboxed and normal environments.
"""
from __future__ import annotations

import shutil
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.fsutil import ensure_dir  # noqa: E402

BASE = Path(__file__).resolve().parent.parent / ".pytest_tmp"


@pytest.fixture
def tmp_path():
    ensure_dir(BASE)
    p = BASE / f"t_{uuid.uuid4().hex[:12]}"
    ensure_dir(p)
    try:
        yield p
    finally:
        shutil.rmtree(p, ignore_errors=True)
