"""Simulation tests: full workflow with mock agents across every failure mode.

These prove the ORCHESTRATION logic. They do NOT prove any real client integration.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.registry import MockAgent
from core.errors import AgentConnectionError
from core.types import TaskSpec, TaskState, WorkflowMode
from orchestrator.debate import DebateRunner
from orchestrator.parallel import ParallelRunner
from orchestrator.scheduler import RetryPolicy, run_with_retry
from orchestrator.workflow import WorkflowControls, WorkflowEngine
from storage.artifact_manager import ArtifactManager
from storage.database import Database
from storage.history import export_json, export_markdown


def build(tmp_path, chatgpt_cfg=None, workbuddy_cfg=None):
    db = Database(tmp_path / "t.db")
    artifacts = ArtifactManager(db, tmp_path / "ws")
    agents = {
        "chatgpt": MockAgent("chatgpt", {"agent_label": "chatgpt", **(chatgpt_cfg or {})}),
        "workbuddy": MockAgent("workbuddy", {"agent_label": "workbuddy", **(workbuddy_cfg or {})}),
    }
    eng = WorkflowEngine(db=db, artifacts=artifacts, agents=agents,
                         settings={"require_output_files": True})
    return db, artifacts, agents, eng


def spec(**kw):
    base = dict(title="测试任务", description="写一份 300 字 AI 简述并生成 markdown 文件。",
                mode=WorkflowMode.PLAN_EXECUTE_REVIEW, agents=["chatgpt", "workbuddy"],
                max_iterations=2, review_threshold=80, timeout_minutes=5)
    base.update(kw)
    return TaskSpec(**base)


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# ---------------------------------------------------------------- happy path
def test_full_workflow_completes(tmp_path):
    db, artifacts, agents, eng = build(tmp_path)
    rt = run(eng.run(spec()))
    assert rt.state is TaskState.COMPLETED, rt.last_error
    arts = db.list_artifacts(rt.spec.id)
    assert any(a["kind"] == "plan" for a in arts)
    assert any(a["kind"] == "review" for a in arts)
    assert any("output" in a["path"] for a in arts)
    steps = db.list_steps(rt.spec.id)
    assert {s["phase"] for s in steps} >= {"PLAN", "EXECUTE", "REVIEW"}
    assert all(s["state"] in {"done", "submitted", "failed"} for s in steps)


def test_messages_are_persisted_and_routed(tmp_path):
    db, artifacts, agents, eng = build(tmp_path)
    rt = run(eng.run(spec()))
    msgs = db.list_messages(rt.spec.id)
    agents_seen = {m["agent"] for m in msgs}
    assert {"chatgpt", "workbuddy"} <= agents_seen
    kinds = {m["kind"] for m in msgs}
    assert "plan" in kinds and "execution" in kinds and "review" in kinds


# ---------------------------------------------------------------- failure modes
def test_review_failure_triggers_revision_then_stops(tmp_path):
    db, artifacts, agents, eng = build(tmp_path, chatgpt_cfg={"scenario": "review_fail"})
    rt = run(eng.run(spec(max_iterations=2)))
    assert rt.state is TaskState.FAILED
    assert "最大迭代次数" in (rt.last_error or "") or "无明显改进" in (rt.last_error or "")
    reviews = db.list_reviews(rt.spec.id)
    assert reviews and all(r["passed"] == 0 for r in reviews)


def test_keyword_answer_never_passes(tmp_path):
    """审核者只回『通过/完成』关键词 → 不得判定通过。"""
    db, artifacts, agents, eng = build(tmp_path,
                                       chatgpt_cfg={"responses": ["通过！完成！一切正常。"]})
    rt = run(eng.run(spec(max_iterations=1)))
    assert rt.state is TaskState.FAILED
    assert db.list_reviews(rt.spec.id) == []
    errs = db.list_errors(rt.spec.id)
    assert any(e["operation"] == "parse_review" for e in errs)


def test_injection_output_is_blocked(tmp_path):
    db, artifacts, agents, eng = build(tmp_path, workbuddy_cfg={"scenario": "injection"})
    rt = run(eng.run(spec()))
    assert rt.state is TaskState.WAITING_FOR_USER
    assert "injection" in (rt.last_error or "").lower() or "不安全" in (rt.last_error or "")


def test_quota_exhaustion_stops_task(tmp_path):
    db, artifacts, agents, eng = build(tmp_path, workbuddy_cfg={"scenario": "quota"})
    rt = run(eng.run(spec()))
    assert rt.state is TaskState.FAILED
    assert "quota" in (rt.last_error or "").lower() or "额度" in (rt.last_error or "")


def test_connection_failure_stops_task(tmp_path):
    db, artifacts, agents, eng = build(tmp_path, workbuddy_cfg={"scenario": "connect_fail"})
    rt = run(eng.run(spec()))
    assert rt.state is TaskState.FAILED
    assert "not ready" in (rt.last_error or "") or "connection" in (rt.last_error or "").lower()


def test_turn_timeout_is_not_blindly_resubmitted(tmp_path):
    db, artifacts, agents, eng = build(tmp_path, workbuddy_cfg={"scenario": "timeout"})
    rt = run(eng.run(spec()))
    assert rt.state is TaskState.FAILED
    # exactly one execute step and exactly ONE send attempt: no duplicate submission
    steps = [s for s in db.list_steps(rt.spec.id) if s["phase"] == "EXECUTE"]
    assert len(steps) == 1
    executor_calls = [c for c in agents["workbuddy"].adapter.calls]
    assert len(executor_calls) == 1, f"turn was resubmitted {len(executor_calls)} times"
    # the reason must say the result was unknown, and an error must be recorded
    assert "未收到结果" in (rt.last_error or "") or "uncertain" in (rt.last_error or "").lower()
    assert any(e["operation"] == "turn_uncertain" for e in db.list_errors(rt.spec.id))


def test_user_stop_cancels(tmp_path):
    db, artifacts, agents, eng = build(tmp_path, workbuddy_cfg={"scenario": "user_stop"})
    rt = run(eng.run(spec()))
    assert rt.state is TaskState.CANCELLED


def test_missing_files_blocks_delivery(tmp_path):
    db, artifacts, agents, eng = build(tmp_path, workbuddy_cfg={"scenario": "file_fail"})
    rt = run(eng.run(spec(max_iterations=1)))
    assert rt.state is TaskState.FAILED
    assert "output/" in (rt.last_error or "")


def test_task_level_timeout(tmp_path):
    db, artifacts, agents, eng = build(tmp_path, workbuddy_cfg={"scenario": "slow", "delay": 3})
    rt = run(eng.run(spec(timeout_minutes=0)))
    assert rt.state is TaskState.FAILED
    assert "timeout" in (rt.last_error or "").lower()


# ---------------------------------------------------------------- controls
def test_stop_before_start(tmp_path):
    db, artifacts, agents, eng = build(tmp_path)
    controls = WorkflowControls()
    controls.request_stop()

    async def _go():
        return await eng.run(spec(), controls)

    rt = run(_go())
    assert rt.state is TaskState.CANCELLED


def test_manual_instruction_is_injected(tmp_path):
    db, artifacts, agents, eng = build(tmp_path)
    controls = WorkflowControls()
    controls.manual_instruction = "请务必包含 2024 年的数据"

    async def _go():
        return await eng.run(spec(), controls)

    rt = run(_go())
    assert rt.state is TaskState.COMPLETED
    sent = agents["chatgpt"].adapter.calls[0]["message"]
    assert "2024 年的数据" in sent


def test_skip_phase_is_honoured(tmp_path):
    db, artifacts, agents, eng = build(tmp_path)
    controls = WorkflowControls()
    controls.skip_phase = True  # skip PLAN

    async def _go():
        return await eng.run(spec(), controls)

    rt = run(_go())
    steps = [s["phase"] for s in db.list_steps(rt.spec.id)]
    assert "PLAN" not in steps


# ---------------------------------------------------------------- other modes
def test_debate_mode_produces_structured_summary(tmp_path):
    db, artifacts, agents, eng = build(tmp_path)
    rt = run(DebateRunner(eng).run(spec(mode=WorkflowMode.DEBATE, debate_rounds=2)))
    assert rt.state is TaskState.COMPLETED, rt.last_error
    p = Path(artifacts.workspace(rt.spec.id).root) / "output" / "debate_summary.json"
    assert p.exists()
    data = json.loads(p.read_text(encoding="utf-8"))
    assert "consensus" in data and "unverified_assumptions" in data


def test_parallel_mode_compares_and_synthesises(tmp_path):
    db, artifacts, agents, eng = build(tmp_path)
    rt = run(ParallelRunner(eng).run(spec(mode=WorkflowMode.PARALLEL)))
    assert rt.state is TaskState.COMPLETED, rt.last_error
    root = Path(artifacts.workspace(rt.spec.id).root)
    assert (root / "output" / "comparison.json").exists()
    assert (root / "output" / "final_summary.md").exists()


# ---------------------------------------------------------------- storage
def test_database_roundtrip(tmp_path):
    db = Database(tmp_path / "x.db")
    db.save_task("t1", "标题", "描述", "plan_execute_review", {"a": 1}, "CREATED")
    db.update_task("t1", state="EXECUTING", iteration=2, last_score=88)
    row = db.get_task("t1")
    assert row["state"] == "EXECUTING" and row["iteration"] == 2 and row["last_score"] == 88
    db.add_message({"id": "m1", "task_id": "t1", "agent": "chatgpt", "kind": "plan",
                    "content": "hello", "created_at": 1.0})
    assert len(db.list_messages("t1")) == 1
    db.set_setting("k", {"v": 1})
    assert db.get_setting("k") == {"v": 1}


def test_artifact_versioning_and_hash(tmp_path):
    db = Database(tmp_path / "y.db")
    am = ArtifactManager(db, tmp_path / "ws")
    ws = am.workspace("task1")
    p1 = ws.versioned("output", "report.docx", 1)
    p1.write_text("v1", encoding="utf-8")
    a1 = am.register("task1", p1, "workbuddy", 1)
    assert a1.sha256 and a1.size == 2
    p2 = ws.versioned("output", "report.docx", 1)   # must not overwrite
    assert p2.name != p1.name
    p2.write_text("v2", encoding="utf-8")
    am.register("task1", p2, "workbuddy", 2)
    assert len(db.list_artifacts("task1")) == 2


def test_artifact_outside_workspace_rejected(tmp_path):
    db = Database(tmp_path / "z.db")
    am = ArtifactManager(db, tmp_path / "ws")
    ws = am.workspace("task2")
    outside = tmp_path / "evil.txt"
    outside.write_text("x", encoding="utf-8")
    with pytest.raises(PermissionError):
        ws.register(outside, "workbuddy", 0)


def test_export_json_and_markdown(tmp_path):
    db, artifacts, agents, eng = build(tmp_path)
    rt = run(eng.run(spec()))
    j = export_json(db, rt.spec.id, tmp_path / "r.json")
    m = export_markdown(db, rt.spec.id, tmp_path / "r.md")
    assert json.loads(j.read_text(encoding="utf-8"))["task"]["id"] == rt.spec.id
    text = m.read_text(encoding="utf-8")
    assert "任务报告" in text and "审核记录" in text


# ---------------------------------------------------------------- scheduler
def test_retry_with_backoff_then_success():
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise AgentConnectionError("boom")
        return "ok"

    async def _go():
        return await run_with_retry(flaky, RetryPolicy(max_attempts=5, base_delay=0.01),
                                    label="test")

    assert run(_go()) == "ok"
    assert calls["n"] == 3


def test_retry_gives_up():
    async def always_fail():
        raise AgentConnectionError("nope")

    async def _go():
        return await run_with_retry(always_fail, RetryPolicy(max_attempts=2, base_delay=0.01))

    with pytest.raises(AgentConnectionError):
        run(_go())


def test_quota_is_never_retried():
    from core.errors import QuotaExceeded
    calls = {"n": 0}

    async def quota():
        calls["n"] += 1
        raise QuotaExceeded("limit")

    async def _go():
        return await run_with_retry(quota, RetryPolicy(max_attempts=5, base_delay=0.01))

    with pytest.raises(QuotaExceeded):
        run(_go())
    assert calls["n"] == 1


# ---------------------------------------------------------------- duplicate detection
def test_duplicate_task_detection(tmp_path):
    db, artifacts, agents, eng = build(tmp_path)
    from orchestrator.task_manager import DuplicateTask, TaskManager
    mgr = TaskManager(db, artifacts, agents, {})
    s = spec()

    async def _go():
        task_id, task = await mgr.start(s)
        with pytest.raises(DuplicateTask):
            await mgr.start(spec())
        # The background workflow must be finished before the test (and its DB)
        # goes away, otherwise it keeps writing to a closed connection.
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.done()

    run(_go())
