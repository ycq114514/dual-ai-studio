"""Assign distinct work to agents, collect isolated outputs and merge by file path."""
from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import unicodedata
from pathlib import Path

from jsonschema import ValidationError, validate

from core.errors import DualAIError, UserCancelled
from core.types import AgentRole, MessageKind, Phase
from orchestrator.evaluator import extract_json
from security.injection import wrap_untrusted
from security.sandbox import check_size
from storage.artifact_manager import sha256_of

ASSIGNMENT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["summary", "assignments"],
    "properties": {
        "summary": {"type": "string"},
        "assignments": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["agent", "task"],
            "properties": {"agent": {"type": "string"}, "task": {"type": "string"}},
        }},
    },
}


class MergeConflict(DualAIError):
    kind = "merge_conflict"


def _regular_path(root: Path, path: Path) -> bool:
    return (not root.is_symlink() and path.is_file() and path.resolve() == path.absolute()
            and path.is_relative_to(root))


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data) -> None:
    with tempfile.TemporaryDirectory(dir=path.parent) as temporary:
        staged = Path(temporary) / "record.json"
        staged.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        staged.replace(path)


def _merge_path(ws, iteration):
    return ws.path("logs", f"merge_v{iteration}.json")


def pending_conflicts(ws, iteration):
    path = _merge_path(ws, iteration)
    if not path.is_file():
        return {}
    data = _read_json(path)
    return data["conflicts"] if not data.get("applied") else {}


def choose_versions(ws, iteration, choices):
    path = _merge_path(ws, iteration)
    data = _read_json(path)
    conflicts = pending_conflicts(ws, iteration)
    if not conflicts or choices.keys() != conflicts.keys() or any(
        name not in {candidate["agent"] for candidate in conflicts[relative]}
        for relative, name in choices.items()
    ):
        raise ValueError("请为每个冲突选中一个实际候选版本")
    data["choices"] = choices
    _write_json(path, data)


def _cached_turn(engine, rt, phase, agent, target):
    if target.is_file():
        return _read_json(target)
    steps = engine.db.list_steps(rt.spec.id)
    if any(step["phase"] == phase.value and step["agent"] == agent
           and int(step["iteration"]) == rt.iteration and step["state"] == "done" for step in steps):
        raise DualAIError(f"{agent} 的 {phase.value} 已完成但本地记录缺失，无法安全恢复")
    return None


