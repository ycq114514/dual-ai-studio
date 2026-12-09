"""Task lifecycle: create (with duplicate detection), run, pause/stop, resume, export."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.errors import DualAIError
from core.events import BUS
from core.logging import get_logger, log_event
from core.types import TaskRuntime, TaskSpec, TaskState, WorkflowMode
from orchestrator.debate import DebateRunner
from orchestrator.parallel import ParallelRunner
from orchestrator.prompts import PromptLibrary
from orchestrator.workflow import WorkflowControls, WorkflowEngine
from security.approval import ApprovalGate
from security.permissions import Budget, BudgetGuard
from storage.artifact_manager import ArtifactManager
from storage.history import export_json, export_markdown
from storage.project_memory import ProjectMemory, project_key
from core.fsutil import ensure_dir

log = get_logger("dual-ai.tasks")


class DuplicateTask(DualAIError):
    kind = "duplicate"


class TaskManager:
    def __init__(self, db, artifacts: ArtifactManager, agents: Dict[str, Any],
                 settings: Optional[Dict[str, Any]] = None,
                 approval: Optional[ApprovalGate] = None):
        self.db = db
        self.artifacts = artifacts
        self.agents = agents
        self.settings = settings or {}
        self.approval = approval or ApprovalGate(require_human=False)
        self.projects = ProjectMemory(db)
        self.prompts = PromptLibrary(self.settings.get("prompts_dir"))
        self._controls: Dict[str, WorkflowControls] = {}
        self._tasks: Dict[str, asyncio.Task] = {}
        self._runtimes: Dict[str, TaskRuntime] = {}
        self._engines: Dict[str, Any] = {}

    # ---------- engine ----------
    def approval_for(self, spec: Optional[TaskSpec] = None) -> ApprovalGate:
        """Approval policy is PER TASK.

        The GUI checkbox (spec.require_human_approval) must actually take effect;
        the process-wide gate may be permissive while a single task demands
        human confirmation. The callback/auto-approve list of the global gate is
        preserved so the GUI dialog keeps working.
        """
        defaults = self.settings.get("defaults") or {}
        if spec is not None:
            require = bool(spec.require_human_approval)
        else:
            require = bool(defaults.get("require_human_approval", False))
        base = self.approval
        return ApprovalGate(
            require_human=require,
            callback=getattr(base, "callback", None),
            auto_approve=list(getattr(base, "auto_approve", []) or []),
        )

    def engine(self, spec: Optional[TaskSpec] = None) -> WorkflowEngine:
        budget = BudgetGuard(Budget(
            max_turns=int(spec.max_turns if spec and spec.max_turns is not None
                          else (self.settings.get("budget") or {}).get("max_turns",
                                                                      self.settings.get("max_turns", 60))),
            max_minutes=float((spec.timeout_minutes if spec else 60)),
            max_cost_usd=float((self.settings.get("budget") or {}).get("max_cost_usd",
                                                                   self.settings.get("max_cost_usd", 0.0))),
            allow_paid_api=bool(spec.allow_paid_api) if spec else False,
        ))
        return WorkflowEngine(
            db=self.db, artifacts=self.artifacts, agents=self.agents,
            prompts=self.prompts, settings=self.settings, bus=BUS,
            approval=self.approval_for(spec), budget=budget,
        )

    # ---------- dedupe ----------
    @staticmethod
    def fingerprint(spec: TaskSpec) -> str:
        raw = json.dumps({
            "title": spec.title.strip(),
            "description": spec.description.strip(),
            "mode": spec.mode.value,
            "agents": sorted(spec.agents),
            "roles": spec.roles,
            "project": project_key(spec.project),
            "acceptance": spec.acceptance,
        }, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def find_duplicate(self, spec: TaskSpec) -> Optional[Dict[str, Any]]:
        fp = self.fingerprint(spec)
        row = self.db.find_task_by_fingerprint(fp)
        if row and row.get("state") not in {TaskState.COMPLETED.value, TaskState.CANCELLED.value,
                                           TaskState.FAILED.value}:
            return row
        return None

    def _prepare_attachments(self, spec):
        if not spec.attachments:
            return
        ws = self.artifacts.workspace(spec.id)
        by_name = {}
        for value in spec.attachments:
            src = Path(value).expanduser().resolve()
            key = src.name.casefold()
            if key in by_name and by_name[key] != src:
                raise ValueError(f"附件名称重复：{src.name}")
            if not src.is_file():
                raise ValueError(f"附件不可读取：{src.name}")
            by_name[key] = src
        spec.attachments = [str(ws.add_input(source)) for source in by_name.values()]

    def enqueue(self, spec):
        dup = self.find_duplicate(spec)
        if dup:
            raise DuplicateTask(f"相同任务已在运行或等待：{dup['id']}")
        self._prepare_attachments(spec)
        spec.extra.setdefault("fingerprint", self.fingerprint(spec))
        ws = self.artifacts.workspace(spec.id)
        self.db.save_task(spec.id, spec.title, spec.description, spec.mode.value,
                          spec.to_dict(), TaskState.QUEUED.value, str(ws.root))
        return spec.id

    def claim_next(self):
        row = self.db.claim_next_task()
        if row:
            return self.spec_from_row(row)
        return None

    # ---------- run ----------
    async def start(self, spec: TaskSpec, controls: Optional[WorkflowControls] = None,
                    allow_duplicate: bool = False,
                    resume: Optional[Dict[str, Any]] = None) -> Tuple[str, asyncio.Task]:
        if spec.id in self._tasks and not self._tasks[spec.id].done():
            raise DuplicateTask(f"task already running: {spec.id}")
        dup = self.find_duplicate(spec)
        if dup and dup["id"] != spec.id and not allow_duplicate:
            raise DuplicateTask(
                f"identical task already running: {dup['id']} ({dup['state']}). "
                "Resume it or pass allow_duplicate=True."
            )
        self._prepare_attachments(spec)
        spec.extra.setdefault("fingerprint", self.fingerprint(spec))
        # persist before scheduling so duplicate detection and crash recovery work
        ws_root = self.artifacts.workspace(spec.id).root
        self.db.save_task(spec.id, spec.title, spec.description, spec.mode.value,
                          spec.to_dict(), TaskState.CREATED.value, str(ws_root))
        controls = controls or WorkflowControls()
        self._controls[spec.id] = controls
        eng = self.engine(spec)
        self._engines[spec.id] = eng

        async def _run() -> TaskRuntime:
            if spec.mode == WorkflowMode.DEBATE:
                rt = await self._run_alternate(spec, controls, DebateRunner(eng))
            elif spec.mode == WorkflowMode.PARALLEL:
                rt = await self._run_alternate(spec, controls, ParallelRunner(eng))
            else:
                rt = await eng.run(spec, controls, resume=resume)
            if rt.state == TaskState.COMPLETED and spec.project:
                ws = self.artifacts.workspace(spec.id)
                try:
                    self.projects.remember_delivery(spec, [
                        path.relative_to(ws.root).as_posix()
                        for path in ws.scan_outputs() if ws.is_output(path)
                    ])
                except Exception as exc:
                    log_event(log, "project history save failed", level=40,
                              task=spec.id, error=str(exc)[:200])
            self._runtimes[spec.id] = rt
            return rt

        task = asyncio.create_task(_run())
        self._tasks[spec.id] = task
        log_event(log, "task started", task=spec.id, mode=spec.mode.value)
        return spec.id, task

    async def _run_alternate(self, spec, controls, runner):
        try:
            return await asyncio.wait_for(runner.run(spec, controls), spec.timeout_minutes * 60)
        except asyncio.TimeoutError:
            error = f"task timeout after {spec.timeout_minutes} minutes"
            self.db.update_task(spec.id, state=TaskState.FAILED.value, last_error=error)
            BUS.emit("task_finished", task_id=spec.id, state=TaskState.FAILED.value, error=error)
            return TaskRuntime(spec=spec, state=TaskState.FAILED, last_error=error)

    async def wait(self, task_id: str) -> TaskRuntime:
        t = self._tasks.get(task_id)
        if t is None:
            raise KeyError(task_id)
        return await t

    def controls(self, task_id: str) -> Optional[WorkflowControls]:
        return self._controls.get(task_id)

    def pause(self, task_id: str) -> bool:
        c = self._controls.get(task_id)
        if c:
            c.request_pause()
            return True
        return False

    def resume(self, task_id: str) -> bool:
        c = self._controls.get(task_id)
        if c:
            c.request_resume()
            return True
        return False

    def stop(self, task_id: str) -> bool:
        c = self._controls.get(task_id)
        if c:
            c.request_stop()
            return True
        return False

    async def cancel_remote(self, task_id: str) -> bool:
        """Interrupt the remote AI generation of the running turn (scheduling continues)."""
        eng = self._engines.get(task_id)
        if eng is None:
            return False
        return await eng.cancel_current_turn(task_id)

    def inject_instruction(self, task_id: str, note: str) -> bool:
        c = self._controls.get(task_id)
        if c:
            c.manual_instruction = note
            return True
        return False

    def running(self) -> List[str]:
        return [tid for tid, t in self._tasks.items() if not t.done()]

    def runtime(self, task_id: str) -> Optional[TaskRuntime]:
        return self._runtimes.get(task_id)

    # ---------- history ----------
    def history(self, limit: int = 50) -> List[Dict[str, Any]]:
        return self.db.list_tasks(limit)

    def detail(self, task_id: str) -> Dict[str, Any]:
        return {
            "task": self.db.get_task(task_id),
            "messages": self.db.list_messages(task_id),
            "steps": self.db.list_steps(task_id),
            "reviews": self.db.list_reviews(task_id),
            "artifacts": self.db.list_artifacts(task_id),
            "errors": self.db.list_errors(task_id),
        }

    def export(self, task_id: str, fmt: str = "markdown", out_dir: Optional[str] = None) -> Path:
        out_dir = Path(out_dir or (Path(self.settings.get("workspaces_root", "workspaces"))
                                   / task_id / "output"))
        ensure_dir(out_dir)
        if fmt == "json":
            return export_json(self.db, task_id, out_dir / f"report_{task_id}.json")
        return export_markdown(self.db, task_id, out_dir / f"report_{task_id}.md")

    # ---------- resume after restart ----------
    def resumable(self) -> List[Dict[str, Any]]:
        rows = self.db.list_tasks(200)
        return [r for r in rows
                if r.get("state") not in {TaskState.COMPLETED.value, TaskState.CANCELLED.value}]

    @staticmethod
    def spec_from_row(row: Dict[str, Any]) -> TaskSpec:
        """Rebuild a TaskSpec from its stored JSON.

        `mode` must be converted to the enum BEFORE construction: passing the raw
        string left spec.mode as a str and any later `.value` access raised
        AttributeError. The default argument of dict.get() is evaluated eagerly,
        which is what made the old code crash.
        """
        raw = json.loads(row["spec_json"] or "{}")
        fields = {k: v for k, v in raw.items() if k in TaskSpec.__annotations__}
        fields.pop("mode", None)
        mode_value = raw.get("mode") or row.get("mode") or WorkflowMode.PLAN_EXECUTE_REVIEW.value
        spec = TaskSpec(**fields)
        spec.mode = WorkflowMode(mode_value)
        spec.id = row["id"]
        return spec

    async def resume_task(self, task_id: str, controls: Optional[WorkflowControls] = None
                          ) -> Tuple[str, asyncio.Task]:
        row = self.db.get_task(task_id)
        if not row:
            raise KeyError(task_id)
        spec = self.spec_from_row(row)
        if row["state"] in {TaskState.COMPLETED.value, TaskState.CANCELLED.value, TaskState.QUEUED.value}:
            raise ValueError("已完成或已取消的任务不能继续")
        if spec.mode in {WorkflowMode.DEBATE, WorkflowMode.PARALLEL}:
            raise ValueError("此工作模式不支持断点恢复")
        missing = set(spec.agents) - self.agents.keys()
        if missing:
            raise ValueError("任务所需 Agent 未配置：" + ", ".join(sorted(missing)))
        checkpoint = self.db.latest_checkpoint(task_id)
        log_event(log, "task resumed", task=task_id,
                  checkpoint_phase=(checkpoint or {}).get("phase"),
                  checkpoint_iteration=(checkpoint or {}).get("iteration"))
        return await self.start(spec, controls, allow_duplicate=True, resume=checkpoint or {})
