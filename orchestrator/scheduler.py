"""Scheduling primitives: retries with exponential backoff, heartbeat, GUI lock, queue."""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from core.errors import (AgentConnectionError, AgentTimeout, BudgetExceeded, DualAIError,
                         QuotaExceeded, TurnUncertain, UserCancelled)
from core.logging import get_logger, log_event

log = get_logger("dual-ai.scheduler")

# Never auto-retry these: resubmitting could duplicate an expensive turn.
NON_RETRYABLE = (QuotaExceeded, UserCancelled, BudgetExceeded, TurnUncertain)


@dataclass
class RetryPolicy:
    max_attempts: int = 3
    base_delay: float = 2.0
    max_delay: float = 60.0
    jitter: float = 0.3
    retryable: Tuple[type, ...] = (AgentConnectionError, AgentTimeout, asyncio.TimeoutError)

    def delay_for(self, attempt: int) -> float:
        d = min(self.base_delay * (2 ** max(0, attempt - 1)), self.max_delay)
        return d * (1 + random.uniform(-self.jitter, self.jitter))


async def run_with_retry(
    fn: Callable[[], Awaitable[Any]],
    policy: Optional[RetryPolicy] = None,
    on_retry: Optional[Callable[[int, Exception, float], Awaitable[None]]] = None,
    label: str = "operation",
) -> Any:
    policy = policy or RetryPolicy()
    attempt = 0
    while True:
        attempt += 1
        try:
            return await fn()
        except asyncio.CancelledError:
            raise
        except NON_RETRYABLE:
            raise
        except Exception as e:
            retryable = isinstance(e, policy.retryable)
            if not retryable or attempt >= policy.max_attempts:
                log_event(log, "giving up", level=40, label=label, attempt=attempt, error=str(e)[:300])
                raise
            delay = policy.delay_for(attempt)
            log_event(log, "retrying", level=30, label=label, attempt=attempt,
                      delay=round(delay, 1), error=str(e)[:200])
            if on_retry:
                await on_retry(attempt, e, delay)
            await asyncio.sleep(delay)


class GuiLock:
    """Global lock so two automation paths never fight over mouse/keyboard."""

    _lock: Optional[asyncio.Lock] = None

    @classmethod
    def get(cls) -> asyncio.Lock:
        if cls._lock is None:
            cls._lock = asyncio.Lock()
        return cls._lock

    @classmethod
    async def acquire(cls):
        return await cls.get().acquire()

    @classmethod
    def release(cls) -> None:
        try:
            cls.get().release()
        except RuntimeError:
            pass


class Heartbeat:
    """Periodic agent health probe; reports connection loss."""

    def __init__(self, agents: Dict[str, Any], interval: float = 60.0,
                 on_lost: Optional[Callable[[str, str], Awaitable[None]]] = None):
        self.agents = agents
        self.interval = interval
        self.on_lost = on_lost
        self._task: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()
        self.last_ok: Dict[str, float] = {n: time.time() for n in agents}

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
                return
            except asyncio.TimeoutError:
                pass
            for name, agent in self.agents.items():
                try:
                    info = await agent.health_check()
                    if info.get("ok"):
                        self.last_ok[name] = time.time()
                    elif self.on_lost:
                        await self.on_lost(name, str(info.get("detail")))
                except Exception as e:
                    if self.on_lost:
                        await self.on_lost(name, str(e)[:200])

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=5)
            except Exception:
                self._task.cancel()


@dataclass
class QueuedJob:
    job_id: str
    coro_factory: Callable[[], Awaitable[Any]]
    meta: Dict[str, Any] = field(default_factory=dict)


class TaskQueue:
    """Bounded-concurrency async queue for workflow runs."""

    def __init__(self, concurrency: int = 1):
        self.concurrency = max(1, concurrency)
        self._queue: asyncio.Queue = asyncio.Queue()
        self._workers: List[asyncio.Task] = []
        self._results: Dict[str, Any] = {}
        self._errors: Dict[str, Exception] = {}
        self._done: Dict[str, asyncio.Event] = {}

    async def start(self) -> None:
        if self._workers:
            return
        for i in range(self.concurrency):
            self._workers.append(asyncio.create_task(self._worker(i)))

    async def _worker(self, idx: int) -> None:
        while True:
            job: QueuedJob = await self._queue.get()
            try:
                self._results[job.job_id] = await job.coro_factory()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._errors[job.job_id] = e
            finally:
                ev = self._done.get(job.job_id)
                if ev:
                    ev.set()
                self._queue.task_done()

    async def submit(self, job_id: str, coro_factory: Callable[[], Awaitable[Any]],
                     meta: Optional[Dict[str, Any]] = None) -> asyncio.Event:
        ev = asyncio.Event()
        self._done[job_id] = ev
        await self._queue.put(QueuedJob(job_id, coro_factory, meta or {}))
        return ev

    async def wait(self, job_id: str) -> Any:
        ev = self._done.get(job_id)
        if ev is None:
            raise KeyError(job_id)
        await ev.wait()
        if job_id in self._errors:
            raise self._errors[job_id]
        return self._results.get(job_id)

    async def stop(self) -> None:
        for w in self._workers:
            w.cancel()
        self._workers.clear()
