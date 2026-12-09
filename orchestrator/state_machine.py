"""Task state machine with an explicit, validated transition table."""
from __future__ import annotations

from typing import Callable, Dict, List, Optional, Set, Tuple

from core.types import TaskState

ALLOWED: Dict[TaskState, Set[TaskState]] = {
    TaskState.CREATED: {TaskState.CONNECTING, TaskState.CANCELLED, TaskState.FAILED},
    TaskState.CONNECTING: {TaskState.DELIVERING, TaskState.WAITING_FOR_APPROVAL, TaskState.PLANNING, TaskState.EXECUTING, TaskState.REVIEWING,
                           TaskState.RETRYING, TaskState.PAUSED, TaskState.FAILED,
                           TaskState.CANCELLED, TaskState.WAITING_FOR_USER},
    TaskState.PLANNING: {TaskState.DELIVERING, TaskState.WAITING_FOR_APPROVAL, TaskState.EXECUTING, TaskState.REVIEWING, TaskState.WAITING_FOR_USER,
                         TaskState.PAUSED, TaskState.RETRYING,
                         TaskState.FAILED, TaskState.CANCELLED, TaskState.COMPLETED},
    TaskState.EXECUTING: {TaskState.DELIVERING, TaskState.WAITING_FOR_APPROVAL, TaskState.REVIEWING, TaskState.REVISING, TaskState.WAITING_FOR_USER,
                          TaskState.PAUSED, TaskState.RETRYING,
                          TaskState.FAILED, TaskState.CANCELLED, TaskState.COMPLETED},
    TaskState.REVIEWING: {TaskState.DELIVERING, TaskState.WAITING_FOR_APPROVAL, TaskState.REVISING, TaskState.COMPLETED, TaskState.EXECUTING,
                          TaskState.WAITING_FOR_USER, TaskState.PAUSED, TaskState.RETRYING,
                          TaskState.FAILED, TaskState.CANCELLED},
    TaskState.REVISING: {TaskState.DELIVERING, TaskState.WAITING_FOR_APPROVAL, TaskState.REVIEWING, TaskState.EXECUTING, TaskState.WAITING_FOR_USER,
                         TaskState.PAUSED, TaskState.RETRYING,
                         TaskState.FAILED, TaskState.CANCELLED},
    TaskState.DELIVERING: {TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED,
                           TaskState.WAITING_FOR_USER},
    TaskState.WAITING_FOR_APPROVAL: {TaskState.DELIVERING, TaskState.PLANNING, TaskState.EXECUTING, TaskState.REVIEWING,
                                     TaskState.REVISING, TaskState.PAUSED, TaskState.FAILED,
                                     TaskState.CANCELLED},
    TaskState.WAITING_FOR_USER: {TaskState.PLANNING, TaskState.EXECUTING, TaskState.REVIEWING,
                                 TaskState.REVISING, TaskState.PAUSED, TaskState.FAILED,
                                 TaskState.CANCELLED},
    TaskState.PAUSED: {TaskState.CONNECTING, TaskState.PLANNING, TaskState.EXECUTING,
                       TaskState.REVIEWING, TaskState.REVISING, TaskState.RETRYING,
                       TaskState.FAILED, TaskState.CANCELLED},
    TaskState.RETRYING: {TaskState.CONNECTING, TaskState.PLANNING, TaskState.EXECUTING,
                         TaskState.REVIEWING, TaskState.REVISING, TaskState.FAILED,
                         TaskState.CANCELLED},
    TaskState.COMPLETED: set(),
    TaskState.FAILED: {TaskState.CONNECTING, TaskState.CREATED},
    TaskState.CANCELLED: set(),
}


class IllegalTransition(ValueError):
    pass


class StateMachine:
    def __init__(self, initial: TaskState = TaskState.CREATED,
                 on_change: Optional[Callable[[TaskState, TaskState, str], None]] = None):
        self.state = initial
        self.on_change = on_change
        self.history: List[Tuple[float, TaskState, TaskState, str]] = []

    def can(self, to: TaskState) -> bool:
        return to in ALLOWED.get(self.state, set()) or to == self.state

    def transition(self, to: TaskState, reason: str = "", force: bool = False) -> TaskState:
        if to == self.state:
            return self.state
        if not force and not self.can(to):
            raise IllegalTransition(f"{self.state.value} -> {to.value} is not allowed ({reason})")
        prev = self.state
        self.state = to
        import time
        self.history.append((time.time(), prev, to, reason))
        if self.on_change:
            self.on_change(prev, to, reason)
        return self.state

    def is_terminal(self) -> bool:
        return self.state.terminal
