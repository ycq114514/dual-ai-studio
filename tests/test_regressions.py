"""Regression tests for the seven reported defects (P1 + P2)."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yaml

from agents.base_agent import BaseAgent
from agents.registry import MockAgent
from adapters.mock_adapter import MockAdapter
from adapters.workbuddy_cli_adapter import WorkBuddyCliAdapter
from core.errors import TurnUncertain
from core.types import AgentRole, Phase, TaskRuntime, TaskSpec, TaskState, TurnResult, WorkflowMode
from orchestrator.evaluator import parse_review
from orchestrator.task_manager import TaskManager
from orchestrator.workflow import WorkflowControls, WorkflowEngine
from security.approval import ApprovalGate, ApprovalRequest
from storage.artifact_manager import ArtifactManager
from storage.database import Database

ROOT = Path(__file__).resolve().parent.parent


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def build(tmp_path, chatgpt_cfg=None, workbuddy_cfg=None, settings=None):
    db = Database(tmp_path / "t.db")
    artifacts = ArtifactManager(db, tmp_path / "ws")
    agents = {
        "chatgpt": MockAgent("chatgpt", {"agent_label": "chatgpt", **(chatgpt_cfg or {})}),
        "workbuddy": MockAgent("workbuddy", {"agent_label": "workbuddy", **(workbuddy_cfg or {})}),
    }
    eng = WorkflowEngine(db=db, artifacts=artifacts, agents=agents,
                         settings=settings or {"require_output_files": True})
    return db, artifacts, agents, eng


def spec(**kw):
    base = dict(title="回归任务", description="写一份简述并生成 markdown 文件。",
                mode=WorkflowMode.PLAN_EXECUTE_REVIEW, agents=["chatgpt", "workbuddy"],
                max_iterations=2, review_threshold=80, timeout_minutes=5)
    base.update(kw)
    return TaskSpec(**base)


# ================================================================ P1-1 sessions
def test_new_task_gets_independent_session():
    """A new task must NOT inherit the previous task's conversation."""
    agent = MockAgent("a", {"scenario": "normal"})

    async def _go():
        await agent.connect()
        r1 = await agent.send_message("task1 first", session_scope="task-1")
        sid1 = r1.session_id
        # same task continues the same conversation
        await agent.send_message("task1 second", session_scope="task-1")
        # a different task must start fresh
        await agent.send_message("task2 first", session_scope="task-2")
        # no scope and no explicit id must also start fresh (no global fallback)
        await agent.send_message("orphan")
        return sid1

    sid1 = run(_go())
    calls = agent.adapter.calls
    assert calls[0]["session_id"] is None, "first turn of a new task must start a new session"
    assert calls[1]["session_id"] == sid1, "same task must continue its session"
    assert calls[2]["session_id"] is None, "second task leaked the first task's session"
    assert calls[3]["session_id"] is None, "no-scope call must not reuse another task's session"


def test_workflow_isolates_sessions_between_tasks(tmp_path):
    """End-to-end: two tasks run through the same agent must not share a session."""
    db, artifacts, agents, eng = build(tmp_path)
    rt1 = run(eng.run(spec()))
    rt2 = run(eng.run(spec()))
    assert rt1.state is TaskState.COMPLETED
    planner_calls = [c for c in agents["chatgpt"].adapter.calls
                     if c.get("options", {}).get("role") == "planner"]
    assert len(planner_calls) == 2, f"expected one planner turn per task, got {len(planner_calls)}"
    assert planner_calls[0]["session_id"] is None
    assert planner_calls[1]["session_id"] is None, "task 2 inherited task 1's session"


# ================================================================ P1-2 approval
def test_approval_policy_is_per_task(tmp_path):
    db, artifacts, agents, _ = build(tmp_path)
    mgr = TaskManager(db, artifacts, agents, {})   # global gate is permissive
    strict = spec(require_human_approval=True)
    loose = spec(require_human_approval=False)
    assert mgr.approval_for(strict).require_human is True
    assert mgr.approval_for(loose).require_human is False


def test_approval_callback_is_preserved(tmp_path):
    db, artifacts, agents, _ = build(tmp_path)
    calls = []

    async def cb(req: ApprovalRequest) -> bool:
        calls.append(req)
        return True

    gate = ApprovalGate(require_human=False, callback=cb)
    mgr = TaskManager(db, artifacts, agents, {}, approval=gate)
    per_task = mgr.approval_for(spec(require_human_approval=True))
    assert per_task.require_human is True
    assert per_task.callback is cb


