"""Shared types for Dual AI Studio.

Everything that crosses a layer boundary (UI <-> orchestrator <-> agent <-> adapter)
is defined here so that layers stay decoupled.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Dict, List, Optional


def new_id(prefix: str = "") -> str:
    raw = uuid.uuid4().hex[:12]
    return f"{prefix}{raw}" if prefix else raw


def now() -> float:
    return time.time()


class TaskState(str, Enum):
    CREATED = "CREATED"
    QUEUED = "QUEUED"
    CONNECTING = "CONNECTING"
    PLANNING = "PLANNING"
    EXECUTING = "EXECUTING"
    REVIEWING = "REVIEWING"
    DELIVERING = "DELIVERING"
    REVISING = "REVISING"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    PAUSED = "PAUSED"
    RETRYING = "RETRYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    @property
    def terminal(self) -> bool:
        return self in {TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED}


class Phase(str, Enum):
    DISCUSS = "DISCUSS"
    PLAN_REPAIR = "PLAN_REPAIR"
    SUBTASK = "SUBTASK"
    MERGE = "MERGE"
    TEST = "TEST"
    PLAN = "PLAN"
    EXECUTE = "EXECUTE"
    REVIEW = "REVIEW"
    REVISE = "REVISE"
    VERIFY = "VERIFY"
    SYNTHESIZE = "SYNTHESIZE"
    DELIVER = "DELIVER"


class AgentRole(str, Enum):
    PLANNER = "planner"
    EXECUTOR = "executor"
    REVIEWER = "reviewer"
    SYNTHESIZER = "synthesizer"


class MessageKind(str, Enum):
    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"
    PLAN = "plan"
    EXECUTION = "execution"
    REVIEW = "review"
    INSTRUCTION = "instruction"
    DEBATE = "debate"
    SYNTHESIS = "synthesis"
    STATUS = "status"
    ERROR = "error"


class WorkflowMode(str, Enum):
    PLAN_EXECUTE_REVIEW = "plan_execute_review"
    DEBATE = "debate"
    PARALLEL = "parallel"
    REVERSE = "reverse"
    QUICK = "quick"
    DEEP = "deep"
    COLLABORATIVE = "collaborative"


@dataclass
class Message:
    task_id: str
    agent: str
    kind: MessageKind
    content: str
    role: Optional[AgentRole] = None
    phase: Optional[Phase] = None
    iteration: int = 0
    id: str = field(default_factory=lambda: new_id("msg_"))
    created_at: float = field(default_factory=now)
    meta: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["kind"] = self.kind.value
        d["role"] = self.role.value if self.role else None
        d["phase"] = self.phase.value if self.phase else None
        return d


@dataclass
class Artifact:
    task_id: str
    name: str
    path: str
    agent: str
    iteration: int
    size: int
    sha256: str
    id: str = field(default_factory=lambda: new_id("art_"))
    created_at: float = field(default_factory=now)
    review_status: str = "pending"  # pending | approved | rejected
    kind: str = "file"
    meta: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Capabilities:
    """What an agent can actually do. Anything False must raise UnsupportedCapability."""
    streaming: bool = False
    file_upload: bool = False
    file_download: bool = False
    session_management: bool = False
    cancel: bool = False
    concurrency: bool = False
    structured_output: bool = False
    deep_research: bool = False
    web_search: bool = False
    local_file_access: bool = False
    mcp: bool = False
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class AgentStatus:
    name: str
    adapter: str
    connected: bool = False
    capabilities: Capabilities = field(default_factory=Capabilities)
    model: Optional[str] = None
    mode: Optional[str] = None
    task_state: str = "idle"
    last_error: Optional[str] = None
    last_checked: float = field(default_factory=now)
    detail: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["capabilities"] = self.capabilities.to_dict()
        return d


@dataclass
class TurnResult:
    """Result of one send_message() round trip."""
    ok: bool
    text: str = ""
    session_id: Optional[str] = None
    agent: str = ""
    duration: float = 0.0
    usage: Dict[str, Any] = field(default_factory=dict)
    events: List[Dict[str, Any]] = field(default_factory=list)
    structured: Optional[Dict[str, Any]] = None
    artifacts: List[str] = field(default_factory=list)
    error: Optional[str] = None
    error_kind: Optional[str] = None
    meta: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TaskSpec:
    """User-facing task configuration."""
    title: str
    description: str
    mode: WorkflowMode = WorkflowMode.PLAN_EXECUTE_REVIEW
    agents: List[str] = field(default_factory=lambda: ["chatgpt", "workbuddy"])
    roles: Dict[str, str] = field(default_factory=dict)  # role -> agent name
    max_iterations: int = 3
    review_threshold: int = 80
    timeout_minutes: int = 60
    attachments: List[str] = field(default_factory=list)
    working_dir: Optional[str] = None
    require_human_approval: bool = False
    allow_paid_api: bool = False
    share_files: bool = True
    continue_session: bool = False
    debate_rounds: int = 3
    max_turns: Optional[int] = None
    project: str = ""
    acceptance: Dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: new_id("task_"))
    created_at: float = field(default_factory=now)
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["mode"] = self.mode.value
        return d


@dataclass
class TaskRuntime:
    """Mutable runtime view of a running task."""
    spec: TaskSpec
    state: TaskState = TaskState.CREATED
    phase: Optional[Phase] = None
    iteration: int = 0
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    last_score: Optional[int] = None
    last_error: Optional[str] = None
    stop_requested: bool = False
    pause_requested: bool = False
    phase_started_at: Optional[float] = None
    phase_durations: Dict[str, float] = field(default_factory=dict)

    def elapsed(self) -> float:
        if self.started_at is None:
            return 0.0
        end = self.finished_at if self.finished_at else now()
        return max(0.0, end - self.started_at)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.spec.id,
            "title": self.spec.title,
            "state": self.state.value,
            "phase": self.phase.value if self.phase else None,
            "iteration": self.iteration,
            "elapsed": self.elapsed(),
            "last_score": self.last_score,
            "last_error": self.last_error,
        }
