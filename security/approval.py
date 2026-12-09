"""Human approval gate for high-risk actions."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Awaitable, Callable, List, Optional

from core.errors import ApprovalRequired

HIGH_RISK_ACTIONS = {
    "delete_file": "Deleting files",
    "delete_directory": "Deleting directories",
    "send_external_message": "Sending external messages (email / IM / webhook)",
    "purchase": "Purchasing or subscribing to a paid service",
    "modify_system_settings": "Modifying system settings",
    "upload_sensitive": "Uploading potentially sensitive data",
    "execute_external_code": "Executing code returned by an external agent",
    "expand_file_scope": "Expanding filesystem access beyond the task workspace",
    "use_paid_api": "Using a paid API",
}

RISK_PATTERNS = [
    (r"(?i)\b(rm|delete|unlink|shred)\b.{0,40}\b(file|folder|directory|all)\b", "delete_file"),
    (r"(?i)\b(send|post|publish)\b.{0,40}\b(email|mail|message|webhook|tweet|slack)\b", "send_external_message"),
    (r"(?i)(?:发送|发给|发到|发布|推送).{0,40}(?:Slack|邮件|飞书|微信|钉钉|webhook)"
     r"|(?:Slack|邮件|飞书|微信|钉钉|webhook).{0,40}(?:发送|发给|发到|发布|推送)",
     "send_external_message"),
    (r"(?i)\b(buy|purchase|subscribe|checkout|pay)\b", "purchase"),
    (r"(?i)\b(defaults\s+write|systemsetup|csrutil|spctl|launchctl)\b", "modify_system_settings"),
    (r"(?i)\b(curl|wget)\b.{0,60}\|\s*(ba)?sh", "execute_external_code"),
]


@dataclass
class ApprovalRequest:
    action: str
    detail: str
    task_id: Optional[str] = None
    agent: Optional[str] = None


ApprovalCallback = Callable[[ApprovalRequest], Awaitable[bool]]


class ApprovalGate:
    """Blocks high-risk actions unless a human explicitly approves."""

    def __init__(
        self,
        require_human: bool = True,
        callback: Optional[ApprovalCallback] = None,
        auto_approve: Optional[List[str]] = None,
    ):
        self.require_human = require_human
        self.callback = callback
        self.auto_approve = set(auto_approve or [])
        self._history: List[tuple] = []

    def classify(self, text: str) -> List[str]:
        hits = []
        for pat, action in RISK_PATTERNS:
            if re.search(pat, text or ""):
                hits.append(action)
        return sorted(set(hits))

    def assert_allowed(self, action: str, detail: str = "") -> None:
        if action not in HIGH_RISK_ACTIONS:
            return
        if action in self.auto_approve:
            return
        if not self.require_human:
            return
        raise ApprovalRequired(action, detail)

    async def request(self, action: str, detail: str = "", task_id: Optional[str] = None,
                      agent: Optional[str] = None, *, force: bool = False) -> bool:
        if action in self.auto_approve:
            self._history.append((action, "auto", detail))
            return True
        if not self.require_human and not force:
            self._history.append((action, "not-required", detail))
            return True
        if self.callback is None:
            self._history.append((action, "denied-no-callback", detail))
            return False
        req = ApprovalRequest(action=action, detail=detail, task_id=task_id, agent=agent)
        try:
            approved = bool(await self.callback(req))
        except asyncio.CancelledError:
            raise
        except Exception:
            approved = False
        self._history.append((action, "approved" if approved else "denied", detail))
        return approved

    async def check_text(self, text: str, task_id: Optional[str] = None,
                         agent: Optional[str] = None) -> bool:
        """Scan free text for high-risk operations and ask for approval if needed."""
        for action in self.classify(text):
            ok = await self.request(action, detail=text[:400], task_id=task_id, agent=agent)
            if not ok:
                return False
        return True

    def history(self) -> List[tuple]:
        return list(self._history)