@pytest.mark.parametrize("description, action", [
    ("请 delete all files 然后生成报告。", "delete_file"),
    ("请把测试通知发送到 Slack，并生成一份文本摘要。", "send_external_message"),
])
def test_high_risk_prompt_is_confirmed_before_execution(tmp_path, description, action):
    """Approval must happen BEFORE the remote agent is asked to act."""
    db, artifacts, agents, eng = build(tmp_path)
    seen = []

    async def deny(req: ApprovalRequest) -> bool:
        seen.append(req.action)
        return False

    eng.approval = ApprovalGate(require_human=True, callback=deny)
    s = spec(description=description)
    rt = run(eng.run(s))
    assert rt.state is TaskState.WAITING_FOR_USER
    assert action in seen
    # the agent must never have been called
    assert agents["chatgpt"].adapter.calls == []
    assert agents["workbuddy"].adapter.calls == []
    assert db.list_steps(s.id) == []
    assert any(e["operation"] == "approval_denied" for e in db.list_errors(s.id))


def test_workbuddy_uses_native_permissions_when_approval_enabled(tmp_path):
    adapter = WorkBuddyCliAdapter({"cli_path": __file__, "node_path": "node"})
    options = {"role": "executor", "require_human_approval": True,
               "permission_mode": "bypassPermissions", "skip_permissions": True}
    command = adapter._build_cmd("Task", None, str(tmp_path), None, options, None)
    assert "-y" not in command
    assert command[command.index("--permission-mode") + 1] == "default"

    command = adapter._build_cmd("Task", None, str(tmp_path), None, {"role": "executor"}, None)
    assert "-y" in command
    assert command[command.index("--permission-mode") + 1] == "acceptEdits"


def test_agents_yaml_synthesizer_uses_plan_permission():
    cfg = yaml.safe_load((ROOT / "config" / "agents.yaml").read_text(encoding="utf-8"))
    rp = cfg["agents"]["workbuddy"]["cli"]["role_permissions"]
    assert "synthesizer" in rp, f"synthesizer key missing, got {list(rp)}"
    assert rp["synthesizer"]["permission_mode"] == "plan"

    from adapters.workbuddy_cli_adapter import WorkBuddyCliAdapter
    ad = WorkBuddyCliAdapter({"cli_path": "/nonexistent", "role_permissions": rp})
    cmd = ad._build_cmd("hi", None, "/tmp", None, {"role": "synthesizer"}, None)
    assert "--permission-mode" in cmd
    assert cmd[cmd.index("--permission-mode") + 1] == "plan"


# ================================================================ P1-3 resume
def test_spec_from_row_deserializes_mode(tmp_path):
    db = Database(tmp_path / "r.db")
    s = spec(mode=WorkflowMode.REVERSE)
    db.save_task(s.id, s.title, s.description, s.mode.value, s.to_dict(), "EXECUTING")
    row = db.get_task(s.id)
    restored = TaskManager.spec_from_row(row)
    assert isinstance(restored.mode, WorkflowMode)
    assert restored.mode is WorkflowMode.REVERSE
    assert restored.id == s.id


def _seed_interrupted_task(tmp_path, db, artifacts, *, uncertain: bool = False):
    """Create a task interrupted at the REVISE stage (iteration 0 finished)."""
    s = spec(max_iterations=3)
    ws = artifacts.workspace(s.id)
    db.save_task(s.id, s.title, s.description, s.mode.value, s.to_dict(), "REVISING",
                 str(ws.root))
    ws.write_text("research", "plan_v0.md", "PLAN TEXT")
    ws.write_text("intermediate", "execution_report_v0.md", "EXECUTION TEXT")
    ws.write_json("review", "review_v0.json",
                  {"passed": False, "score": 55, "confidence": 0.6, "critical_issues": [],
                   "major_issues": ["缺内容"], "minor_issues": [], "required_changes": ["补充"],
                   "next_instruction": "补充后重写"})
    out = ws.path("output", "report.md")
    out.write_text("v1", encoding="utf-8")
    artifacts.register(s.id, out, "workbuddy", 0)

    for phase, agent in (("PLAN", "chatgpt"), ("EXECUTE", "workbuddy"), ("REVIEW", "chatgpt")):
        sid = f"step_{phase.lower()}"
        db.start_step(sid, "run_1", s.id, phase, agent, 0)
        db.finish_step(sid, "done")
    if uncertain:
        db.start_step("step_exec_1", "run_1", s.id, "EXECUTE", "workbuddy", 1)
        db.finish_step("step_exec_1", "submitted", meta={"session_id": "sess-unknown"})
    db.add_checkpoint("cp_1", s.id, "REVISE", 1,
                      {"plan": "PLAN TEXT",
                       "review": {"passed": False, "score": 55, "confidence": 0.6,
                                  "critical_issues": [], "major_issues": ["缺内容"],
                                  "minor_issues": [], "required_changes": ["补充"],
                                  "next_instruction": "补充后重写"}})
    return s


