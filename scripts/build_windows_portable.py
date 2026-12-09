"""Build the transferable Windows x64 ZIP using an official runtime and Windows wheels.

Run pip install --target SITE_PACKAGES with the Windows tag first. The input
directory should contain Windows packages only. See the cross-platform README.
"""
from __future__ import annotations

import argparse
from importlib.resources import files
from io import BytesIO
from pathlib import Path
import shutil
import struct
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent.parent
MODULES = ("adapters", "agents", "config", "core", "orchestrator", "prompts", "security", "storage", "ui")
LAUNCHER = r'''@echo off
setlocal DisableDelayedExpansion
if not exist "%~dp0runtime\pythonw.exe" (
    echo Extract the entire ZIP before starting Dual AI Studio.
    pause
    exit /b 1
)
if not exist "%~dp0app\main.py" (
    echo The app folder is missing. Extract the entire ZIP.
    pause
    exit /b 1
)
start "" /d "%~dp0app" "%~dp0runtime\pythonw.exe" "%~dp0app\main.py"
'''
DIAGNOSTICS = r'''@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
"%~dp0runtime\python.exe" -X utf8 "%~dp0app\main.py" doctor
echo.
pause
'''


def verify_amd64(file):
    with file.open("rb") as stream:
        assert stream.read(2) == b"MZ", f"Not a Windows executable: {file.name}"
        stream.seek(60)
        offset = struct.unpack("<I", stream.read(4))[0]
        stream.seek(offset)
        assert stream.read(6) == b"PE\0\0\x64\x86", f"Not Windows x64: {file.name}"


def write_launcher(bundle):
    try:
        distlib = files("distlib")
    except ModuleNotFoundError:
        distlib = files("pip._vendor.distlib")
    launcher = distlib.joinpath("w64.exe").read_bytes()
    assert "<launcher_dir>".encode("utf-16le") in launcher
    boot = BytesIO()
    with ZipFile(boot, "w") as archive:
        archive.writestr("__main__.py", "from main import main\nraise SystemExit(main())\n")
    executable = bundle / "Dual AI Studio.exe"
    executable.write_bytes(launcher + b"#!<launcher_dir>\\runtime\\pythonw.exe\n" + boot.getvalue())
    (bundle / "distlib-LICENSE.txt").write_bytes(distlib.joinpath("LICENSE.txt").read_bytes())


def build(runtime_archive, packages, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
        bundle = Path(temporary) / "Dual AI Studio"
        runtime = bundle / "runtime"
        application = bundle / "app"
        runtime.mkdir(parents=True)
        application.mkdir()
        with ZipFile(runtime_archive) as archive:
            archive.extractall(runtime)
        pth, = runtime.glob("python*._pth")
        python_zip, = runtime.glob("python3*.zip")
        pth.write_text(f"{python_zip.name}\n.\n..\\app\nsite-packages\n", encoding="ascii")
        shutil.copytree(packages, runtime / "site-packages",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "bin", "Scripts"))
        for name in MODULES:
            shutil.copytree(ROOT / name, application / name,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.db", "*.db-*"))
        shutil.copy2(ROOT / "main.py", application)
        shutil.copy2(ROOT / "README.md", bundle)
        (application / ".dual-ai-portable").touch()
        for name, script in (("Launch Dual AI Studio.cmd", LAUNCHER), ("Check AI Clients.cmd", DIAGNOSTICS)):
            (bundle / name).write_bytes(script.replace("\n", "\r\n").encode("ascii"))
        write_launcher(bundle)
        for file in bundle.rglob("*"):
            if file.suffix.lower() in {".exe", ".dll", ".pyd"}:
                verify_amd64(file)
        plugins = runtime / "site-packages/PySide6/plugins/platforms"
        assert (plugins / "qwindows.dll").is_file(), "Qt Windows platform plugin is missing"
        assert (plugins / "qoffscreen.dll").is_file(), "Qt offscreen platform plugin is missing"
        archive_tmp = Path(temporary) / "package.zip"
        with ZipFile(archive_tmp, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
            for file in sorted(bundle.rglob("*")):
                if file.is_file():
                    archive.write(file, file.relative_to(bundle.parent).as_posix())
        archive_tmp.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--packages", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build(args.runtime, args.packages, args.output.resolve())
