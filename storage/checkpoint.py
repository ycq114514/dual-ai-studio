"""Checkpointing: snapshot enough state to resume a workflow after a restart."""
from __future__ import annotations

from typing import Any, Dict, Optional

from core.types import new_id


class CheckpointStore:
    def __init__(self, db):
        self.db = db

    def save(self, task_id: str, phase: Optional[str], iteration: int, state: Dict[str, Any]) -> str:
        cp_id = new_id("cp_")
        self.db.add_checkpoint(cp_id, task_id, phase, iteration, state)
        return cp_id

    def load(self, task_id: str) -> Optional[Dict[str, Any]]:
        return self.db.latest_checkpoint(task_id)
