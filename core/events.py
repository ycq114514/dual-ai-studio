"""Async event bus used to decouple the orchestrator from the UI / logging."""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from core.types import now


class EventBus:
    """Fan-out bus. Subscribers get their own asyncio.Queue."""

    def __init__(self, maxsize: int = 2000):
        self._subs: List[asyncio.Queue] = []
        self._maxsize = maxsize
        self._history: List[Dict[str, Any]] = []
        self._keep_history = 500

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._maxsize)
        self._subs.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        if q in self._subs:
            self._subs.remove(q)

    def emit(self, event_type: str, **payload: Any) -> None:
        evt = {"type": event_type, "ts": now(), **payload}
        self._history.append(evt)
        if len(self._history) > self._keep_history:
            self._history = self._history[-self._keep_history:]
        for q in list(self._subs):
            try:
                q.put_nowait(evt)
            except asyncio.QueueFull:
                # Drop oldest to keep the UI alive; never block the orchestrator.
                try:
                    q.get_nowait()
                    q.put_nowait(evt)
                except Exception:
                    pass

    def history(self, task_id: Optional[str] = None) -> List[Dict[str, Any]]:
        if task_id is None:
            return list(self._history)
        return [e for e in self._history if e.get("task_id") == task_id]


BUS = EventBus()