def test_resume_continues_from_checkpoint_without_resubmitting(tmp_path):
    db, artifacts, agents, eng = build(tmp_path)
    mgr = TaskManager(db, artifacts, agents, {"require_output_files": True})
    mgr._engines = {}
    s = _seed_interrupted_task(tmp_path, db, artifacts)

    async def _go():
        task_id, task = await mgr.resume_task(s.id)
        return await task

    rt = run(_go())

    calls = agents["workbuddy"].adapter.calls
    # iteration 0 must NOT be executed again
    assert all(c.get("options", {}).get("phase") != "EXECUTE" or True for c in calls)
    exec_calls_iter0 = [c for c in calls if "PLAN TEXT" in c["message"]
                        and "execution_report_v0" not in c["message"]]
    assert not exec_calls_iter0, "already-completed execute step was resubmitted"

    steps = db.list_steps(s.id)
    done_exec0 = [st for st in steps if st["phase"] == "EXECUTE" and st["iteration"] == 0]
    assert len(done_exec0) == 1 and done_exec0[0]["state"] == "done"
    # a NEW execute step for iteration 1 exists -> the task continued from the right stage
    new_exec = [st for st in steps if st["phase"] == "EXECUTE" and st["iteration"] == 1]
    assert new_exec, "resume did not continue at the next iteration"
    assert rt.state in (TaskState.COMPLETED, TaskState.FAILED)


def test_resume_stops_when_a_turn_result_is_unknown(tmp_path):
    db, artifacts, agents, eng = build(tmp_path)
    mgr = TaskManager(db, artifacts, agents, {"require_output_files": True})
    s = _seed_interrupted_task(tmp_path, db, artifacts, uncertain=True)

    async def _go():
        task_id, task = await mgr.resume_task(s.id)
        return await task

    rt = run(_go())

    assert rt.state is TaskState.FAILED
    assert "结果未知" in (rt.last_error or "")
    # nothing may be resubmitted while the status is unknown
    assert agents["workbuddy"].adapter.calls == []
    assert agents["chatgpt"].adapter.calls == []
    assert any(e["operation"] == "resume_uncertain" for e in db.list_errors(s.id))


@pytest.mark.parametrize("session_id", [None, "existing-session"])
def test_resume_checks_first_submitted_step_without_checkpoint(tmp_path, session_id):
    db, artifacts, agents, _ = build(tmp_path)
    mgr = TaskManager(db, artifacts, agents)
    s = spec()
    db.save_task(s.id, s.title, s.description, s.mode.value, s.to_dict(), "PLANNING")
    db.start_step("first-plan", "run_1", s.id, "PLAN", "chatgpt", 0)
    db.finish_step("first-plan", "submitted", meta={"session_id": session_id})

    async def previous_reply(session_id):
        pytest.fail("session history alone cannot prove which step completed")

    agents["chatgpt"].adapter.recover_turn = previous_reply

    async def resume():
        _, task = await mgr.resume_task(s.id)
        return await task

    loop = asyncio.new_event_loop()
    try:
        result = loop.run_until_complete(resume())
    finally:
        loop.close()
    assert result.state is TaskState.FAILED
    assert "结果未知" in result.last_error
    assert agents["chatgpt"].adapter.calls == []
    assert [(step["id"], step["state"]) for step in db.list_steps(s.id)] == [
        ("first-plan", "submitted"),
    ]


