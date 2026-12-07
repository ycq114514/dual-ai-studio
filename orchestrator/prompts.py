"""Prompt library: system prompts live in prompts/*.md and can be edited by the user."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Dict, Optional
from core.fsutil import ensure_dir

DEFAULT_DIR = Path(__file__).resolve().parent.parent / "prompts"

FALLBACKS: Dict[str, str] = {
    "planner": "# Planner\nAnalyse the goal, define acceptance criteria, break it into steps, "
               "list sources and risks, and produce a complete execution instruction.",
    "executor": "# Executor\nExecute the plan, produce real deliverables in the workspace, "
                "never fabricate results, and address every review item.",
    "reviewer": "# Reviewer\nIndependently review the result against the original task and the "
                "acceptance criteria. Output strict JSON only.",
    "synthesizer": "# Synthesizer\nSummarise all phases, keep evidence and citations, state "
                   "completion level and residual issues.",
    "debate": "# Debate\nArgue your position, then rebut, then check. Never treat agreement as proof.",
}


class PromptLibrary:
    def __init__(self, directory: Optional[str | Path] = None):
        self.dir = Path(directory) if directory else DEFAULT_DIR
        ensure_dir(self.dir)

    def path(self, name: str) -> Path:
        return self.dir / f"{name}.md"

    def get(self, name: str) -> str:
        p = self.path(name)
        if p.exists():
            return p.read_text(encoding="utf-8")
        return FALLBACKS.get(name, "")

    def set(self, name: str, content: str) -> Path:
        p = self.path(name)
        p.write_text(content, encoding="utf-8")
        return p

    def names(self) -> Dict[str, str]:
        out = {p.stem: str(p) for p in sorted(self.dir.glob("*.md"))}
        for k in FALLBACKS:
            out.setdefault(k, "")
        return out

    def export_all(self, dest: str | Path) -> Path:
        dest = Path(dest)
        ensure_dir(dest)
        for p in self.dir.glob("*.md"):
            shutil.copy2(p, dest / p.name)
        return dest

    def import_all(self, src: str | Path) -> int:
        src = Path(src)
        n = 0
        for p in src.glob("*.md"):
            shutil.copy2(p, self.dir / p.name)
            n += 1
        return n
