from pathlib import Path, PureWindowsPath

import pytest

from adapters.cli_process import client_prefix, windows_cli
from core.config import installed_data_root
from core.errors import AgentConnectionError
from orchestrator.workflow import WorkflowEngine


def test_packaged_app_data_is_os_specific(tmp_path):
    personal = tmp_path / "User Profile"
    local = personal / "AppData" / "Local"
    assert installed_data_root("win32", personal, str(local)) == local / "Dual AI Studio"
    assert installed_data_root("win32", personal) == local / "Dual AI Studio"
    assert installed_data_root("darwin", personal) == personal / "Library/Application Support/Dual AI Studio"


def test_windows_launchers_resolve_without_cmd_or_powershell(tmp_path):
    npm = tmp_path / "npm install"
    npm.mkdir()
    wrapper = npm / "codex.cmd"
    wrapper.touch()
    executable = npm / "node_modules/@openai/codex/bin/codex.js"
    executable.parent.mkdir(parents=True)
    executable.touch()
    assert client_prefix(str(wrapper), "codex", "node.exe") == ["node.exe", str(executable)]

    wheel = npm / "codebuddy.exe"
    wheel.touch()
    assert client_prefix(str(wheel), "codebuddy", "node.exe") == [str(wheel)]
    with pytest.raises(AgentConnectionError):
        client_prefix(str(npm / "unrecognized.ps1"), "codebuddy", "node.exe")


def test_windows_npm_discovery_works_even_without_refreshed_path(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr("adapters.cli_process.shutil.which", lambda _: None)
    home = tmp_path / "npm"
    home.mkdir()
    path = home / "codebuddy.cmd"
    path.touch()
    assert windows_cli(("codebuddy", "cbc")) == str(path)


def test_workspace_paths_are_posix_in_artifact_lists():
    class Workspace:
        root = PureWindowsPath(r"C:\task")
        def scan_outputs(self):
            return [self.root / "output" / "sub" / "deliverable.md"]

    assert WorkflowEngine._list_files(None, Workspace()) == ["output/sub/deliverable.md"]
