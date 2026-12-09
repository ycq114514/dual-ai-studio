"""WorkBuddy side: the official CLI bundled inside WorkBuddy.app.

Discovered on this machine (2026-12-07):
  * /Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/bin/codebuddy
  * package: @genie/agent-cli 2.181.0, product.json -> {"productName":"WorkBuddy","platform":"CLI"}
  * supports: -p/--print, --output-format text|json|stream-json, --json-schema,
    --session-id / --resume / --continue, --add-dir, --permission-mode, --max-turns,
    --effort, --model, --serve (REST), --acp (Agent Client Protocol)
  * authentication is separate from the desktop app: needs a one-time `/login` in a TTY.
    Credentials live in ~/.codebuddy (we never read or copy them).

The stream-json event schema is parsed tolerantly (this CLI mirrors the Claude Code
stream-json contract); the parser is verified against real output once logged in.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from adapters.base_adapter import BaseAdapter, DeltaCallback
from adapters.cli_process import (cleanup_exited_group, client_prefix, existing_cli, find_node, spawn_options,
                                  terminate_client, windows_cli)
from core.errors import AgentConnectionError, AgentTimeout, QuotaExceeded
from core.logging import get_logger, log_event, summarize
from core.types import Capabilities, TurnResult
from security.sandbox import is_within

log = get_logger("dual-ai.workbuddy")

APP_CANDIDATES = [
    "/Applications/WorkBuddy.app",
    "/Applications/WorkBuddy AI.app",
]

AUTH_MARKERS = ("authentication required", "please use /login", "please run /login", "not logged in")
QUOTA_MARKERS = ("rate limit", "quota", "insufficient", "too many requests", "usage limit",
                 "额度", "限流")


def find_workbuddy_cli(explicit: Optional[str] = None) -> Optional[str]:
    configured = existing_cli(explicit, os.environ.get("WORKBUDDY_CLI_PATH"))
    if configured:
        return configured
    if sys.platform == "win32":
        return windows_cli(("codebuddy", "cbc"))
    for app in APP_CANDIDATES:
        candidate = Path(app) / "Contents/Resources/app.asar.unpacked/cli/bin/codebuddy"
        if path := existing_cli(str(candidate)):
            return path
    return shutil.which("codebuddy") or shutil.which("cbc")


class WorkBuddyCliAdapter(BaseAdapter):
    name = "workbuddy_cli"
    requires_paid_api = False

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(config)
        self.cli = find_workbuddy_cli(self.config.get("cli_path"))
        self.node = self.config.get("node_path") or find_node()
        self.model = self.config.get("model")               # None -> CLI default (auto)
        self.effort = self.config.get("effort")
        self.output_format = self.config.get("output_format", "stream-json")
        self.max_turns = int(self.config.get("max_turns", 40))
        self.default_timeout = float(self.config.get("timeout", 1800))
        # role -> permission profile
        self.role_permissions: Dict[str, Dict[str, Any]] = self.config.get("role_permissions", {
            "planner": {"permission_mode": "plan"},
            "reviewer": {"permission_mode": "plan"},
            "synthesizer": {"permission_mode": "plan"},
            "executor": {"permission_mode": "acceptEdits", "skip_permissions": True},
        })
        self.default_permission_mode = self.config.get("permission_mode", "acceptEdits")
        self.skip_permissions = bool(self.config.get("skip_permissions", False))
        self.disallowed_tools: List[str] = self.config.get("disallowed_tools", [])
        self.append_system_prompt = self.config.get("append_system_prompt")
        self._procs: Dict[str, asyncio.subprocess.Process] = {}
        self._turn_seq = 0
        self._auth_ok: Optional[bool] = None

    # ---------- lifecycle ----------
    async def connect(self) -> None:
        if not self.cli:
            raise AgentConnectionError(
                "WorkBuddy CLI not found. Install the official CLI or set its path in Settings."
            )
        self._connected = True

    async def disconnect(self) -> None:
        for p in list(self._procs.values()):
            try:
                await terminate_client(p)
            except Exception:
                pass
        self._procs.clear()
        self._connected = False

    async def health_check(self, deep: bool = False) -> Dict[str, Any]:
        if not self.cli:
            return {"ok": False, "detail": "workbuddy cli not found", "adapter": self.name}
        try:
            proc = await asyncio.create_subprocess_exec(
                *client_prefix(self.cli, "codebuddy", self.node), "--version",
                **spawn_options(),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                cwd=str(Path.home()),
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=90)
            txt = out.decode("utf-8", "replace").strip()
        except Exception as e:
            return {"ok": False, "detail": f"cannot run workbuddy cli: {e}", "adapter": self.name}

        version = txt.splitlines()[-1] if txt else "unknown"
        base = {
            "version": version,
            "cli": self.cli,
            "node": self.node,
            "adapter": self.name,
            "uses_subscription": True,
            "extra_cost": "none (WorkBuddy plan entitlement)",
            "deep_checked": deep,
        }

        if not deep:
            # A cheap check cannot prove authentication: only report what we know.
            if self._auth_ok is True:
                return {**base, "ok": True, "detail": "authenticated (cached from last turn)"}
            if self._auth_ok is False:
                return {**base, "ok": False,
                        "detail": "not authenticated (last turn failed); run /login in a TTY"}
            return {**base, "ok": True,
                    "detail": "cli reachable; authentication not verified (run a deep check)",
                    "auth_verified": False}

        # deep check: one minimal real turn
        try:
            with tempfile.TemporaryDirectory(prefix="dual-ai-model-") as cwd:
                res = await self.send("只回复两个字符：OK。不要使用任何工具。",
                                      options={"role": "planner", "max_turns": 1,
                                               "model": self.model, "effort": self.effort},
                                      cwd=cwd, timeout=180)
        except AgentConnectionError as e:
            return {**base, "ok": False, "detail": f"not authenticated: {e}", "auth_verified": True}
        except Exception as e:
            return {**base, "ok": False, "detail": f"deep check failed: {e}", "auth_verified": True}
        return {**base, "ok": bool(res.ok), "auth_verified": True,
                "detail": (f"model {self.model or 'default'} / {self.effort or 'default'}: authenticated"
                           if res.ok else f"turn failed: {res.error}")}

    # ---------- command ----------
    def _build_cmd(self, prompt: str, session_id: Optional[str], cwd: Optional[str],
                   output_schema: Optional[Dict[str, Any]], options: Dict[str, Any],
                   new_session_id: Optional[str]) -> List[str]:
        role = options.get("role")
        prof = dict(self.role_permissions.get(role, {})) if role else {}
        prof.update({k: v for k, v in options.items() if k in
                     ("permission_mode", "skip_permissions", "max_turns", "model", "effort", "tools")})
        if options.get("require_human_approval"):
            prof["skip_permissions"] = False
            if prof.get("permission_mode", self.default_permission_mode) != "plan":
                prof["permission_mode"] = "default"

        cmd = [*client_prefix(self.cli, "codebuddy", self.node), "-p", "--output-format", self.output_format,
               "--max-turns", str(prof.get("max_turns", self.max_turns))]
        perm = prof.get("permission_mode", self.default_permission_mode)
        if perm:
            cmd += ["--permission-mode", perm]
        if prof.get("skip_permissions", self.skip_permissions):
            cmd.append("-y")
        model = prof.get("model", self.model)
        if model:
            cmd += ["--model", model]
        effort = prof.get("effort", self.effort)
        if effort:
            cmd += ["--effort", effort]
        if cwd:
            cmd += ["--add-dir", cwd]
        if "tools" in prof:
            cmd += ["--tools", prof["tools"]]
        if self.disallowed_tools:
            cmd += ["--disallowedTools", ",".join(self.disallowed_tools)]
        if self.append_system_prompt:
            cmd += ["--append-system-prompt", self.append_system_prompt]
        if output_schema:
            cmd += ["--json-schema", json.dumps(output_schema, ensure_ascii=False)]
        if session_id:
            cmd += ["--resume", session_id]
        elif new_session_id:
            cmd += ["--session-id", new_session_id]
        if prompt:
            cmd.append(prompt)
        return cmd

    # ---------- send ----------
    async def send(
        self,
        message: str,
        session_id: Optional[str] = None,
        attachments: Optional[List[str]] = None,
        output_schema: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
        on_delta: Optional[DeltaCallback] = None,
        cwd: Optional[str] = None,
        options: Optional[Dict[str, Any]] = None,
    ) -> TurnResult:
        if not self.cli:
            raise AgentConnectionError("workbuddy cli not found")
        options = options or {}
        self._turn_seq += 1
        turn_id = f"wb_turn_{self._turn_seq}_{uuid.uuid4().hex[:6]}"
        timeout = timeout or self.default_timeout
        started = time.time()

        for a in attachments or []:
            p = Path(a)
            if cwd and p.exists() and not is_within(p, Path(cwd)):
                raise AgentConnectionError(f"attachment outside task workspace: {p}")

        new_session_id = None if session_id else str(uuid.uuid4())
        prompt = message
        if attachments:
            listing = "\n".join(f"- {Path(a).name} (路径: {a})" for a in attachments if Path(a).exists())
            if listing:
                prompt += f"\n\n[可用文件，均位于本任务工作目录内]\n{listing}"

        use_stdin = sys.platform == "win32" or len(prompt) > 120_000
        cmd = self._build_cmd("" if use_stdin else prompt, session_id, cwd,
                              output_schema, options, new_session_id)
        log_event(log, "workbuddy send", turn=turn_id, session=session_id or new_session_id,
                  cwd=cwd, role=options.get("role"), prompt=summarize(message, 200))

        err_file = tempfile.TemporaryFile(mode="w+b")
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE if use_stdin else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                # stderr goes to a temp file, NOT a pipe: orphaned MCP children keep
                # inherited pipes open forever and would block our reader.
                stderr=err_file,
                cwd=cwd or str(Path.home()),
                **spawn_options(),
            )
        except Exception as e:
            err_file.close()
            raise AgentConnectionError(f"failed to start workbuddy cli: {e}") from e

        self._procs[turn_id] = proc
        result = TurnResult(ok=False, agent="workbuddy", session_id=session_id or new_session_id)
        events: List[Dict[str, Any]] = []
        texts: List[str] = []
        final_result: Optional[str] = None
        structured_output = None
        errors: List[str] = []
        seen_session: Optional[str] = None
        result_is_error = False
        result_usage: Dict[str, Any] = {}

        async def _pump() -> None:
            nonlocal final_result, seen_session, result_is_error, result_usage, structured_output
            assert proc.stdout is not None
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                raw = line.decode("utf-8", "replace").strip()
                if not raw:
                    continue
                try:
                    evt = json.loads(raw)
                except json.JSONDecodeError:
                    events.append({"type": "raw", "text": raw[:2000]})
                    continue
                events.append(evt)
                etype = evt.get("type")
                if etype == "system" and evt.get("session_id"):
                    seen_session = evt["session_id"]
                elif etype == "assistant":
                    msg = evt.get("message") or {}
                    for block in msg.get("content") or []:
                        if isinstance(block, dict) and block.get("type") == "text":
                            t = block.get("text") or ""
                            if t:
                                texts.append(t)
                                if on_delta:
                                    await on_delta(t)
                        elif isinstance(block, dict) and block.get("type") == "tool_use":
                            events.append({"type": "trace", "item_type": "tool_use",
                                           "text": str(block.get("name"))[:200]})
                elif etype == "result":
                    seen_session = evt.get("session_id") or seen_session
                    if evt.get("is_error") or str(evt.get("subtype", "")).startswith("error"):
                        result_is_error = True
                        for e in (evt.get("errors") or []):
                            errors.append(str(e))
                        if evt.get("error"):
                            errors.append(str(evt["error"]))
                        if not errors and evt.get("result"):
                            errors.append(str(evt["result"]))
                    else:
                        content = evt.get("result")
                        if isinstance(content, str) and content.strip():
                            final_result = content
                        structured = evt.get("structured_output")
                        if not isinstance(structured, dict):
                            structured = evt.get("structuredOutput")
                        if not isinstance(structured, dict) and isinstance(content, dict) and output_schema:
                            structured = content
                        if isinstance(structured, dict):
                            structured_output = structured
                        result_usage = evt.get("usage") or result_usage
                elif etype in ("error", "stream_error"):
                    errors.append(str(evt.get("error") or evt.get("message") or "error"))
                elif etype == "stream_event":
                    delta = ((evt.get("event") or {}).get("delta") or {})
                    t = delta.get("text")
                    if t and on_delta:
                        await on_delta(t)

        try:
            await asyncio.wait_for(self._run(proc, prompt if use_stdin else None, _pump), timeout=timeout)
        except asyncio.TimeoutError:
            await terminate_client(proc)
            result.error = f"timeout after {timeout}s"
            result.error_kind = "timeout"
            result.duration = time.time() - started
            result.events = events
            raise AgentTimeout(result.error)
        except asyncio.CancelledError:
            await terminate_client(proc)
            raise
        finally:
            self._procs.pop(turn_id, None)
            err_file.seek(0)
            stderr_txt = err_file.read().decode("utf-8", "replace")
            err_file.close()

        result.duration = time.time() - started
        result.events = events
        result.session_id = seen_session or result.session_id
        result.usage = result_usage or {}
        # An error result must never be mistaken for an answer.
        if result_is_error:
            result.text = ""
        elif output_schema and isinstance(structured_output, dict):
            result.structured = structured_output
            result.text = json.dumps(structured_output, ensure_ascii=False)
        else:
            result.text = (final_result or "\n".join(texts)).strip()

        joined_err = " | ".join(errors) + " " + stderr_txt
        low = joined_err.lower()
        if any(m in low for m in AUTH_MARKERS):
            self._auth_ok = False
            result.error = ("WorkBuddy CLI is not authenticated. Run the CLI once in a terminal "
                            "and use /login.")
            result.error_kind = "auth"
            raise AgentConnectionError(result.error)
        if any(m in low for m in QUOTA_MARKERS):
            result.error = "quota or rate limit reached"
            result.error_kind = "quota"
            raise QuotaExceeded(result.error + f": {joined_err[:300]}")

        if result_is_error:
            result.ok = False
            result.error = (errors[-1] if errors else (stderr_txt[:400] or "execution error"))
            result.error_kind = "execution_error"
        elif result.text:
            result.ok = True
            self._auth_ok = True
        else:
            result.ok = False
            result.error = (errors[-1] if errors else (stderr_txt[:400] or "no answer"))
            result.error_kind = "empty"

        if output_schema and result.text and result.structured is None:
            result.structured = _try_json(result.text)

        log_event(log, "workbuddy done", turn=turn_id, ok=result.ok, chars=len(result.text),
                  duration=round(result.duration, 1), session=result.session_id,
                  answer=summarize(result.text, 200))
        return result

    async def _run(self, proc, stdin_prompt: Optional[str], pump) -> None:
        if stdin_prompt is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_prompt.encode("utf-8"))
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass

        pump_task = asyncio.create_task(pump())
        # never block on stdout EOF: child processes may hold the pipe open
        await proc.wait()
        try:
            await asyncio.wait_for(asyncio.shield(pump_task), timeout=10)
        except asyncio.TimeoutError:
            pump_task.cancel()
            try:
                await pump_task
            except (asyncio.CancelledError, Exception):
                pass
        finally:
            cleanup_exited_group(proc)

    async def cancel(self, turn_id: Optional[str] = None) -> bool:
        targets = [self._procs[turn_id]] if turn_id and turn_id in self._procs else list(self._procs.values())
        if not targets:
            return False
        for p in targets:
            await terminate_client(p)
        return True

    async def get_status(self, turn_id: str) -> Dict[str, Any]:
        return {"turn_id": turn_id, "running": turn_id in self._procs}

    def capabilities(self) -> Capabilities:
        return Capabilities(
            streaming=True,
            file_upload=False,      # local workspace access instead of upload
            file_download=False,
            session_management=True,
            cancel=True,
            concurrency=True,
            structured_output=True,
            deep_research=bool(self.config.get("deep_research", True)),
            web_search=bool(self.config.get("web_search", True)),
            local_file_access=True,
            mcp=bool(self.config.get("mcp", True)),
            notes=("Official WorkBuddy CLI bundled in the app (@genie/agent-cli). "
                   "Uses the WorkBuddy plan; requires a one-time /login."),
        )


def _try_json(text: str) -> Optional[Dict[str, Any]]:
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        if t.lower().startswith("json"):
            t = t[4:]
        t = t.strip("`").strip()
    start, end = t.find("{"), t.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        obj = json.loads(t[start:end + 1])
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None
