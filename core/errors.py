"""Error hierarchy. Adapters must raise these instead of leaking vendor errors."""
from __future__ import annotations


class DualAIError(Exception):
    """Base class."""

    kind = "error"


class UnsupportedCapability(DualAIError):
    """The client cannot do this. Never silently degrade."""

    kind = "unsupported_capability"


class AgentConnectionError(DualAIError):
    kind = "connection"


class AgentTimeout(DualAIError):
    kind = "timeout"


class QuotaExceeded(DualAIError):
    """Subscription quota / rate limit hit. Must not auto-retry blindly."""

    kind = "quota"


class OutputSchemaError(DualAIError):
    """Model output did not satisfy the required schema."""

    kind = "output_schema"


class InjectionBlocked(DualAIError):
    """Content was rejected by the prompt-injection guard."""

    kind = "injection"


class PermissionDenied(DualAIError):
    kind = "permission"


class ApprovalRequired(DualAIError):
    """High-risk action needs explicit human approval."""

    kind = "approval_required"

    def __init__(self, action: str, detail: str = ""):
        super().__init__(f"approval required: {action}")
        self.action = action
        self.detail = detail


class UserCancelled(DualAIError):
    kind = "cancelled"


class BudgetExceeded(DualAIError):
    """Local budget guard (turns / minutes / cost) tripped."""

    kind = "budget"


class AdapterNotReady(DualAIError):
    kind = "not_ready"


class TurnUncertain(DualAIError):
    """The turn was submitted but no result was received and recovery failed.

    Must NEVER be auto-retried: resubmitting could duplicate an expensive turn.
    """

    kind = "turn_uncertain"


class TurnUncertain(DualAIError):
    """The turn was submitted but no result was received and recovery failed.

    Must NEVER be auto-retried: resubmitting could duplicate an expensive turn.
    """

    kind = "turn_uncertain"