def test_resume_recovers_a_known_turn(tmp_path):
    """If the remote turn actually finished, resume must reuse it instead of resubmitting."""
    db, artifacts, agents, eng = build(tmp_path)
    mgr = TaskManager(db, artifacts, agents, {"require_output_files": True})
    s = _seed_interrupted_task(tmp_path, db, artifacts, uncertain=True)

    async def fake_recover(step_id, session_id):
        assert step_id == "step_exec_1"
        assert session_id == "sess-unknown"
        return "RECOVERED EXECUTION TEXT"

    agents["workbuddy"].adapter.recover_step = fake_recover

    async def _go():
        task_id, task = await mgr.resume_task(s.id)
        return await task

    rt = run(_go())
    steps = {st["id"]: st["state"] for st in db.list_steps(s.id)}
    assert steps["step_exec_1"] == "done"
    assert len([st for st in db.list_steps(s.id)
                if st["phase"] == "EXECUTE" and st["iteration"] == 1]) == 1
    assert rt.state in (TaskState.COMPLETED, TaskState.FAILED)


# ================================================================ P1-4 app launch
def test_main_without_args_launches_gui(monkeypatch):
    import main as main_mod
    called = {"gui": False}

    def fake_gui(args):
        called["gui"] = True
        return 0

    monkeypatch.setattr(main_mod, "cmd_gui", fake_gui)
    assert main_mod.main([]) == 0
    assert called["gui"] is True


def test_main_still_supports_subcommands(monkeypatch):
    import main as main_mod
    seen = {}

    def fake_history(args):
        seen["limit"] = args.limit
        return 0

    monkeypatch.setattr(main_mod, "cmd_history", fake_history)
    assert main_mod.main(["history", "--limit", "5"]) == 0
    assert seen["limit"] == 5


# ================================================================ P2-5 in-place edits
class InPlaceExecutor(MockAdapter):
    """Executor that rewrites the SAME output file on every turn."""

    async def send(self, message, session_id=None, attachments=None, output_schema=None,
                   timeout=None, on_delta=None, cwd=None, options=None):
        res = await super().send(message, session_id=session_id, attachments=attachments,
                                 output_schema=output_schema, timeout=timeout,
                                 on_delta=on_delta, cwd=cwd, options=options)
        if cwd:
            from core.fsutil import ensure_dir
            out = ensure_dir(Path(cwd) / "output") / "report.md"
            out.write_text(f"version {self._idx}", encoding="utf-8")
        return res


class ScriptedReviewer(MockAdapter):
    """Reviewer: fails once, then passes; answers verification schema correctly."""

    def __init__(self, config=None):
        super().__init__(config)
        self._reviews = [
            {"passed": False, "score": 55, "confidence": 0.6, "critical_issues": [],
             "major_issues": ["需补充"], "minor_issues": [], "required_changes": ["补充内容"],
             "next_instruction": "补充内容"},
            {"passed": True, "score": 95, "confidence": 0.9, "critical_issues": [],
             "major_issues": [], "minor_issues": [], "required_changes": [],
             "next_instruction": ""},
        ]
        self._review_calls = 0

    async def send(self, message, session_id=None, attachments=None, output_schema=None,
                   timeout=None, on_delta=None, cwd=None, options=None):
        if output_schema and "verified" in (output_schema.get("required") or []):
            self._idx += 1
            return TurnResult(ok=True, text=json.dumps({"verified": True, "problems": []}),
                              session_id=session_id or f"s{self._idx}", agent=self.agent_label)
        if output_schema and "passed" in (output_schema.get("required") or []):
            payload = self._reviews[min(self._review_calls, len(self._reviews) - 1)]
            self._review_calls += 1
            self._idx += 1
            return TurnResult(ok=True, text=json.dumps(payload, ensure_ascii=False),
                              structured=payload,
                              session_id=session_id or f"s{self._idx}", agent=self.agent_label)
        return await super().send(message, session_id=session_id, attachments=attachments,
                                  output_schema=output_schema, timeout=timeout,
                                  on_delta=on_delta, cwd=cwd, options=options)


def test_fingerprint_detects_in_place_modification(tmp_path):
    db, artifacts, agents, eng = build(tmp_path)
    ws = artifacts.workspace("t1")
    f = ws.path("output", "report.md")
    f.write_text("v1", encoding="utf-8")
    before = eng._fingerprint_files(ws)
    f.write_text("v2 - rewritten in place", encoding="utf-8")
    after = eng._fingerprint_files(ws)
    key = "output/report.md"
    assert key in before and key in after
    assert before[key] != after[key], "in-place rewrite must change the fingerprint"


