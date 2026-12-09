"""Check actual deliverables and optionally run a fixed Python test command."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import sys
import tempfile
from pathlib import Path, PurePosixPath

MAX_PARSE_BYTES = 5_000_000
TEST_OUTPUT_LIMIT = 120_000
SANDBOX = Path("/usr/bin/sandbox-exec")


def isolated_python_available() -> bool:
    return sys.platform == "darwin" and SANDBOX.is_file()


def _reject_constant(value):
    raise ValueError(f"非法 JSON 常量：{value}")


def required_paths(entries):
    if not isinstance(entries, list):
        raise ValueError("必需文件需要使用列表")
    paths = []
    for entry in entries:
        if not isinstance(entry, str):
            raise ValueError("必需文件必须是相对路径")
        value = entry.strip()
        if value.startswith("output/"):
            value = value.removeprefix("output/")
        path = PurePosixPath(value)
        if not path.parts or path.is_absolute() or ".." in path.parts or "\\" in value:
            raise ValueError(f"无效交付路径：{entry}")
        paths.append(path.as_posix())
    return list(dict.fromkeys(paths))


def _sandbox_profile(work, python):
    real = python.resolve()
    roots = [Path(p) for p in (
        "/System", "/usr/lib", "/usr/share", "/usr/bin",
        "/Library/Developer/CommandLineTools", "/private/var/db/timezone",
        "/private/preboot/Cryptexes/OS",
    )]
    for candidate in (python, real):
        prefix = candidate.parent.parent
        if candidate.parent.name == "bin" and prefix not in (Path("/"), Path("/usr"), Path.home()):
            if not Path.home().is_relative_to(prefix):
                roots.append(prefix)
    # macOS system libraries can be mapped into the interpreter. Write access is
    # limited to the temporary copy; no network or child program execution.
    dyld = Path("/System/Library/Sandbox/Profiles/dyld-support.sb")
    return "\n".join([
        "(version 1)", "(deny default)",
        *([f'(import "{dyld}")'] if dyld.is_file() else []),
        "(allow process-info*)", "(allow sysctl-read)",
        "(allow file-read-metadata)", "(allow signal (target self))",
        *(f"(allow process-exec (literal {json.dumps(str(path))}))"
          for path in {python, real}),
        *(f"(allow file-read* file-map-executable (subpath {json.dumps(str(path))}))" for path in {*roots, work}),
        *(f"(allow file-read* (literal {json.dumps(str(path))}))"
          for path in {python, real, Path("/dev/null"), Path("/dev/urandom"), Path("/dev/random")}),
        f"(allow file-write* (subpath {json.dumps(str(work))}))",
        '(allow file-write* (literal "/dev/null"))',
    ])


async def _test_process(command, cwd, env):
    process = await asyncio.create_subprocess_exec(
        *command, cwd=cwd, env=env, start_new_session=True,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    buffer = bytearray()

    async def collect():
        while chunk := await process.stdout.read(8192):
            buffer.extend(chunk)
            if len(buffer) > TEST_OUTPUT_LIMIT:
                raise OverflowError("测试输出超过 120 KB")
        return await process.wait()

    error = None
    code = None
    try:
        code = await asyncio.wait_for(collect(), timeout=90)
    except asyncio.TimeoutError:
        error = "测试超过 90 秒"
    except OverflowError as exc:
        error = str(exc)
    finally:
        if process.returncode is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.communicate()
    return code, buffer[:TEST_OUTPUT_LIMIT].decode("utf-8", "replace"), error


async def _python_checks(files, mode, interpreter):
    if not isolated_python_available():
        return "此平台不可执行隔离 Python 测试。可使用必需文件与语法检查。", ""
    if not interpreter:
        interpreter = shutil.which("python3") or ""
    python = Path(interpreter).expanduser().absolute()
    devtools = Path("/Library/Developer/CommandLineTools/usr/bin/python3")
    if python == Path("/usr/bin/python3") and devtools.is_file():
        python = devtools
        framework = devtools.resolve().parent.parent
        embedded = framework / "Resources/Python.app/Contents/MacOS/Python"
        if embedded.is_file():
            python = embedded
    if not interpreter or not python.is_file() or not os.access(python, os.X_OK):
        return "未找到可执行的 Python，请在验收设置中选择解释器", ""
    with tempfile.TemporaryDirectory(prefix="dual-ai-tests-") as temporary:
        work = Path(temporary).resolve()
        project = work / "project"
        project.mkdir()
        home = work / "home"
        home.mkdir()
        for relative, source in files.items():
            destination = project / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        profile = work / "sandbox.sb"
        profile.write_text(_sandbox_profile(work, python), encoding="utf-8")
        argv = ["-m", "unittest", "discover", "-s", "tests" if (project / "tests").is_dir() else "."]
        if mode == "pytest":
            argv = ["-m", "pytest", "-q", "-p", "no:cacheprovider"]
        env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(work),
               "LANG": "en_US.UTF-8", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"}
        code, output, error = await _test_process([str(SANDBOX), "-f", str(profile),
                                                    str(python), *argv], str(project), env)
        if error:
            return error, output
        if code != 0:
            return f"{mode} 退出码 {code}，详见测试记录", output
        if mode == "unittest" and not re.search(r"^Ran [1-9]\d* tests?", output, re.M):
            return "unittest 没有发现可运行的测试", output
        return None, output


async def check_deliverables(ws, options):
    mode = options.get("python_suite") or ""
    if mode not in {"", "unittest", "pytest"}:
        raise ValueError("未知的 Python 测试类型")
    required = required_paths(options.get("required_files", []))
    files = {p.relative_to(ws.root / "output").as_posix(): p for p in ws.scan_outputs()
             if ws.is_output(p) and p.name != "final_summary.md"}
    problems = [f"缺少必需文件：output/{name}" for name in required if name not in files]
    checked = []
    if options.get("syntax"):
        # Compile source into an AST without importing or running it.
        for name, path in files.items():
            if path.suffix.lower() not in {".py", ".json"}:
                continue
            checked.append(name)
            try:
                if path.stat().st_size > MAX_PARSE_BYTES:
                    raise ValueError("文件超过 5 MB")
                if path.suffix.lower() == ".json":
                    json.loads(path.read_bytes(), parse_constant=_reject_constant)
                else:
                    compile(path.read_bytes(), name, "exec")
            except (ValueError, SyntaxError, OSError, RecursionError) as exc:
                problems.append(f"{name}：{str(exc)[:220]}")
    log = ""
    if mode and not problems:
        try:
            error, log = await _python_checks(files, mode, options.get("interpreter"))
        except (ValueError, OSError) as exc:
            error = f"无法启动测试：{exc}"
        if error:
            problems.append(error)
    return {"passed": not problems, "required": required, "syntax_checked": checked,
            "python_suite": mode, "problems": problems, "test_output": log}
