"""Manual adapter + recovery + context tests."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adapters.manual_adapter import ManualAdapter
from core.errors import AgentTimeout
from core.types import TaskSpec, WorkflowMode
from orchestrator.context import ContextManager
from orchestrator.recovery import Recovery
from storage.database import Database


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_manual_adapter_reply_file(tmp_path):
    ad = ManualAdapter({"workspace": str(tmp_path), "poll_interval": 0.05, "timeout": 5})

    async def _go():
        await ad.connect()
        task = asyncio.create_task(ad.send("请写一段话", cwd=str(tmp_path)))
        await asyncio.sleep(0.2)
        mdir = tmp_path / "manual"
        files = sorted(mdir.glob("*.prompt.md"))
        assert files, "prompt file must be written"
        reply = files[0].with_name(files[0].name.replace(".prompt.md", ".reply.md"))
        reply.write_text("这是人工粘贴的回答", encoding="utf-8")
        return await task

    res = run(_go())
    assert res.ok and res.text == "这是人工粘贴的回答"
    assert res.meta.get("manual") is True


def test_manual_adapter_timeout(tmp_path):
    ad = ManualAdapter({"workspace": str(tmp_path), "poll_interval": 0.05, "timeout": 0.3})

    async def _go():
        await ad.connect()
        return await ad.send("hello", cwd=str(tmp_path))

    with pytest.raises(AgentTimeout):
        run(_go())


def test_manual_adapter_reply_provider(tmp_path):
    async def provider(prompt, prompt_file):
        return f"收到：{prompt[:10]}"

    ad = ManualAdapter({"workspace": str(tmp_path), "reply_provider": provider, "timeout": 5})

    async def _go():
        await ad.connect()
        return await ad.send("测试提示词内容", cwd=str(tmp_path))

    res = run(_go())
    assert res.ok and res.text.startswith("收到：")


def test_manual_adapter_is_honest_about_capabilities():
    caps = ManualAdapter({}).capabilities()
    assert caps.streaming is False
    assert caps.cancel is False
    assert "manual" in caps.notes.lower()


# ---------------------------------------------------------------- context
def test_context_summary_keeps_constraints_and_hedges(tmp_path):
    db = Database(tmp_path / "c.db")
    ctx = ContextManager(db, max_chars=4000)
    summary = ctx.build_summary(
        task_description="原始目标：写综述",
        completed=["已完成 A", "已完成 B"],
        confirmed=["已确认结论 1"],
        pending=["待办 1"],
        latest_review={"score": 70, "passed": False, "required_changes": ["补充引用"]},
        key_files=["output/a.md"],
        constraints=["不得伪造引用", "只能访问任务工作目录"],
    )
    assert "原始任务目标" in summary
    assert "已确认结论" in summary
    assert "不得伪造引用" in summary
    assert "补充引用" in summary
    assert "output/a.md" in summary


def test_context_summary_truncates(tmp_path):
    db = Database(tmp_path / "c2.db")
    ctx = ContextManager(db, max_chars=200)
    summary = ctx.build_summary("目标" * 500, [], [], [], None, [], ["约束"])
    assert len(summary) <= 260
    assert "截断" in summary or len(summary) <= 200 + 60


def test_session_is_remembered(tmp_path):
    db = Database(tmp_path / "c3.db")
    ctx = ContextManager(db)
    ctx.remember("chatgpt", "t1", "sess-123", title="任务")
    assert ctx.session("chatgpt", "t1").session_id == "sess-123"
    assert db.get_session("chatgpt", "t1")["id"] == "sess-123"


# ---------------------------------------------------------------- recovery
def test_recovery_lists_interrupted_tasks(tmp_path):
    db = Database(tmp_path / "r.db")
    db.save_task("t1", "a", "b", "plan_execute_review", {}, "EXECUTING")
    db.save_task("t2", "a", "b", "plan_execute_review", {}, "COMPLETED")
    rec = Recovery(db, {})
    ids = [r["id"] for r in rec.interrupted_tasks()]
    assert "t1" in ids and "t2" not in ids


def test_recovery_pending_turn_without_session(tmp_path):
    db = Database(tmp_path / "r2.db")
    rec = Recovery(db, {})
    assert run(rec.recover_pending_turn("t1", "chatgpt", None)) is None


def test_checkpoint_roundtrip(tmp_path):
    db = Database(tmp_path / "cp.db")
    from storage.checkpoint import CheckpointStore
    cp = CheckpointStore(db)
    cp.save("t1", "PLAN", 0, {"plan": "abc"})
    loaded = cp.load("t1")
    assert loaded["state"]["plan"] == "abc"
    assert loaded["phase"] == "PLAN"
