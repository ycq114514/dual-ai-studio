"""Start native client processes without feeding task text through a command shell."""
from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

from core.errors import AgentConnectionError

NPM_ENTRIES = {
    "codex": Path("@openai/codex/bin/codex.js"),
    "codebuddy": Path("@tencent-ai/codebuddy-code/bin/codebuddy"),
}


def existing_cli(*locations):
    for value in locations:
        if value:
            candidate = Path(os.path.expandvars(value)).expanduser()
            if candidate.is_file():
                return str(candidate.absolute())
    return None


def windows_cli(names):
    roots = [Path.home() / ".local" / "bin"]
    if value := os.environ.get("APPDATA"):
        roots.append(Path(value) / "npm")
    if value := os.environ.get("LOCALAPPDATA"):
        roots.append(Path(value) / "Microsoft" / "WindowsApps")
    for extension in (".exe", ".cmd", ".ps1"):
        for name in names:
            path = existing_cli(shutil.which(name + extension),
                                *(str(root / (name + extension)) for root in roots))
            if path:
                return path
    return None


def find_node():
    if sys.platform == "win32":
        candidates = [shutil.which("node.exe")]
        for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            if value := os.environ.get(key):
                candidates.append(str(Path(value) / "nodejs" / "node.exe"))
        return existing_cli(*candidates) or "node.exe"
    base = Path.home() / ".workbuddy" / "binaries" / "node" / "versions"
    if base.is_dir():
        for version in sorted(base.iterdir(), reverse=True):
            if path := existing_cli(str(version / "bin/node")):
                return path
    return shutil.which("node") or "node"


def _workbuddy_is_native(path: Path):
    if path.suffix.lower() == ".exe":
        return True
    try:
        with path.open("rb") as stream:
            magic = stream.read(4)
    except OSError:
        return False
    return magic in {b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe",
                     b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf",
                     b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce"}


def client_prefix(executable, owner, node=None):
    path = Path(executable)
    suffix = path.suffix.lower()
    if suffix in {".cmd", ".bat", ".ps1"}:
        candidates = [path.parent / "node_modules" / NPM_ENTRIES[owner]]
        if path.parent.name.lower() == ".bin":
            candidates.insert(0, path.parent.parent / NPM_ENTRIES[owner])
        match = existing_cli(*(str(p) for p in candidates))
        if not match:
            raise AgentConnectionError(
                f"Cannot resolve the npm launcher {path.name}. Select the native .exe or the npm package entry file.")
        return [node or find_node(), match]
    if suffix in {".js", ".mjs", ".cjs"} or (owner == "codebuddy" and not _workbuddy_is_native(path)):
        return [node or find_node(), str(path)]
    return [str(path)]


def spawn_options():
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


async def _terminate_windows(process):
    if process.returncode is not None:
        return
    system = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    taskkill = Path(system) / "System32" / "taskkill.exe"
    if taskkill.is_file():
        try:
            child = await asyncio.create_subprocess_exec(
                str(taskkill), "/PID", str(process.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                **spawn_options())
            await asyncio.wait_for(child.wait(), timeout=4)
        except (OSError, asyncio.TimeoutError):
            pass
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass


def _signal_group(process, sig):
    try:
        os.killpg(process.pid, sig)
    except (AttributeError, OSError):
        if process.returncode is None:
            try:
                process.send_signal(sig)
            except (ValueError, ProcessLookupError):
                pass


def cleanup_exited_group(process):
    if sys.platform != "win32" and process.returncode is not None:
        _signal_group(process, signal.SIGTERM)


async def terminate_client(process, grace=8):
    if sys.platform == "win32":
        await _terminate_windows(process)
    else:
        _signal_group(process, signal.SIGINT)
    try:
        await asyncio.wait_for(process.wait(), timeout=grace)
    except asyncio.TimeoutError:
        if sys.platform == "win32":
            await _terminate_windows(process)
        else:
            _signal_group(process, signal.SIGKILL)
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except asyncio.TimeoutError:
            pass