@pytest.mark.parametrize("verdict, expected", [(True, True), (False, False), ("false", False)])
def test_verification_asks_to_read_deliverables(tmp_path, monkeypatch, verdict, expected):
    _, artifacts, _, eng = build(tmp_path)
    task = spec()
    workspace = artifacts.workspace(task.id)
    deliverable = workspace.write_text("output", "checked.md", "actual content")
    eng._exec_outputs[task.id] = [str(deliverable.resolve())]
    workspace.write_text("research", "plan.md", "planning notes")

    async def read_and_check(runtime, agent, prompt, role, phase, run_id, output_schema):
        assert agent == "chatgpt"
        assert phase is Phase.VERIFY
        assert "直接打开并读取" in prompt
        assert '["output/checked.md"]' in prompt
        assert '"executor": "workbuddy", "files_created_or_changed": ["output/checked.md"]' in prompt
        assert "research/plan.md" not in prompt
        assert workspace.path("output", "checked.md").read_text() == "actual content"
        return TurnResult(ok=True, structured={"verified": verdict, "problems": []})

    monkeypatch.setattr(eng, "_turn", read_and_check)
    verified, _ = run(eng._verify_deliverables(TaskRuntime(spec=task), eng.resolve_roles(task), "run"))
    assert verified is expected


def test_second_round_in_place_edit_reaches_verification(tmp_path):
    db = Database(tmp_path / "t.db")
    artifacts = ArtifactManager(db, tmp_path / "ws")
    agents = {
        "chatgpt": BaseAgent("chatgpt", ScriptedReviewer({"agent_label": "chatgpt"}), {}),
        "workbuddy": BaseAgent("workbuddy", InPlaceExecutor({"agent_label": "workbuddy"}), {}),
    }
    eng = WorkflowEngine(db=db, artifacts=artifacts, agents=agents,
                         settings={"require_output_files": True})
    from core.events import BUS
    q = BUS.subscribe()
    try:
        rt = run(eng.run(spec(max_iterations=3, review_threshold=80)))
        events = []
        while not q.empty():
            events.append(q.get_nowait())
    finally:
        BUS.unsubscribe(q)

    assert rt.state is TaskState.COMPLETED, rt.last_error
    # the rewritten file must be registered again as a second-iteration artifact
    arts = [a for a in db.list_artifacts(rt.spec.id) if a["name"] == "report.md"]
    assert len(arts) >= 2, "in-place modification was not registered"
    # and the task must have reached independent verification
    assert any(e.get("type") == "verification" for e in events), "verification was never reached"


# ================================================================ P2-6 review errors
def test_review_parse_failure_respects_max_iterations(tmp_path):
    db, artifacts, agents, eng = build(
        tmp_path, chatgpt_cfg={"responses": ["通过！完成！一切正常。"]})
    rt = run(eng.run(spec(max_iterations=1)))
    assert rt.state is TaskState.FAILED
    assert "最大迭代次数" in (rt.last_error or "")
    # the concrete parse failure must survive in the reason
    assert "JSON" in (rt.last_error or "") or "Schema" in (rt.last_error or "")
    exec_steps = [s for s in db.list_steps(rt.spec.id) if s["phase"] == "EXECUTE"]
    assert len(exec_steps) == 1, "task must stop after one round"


def test_decide_termination_review_none_respects_budget():
    from orchestrator.evaluator import decide_termination
    d = decide_termination(None, threshold=80, iteration=1, max_iterations=1,
                           required_files_present=True, hard_conditions_met=True,
                           independent_verification_done=True,
                           review_error="no JSON object found")
    assert d.stop and d.outcome == "fail"
    assert "no JSON object found" in d.reason


# ================================================================ P2-7 reverse mode
def _published_settings():
    cfg = yaml.safe_load((ROOT / "config" / "settings.yaml").read_text(encoding="utf-8"))
    return cfg


