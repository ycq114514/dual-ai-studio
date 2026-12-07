"""Per-task workspace + artifact registry with versioning and hashing."""
from __future__ import annotations

import hashlib
import json
import shutil
import time
from pathlib import Path
from typing import Dict, List, Optional

from core.types import Artifact, new_id
from security.sandbox import check_size, is_within, safe_join
from core.fsutil import ensure_dir

SUBDIRS = ["input", "references", "research", "intermediate", "review", "output", "logs"]


def sha256_of(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


class Workspace:
    """Isolated directory tree for one task. All agent file access is jailed here."""

    def __init__(self, root: str | Path, task_id: str):
        self.task_id = task_id
        self.root = Path(root).expanduser().resolve() / task_id
        self.ensure()

    def ensure(self) -> None:
        ensure_dir(self.root)
        for d in SUBDIRS:
            ensure_dir(self.root / d)
        meta = self.root / "metadata.json"
        if not meta.exists():
            meta.write_text(json.dumps({
                "task_id": self.task_id,
                "created_at": time.time(),
                "subdirs": SUBDIRS,
            }, ensure_ascii=False, indent=2), encoding="utf-8")

    def dir(self, name: str) -> Path:
        if name not in SUBDIRS:
            raise ValueError(f"unknown workspace subdir: {name}")
        p = self.root / name
        ensure_dir(p)
        return p

    def path(self, subdir: str, filename: str) -> Path:
        return safe_join(self.root, subdir, filename)

    def contains(self, p: str | Path) -> bool:
        return is_within(Path(p), self.root)

    # ---------- attachments ----------
    def add_input(self, src: str | Path) -> Path:
        src = Path(src).expanduser().resolve()
        check_size(src)
        dst = self.dir("input") / src.name
        if src != dst:
            shutil.copy2(src, dst)
        return dst

    # ---------- artifacts ----------
    def versioned(self, subdir: str, base_name: str, iteration: int) -> Path:
        """report_v1.docx style naming; never overwrites an existing version."""
        stem = Path(base_name).stem
        suffix = Path(base_name).suffix
        d = self.dir(subdir)
        candidate = d / f"{stem}_v{iteration}{suffix}"
        n = iteration
        while candidate.exists():
            n += 1
            candidate = d / f"{stem}_v{n}{suffix}"
        return candidate

    def register(self, path: str | Path, agent: str, iteration: int = 0,
                 kind: str = "file", review_status: str = "pending",
                 meta: Optional[Dict] = None) -> Artifact:
        p = Path(path).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(str(p))
        if not self.contains(p):
            raise PermissionError(f"artifact outside workspace: {p}")
        size = check_size(p)
        art = Artifact(
            task_id=self.task_id,
            name=p.name,
            path=str(p),
            agent=agent,
            iteration=iteration,
            size=size,
            sha256=sha256_of(p),
            id=new_id("art_"),
            review_status=review_status,
            kind=kind,
            meta=meta or {},
        )
        return art

    def scan_outputs(self) -> List[Path]:
        out = []
        for d in ("output", "research", "intermediate", "review"):
            for p in sorted(self.dir(d).glob("*")):
                if p.is_file():
                    out.append(p)
        return out

    def write_json(self, subdir: str, filename: str, payload: Dict) -> Path:
        p = self.path(subdir, filename)
        p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return p

    def write_text(self, subdir: str, filename: str, text: str) -> Path:
        p = self.path(subdir, filename)
        p.write_text(text, encoding="utf-8")
        return p

    def tree(self) -> Dict[str, List[str]]:
        return {d: sorted(x.name for x in self.dir(d).glob("*") if x.is_file()) for d in SUBDIRS}


class ArtifactManager:
    """Registry that pairs the workspace with the database."""

    def __init__(self, db, workspaces_root: str | Path):
        self.db = db
        self.workspaces_root = Path(workspaces_root).expanduser().resolve()
        ensure_dir(self.workspaces_root)

    def workspace(self, task_id: str) -> Workspace:
        return Workspace(self.workspaces_root, task_id)

    def register(self, task_id: str, path: str | Path, agent: str, iteration: int = 0,
                 kind: str = "file", review_status: str = "pending",
                 meta: Optional[Dict] = None) -> Artifact:
        ws = self.workspace(task_id)
        art = ws.register(path, agent, iteration, kind, review_status, meta)
        self.db.add_artifact(art.to_dict())
        return art

    def register_all_outputs(self, task_id: str, agent: str, iteration: int) -> List[Artifact]:
        ws = self.workspace(task_id)
        known = {a["path"] for a in self.db.list_artifacts(task_id)}
        out = []
        for p in ws.scan_outputs():
            if str(p) in known:
                continue
            out.append(self.register(task_id, p, agent, iteration))
        return out

    def list(self, task_id: str) -> List[Dict]:
        return self.db.list_artifacts(task_id)

    def mark_review(self, artifact_id: str, status: str) -> None:
        self.db.update_artifact_review(artifact_id, status)
