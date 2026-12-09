"""Regressions for v2 delivery, acceptance feedback and task controls."""
from pathlib import Path

import pytest

from agents.registry import MockAgent
from core.errors import DualAIError
from core.types import TaskState, WorkflowMode
from orchestrator.task_manager import TaskManager
from tests.test_simulation import build, spec


@pytest.mark.asyncio
async def test_quick_nested_file_and_two_call_budget(tmp_path, monkeypatch):
    db, artifacts, agents, _ = build(tmp_path)
    manager = TaskManager(db, artifacts, agents)
    task_spec = spec(mode=WorkflowMode.QUICK, max_turns=2)
    original_send = agents["workbuddy"].adapter.send

    async def nested(*args, cwd, **kwargs):
        result = await original_send(*args, cwd=cwd, **kwargs)
        root = Path(cwd) / "output"
        nested_dir = root / "site" / "assets"
        nested_dir.mkdir(parents=True)
        next(root.glob("*.md")).rename(nested_dir / "report.md")
        return result

    monkeypatch.setattr(agents["workbuddy"].adapter, "send", nested)
    _, job = await manager.start(task_spec)
    assert (await job).state == TaskState.COMPLETED
    assert [r["phase"] for r in db.list_steps(task_spec.id)] == ["EXECUTE", "VERIFY"]
    output = artifacts.workspace(task_spec.id).dir("output")
    assert (output / "site/assets/report.md").is_file()
    assert "site/assets/report.md" in (output / "final_summary.md").read_text()


@pytest.mark.asyncio
async def test_call_limit_prevents_next_model_invocation(tmp_path):
    db, artifacts, agents, _ = build(tmp_path)
    manager = TaskManager(db, artifacts, agents)
    _, job = await manager.start(spec(mode=WorkflowMode.QUICK, max_turns=1))
    result = await job
    assert result.state == TaskState.FAILED
    assert "调用次数" in result.last_error
    assert not agents["chatgpt"].adapter.calls


@pytest.mark.asyncio
async def test_resume_failed_delivery_reuses_accepted_work(tmp_path, monkeypatch):
    db, artifacts, agents, _ = build(tmp_path)
    manager = TaskManager(db, artifacts, agents)
    task_spec = spec()
    adapter = agents["chatgpt"].adapter
    send = adapter.send
    should_fail = True

    async def fail_delivery(*args, **kwargs):
        if kwargs.get("options", {}).get("phase") == "DELIVER" and should_fail:
            raise DualAIError("summary failed")
        return await send(*args, **kwargs)

    monkeypatch.setattr(adapter, "send", fail_delivery)
    _, job = await manager.start(task_spec)
    assert (await job).state == TaskState.FAILED
    should_fail = False
    _, job = await manager.resume_task(task_spec.id)
    result = await job
    assert result.state == TaskState.COMPLETED, result.last_error
    assert [s["phase"] for s in db.list_steps(task_spec.id)] == [
        "PLAN", "EXECUTE", "REVIEW", "VERIFY", "DELIVER", "DELIVER",
    ]
    assert artifacts.workspace(task_spec.id).path("output", "final_summary.md").is_file()


@pytest.mark.asyncio
async def test_quick_feeds_back_specific_verification_problem(tmp_path, monkeypatch):
    db, _, agents, engine = build(tmp_path)
    feedback = "缺少 section 2"
    adapter = agents["chatgpt"].adapter
    send = adapter.send
    first = True

    async def verify(*args, **kwargs):
        nonlocal first
        result = await send(*args, **kwargs)
        if first:
            result.structured = {"verified": False, "problems": [feedback]}
            first = False
        return result

    monkeypatch.setattr(adapter, "send", verify)
    result = await engine.run(spec(mode=WorkflowMode.QUICK))
    assert result.state == TaskState.COMPLETED
    assert feedback in agents["workbuddy"].adapter.calls[1]["message"]
    assert any(feedback in r["message"] for r in db.list_errors(result.spec.id))


@pytest.mark.asyncio
async def test_deep_allocates_third_agent_and_requires_explicit_delivery_approval(tmp_path):
    db, _, agents, engine = build(tmp_path)
    agents["extra-reviewer"] = MockAgent("extra-reviewer")
    approvals = []

    async def approve(request):
        approvals.append(request)
        return True

    engine.approval.callback = approve
    task_spec = spec(mode=WorkflowMode.DEEP, agents=[*agents],
                     roles={"reviewer": "extra-reviewer"}, extra={"approve_delivery": True})
    result = await engine.run(task_spec)
    assert result.state == TaskState.COMPLETED
    verifies = [r["agent"] for r in db.list_steps(task_spec.id) if r["phase"] == "VERIFY"]
    assert verifies == ["extra-reviewer", "chatgpt"]
    assert [request.action for request in approvals] == ["approve_delivery"]


def test_output_restore_preserves_current_and_initial_versions(tmp_path):
    _, artifacts, _, _ = build(tmp_path)
    ws = artifacts.workspace("task_test")
    old = ws.write_text("output", "old.txt", "before\n")
    ws.snapshot_output()
    old.write_text("after\n")
    new = ws.write_text("output", "new.txt", "new\n")
    assert "-before\n+after" in ws.output_diff(old)
    backup = ws.restore_output(old)
    assert backup.read_text() == "after\n"
    assert old.read_text() == "before\n"
    backup = ws.restore_output(new)
    assert backup.read_text() == "new\n"
    assert not new.exists()


@pytest.mark.asyncio
async def test_parallel_keeps_same_named_files_in_three_distinct_candidates(tmp_path, monkeypatch):
    db, artifacts, agents, _ = build(tmp_path)
    agents["third"] = MockAgent("third")

    def use_same_filename(name, original):
        async def send(*args, cwd, **kwargs):
            result = await original(*args, cwd=cwd, **kwargs)
            if kwargs.get("options", {}).get("role") == "executor":
                (Path(cwd) / "output" / "report.txt").write_text(name, encoding="utf-8")
            return result
        return send

    for name, agent in agents.items():
        monkeypatch.setattr(agent.adapter, "send", use_same_filename(name, agent.adapter.send))
    manager = TaskManager(db, artifacts, agents)
    task_spec = spec(mode=WorkflowMode.PARALLEL, agents=list(agents))
    _, job = await manager.start(task_spec)
    runtime = await job
    assert runtime.state == TaskState.COMPLETED, runtime.last_error
    output = artifacts.workspace(task_spec.id).dir("output")
    files = list(output.rglob("report.txt"))
    assert len(files) == 3
    assert {path.read_text() for path in files} == set(agents)


@pytest.mark.asyncio
async def test_declined_delivery_can_be_approved_from_checkpoint(tmp_path):
    db, artifacts, agents, _ = build(tmp_path)
    manager = TaskManager(db, artifacts, agents)
    approvals = iter([False, True])

    async def approve(_request):
        return next(approvals)

    manager.approval.callback = approve
    task_spec = spec(mode=WorkflowMode.QUICK, extra={"approve_delivery": True})
    _, job = await manager.start(task_spec)
    assert (await job).state == TaskState.WAITING_FOR_USER
    summary = artifacts.workspace(task_spec.id).path("output", "final_summary.md")
    assert not summary.exists()
    _, job = await manager.resume_task(task_spec.id)
    assert (await job).state == TaskState.COMPLETED
    assert summary.is_file()
    assert [s["phase"] for s in db.list_steps(task_spec.id)] == ["EXECUTE", "VERIFY"]
