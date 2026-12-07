"""Adapter base class.

An adapter knows how to talk to ONE concrete client (CLI / CDP / AX / manual).
It never contains workflow logic.
"""
from __future__ import annotations

import abc
from typing import Any, Awaitable, Callable, Dict, List, Optional

from core.errors import UnsupportedCapability
from core.types import Capabilities, TurnResult

DeltaCallback = Callable[[str], Awaitable[None]]


class BaseAdapter(abc.ABC):
    name: str = "base"
    requires_paid_api: bool = False

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config: Dict[str, Any] = config or {}
        self._connected = False

    # ---------- lifecycle ----------
    async def connect(self) -> None:
        self._connected = True

    async def disconnect(self) -> None:
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    @abc.abstractmethod
    async def health_check(self, deep: bool = False) -> Dict[str, Any]:
        """Return {"ok": bool, "detail": str, ...}. Must never raise for a simple failure."""

    # ---------- conversation ----------
    async def create_session(self) -> Optional[str]:
        raise UnsupportedCapability(f"{self.name}: create_session")

    @abc.abstractmethod
    async def send(
        self,
        message: str,
        session_id: Optional[str] = None,
        attachments: Optional[List[str]] = None,
        output_schema: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
        on_delta: Optional[DeltaCallback] = None,
        cwd: Optional[str] = None,
        options: Optional[Dict[str, Any]] = None,
    ) -> TurnResult:
        """Send one message and wait for the complete answer.

        `options` carries role-specific knobs (permission profile, model override...).
        Adapters must ignore options they do not understand.
        """

    async def cancel(self, turn_id: Optional[str] = None) -> bool:
        raise UnsupportedCapability(f"{self.name}: cancel")

    async def get_status(self, turn_id: str) -> Dict[str, Any]:
        raise UnsupportedCapability(f"{self.name}: get_status")

    async def recover_turn(self, session_id: str) -> Optional[str]:
        """Try to read the answer of a turn that was sent but never received."""
        return None

    async def recover_step(self, step_id: str, session_id: Optional[str]) -> Optional[str]:
        """Return a completed reply only when the adapter can identify the exact step."""
        return None

    # ---------- files ----------
    async def upload_file(self, file_path: str) -> str:
        raise UnsupportedCapability(f"{self.name}: upload_file")

    async def list_artifacts(self, session_id: Optional[str] = None) -> List[str]:
        raise UnsupportedCapability(f"{self.name}: list_artifacts")

    async def download_artifact(self, artifact_id: str, dest: str) -> str:
        raise UnsupportedCapability(f"{self.name}: download_artifact")

    # ---------- capabilities ----------
    @abc.abstractmethod
    def capabilities(self) -> Capabilities:
        ...

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "requires_paid_api": self.requires_paid_api,
            "capabilities": self.capabilities().to_dict(),
        }
