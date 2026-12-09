"""Configuration loading + application wiring."""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

from agents.registry import create_agent
from core.fsutil import ensure_dir
from core.logging import setup_logging
from core.types import TaskSpec, WorkflowMode
from orchestrator.task_manager import TaskManager
from security.approval import ApprovalGate
from storage.artifact_manager import ArtifactManager
from storage.database import Database

ROOT = Path(__file__).resolve().parent.parent

APP_NAME = "Dual AI Studio"


def is_frozen() -> bool:
    """True when running from a PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False))


def resource_root() -> Path:
    """Read-only resources (config templates, bundled prompts).

    In a frozen app the resources live next to the bundled modules; in the source
    tree this is the project root.
    """
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return ROOT


def is_packaged() -> bool:
    """Frozen builds and the Windows embeddable Python distribution."""
    return is_frozen() or (sys.platform == "win32" and (ROOT / ".dual-ai-portable").is_file())


def installed_data_root(platform: str, home: Path, local_appdata: Optional[str] = None) -> Path:
    if platform == "win32":
        local = Path(local_appdata) if local_appdata else home / "AppData" / "Local"
        return local / APP_NAME
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_NAME
    return home / ".local" / "share" / APP_NAME


def data_root() -> Path:
    """Keep user files separate from desktop binaries so upgrades keep their data."""
    if override := os.environ.get("DUAL_AI_STUDIO_DATA_DIR"):
        base = Path(override).expanduser().resolve()
    elif is_packaged():
        base = installed_data_root(sys.platform, Path.home(), os.environ.get("LOCALAPPDATA"))
    else:
        base = ROOT
    ensure_dir(base)
    return base


def _seed_dir(src: Path, dst: Path) -> Path:
    """Copy bundled templates into the writable data dir on first run."""
    if not dst.exists() and src.exists():
        ensure_dir(dst)
        for f in src.glob("*.md"):
            try:
                shutil.copy2(f, dst / f.name)
            except Exception:
                pass
    return dst


def load_yaml(path: str | Path) -> Dict[str, Any]:
    p = Path(path)
    if not p.is_absolute():
        p = resource_root() / p
    if not p.exists():
        return {}
    with p.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_settings(path: str | Path = "config/settings.yaml") -> Dict[str, Any]:
    return load_yaml(path)


def load_agents_config(path: str | Path = "config/agents.yaml") -> Dict[str, Any]:
    return load_yaml(path)


@dataclass
class AppContext:
    settings: Dict[str, Any]
    agents_cfg: Dict[str, Any]
    db: Database
    artifacts: ArtifactManager
    agents: Dict[str, Any] = field(default_factory=dict)
    manager: Optional[TaskManager] = None
    approval: Optional[ApprovalGate] = None
    config_path: Optional[Path] = None
    agents_config_path: Optional[Path] = None
    prompts_dir: Optional[Path] = None
    data_root: Optional[Path] = None
    db_path: Optional[Path] = None

    def resolve(self, p: str) -> Path:
        path = Path(p)
        return path if path.is_absolute() else (data_root() / path)


def build_agents(agents_cfg: Dict[str, Any], only: Optional[list] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for name, cfg in (agents_cfg.get("agents") or {}).items():
        if (only and name not in only) or not (cfg or {}).get("enabled", True):
            continue
        cfg = dict(cfg or {})
        cfg["name"] = name
        try:
            out[name] = create_agent(cfg.get("type", name), cfg)
        except Exception as e:  # keep booting even if one agent is misconfigured
            from core.logging import get_logger, log_event
            log_event(get_logger("dual-ai.config"), "agent init failed", level=40,
                      agent=name, error=str(e)[:300])
    return out


def build_app(settings_path: str = "config/settings.yaml",
              agents_path: str = "config/agents.yaml",
              only_agents: Optional[list] = None,
              db_path: Optional[str] = None) -> AppContext:
    res_root = resource_root()
    dat_root = data_root()
    def config_file(path: str) -> Path:
        bundled = res_root / path
        if Path(path).is_absolute() or dat_root == res_root:
            return bundled
        local = dat_root / Path(path).name
        if not local.exists() and bundled.exists():
            shutil.copy2(bundled, local)
        return local

    config_path = config_file(settings_path)
    agents_config_path = config_file(agents_path)
    settings = load_settings(config_path)
    agents_cfg = load_agents_config(agents_config_path)

    paths = settings.get("paths", {})
    app_cfg = settings.get("app", {})

    log_dir = dat_root / paths.get("logs", "logs")
    ensure_dir(log_dir)
    setup_logging(app_cfg.get("log_level", "INFO"), str(log_dir))

    db_file = Path(db_path) if db_path else dat_root / paths.get("db", "storage/dual_ai.db")
    db = Database(db_file)
    workspaces_root = dat_root / paths.get("workspaces_root", "workspaces")
    artifacts = ArtifactManager(db, workspaces_root)
    agents = build_agents(agents_cfg, only_agents)

    # editable prompts live in the writable data dir, seeded from the bundle
    prompts_dir = _seed_dir(res_root / paths.get("prompts_dir", "prompts"),
                            dat_root / paths.get("prompts_dir", "prompts"))

    approval = ApprovalGate(require_human=bool(
        (settings.get("defaults") or {}).get("require_human_approval", False)))
    manager = TaskManager(db, artifacts, agents, {
        **settings,
        "workspaces_root": str(workspaces_root),
        "prompts_dir": str(prompts_dir),
    }, approval=approval)

    return AppContext(settings=settings, agents_cfg=agents_cfg, db=db, artifacts=artifacts,
                      agents=agents, manager=manager, approval=approval,
                      config_path=config_path, agents_config_path=agents_config_path,
                      prompts_dir=prompts_dir,
                      data_root=dat_root, db_path=db_file)


def make_spec(description: str, settings: Dict[str, Any], **overrides: Any) -> TaskSpec:
    d = (settings.get("defaults") or {})

    def pick(key: str, default: Any) -> Any:
        """None means 'not provided' so CLI defaults can fall back to settings."""
        v = overrides.pop(key, None)
        return default if v is None else v

    spec = TaskSpec(
        title=pick("title", None) or description.strip().splitlines()[0][:60],
        description=description,
        mode=WorkflowMode(pick("mode", d.get("mode", "plan_execute_review"))),
        agents=pick("agents", None) or ["chatgpt", "workbuddy"],
        max_iterations=int(pick("max_iterations", d.get("max_iterations", 3))),
        review_threshold=int(pick("review_threshold", d.get("review_threshold", 80))),
        timeout_minutes=int(pick("timeout_minutes", d.get("timeout_minutes", 60))),
        allow_paid_api=bool(pick("allow_paid_api", d.get("allow_paid_api", False))),
        require_human_approval=bool(pick("require_human_approval",
                                         d.get("require_human_approval", False))),
    )
    for k, v in overrides.items():
        setattr(spec, k, v)
    return spec
