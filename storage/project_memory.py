"""User-edited Markdown notes and delivery history scoped to a named project."""
from __future__ import annotations

import json


def project_key(name: str) -> str:
    return " ".join(name.split())[:100].casefold()


class ProjectMemory:
    def __init__(self, db):
        self.db = db

    def names(self):
        return self.db.project_names()

    def notes(self, name):
        return self.db.project_notes(project_key(name))

    def save(self, name, notes):
        key = project_key(name)
        if not key:
            raise ValueError("请填写项目名称")
        if len(notes) > 20_000:
            raise ValueError("项目笔记最多 20,000 字符")
        self.db.save_project_notes(key, " ".join(name.split())[:100], notes.strip())

    def remember_delivery(self, spec, artifacts):
        key = project_key(spec.project)
        if key:
            files = sorted({f for f in artifacts if f != "output/final_summary.md"})
            self.db.add_project_delivery(
                key, " ".join(spec.project.split())[:100], spec.id, spec.title[:160], files[:20])

    def history(self, name):
        rows = self.db.project_deliveries(project_key(name))
        return "\n".join(f"- {row['title']} · {', '.join(json.loads(row['files_json'])[:5])}"
                         for row in rows)

    def context(self, name):
        key = project_key(name)
        if not key:
            return ""
        notes = self.db.project_notes(key)
        history = self.history(name)
        parts = []
        if notes:
            parts.append(notes[:8000])
        if history:
            parts.append("最近完成的任务（历史记录）\n" + history[:4000])
        return "\n\n".join(parts)
