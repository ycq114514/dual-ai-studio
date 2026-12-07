"""Unified agent interface.

Every AI client is exposed through this class so the orchestrator never knows whether
it is talking to a CLI, a GUI automation bridge, or a human.
"""
from __future__ import annotations

import abc
import asyncio
import time
from typing import Any, AsyncIterator, Dict, List, Optional

from adapters.base_adapter import BaseAdapter
from core.errors import UnsupportedCapability
from core.logging import get_logger, log_event
from core.types import AgentStatus, Capabilities, TurnResult, new_id


class BaseAgent(abc.ABC):
    """Adapter-backed agent. Subclasses only declare identity + defaults."""

    display_name: str = "agent"

    def __init__(self, name: str, adapter: BaseAdapter, config: Optional[Dict[str, Any]] = None):
        self.name = name
        self.adapter = adapter
        self.config: Dict[str, Any] = config or {}
        self.status = AgentStatus(name=name, adapter=adapter.name,
                                  capabilities=adapter.capabilities())
        self._turns: Dict[str, TurnResult] = {}
        self._tasks: Dict[str, asyncio.Task] = {}
        self._deltas: Dict[str, List[str]] = {}
        self._session_id: Optional[str] = None
        # task scope -> session id, so two tasks never share a conversation
        self._sessions: Dict[str, Optional[str]] = {}

    # ---------- lifecycle ----------
    async def connect(self) -> None:
        try:
            await self.adapter.connect()
            self.status.connected = True
            self.status.last_error = None
        except Exception as e:
            self.status.connected = False
            self.status.last_error = str(e)[:400]
            raise
        self.status.last_checked = time.time()

    async def disconnect(self) -> None:
        for t in list(self._tasks.values()):
            t.cancel()
        await self.adapter.disconnect()
        self.status.connected = False

    async def health_check(self, deep: bool = False) -> Dict[str, Any]:
        info = await self.adapter.health_check(deep=deep)
        self.status.connected = bool(info.get("ok"))
        self.status.last_checked = time.time()
        self.status.detail = info
        if info.get("model"):
            self.status.model = info["model"]
        if not info.get("ok"):
            self.status.last_error = str(info.get("detail"))[:400]
        else:
            self.status.last_error = None
        return info

    # ---------- sessions ----------
    async def create_session(self, scope: Optional[str] = None) -> Optional[str]:
        if not self.status.capabilities.session_management:
            raise UnsupportedCapability(f"{self.name}: session management not supported")
        sid = await self.adapter.create_session()
        self._remember_session(scope, sid)
        return sid

    @property
    def session_id(self) -> Optional[str]:
        """Last session id seen by this agent (informational only).

        It is NEVER used as a fallback: doing so leaked one task's conversation
        into the next task.
        """
        return self._session_id

    def session_for(self, scope: Optional[str]) -> Optional[str]:
        """Session id remembered for a given task scope (None if unknown)."""
        if scope is None:
            return None
        return self._sessions.get(scope)

    def _remember_session(self, scope: Optional[str], session_id: Optional[str]) -> None:
        if not session_id:
            return
        self._session_id = session_id
        if scope is not None:
            self._sessions[scope] = session_id

    def set_session(self, session_id: Optional[str], scope: Optional[str] = None) -> None:
        self._remember_session(scope, session_id)

    # ---------- messaging ----------
    async def send_message(
        self,
        message: str,
        session_id: Optional[str] = None,
        attachments: Optional[List[str]] = None,
        *,
        options: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
        cwd: Optional[str] = None,
        output_schema: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
        session_scope: Optional[str] = None,
    ) -> TurnResult:
        turn_id = task_id or new_id("turn_")
        # Session resolution, in strict order:
        #   1. explicit session_id (caller knows exactly which conversation to continue)
        #   2. the session remembered for THIS task scope
        #   3. None -> the adapter starts a brand new session
        # Never fall back to self._session_id: that belongs to a different task.
        if session_id is not None:
            sid: Optional[str] = session_id
        elif session_scope is not None:
            sid = self._sessions.get(session_scope)
        else:
            sid = None
        self._deltas[turn_id] = []
        self.status.task_state = "running"

        async def _on_delta(chunk: str) -> None:
            self._deltas.setdefault(turn_id, []).append(chunk)

        try:
            result = await self.adapter.send(
                message,
                session_id=sid,
                attachments=attachments,
                output_schema=output_schema,
                timeout=timeout,
                on_delta=_on_delta,
                cwd=cwd,
                options=options,
            )
        except Exception as e:
            self.status.task_state = "error"
            self.status.last_error = str(e)[:400]
            log_event(get_logger("dual-ai.agent"), "turn failed", level=40,
                      agent=self.name, turn=turn_id, error=str(e)[:300])
            raise
        self.status.task_state = "idle"
        if result.session_id:
            self._remember_session(session_scope, result.session_id)
        self._turns[turn_id] = result
        return result

    async def start_turn(self, message: str, **kwargs) -> str:
        """Fire a turn in the background and return its id (used for long tasks)."""
        turn_id = kwargs.pop("task_id", None) or new_id("turn_")
        task = asyncio.create_task(self.send_message(message, task_id=turn_id, **kwargs))
        self._tasks[turn_id] = task
        return turn_id

    async def get_status(self, task_id: str) -> Dict[str, Any]:
        t = self._tasks.get(task_id)
        if t is not None and not t.done():
            return {"task_id": task_id, "state": "running"}
        res = self._turns.get(task_id)
        if res is None:
            return {"task_id": task_id, "state": "unknown"}
        return {"task_id": task_id, "state": "done" if res.ok else "failed",
                "error": res.error}

    async def get_result(self, task_id: str) -> TurnResult:
        t = self._tasks.get(task_id)
        if t is not None:
            if not t.done():
                await t
            return self._turns[task_id]
        if task_id in self._turns:
            return self._turns[task_id]
        raise UnsupportedCapability(f"{self.name}: no result for {task_id}")

    async def stream_result(self, task_id: str) -> AsyncIterator[str]:
        """Replay buffered deltas, then follow until the turn completes."""
        sent = 0
        while True:
            buf = self._deltas.get(task_id, [])
            while sent < len(buf):
                yield buf[sent]
                sent += 1
            t = self._tasks.get(task_id)
            if t is None or t.done():
                buf = self._deltas.get(task_id, [])
                while sent < len(buf):
                    yield buf[sent]
                    sent += 1
                return
            await asyncio.sleep(0.2)

    async def cancel_task(self, task_id: str) -> bool:
        if not self.status.capabilities.cancel:
            raise UnsupportedCapability(f"{self.name}: cancel not supported")
        t = self._tasks.get(task_id)
        if t is not None and not t.done():
            ok = await self.adapter.cancel(task_id)
            t.cancel()
            return ok or True
        return await self.adapter.cancel(task_id)

    async def recover_turn(self, session_id: str) -> Optional[str]:
        return await self.adapter.recover_turn(session_id)

    async def recover_step(self, step_id: str, session_id: Optional[str]) -> Optional[str]:
        return await self.adapter.recover_step(step_id, session_id)

    # ---------- files ----------
    async def upload_file(self, file_path: str) -> str:
        if not self.status.capabilities.file_upload:
            raise UnsupportedCapability(
                f"{self.name}: file upload not supported; share the workspace path instead")
        return await self.adapter.upload_file(file_path)

    async def list_artifacts(self, task_id: Optional[str] = None) -> List[str]:
        if not self.status.capabilities.file_download:
            raise UnsupportedCapability(f"{self.name}: artifact listing not supported")
        return await self.adapter.list_artifacts(task_id)

    async def download_artifact(self, artifact_id: str, dest: Optional[str] = None) -> str:
        if not self.status.capabilities.file_download:
            raise UnsupportedCapability(f"{self.name}: artifact download not supported")
        return await self.adapter.download_artifact(artifact_id, dest or ".")

    # ---------- capabilities ----------
    async def get_capabilities(self) -> Capabilities:
        return self.status.capabilities

    def snapshot(self) -> Dict[str, Any]:
        return self.status.to_dict()
