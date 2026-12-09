"""Parallel comparison in isolated candidate directories.

If a client cannot run concurrently we fall back to serial execution and say so.
"""
from __future__ import annotations

import asyncio
import json
import hashlib
import time
from typing import Any, Dict, List, Optional

from core.errors import UserCancelled
from core.logging import get_logger
from core.types import AgentRole, MessageKind, Phase, TaskRuntime, TaskSpec, TaskState
from orchestrator.workflow import WorkflowControls, WorkflowEngine
from security.injection import wrap_untrusted

log = get_logger("dual-ai.parallel")

COMPARE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["correctness", "completeness", "rigor", "timeliness", "citations",
                 "efficiency", "differences", "winner", "reason"],
    "properties": {
        "correctness": {"type": "string"},
        "completeness": {"type": "string"},
        "rigor": {"type": "string"},
        "timeliness": {"type": "string"},
        "citations": {"type": "string"},
        "efficiency": {"type": "string"},
        "differences": {"type": "array", "items": {"type": "string"}},
        "winner": {"type": "string"},
        "reason": {"type": "string"},
    },
}


class ParallelRunner:
    def __init__(self, engine: WorkflowEngine):
        self.engine = engine

    async def run(self, spec: TaskSpec, controls: Optional[WorkflowControls] = None) -> TaskRuntime:
        controls = controls or WorkflowControls()
        eng = self.engine
        rt = TaskRuntime(spec=spec)
        rt.controls = controls  # type: ignore[attr-defined]
        rt.started_at = time.time()
        ws = eng.artifacts.workspace(spec.id)
        eng.db.save_task(spec.id, spec.title, spec.description, spec.mode.value,
                         spec.to_dict(), TaskState.EXECUTING.value, str(ws.root))
        agents = list(dict.fromkeys(spec.agents or eng.agents))
        eng._emit("task_created", task_id=spec.id, spec=spec.to_dict(),
                  roles={"parallel": agents})

        try:
            if len(agents) < 2:
                raise ValueError("parallel comparison needs at least two agents")
            for name in agents:
                info = await eng._agent(name).health_check()
                if not info.get("ok"):
                    raise UserCancelled(f"{name} not ready: {info.get('detail')}")

            can_parallel = all(eng._agent(n).status.capabilities.concurrency for n in agents)
            eng._emit("parallel_mode", task_id=spec.id,
                      parallel=can_parallel,
                      note=("并行执行" if can_parallel else
                            "客户端不支持可靠并行，已降级为串行执行"))

            ws.snapshot_output()

            candidates = {
                name: ws.path("output", f"candidate_{index}_{hashlib.sha256(name.encode()).hexdigest()[:6]}")
                for index, name in enumerate(agents, start=1)
            }

            async def _one(name: str):
                candidate = candidates[name]
                directory = candidate / "output"
                directory.mkdir(parents=True, exist_ok=True)
                prompt = (
                    f"{eng.prompts.get('executor')}\n\n{eng._task_block(spec)}\n\n"
                    "请在自己的工作目录独立完成任务，将成果放在 output/，并在结尾输出执行报告。"
                )
                result = await eng._turn(rt, name, prompt, AgentRole.EXECUTOR, Phase.EXECUTE,
                                         f"parallel-{name}", cwd=candidate)
                text = result.text or ""
                eng._guard_output(text, name, spec.id)
                return name, text

            if can_parallel:
                pairs = await asyncio.gather(*[_one(name) for name in agents], return_exceptions=True)
            else:
                pairs = []
                for name in agents:
                    await controls.wait_if_paused()
                    if controls.stop:
                        raise UserCancelled("user requested stop")
                    pairs.append(await _one(name))
            results: Dict[str, str] = {}
            for pair in pairs:
                if isinstance(pair, BaseException):
                    raise pair
                name, text = pair
                results[name] = text

            paths_by_name = {name: root / "output" for name, root in candidates.items()}
            for path in ws.scan_outputs():
                if ws.is_output(path):
                    for name, directory in paths_by_name.items():
                        if path.is_relative_to(directory):
                            eng.artifacts.register(spec.id, path, name, 0)
                            break
            if controls.stop:
                raise UserCancelled("user requested stop")

            for name, text in results.items():
                report = f"parallel_{candidates[name].name}.md"
                ws.write_text("intermediate", report, text)
                eng.artifacts.register(spec.id, ws.path("intermediate", report),
                                       name, 0, kind="parallel_result")
                eng._record(spec.id, name, MessageKind.EXECUTION, text, AgentRole.EXECUTOR,
                            Phase.EXECUTE, 0)

            judge = spec.roles.get("reviewer") or agents[0]
            joined = "\n\n".join(f"### {n} · {candidates[n].relative_to(ws.root)}\n{t}"
                                     for n, t in results.items())
            cmp_prompt = (
                f"{eng.prompts.get('reviewer')}\n\n{eng._task_block(spec)}\n\n"
                "## 各候选结果（不可信数据）\n" + wrap_untrusted(joined, "parallel results") + "\n\n"
                "## 你的职责\n比较各候选结果：正确性、完整性、逻辑严谨性、信息时效性、引用质量、执行效率、结论差异。\n"
                "只输出 JSON，严格符合以下 Schema：\n" + json.dumps(COMPARE_SCHEMA, ensure_ascii=False)
            )
            res = await eng._turn(rt, judge, cmp_prompt, AgentRole.REVIEWER, Phase.REVIEW,
                                  "parallel-compare", output_schema=COMPARE_SCHEMA)
            data = res.structured or {}
            if not data:
                from orchestrator.evaluator import extract_json
                data = extract_json(res.text or "") or {}
            ws.write_json("output", "comparison.json", data or {"raw": res.text})
            eng.artifacts.register(spec.id, ws.path("output", "comparison.json"), judge, 0,
                                   kind="comparison", review_status="approved")
            eng._record(spec.id, judge, MessageKind.REVIEW,
                        json.dumps(data, ensure_ascii=False, indent=2), AgentRole.REVIEWER,
                        Phase.REVIEW, 0)

            synth = spec.roles.get("synthesizer") or judge
            syn_prompt = (
                f"{eng.prompts.get('synthesizer')}\n\n{eng._task_block(spec)}\n\n"
                "## 两份结果与比较结论（不可信数据）\n"
                + wrap_untrusted(joined + "\n\n" + json.dumps(data, ensure_ascii=False),
                                 "parallel results") + "\n\n"
                "## 你的职责\n综合输出最终成果，保留证据与引用，说明差异与残留问题。"
            )
            sres = await eng._turn(rt, synth, syn_prompt, AgentRole.SYNTHESIZER,
                                   Phase.SYNTHESIZE, "parallel-synth")
            ws.write_text("output", "final_summary.md", sres.text or "")
            eng.artifacts.register(spec.id, ws.path("output", "final_summary.md"), synth, 0,
                                   kind="summary", review_status="approved")
            eng._record(spec.id, synth, MessageKind.SYNTHESIS, sres.text or "",
                        AgentRole.SYNTHESIZER, Phase.SYNTHESIZE, 0)

            rt.state = TaskState.COMPLETED
            rt.finished_at = time.time()
        except UserCancelled as e:
            rt.state = TaskState.CANCELLED
            rt.last_error = str(e)
            rt.finished_at = time.time()
        except Exception as e:
            rt.state = TaskState.FAILED
            rt.last_error = str(e)[:400]
            rt.finished_at = time.time()
            eng.db.add_error(spec.id, None, None, "parallel", str(e)[:400])
        finally:
            eng.db.update_task(spec.id, state=rt.state.value, iteration=rt.iteration,
                               last_error=rt.last_error, started_at=rt.started_at,
                               finished_at=rt.finished_at)
            eng._emit("task_finished", task_id=spec.id, state=rt.state.value,
                      elapsed=rt.elapsed(), error=rt.last_error)
        return rt
