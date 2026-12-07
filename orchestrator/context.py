"""Session + context management with summarisation for long tasks.

Sessions are per agent and per task, so a multi-hour task never re-sends the whole
history: we continue the same session and pass a compact, explicitly-hedged summary.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.logging import get_logger, log_event, summarize

log = get_logger("dual-ai.context")


@dataclass
class SessionContext:
    agent: str
    task_id: str
    session_id: Optional[str] = None
    title: str = ""
    created_at: float = field(default_factory=time.time)
    messages: List[Dict[str, Any]] = field(default_factory=list)
    current_task: str = ""
    iteration: int = 0
    files: List[str] = field(default_factory=list)
    summary: str = ""


class ContextManager:
    def __init__(self, db, max_chars: int = 12000):
        self.db = db
        self.max_chars = max_chars
        self._sessions: Dict[str, SessionContext] = {}

    def session(self, agent: str, task_id: str) -> SessionContext:
        key = f"{agent}:{task_id}"
        if key not in self._sessions:
            row = self.db.get_session(agent, task_id)
            ctx = SessionContext(agent=agent, task_id=task_id)
            if row:
                ctx.session_id = row["id"]
                ctx.title = row.get("title") or ""
            self._sessions[key] = ctx
        return self._sessions[key]

    def remember(self, agent: str, task_id: str, session_id: Optional[str],
                 title: str = "", meta: Optional[Dict[str, Any]] = None) -> None:
        ctx = self.session(agent, task_id)
        if session_id:
            ctx.session_id = session_id
        if title:
            ctx.title = title
        if session_id:
            self.db.save_session(session_id, agent, task_id, title or ctx.title, meta or {})

    def add_message(self, agent: str, task_id: str, role: str, content: str) -> None:
        ctx = self.session(agent, task_id)
        ctx.messages.append({"role": role, "content": content, "ts": time.time()})

    def add_file(self, agent: str, task_id: str, path: str) -> None:
        ctx = self.session(agent, task_id)
        if path not in ctx.files:
            ctx.files.append(path)

    # ---------- summarisation ----------
    def build_summary(
        self,
        task_description: str,
        completed: List[str],
        confirmed: List[str],
        pending: List[str],
        latest_review: Optional[Dict[str, Any]],
        key_files: List[str],
        constraints: List[str],
    ) -> str:
        """Compact context block. Unverified claims are never labelled as confirmed."""
        parts: List[str] = ["## 上下文摘要（由本程序生成，非模型臆测）"]
        parts.append(f"### 原始任务目标\n{task_description.strip()[:1500]}")
        if completed:
            parts.append("### 已完成事项\n" + "\n".join(f"- {c}" for c in completed[-12:]))
        if confirmed:
            parts.append("### 已确认结论（仅限经审核确认的内容）\n" +
                         "\n".join(f"- {c}" for c in confirmed[-12:]))
        if pending:
            parts.append("### 尚未完成事项\n" + "\n".join(f"- {p}" for p in pending[-12:]))
        if latest_review:
            parts.append("### 最近一次审核意见\n" +
                         f"- 得分: {latest_review.get('score')}, 通过: {latest_review.get('passed')}\n" +
                         "\n".join(f"- 必须修改: {c}" for c in (latest_review.get('required_changes') or [])[:10]))
        if key_files:
            parts.append("### 关键文件及路径\n" + "\n".join(f"- {f}" for f in key_files[-20:]))
        if constraints:
            parts.append("### 不可丢失的约束\n" + "\n".join(f"- {c}" for c in constraints))
        text = "\n\n".join(parts)
        if len(text) > self.max_chars:
            text = text[: self.max_chars] + "\n...[摘要已截断，完整记录见任务工作目录]"
        return text

    def record_summary(self, agent: str, task_id: str, summary: str) -> None:
        ctx = self.session(agent, task_id)
        ctx.summary = summary
        log_event(log, "context summarised", agent=agent, task=task_id,
                  chars=len(summary), preview=summarize(summary, 120))
