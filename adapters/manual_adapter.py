"""Manual (human-in-the-loop) adapter.

Always works, needs no automation permission. The prompt is written to the task
workspace and the operator pastes the answer back (GUI dialog, or a file).
This is the honest fallback when a client cannot be automated.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from adapters.base_adapter import BaseAdapter, DeltaCallback
from core.errors import AgentTimeout
from core.events import BUS
from core.logging import get_logger, log_event, summarize
from core.types import Capabilities, TurnResult
from core.fsutil import ensure_dir

log = get_logger("dual-ai.manual")

ReplyProvider = Callable[[str, str], Awaitable[Optional[str]]]


class ManualAdapter(BaseAdapter):
    name = "manual"
    requires_paid_api = False

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(config)
        self.workspace = Path(self.config.get("workspace", ".")).expanduser().resolve()
        self.poll_interval = float(self.config.get("poll_interval", 1.0))
        self.reply_provider: Optional[ReplyProvider] = self.config.get("reply_provider")
        self.default_timeout = float(self.config.get("timeout", 3600))
        self.agent_label = self.config.get("agent_label", "workbuddy")

    async def connect(self) -> None:
        ensure_dir(self.workspace / "manual")
        self._connected = True

    async def disconnect(self) -> None:
        self._connected = False

    async def health_check(self, deep: bool = False) -> Dict[str, Any]:
        return {
            "ok": True,
            "detail": "manual adapter ready (human supplies the answer)",
            "adapter": self.name,
            "uses_subscription": True,
            "extra_cost": "none",
        }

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
        ws = Path(cwd) if cwd else self.workspace
        mdir = ws / "manual"
        ensure_dir(mdir)
        turn = f"turn_{int(time.time())}"
        prompt_file = mdir / f"{turn}.prompt.md"
        reply_file = mdir / f"{turn}.reply.md"

        body = message
        if attachments:
            body += "\n\n---\n附件（请在该客户端中手动上传）：\n" + "\n".join(
                f"- {a}" for a in attachments)
        if output_schema:
            import json as _json
            body += ("\n\n---\n请严格按以下 JSON Schema 输出（仅输出 JSON）：\n"
                     + _json.dumps(output_schema, ensure_ascii=False))
        prompt_file.write_text(body, encoding="utf-8")

        BUS.emit("manual_prompt", agent=self.agent_label, turn=turn,
                 prompt_file=str(prompt_file), reply_file=str(reply_file),
                 prompt=message[:4000])
        log_event(log, "manual prompt waiting", turn=turn, prompt=summarize(message, 200))

        started = time.time()
        timeout = timeout or self.default_timeout

        if self.reply_provider is not None:
            try:
                answer = await asyncio.wait_for(
                    self.reply_provider(message, str(prompt_file)), timeout=timeout)
            except asyncio.TimeoutError:
                raise AgentTimeout(f"manual reply timeout after {timeout}s")
            if answer is None:
                return TurnResult(ok=False, agent=self.agent_label, session_id=session_id,
                                  error="operator cancelled", error_kind="cancelled",
                                  duration=time.time() - started)
            return TurnResult(ok=True, agent=self.agent_label, session_id=session_id or turn,
                              text=answer.strip(), duration=time.time() - started,
                              meta={"manual": True, "prompt_file": str(prompt_file)})

        while time.time() - started < timeout:
            if reply_file.exists():
                text = reply_file.read_text(encoding="utf-8", errors="replace").strip()
                if text:
                    return TurnResult(ok=True, agent=self.agent_label,
                                      session_id=session_id or turn, text=text,
                                      duration=time.time() - started,
                                      meta={"manual": True, "prompt_file": str(prompt_file),
                                            "reply_file": str(reply_file)})
            await asyncio.sleep(self.poll_interval)
        raise AgentTimeout(f"manual reply timeout after {timeout}s (expected {reply_file})")

    def capabilities(self) -> Capabilities:
        return Capabilities(
            streaming=False,
            file_upload=False,
            file_download=False,
            session_management=False,
            cancel=False,
            concurrency=False,
            structured_output=False,
            deep_research=True,
            web_search=True,
            local_file_access=True,
            mcp=False,
            notes="Human operator relays messages; fully manual.",
        )
