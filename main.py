#!/usr/bin/env python3
"""Dual AI Studio — entry point.

Commands:
  doctor      check both clients, print the capability matrix
  run         run one task end to end (CLI mode)
  selftest    run the full workflow with mock agents (simulation only)
  gui         launch the desktop GUI
  history     list stored tasks
  export      export a task report (markdown / json)
  resume      resume an interrupted task
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.config import build_app, make_spec  # noqa: E402
from core.events import BUS  # noqa: E402
from core.types import WorkflowMode  # noqa: E402


def _print(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


async def cmd_doctor(args) -> int:
    app = build_app(only_agents=args.agents)
    out: Dict[str, Any] = {"agents": {}}
    ok_all = True
    for name, agent in app.agents.items():
        info = await agent.health_check(deep=args.deep)
        caps = (await agent.get_capabilities()).to_dict()
        out["agents"][name] = {"health": info, "capabilities": caps,
                               "adapter": agent.adapter.name}
        ok_all = ok_all and bool(info.get("ok"))
    out["all_ok"] = ok_all
    _print(out)
    return 0 if ok_all else 1


async def _run_task(args, use_mock: bool = False) -> int:
    only = ["mock_a", "mock_b"] if use_mock else args.agents
    app = build_app(only_agents=only)
    if use_mock:
        from agents.registry import MockAgent
        app.agents = {
            "chatgpt": MockAgent("chatgpt", {"agent_label": "chatgpt", "scenario": "normal"}),
            "workbuddy": MockAgent("workbuddy", {"agent_label": "workbuddy", "scenario": "normal"}),
        }
        app.manager.agents = app.agents

    spec = make_spec(args.task, app.settings,
                     mode=args.mode,
                     max_iterations=args.max_iterations,
                     review_threshold=args.threshold,
                     timeout_minutes=args.timeout,
                     max_turns=getattr(args, "max_turns", None),
                     agents=list(app.agents.keys()))

    q = BUS.subscribe()

    async def _pump() -> None:
        while True:
            evt = await q.get()
            t = evt.get("type")
            if t in {"phase_start", "phase_end", "task_state", "decision", "review",
                     "injection_blocked", "retry", "artifact", "task_finished", "error"}:
                brief = {k: v for k, v in evt.items() if k not in {"ts", "message"}}
                print(f"[{t}] {json.dumps(brief, ensure_ascii=False)[:400]}", flush=True)

    pump = asyncio.create_task(_pump())
    task_id, task = await app.manager.start(spec, allow_duplicate=True)
    print(f"task_id={task_id}", flush=True)
    try:
        rt = await task
    finally:
        pump.cancel()
    print("\n=== RESULT ===")
    _print(rt.to_dict())
    report = app.manager.export(task_id, "markdown")
    print(f"report: {report}")
    return 0 if rt.state.value == "COMPLETED" else 1


def cmd_run(args) -> int:
    return asyncio.run(_run_task(args))


def cmd_selftest(args) -> int:
    args.agents = ["chatgpt", "workbuddy"]
    args.mode = args.mode or "plan_execute_review"
    return asyncio.run(_run_task(args, use_mock=True))


def cmd_history(args) -> int:
    app = build_app()
    rows = app.manager.history(args.limit)
    for r in rows:
        print(f"{r['id']}  {r['state']:<10} iter={r.get('iteration')}  "
              f"score={r.get('last_score')}  {r['title'][:60]}")
    return 0


def cmd_export(args) -> int:
    app = build_app()
    p = app.manager.export(args.task_id, args.format)
    print(str(p))
    return 0


def cmd_resume(args) -> int:
    async def _go() -> int:
        app = build_app()
        task_id, task = await app.manager.resume_task(args.task_id)
        rt = await task
        _print(rt.to_dict())
        return 0
    return asyncio.run(_go())


def cmd_gui(args) -> int:
    try:
        from ui.main_window import run_gui
    except Exception as e:
        print(f"GUI unavailable: {e}", file=sys.stderr)
        return 2
    return run_gui(smoke=args.smoke)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dual-ai-studio", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("doctor", help="check clients and print capabilities")
    d.add_argument("--agents", nargs="*", default=None)
    d.add_argument("--deep", action="store_true", help="run a real minimal turn to verify auth")
    d.set_defaults(func=lambda a: asyncio.run(cmd_doctor(a)))

    r = sub.add_parser("run", help="run a task end to end")
    r.add_argument("task", help="task description")
    r.add_argument("--mode", default=None,
                   choices=[m.value for m in WorkflowMode])
    r.add_argument("--agents", nargs="*", default=["chatgpt", "workbuddy"])
    r.add_argument("--max-iterations", type=int, default=3)
    r.add_argument("--threshold", type=int, default=80)
    r.add_argument("--timeout", type=int, default=60, help="minutes")
    r.add_argument("--max-turns", type=int, help="maximum model calls")
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("selftest", help="simulate a full workflow with mock agents")
    s.add_argument("task", nargs="?", default="写一份 300 字的人工智能发展简述，并生成 markdown 文件。")
    s.add_argument("--mode", default="plan_execute_review")
    s.add_argument("--max-iterations", type=int, default=2)
    s.add_argument("--threshold", type=int, default=80)
    s.add_argument("--timeout", type=int, default=5)
    s.set_defaults(func=cmd_selftest)

    h = sub.add_parser("history", help="list stored tasks")
    h.add_argument("--limit", type=int, default=30)
    h.set_defaults(func=cmd_history)

    e = sub.add_parser("export", help="export a task report")
    e.add_argument("task_id")
    e.add_argument("--format", default="markdown", choices=["markdown", "json"])
    e.set_defaults(func=cmd_export)

    rs = sub.add_parser("resume", help="resume an interrupted task")
    rs.add_argument("task_id")
    rs.set_defaults(func=cmd_resume)

    g = sub.add_parser("gui", help="launch the desktop GUI")
    g.add_argument("--smoke", action="store_true", help=argparse.SUPPRESS)
    g.set_defaults(func=cmd_gui)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Double-clicking the packaged .app passes no arguments. Without this the
    # subparser requirement made the app exit with status 2 instead of opening
    # the main window. Explicit subcommands are unaffected.
    if not argv:
        argv = ["gui"]
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
