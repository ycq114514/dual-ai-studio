"""Recovery: reconnect, orphan-turn lookup, restart-safe resume."""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from core.errors import AgentConnectionError
from core.logging import get_logger, log_event
from orchestrator.scheduler import RetryPolicy, run_with_retry

log = get_logger("dual-ai.recovery")


class Recovery:
    def __init__(self, db, agents: Dict[str, Any], policy: Optional[RetryPolicy] = None):
        self.db = db
        self.agents = agents
        self.policy = policy or RetryPolicy(max_attempts=4, base_delay=2.0)

    async def reconnect(self, name: str) -> bool:
        agent = self.agents.get(name)
        if agent is None:
            return False

        async def _try() -> bool:
            await agent.connect()
            info = await agent.health_check()
            if not info.get("ok"):
                raise AgentConnectionError(str(info.get("detail")))
            return True

        try:
            ok = await run_with_retry(_try, self.policy, label=f"reconnect:{name}")
            log_event(log, "reconnected", agent=name, ok=ok)
            return bool(ok)
        except Exception as e:
            log_event(log, "reconnect failed", level=40, agent=name, error=str(e)[:300])
            return False

    async def recover_pending_turn(self, task_id: str, agent_name: str,
                                   session_id: Optional[str]) -> Optional[str]:
        """Look for an answer that was produced but never received.

        Prevents blindly resubmitting an expensive turn after a crash.
        """
        agent = self.agents.get(agent_name)
        if agent is None or not session_id:
            return None
        try:
            text = await agent.recover_turn(session_id)
        except Exception as e:
            log_event(log, "recover_turn error", level=30, agent=agent_name, error=str(e)[:200])
            return None
        if text:
            log_event(log, "recovered pending turn", task=task_id, agent=agent_name,
                      chars=len(text))
        return text

    def interrupted_tasks(self) -> List[Dict[str, Any]]:
        """Tasks whose last persisted state is not terminal (app was closed mid-run)."""
        rows = self.db.list_tasks(200)
        terminal = {"COMPLETED", "CANCELLED", "FAILED"}
        return [r for r in rows if r.get("state") not in terminal]

    def last_checkpoint(self, task_id: str) -> Optional[Dict[str, Any]]:
        return self.db.latest_checkpoint(task_id)

    async def ensure_all_connected(self) -> Dict[str, bool]:
        out: Dict[str, bool] = {}
        for name in self.agents:
            agent = self.agents[name]
            info = await agent.health_check()
            out[name] = bool(info.get("ok"))
            if not out[name]:
                out[name] = await self.reconnect(name)
        return out
