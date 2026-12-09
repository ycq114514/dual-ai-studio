"""Per-task workspace + artifact registry with versioning and hashing."""
from __future__ import annotations

import difflib
import hashlib
import os
import tempfile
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

    def is_output(self, path: str | Path) -> bool:
        output = self.root / "output"
        return (not output.is_symlink() and Path(path).is_file()
                and Path(path).resolve().is_relative_to(output.resolve()))

    def scan_outputs(self) -> List[Path]:
        out = []
        for d in ("output", "research", "intermediate", "review"):
            root = self.dir(d)
            if root.is_symlink():
                continue
            out.extend(p for p in sorted(root.rglob("*"))
                       if not p.is_symlink() and p.is_file() and self.contains(p))
        return out

    def snapshot_output(self) -> None:
        """Keep the first state of the task's output directory for comparison and restore."""
        history = self.path("logs", "output-history")
        baseline = history / "original"
        if baseline.is_dir():
            return
        history.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=history) as tmp:
            staged = Path(tmp) / "original"
            staged.mkdir()
            for path in self.scan_outputs():
                if self.is_output(path):
                    target = staged / path.relative_to(self.root / "output")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, target)
            os.replace(staged, baseline)

    def _output_paths(self, path: Path) -> tuple[Path, Path | None]:
        rel = path.absolute().relative_to(self.root / "output")
        if not self.is_output(path) or path.absolute() != path.resolve():
            raise ValueError("只能操作任务中的普通交付文件")
        baseline = self.path("logs", "output-history/original")
        if not baseline.is_dir():
            raise ValueError("此任务没有执行前的文件快照")
        original = safe_join(baseline, str(rel))
        return rel, original if original.is_file() else None

    def output_diff(self, path: Path) -> str:
        rel, original = self._output_paths(path)
        contents = []
        for version in (original, path):
            data = b""
            if version is not None:
                with version.open("rb") as stream:
                    data = stream.read(128_001)
            if len(data) > 128_000 or b"\0" in data:
                return "文件过大或属于二进制格式，仅支持恢复。"
            try:
                contents.append(data.decode("utf-8").splitlines())
            except UnicodeDecodeError:
                return "文件不是 UTF-8 文本，仅支持恢复。"
        diff = difflib.unified_diff(*contents, fromfile=f"执行前/{rel}", tofile=f"当前/{rel}",
                                   lineterm="")
        return "\n".join(diff) or "文件内容与执行前一致。"

    def restore_output(self, path: Path) -> Path:
        rel, original = self._output_paths(path)
        backup = self.path("logs", f"output-history/{new_id('rollback_')}/{rel}")
        backup.parent.mkdir(parents=True, exist_ok=True)
        if original is None:
            os.replace(path, backup)
        else:
            shutil.copy2(path, backup)
            with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
                staged = Path(tmp) / path.name
                shutil.copy2(original, staged)
                os.replace(staged, path)
        return backup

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
