"""Budget + permission guards: turns, wall-clock time, and paid-API refusal."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Dict, Optional

from core.errors import BudgetExceeded, PermissionDenied


@dataclass
class Budget:
    max_turns: int = 40
    max_minutes: float = 60.0
    max_cost_usd: float = 0.0          # 0 == refuse any paid spend
    allow_paid_api: bool = False
    max_consecutive_no_improvement: int = 2


@dataclass
class BudgetGuard:
    budget: Budget = field(default_factory=Budget)
    turns: int = 0
    cost_usd: float = 0.0
    started_at: float = field(default_factory=time.time)
    no_improvement_streak: int = 0

    def charge_turn(self, n: int = 1) -> None:
        self.turns += n
        self.check()

    def charge_cost(self, usd: float) -> None:
        if usd <= 0:
            return
        if not self.budget.allow_paid_api:
            raise PermissionDenied(
                f"paid API spend refused (${usd:.4f}); enable allow_paid_api to permit it"
            )
        self.cost_usd += usd
        self.check()

    def elapsed_minutes(self) -> float:
        return (time.time() - self.started_at) / 60.0

    def note_score(self, score: Optional[int], threshold: int) -> None:
        """Track whether review scores are actually improving."""
        if score is None:
            return
        if getattr(self, "_last_score", None) is not None and score <= self._last_score:
            self.no_improvement_streak += 1
        else:
            self.no_improvement_streak = 0
        self._last_score = score

    def check(self) -> None:
        if self.turns > self.budget.max_turns:
            raise BudgetExceeded(f"turn budget exceeded ({self.turns}/{self.budget.max_turns})")
        if self.elapsed_minutes() > self.budget.max_minutes:
            raise BudgetExceeded(
                f"time budget exceeded ({self.elapsed_minutes():.1f}/{self.budget.max_minutes} min)"
            )
        if self.cost_usd > self.budget.max_cost_usd:
            raise BudgetExceeded(f"cost budget exceeded (${self.cost_usd:.4f})")
        if self.no_improvement_streak >= self.budget.max_consecutive_no_improvement:
            raise BudgetExceeded(
                f"no improvement for {self.no_improvement_streak} consecutive reviews"
            )

    def snapshot(self) -> Dict[str, float]:
        return {
            "turns": self.turns,
            "max_turns": self.budget.max_turns,
            "elapsed_minutes": round(self.elapsed_minutes(), 2),
            "max_minutes": self.budget.max_minutes,
            "cost_usd": round(self.cost_usd, 6),
            "max_cost_usd": self.budget.max_cost_usd,
            "no_improvement_streak": self.no_improvement_streak,
        }


# Adapters that need a separately billed API key must declare themselves here.
PAID_API_ADAPTERS = {"openai_api", "anthropic_api", "gemini_api", "azure_openai"}


def assert_adapter_allowed(adapter_name: str, allow_paid_api: bool = False) -> None:
    if adapter_name in PAID_API_ADAPTERS and not allow_paid_api:
        raise PermissionDenied(
            f"adapter '{adapter_name}' requires a separately paid API key; "
            "disabled by default (allow_paid_api=false)"
        )