async def _run_agents(engine, rt, names, run_one):
    await rt.controls.wait_if_paused()
    if rt.controls.stop:
        raise UserCancelled("user requested stop")
    if all(engine._agent(name).status.capabilities.concurrency for name in names):
        results = await asyncio.gather(*(run_one(name) for name in names), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return results
    results = []
    for name in names:
        await rt.controls.wait_if_paused()
        if rt.controls.stop:
            raise UserCancelled("user requested stop")
        results.append(await run_one(name))
    return results


async def plan_collaboration(engine, rt, roles, run_id):
    spec = rt.spec
    ws = engine.artifacts.workspace(spec.id)
    participants = list(dict.fromkeys(spec.agents))
    planner = roles[AgentRole.PLANNER]
    reviewer = roles[AgentRole.REVIEWER]
    workers = [agent for agent in participants if agent != reviewer] if len(participants) > 2 else participants
    if len(participants) < 2:
        raise DualAIError("分工协作至少需要两个 Agent")

    async def propose(name):
        path = ws.path("logs", f"proposal_v{rt.iteration}_{participants.index(name)}.json")
        stored = _cached_turn(engine, rt, Phase.DISCUSS, name, path)
        if stored is not None:
            engine._guard_output(stored["text"], name, spec.id)
            return name, stored["text"]
        result = await engine._turn(
            rt, name, f"{engine._task_block(spec)}\n\n"
            "针对这个项目提出你的执行方案。列出建议由不同 Agent 负责的文件、接口与验收方法。"
            "只讨论分工和依赖，不写文件。", AgentRole.PLANNER, Phase.DISCUSS, run_id,
            record_path=path)
        text = result.text or ""
        engine._guard_output(text, name, spec.id)
        engine._record(spec.id, name, MessageKind.DEBATE, text, AgentRole.PLANNER,
                       Phase.DISCUSS, rt.iteration)
        return name, text

    assignment_path = ws.path("logs", f"assignments_v{rt.iteration}.json")
    saved = _cached_turn(engine, rt, Phase.PLAN, planner, assignment_path)
    proposals = ""
    if saved is None:
        proposals = "\n\n".join(wrap_untrusted(text[:5500], name)
                                for name, text in await _run_agents(engine, rt, participants, propose))
        if rt.controls.stop:
            raise UserCancelled("user requested stop")
        result = await engine._turn(
            rt, planner, f"{engine._task_block(spec)}\n\n## 提议\n{proposals}\n\n"
            f"可用 Agent ID：{json.dumps(workers, ensure_ascii=False)}。"
            "回应提议中的主要分歧，选定方案并拆成至少两项可同时完成的实际子任务。"
            "每项交给不同的 Agent，必须使用给定 ID，明确各自应交付的相对路径、共享接口和验收条件。"
            "子任务在不同目录执行，不能要求另一子任务先生成文件。"
            "用 JSON 的 summary 记录取舍，assignments 记录分工。",
            AgentRole.PLANNER, Phase.PLAN, run_id, output_schema=ASSIGNMENT_SCHEMA, record_path=assignment_path)
        saved = {"text": result.text or "", "structured": result.structured}
    def validate_plan(record):
        raw = record.get("structured") or extract_json(record["text"]) or {}
        validate(raw, ASSIGNMENT_SCHEMA)
        names = [assignment["agent"] for assignment in raw["assignments"]]
        if len(set(names)) != len(names) or not set(names) <= set(workers) or len(names) < 2:
            raise ValueError("至少分给两个不同的可用 Agent")
        if not raw["summary"].strip() or any(not a["task"].strip() for a in raw["assignments"]):
            raise ValueError("讨论结论和子任务都需要内容")
        return raw

    try:
        raw = validate_plan(saved)
    except (ValidationError, ValueError) as first_error:
        repaired_path = ws.path("logs", f"assignments_repaired_v{rt.iteration}.json")
        repair = _cached_turn(engine, rt, Phase.PLAN_REPAIR, planner, repaired_path)
        if repair is None:
            if not proposals:
                proposals = "\n\n".join(wrap_untrusted(text[:5500], name)
                                        for name, text in await _run_agents(engine, rt, participants, propose))
            reason = str(first_error).splitlines()[0][:200]
            result = await engine._turn(
                rt, planner,
                f"{engine._task_block(spec)}\n\n讨论结果：\n{proposals}\n\n"
                f"上一份分工无法通过程序校验（{reason}）。"
                f"直接返回 JSON，不要调用工具或写计划文件。允许的 Agent ID 为 {json.dumps(workers)}。"
                "输出一个 summary 字符串和 assignments 数组，给至少两位不同 Agent 实际分工，"
                "每项仅包含 agent 和 task 两个字符串，写清楚各自的交付路径。"
                f"\n上一份结果：\n{wrap_untrusted(saved['text'][:2000], planner)}",
                AgentRole.PLANNER, Phase.PLAN_REPAIR, run_id,
                output_schema=ASSIGNMENT_SCHEMA, record_path=repaired_path)
            repair = {"text": result.text or "", "structured": result.structured}
        try:
            raw = validate_plan(repair)
        except (ValidationError, ValueError) as exc:
            raise DualAIError(f"分工方案无效：{str(exc).splitlines()[0][:200]}") from exc
    plan = json.dumps(raw, ensure_ascii=False, indent=2)
    engine._guard_output(plan, planner, spec.id)
    report = ws.write_text("research", f"plan_v{rt.iteration}.md", plan)
    artifact = engine.artifacts.register(spec.id, report, planner, rt.iteration, kind="plan")
    engine._emit("artifact", task_id=spec.id, artifact=artifact.to_dict())
    engine._record(spec.id, planner, MessageKind.PLAN, plan, AgentRole.PLANNER,
                   Phase.PLAN, rt.iteration)
    return plan


async def execute_collaboration(engine, rt, roles, run_id, plan, review, missing):
    spec = rt.spec
    ws = engine.artifacts.workspace(spec.id)
    ws.snapshot_output()
    coordinator = roles[AgentRole.EXECUTOR]
    plan = json.loads(plan)
    tasks = {item["agent"]: item["task"] for item in plan["assignments"]}
    root = ws.path("intermediate", f"branches_v{rt.iteration}")
    root.mkdir(exist_ok=True)
    manifest_path = _merge_path(ws, rt.iteration)
    reports = {}
    feedback = "；".join(missing or [])
    if review:
        feedback += "\n" + json.dumps(review.to_dict(), ensure_ascii=False)
    note = rt.controls.take_manual_instruction()
    manifest = _read_json(manifest_path) if manifest_path.is_file() else None

    async def branch(name):
        index = list(tasks).index(name)
        directory = root / str(index)
        if directory.is_symlink():
            raise DualAIError("子任务目录不能使用符号链接")
        output = directory / "output"
        output.mkdir(parents=True, exist_ok=True)
        record = ws.path("logs", f"subtask_v{rt.iteration}_{index}.json")
        stored = _cached_turn(engine, rt, Phase.SUBTASK, name, record)
        if stored is not None:
            engine._guard_output(stored["text"], name, spec.id)
            await engine._approve_text(stored["text"], spec.id, name)
            return name, stored["text"]
        if output.is_symlink():
            raise DualAIError("子任务交付目录不能使用符号链接")
        for attachment in spec.attachments:
            source = Path(attachment)
            if _regular_path(ws.root / "input", source):
                local = directory / "input"
                local.mkdir(exist_ok=True)
                shutil.copy2(source, local / source.name)
        # References come from the last integrated version. Each branch edits its own output.
        for source in ws.scan_outputs():
            if ws.is_output(source) and source.name.casefold() != "final_summary.md":
                target = directory / "references" / source.relative_to(ws.root / "output")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
        prompt = (
            f"{engine._task_block(spec)}\n\n"
            f"## 协作方案\n{wrap_untrusted(plan['summary'], '讨论结论')}\n\n"
            f"## 你的分工\n{wrap_untrusted(tasks[name], '任务规划')}\n\n"
            f"## 待修正问题\n{wrap_untrusted(feedback, '审核与验收')}\n\n"
            "只在你自己的工作目录内读写。附件在 input/，上次已合并的交付物副本在 references/。"
            "只把你负责的新增或修订好的完整文件放在 output/，保留双方约定的相对路径。"
            "不要覆盖其他子任务的文件，不要生成 final_summary.md。返回简短的文件与接口说明。"
        )
        if note:
            prompt += f"\n## 用户补充\n{note}"
        result = await engine._turn(rt, name, prompt, AgentRole.EXECUTOR, Phase.SUBTASK, run_id,
                                    cwd=directory, record_path=record)
        text = result.text or ""
        engine._guard_output(text, name, spec.id)
        await engine._approve_text(text, spec.id, name)
        engine._record(spec.id, name, MessageKind.EXECUTION, text, AgentRole.EXECUTOR,
                       Phase.SUBTASK, rt.iteration)
        return name, text

    for name, report in await _run_agents(engine, rt, list(tasks), branch):
        reports[name] = report
    if rt.controls.stop:
        raise UserCancelled("user requested stop")

    engine._emit("phase_start", task_id=spec.id, phase=Phase.MERGE.value, agent="system")
    candidates = {}
    for index, name in enumerate(tasks):
        output = root / str(index) / "output"
        for file in sorted(output.rglob("*")):
            if not _regular_path(output, file):
                continue
            relative = file.relative_to(output).as_posix()
            if relative.casefold() == "final_summary.md":
                continue
            check_size(file)
            candidates.setdefault(relative, []).append({
                "agent": name, "path": file.relative_to(ws.root).as_posix(), "sha256": sha256_of(file),
            })
    if not candidates:
        raise DualAIError("所有子任务均未生成交付文件")

    conflicts = {relative: files for relative, files in candidates.items()
                 if len({candidate["sha256"] for candidate in files}) > 1}
    # A path that is both a directory and a file cannot be integrated by content selection.
    normalize = lambda path: unicodedata.normalize("NFC", path).casefold()
    known = {}
    for relative in candidates:
        for part in [relative, *(p.as_posix() for p in Path(relative).parents if p != Path("."))]:
            key = normalize(part)
            if known.setdefault(key, part) != part:
                raise DualAIError(f"以下路径只在大小写或字符编码上不同：{known[key]} / {part}")
    names = {normalize(relative) for relative in candidates}
    for relative in candidates:
        if any(normalize(parent.as_posix()) in names for parent in Path(relative).parents):
            raise DualAIError(f"文件与目录同名：{relative}。请调整分工路径后重新运行。")
    choices = manifest.get("choices", {}) if manifest and manifest.get("conflicts") == conflicts else {}
    if conflicts.keys() - choices.keys():
        _write_json(manifest_path, {"conflicts": conflicts, "choices": {}})
        engine._emit("merge_conflict", task_id=spec.id, iteration=rt.iteration,
                     paths=list(conflicts))
        raise MergeConflict(f"有 {len(conflicts)} 个路径存在不同版本。请从历史任务处理文件冲突后继续。")

    published = []
    for relative, files in sorted(candidates.items()):
        selected = next((file for file in files if file["agent"] == choices.get(relative)), files[0])
        source = ws.root / selected["path"]
        destination = ws.root / "output" / relative
        if not _regular_path(root, source) or not ws.contains(destination) or destination.resolve() != destination.absolute():
            raise DualAIError(f"不安全的交付文件路径：{relative}")
        if destination.exists() and not destination.is_file():
            raise DualAIError(f"交付路径不是普通文件：{relative}")
        published.append((relative, source, destination, selected["agent"]))
    for _, source, destination, _ in published:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
            staged = Path(temporary) / "artifact"
            shutil.copy2(source, staged)
            staged.replace(destination)
    previous = engine._exec_outputs.get(spec.id, [])
    artifacts = []
    for _, _, destination, author in published:
        artifact = engine.artifacts.register(
            spec.id, destination, author, rt.iteration, meta={"merged_by": coordinator})
        artifacts.append(artifact.path)
        engine._emit("artifact", task_id=spec.id, artifact=artifact.to_dict())
    engine._exec_outputs[spec.id] = list(dict.fromkeys(
        [*(path for path in previous if ws.is_output(path)), *artifacts]))
    if conflicts:
        _write_json(manifest_path, {"conflicts": conflicts, "choices": choices, "applied": True})
    summary = "\n\n".join(f"## {name}\n{text}" for name, text in reports.items())
    summary += "\n\n## 已合并文件\n" + "\n".join(
        f"- {relative} · {author}" for relative, _, _, author in published)
    ws.write_text("intermediate", f"execution_report_v{rt.iteration}.md", summary)
    engine.checkpoints.save(spec.id, Phase.EXECUTE.value, rt.iteration, {"missing": missing or []})
    engine._record(spec.id, coordinator, MessageKind.EXECUTION, summary, AgentRole.EXECUTOR,
                   Phase.EXECUTE, rt.iteration)
    engine._emit("phase_end", task_id=spec.id, phase=Phase.MERGE.value, ok=True)
    return summary