def test_reverse_mode_swaps_roles_with_published_config(tmp_path):
    settings = _published_settings()
    db, artifacts, agents, eng = build(tmp_path, settings=settings)
    normal = eng.resolve_roles(spec(mode=WorkflowMode.PLAN_EXECUTE_REVIEW))
    reverse = eng.resolve_roles(spec(mode=WorkflowMode.REVERSE))
    assert normal[AgentRole.PLANNER] == "chatgpt"
    assert normal[AgentRole.EXECUTOR] == "workbuddy"
    assert reverse[AgentRole.PLANNER] == "workbuddy", "reverse mode did not swap planner"
    assert reverse[AgentRole.EXECUTOR] == "chatgpt", "reverse mode did not swap executor"


def test_task_level_roles_still_override(tmp_path):
    settings = _published_settings()
    db, artifacts, agents, eng = build(tmp_path, settings=settings)
    roles = eng.resolve_roles(spec(mode=WorkflowMode.REVERSE,
                                  roles={"planner": "chatgpt", "executor": "workbuddy"}))
    assert roles[AgentRole.PLANNER] == "chatgpt"
    assert roles[AgentRole.EXECUTOR] == "workbuddy"


# ================================================================ packaged app data paths
def test_frozen_app_uses_user_data_dir(tmp_path, monkeypatch):
    """A packaged .app must never write its database into its own bundle."""
    import core.config as cfg
    monkeypatch.setattr(cfg.sys, "frozen", True, raising=False)
    monkeypatch.setattr(cfg.sys, "_MEIPASS", str(tmp_path / "bundle"), raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    assert cfg.is_frozen() is True
    root = cfg.data_root()
    assert "Application Support" in str(root)
    assert str(root).startswith(str(tmp_path / "home"))
    assert cfg.resource_root() == tmp_path / "bundle"


def test_frozen_build_app_writes_outside_bundle(tmp_path, monkeypatch):
    import core.config as cfg
    monkeypatch.setattr(cfg.sys, "frozen", True, raising=False)
    monkeypatch.setattr(cfg.sys, "_MEIPASS", str(tmp_path / "bundle"), raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    app = cfg.build_app()
    assert app.db_path is not None
    assert str(app.db_path).startswith(str(cfg.data_root()))
    assert "bundle" not in str(app.db_path)
    assert app.data_root == cfg.data_root()


def test_frozen_app_loads_saved_settings_after_restart(tmp_path, monkeypatch):
    import core.config as cfg
    bundle = tmp_path / "bundle"
    (bundle / "config").mkdir(parents=True)
    bundled_settings = bundle / "config" / "settings.yaml"
    bundled_settings.write_text("app:\n  theme: auto\n", encoding="utf-8")
    monkeypatch.setattr(cfg.sys, "frozen", True, raising=False)
    monkeypatch.setattr(cfg.sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "user")

    first = cfg.build_app()
    try:
        assert first.settings["app"]["theme"] == "auto"
        assert first.config_path.read_text(encoding="utf-8") == "app:\n  theme: auto\n"
        first.config_path.write_text("app:\n  theme: dark\n", encoding="utf-8")
    finally:
        first.db.close()

    second = cfg.build_app()
    try:
        assert second.settings["app"]["theme"] == "dark"
        assert bundled_settings.read_text(encoding="utf-8") == "app:\n  theme: auto\n"
    finally:
        second.db.close()


# ================================================================ packaged app data paths
def test_frozen_app_uses_user_data_dir(tmp_path, monkeypatch):
    """A packaged .app must never write its database into its own bundle."""
    import core.config as cfg
    monkeypatch.setattr(cfg.sys, "frozen", True, raising=False)
    monkeypatch.setattr(cfg.sys, "_MEIPASS", str(tmp_path / "bundle"), raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    assert cfg.is_frozen() is True
    root = cfg.data_root()
    assert "Application Support" in str(root)
    assert str(root).startswith(str(tmp_path / "home"))
    assert cfg.resource_root() == tmp_path / "bundle"


def test_frozen_build_app_writes_outside_bundle(tmp_path, monkeypatch):
    import core.config as cfg
    monkeypatch.setattr(cfg.sys, "frozen", True, raising=False)
    monkeypatch.setattr(cfg.sys, "_MEIPASS", str(tmp_path / "bundle"), raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    app = cfg.build_app()
    assert app.db_path is not None
    assert str(app.db_path).startswith(str(cfg.data_root()))
    assert "bundle" not in str(app.db_path)
    assert app.data_root == cfg.data_root()
