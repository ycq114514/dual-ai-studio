"""Export task history as JSON and Markdown."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List
from core.fsutil import ensure_dir


def _fmt_ts(ts: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except Exception:
        return "-"


def export_json(db, task_id: str, out_path: str | Path) -> Path:
    task = db.get_task(task_id) or {}
    payload = {
        "task": task,
        "messages": db.list_messages(task_id),
        "steps": db.list_steps(task_id),
        "reviews": db.list_reviews(task_id),
        "artifacts": db.list_artifacts(task_id),
        "errors": db.list_errors(task_id),
        "exported_at": time.time(),
    }
    p = Path(out_path)
    ensure_dir(p.parent)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def export_markdown(db, task_id: str, out_path: str | Path) -> Path:
    task = db.get_task(task_id) or {}
    lines: List[str] = []
    lines.append(f"# 任务报告：{task.get('title', task_id)}")
    lines.append("")
    lines.append(f"- 任务 ID：`{task_id}`")
    lines.append(f"- 模式：{task.get('mode')}")
    lines.append(f"- 状态：{task.get('state')}")
    lines.append(f"- 迭代轮次：{task.get('iteration')}")
    lines.append(f"- 最近评分：{task.get('last_score')}")
    lines.append(f"- 创建时间：{_fmt_ts(task.get('created_at'))}")
    lines.append(f"- 结束时间：{_fmt_ts(task.get('finished_at'))}")
    if task.get("last_error"):
        lines.append(f"- 最近错误：{task['last_error']}")
    lines.append("")
    lines.append("## 任务描述")
    lines.append("")
    lines.append(task.get("description", ""))
    lines.append("")

    steps = db.list_steps(task_id)
    if steps:
        lines.append("## 工作流阶段")
        lines.append("")
        lines.append("| 阶段 | Agent | 轮次 | 状态 | 耗时(s) | 错误 |")
        lines.append("|---|---|---|---|---|---|")
        for s in steps:
            dur = f"{s['duration']:.1f}" if s.get("duration") else "-"
            lines.append(f"| {s['phase']} | {s.get('agent') or '-'} | {s.get('iteration')} | "
                         f"{s['state']} | {dur} | {(s.get('error') or '')[:60]} |")
        lines.append("")

    reviews = db.list_reviews(task_id)
    if reviews:
        lines.append("## 审核记录")
        lines.append("")
        for r in reviews:
            try:
                payload = json.loads(r["payload_json"])
            except Exception:
                payload = {}
            lines.append(f"### 第 {r['iteration']} 轮 — 得分 {r.get('score')} "
                         f"({'通过' if r['passed'] else '未通过'})")
            for key, label in [("critical_issues", "严重问题"), ("major_issues", "主要问题"),
                               ("minor_issues", "次要问题"), ("required_changes", "必须修改")]:
                items = payload.get(key) or []
                if items:
                    lines.append(f"**{label}**")
                    for it in items:
                        lines.append(f"- {it}")
            if payload.get("next_instruction"):
                lines.append(f"\n下一轮指令：{payload['next_instruction']}")
            lines.append("")

    msgs = db.list_messages(task_id)
    if msgs:
        lines.append("## 对话记录")
        lines.append("")
        for m in msgs:
            head = f"**[{_fmt_ts(m['created_at'])}] {m['agent']} / {m['kind']}"
            if m.get("phase"):
                head += f" / {m['phase']}"
            head += f" / 轮次 {m.get('iteration', 0)}**"
            lines.append(head)
            lines.append("")
            lines.append(m["content"])
            lines.append("")

    arts = db.list_artifacts(task_id)
    if arts:
        lines.append("## 产物")
        lines.append("")
        lines.append("| 文件 | Agent | 轮次 | 大小 | SHA-256(前12) | 审查状态 |")
        lines.append("|---|---|---|---|---|---|")
        for a in arts:
            lines.append(f"| {a['name']} | {a['agent']} | {a['iteration']} | {a['size']} | "
                         f"`{a['sha256'][:12]}` | {a['review_status']} |")
        lines.append("")

    errs = db.list_errors(task_id)
    if errs:
        lines.append("## 错误")
        lines.append("")
        for e in errs:
            lines.append(f"- [{_fmt_ts(e['created_at'])}] {e.get('agent') or '-'} / "
                         f"{e.get('operation')}: {e['message']}")
        lines.append("")

    p = Path(out_path)
    ensure_dir(p.parent)
    p.write_text("\n".join(lines), encoding="utf-8")
    return p
