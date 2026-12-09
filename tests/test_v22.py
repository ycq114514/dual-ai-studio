from pathlib import Path

import pytest

from agents.registry import MockAgent
from core.types import Phase, TaskState, WorkflowMode
from orchestrator.acceptance import check_deliverables
from orchestrator.collaboration import ASSIGNMENT_SCHEMA, choose_versions, pending_conflicts
from orchestrator.task_manager import TaskManager
from storage.database import Database
from storage.artifact_manager import ArtifactManager
from tests.test_simulation import build, spec


def configure_collaboration(monkeypatch, agents, collide=False):
    def send_for(name, original):
        async def send(message, *, cwd, options, output_schema=None, **kwargs):
            result = await original(message, cwd=cwd, options=options,
                                    output_schema=output_schema, **kwargs)
            if output_schema is ASSIGNMENT_SCHEMA:
                result.text = ""
                result.structured = {
                    "summary": "独立实现文件，各自保留自己的相对路径",
                    "assignments": [
                        {"agent": "workbuddy", "task": "写入第一个文件"},
                        {"agent": "writer2", "task": "写入第二个文件"},
                    ],
                }
            if options.get("phase") == Phase.SUBTASK.value:
                output = Path(cwd) / "output"
                path = "same.txt" if collide else f"{name}.txt"
                (output / path).write_text(name, encoding="utf-8")
            return result
        return send

    for name, agent in agents.items():
        monkeypatch.setattr(agent.adapter, "send", send_for(name, agent.adapter.send))


@pytest.mark.asyncio
async def test_collaboration_requires_choice_and_keeps_completed_subtasks(tmp_path, monkeypatch):
    db, artifacts, agents, _ = build(tmp_path)
    agents["writer2"] = MockAgent("writer2", {"agent_label": "writer2"})
    configure_collaboration(monkeypatch, agents, collide=True)
    manager = TaskManager(db, artifacts, agents)
    task_spec = spec(mode=WorkflowMode.COLLABORATIVE, agents=list(agents),
                     project="Demo", acceptance={"required_files": ["same.txt"]})
    manager.projects.save("demo", "请使用 UTF-8")
    _, run = await manager.start(task_spec)
    result = await run
    assert result.state == TaskState.WAITING_FOR_USER, result.last_error
    ws = artifacts.workspace(task_spec.id)
    assert not ws.path("output", "same.txt").exists()
    assert set(pending_conflicts(ws, 0)) == {"same.txt"}
    choose_versions(ws, 0, {"same.txt": "writer2"})
    _, run = await manager.resume_task(task_spec.id)
    result = await run
    assert result.state == TaskState.COMPLETED, result.last_error
    assert ws.path("output", "same.txt").read_text() == "writer2"
    assert not pending_conflicts(ws, 0)
    steps = db.list_steps(task_spec.id)
    assert sum(row["phase"] == Phase.SUBTASK.value for row in steps) == 2
    assert sum(row["phase"] == Phase.PLAN.value for row in steps) == 1
    assert "same.txt" in manager.projects.history("DEMO")
    assert "same.txt" not in manager.projects.history("different")
    assert "请使用 UTF-8" in agents["chatgpt"].adapter.calls[0]["message"]
    assert any(row["kind"] == "test_report" for row in db.list_artifacts(task_spec.id))


@pytest.mark.asyncio
async def test_collaboration_detects_missing_output_before_review(tmp_path, monkeypatch):
    db, artifacts, agents, _ = build(tmp_path)
    agents["writer2"] = MockAgent("writer2", {"agent_label": "writer2"})
    configure_collaboration(monkeypatch, agents)
    manager = TaskManager(db, artifacts, agents)
    task_spec = spec(mode=WorkflowMode.COLLABORATIVE, agents=list(agents), max_iterations=1,
                     acceptance={"required_files": ["missing.md"]})
    _, run = await manager.start(task_spec)
    result = await run
    assert result.state == TaskState.FAILED
    assert "output/missing.md" in result.last_error
    assert all(row["phase"] != Phase.REVIEW.value for row in db.list_steps(task_spec.id))


@pytest.mark.asyncio
async def test_queue_persists_in_submission_order_and_runs_once(tmp_path):
    db, artifacts, agents, _ = build(tmp_path)
    manager = TaskManager(db, artifacts, agents)
    attachment = tmp_path / "brief.txt"
    attachment.write_text("keep")
    queued = spec(title="first", mode=WorkflowMode.QUICK, attachments=[str(attachment)])
    next_task = spec(title="second")
    cancelled = spec(title="cancel")
    for item in (queued, next_task, cancelled):
        manager.enqueue(item)
    attachment.unlink()
    db.close()

    reopened = Database(db.path)
    manager = TaskManager(reopened, ArtifactManager(reopened, artifacts.workspaces_root), agents)
    assert reopened.cancel_queued_task(cancelled.id)
    first = manager.claim_next()
    assert first.id == queued.id
    assert Path(first.attachments[0]).read_text() == "keep"
    _, job = await manager.start(first)
    assert (await job).state == TaskState.COMPLETED
    assert manager.claim_next().id == next_task.id
    assert manager.claim_next() is None


@pytest.mark.asyncio
async def test_static_checks_read_actual_files_and_reject_unsafe_required_path(tmp_path):
    _, artifacts, _, _ = build(tmp_path)
    ws = artifacts.workspace("task_check")
    ws.write_text("output", "invalid.py", "return outside_function")
    ws.write_text("output", "invalid.json", '{"bad": NaN}')
    result = await check_deliverables(ws, {"required_files": ["missing.txt"], "syntax": True})
    assert not result["passed"]
    assert {"invalid.py", "invalid.json"} == set(result["syntax_checked"])
    assert len(result["problems"]) == 3
    with pytest.raises(ValueError):
        await check_deliverables(ws, {"required_files": ["../../outside.txt"]})


@pytest.mark.asyncio
async def test_invalid_plan_is_repaired_without_repeating_discussion(tmp_path, monkeypatch):
    db, artifacts, agents, _ = build(tmp_path)
    agents["writer2"] = MockAgent("writer2", {"agent_label": "writer2"})
    configure_collaboration(monkeypatch, agents)
    planner = agents["chatgpt"].adapter
    send = planner.send

    async def invalid_first(message, *, options, **kwargs):
        result = await send(message, options=options, **kwargs)
        if options["phase"] == Phase.PLAN.value:
            result.structured = None
            result.text = "this was prose instead of a valid assignment"
        return result

    monkeypatch.setattr(planner, "send", invalid_first)
    manager = TaskManager(db, artifacts, agents)
    task_spec = spec(mode=WorkflowMode.COLLABORATIVE, agents=list(agents))
    _, job = await manager.start(task_spec)
    result = await job
    assert result.state == TaskState.COMPLETED, result.last_error
    steps = [step["phase"] for step in db.list_steps(task_spec.id)]
    assert steps.count(Phase.DISCUSS.value) == 3
    assert steps.count(Phase.PLAN_REPAIR.value) == 1
    assert steps.count(Phase.SUBTASK.value) == 2
