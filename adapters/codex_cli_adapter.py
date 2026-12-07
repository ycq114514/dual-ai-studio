"""ChatGPT side: official Codex CLI bundled inside ChatGPT.app.

Verified on this machine (2026-12-07):
  * binary: /Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex (0.174.0-alpha.17)
  * `codex login status` -> "Logged in using ChatGPT"  (uses the existing subscription)
  * `codex exec --json` emits JSONL:
        {"type":"thread.started","thread_id":"..."}
        {"type":"turn.started"}
        {"type":"item.completed","item":{"type":"agent_message","text":"..."}}
        {"type":"turn.completed","usage":{...}}
        {"type":"error","message":"..."}   # may be transient (reconnect)
  * multi-turn: `codex exec resume <thread_id> ...`
  * structured output: `--output-schema <file>`
  * session files: ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl (used for recovery)

No OpenAI API key is involved; this is the ChatGPT plan entitlement.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import signal
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from adapters.base_adapter import BaseAdapter, DeltaCallback
from core.errors import (AgentConnectionError, AgentTimeout, QuotaExceeded,
                         UnsupportedCapability)
from core.logging import get_logger, log_event, summarize
from core.types import Capabilities, TurnResult
from security.sandbox import is_within

log = get_logger("dual-ai.codex")

DEFAULT_BIN_CANDIDATES = [
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
    "/Applications/Codex.app/Contents/Resources/codex-cli/bin/codex",
]

QUOTA_MARKERS = (
    "rate limit", "usage limit", "quota", "insufficient_quota", "too many requests",
    "you have exceeded", "plan limit", "credits",
)
AUTH_MARKERS = ("not logged in", "please run codex login", "authentication", "unauthorized")


def find_codex_binary(explicit: Optional[str] = None) -> Optional[str]:
    if explicit and Path(explicit).exists():
        return explicit
    env = os.environ.get("CODEX_CLI_PATH")
    if env and Path(env).exists():
        return env
    for c in DEFAULT_BIN_CANDIDATES:
        if Path(c).exists():
            return c
    return shutil.which("codex")


class CodexCliAdapter(BaseAdapter):
    name = "codex_cli"
    requires_paid_api = False

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(config)
        self.binary = find_codex_binary(self.config.get("binary"))
        self.sandbox_mode = self.config.get("sandbox", "read-only")
        self.model = self.config.get("model")            # None -> user config default
        self.effort = self.config.get("reasoning_effort")  # low|medium|high
        self.use_user_config = bool(self.config.get("use_user_config", True))
        self.extra_config: Dict[str, Any] = self.config.get("extra_config", {}) or {}
        self.default_timeout = float(self.config.get("timeout", 900))
        self._procs: Dict[str, asyncio.subprocess.Process] = {}
        self._turn_seq = 0

    # ---------- lifecycle ----------
    async def connect(self) -> None:
        if not self.binary:
            raise AgentConnectionError(
                "Codex CLI not found. Expected it inside ChatGPT.app "
                "(Contents/Resources/codex-cli/bin/codex)."
            )
        self._connected = True

    async def disconnect(self) -> None:
        for tid, p in list(self._procs.items()):
            try:
                p.kill()
            except Exception:
                pass
        self._procs.clear()
        self._connected = False

    async def health_check(self, deep: bool = False) -> Dict[str, Any]:
        if not self.binary:
            return {"ok": False, "detail": "codex binary not found", "adapter": self.name}
        try:
            proc = await asyncio.create_subprocess_exec(
                self.binary, "--version",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
            version = out.decode("utf-8", "replace").strip()
        except Exception as e:
            return {"ok": False, "detail": f"cannot run codex: {e}", "adapter": self.name}

        auth = "unknown"
        try:
            proc = await asyncio.create_subprocess_exec(
                self.binary, "login", "status",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=60)
            auth = out.decode("utf-8", "replace").strip().splitlines()[-1] if out else "unknown"
        except Exception as e:
            auth = f"login status failed: {e}"

        ok = "chatgpt" in auth.lower() or "logged in" in auth.lower()
        return {
            "ok": ok,
            "detail": auth,
            "version": version,
            "binary": self.binary,
            "adapter": self.name,
            "uses_subscription": True,
            "extra_cost": "none (ChatGPT plan entitlement)",
        }

    # ---------- command building ----------
    def _build_cmd(self, session_id: Optional[str], cwd: Optional[str],
                   output_schema: Optional[Dict[str, Any]], schema_path: Optional[str],
                   images: List[str], sandbox: Optional[str] = None) -> List[str]:
        cmd = [self.binary, "exec", "--json", "--skip-git-repo-check",
               "--sandbox", sandbox or self.sandbox_mode, "--color", "never"]
        if not self.use_user_config:
            cmd.append("--ignore-user-config")
        if cwd:
            cmd += ["-C", cwd]
        if self.model:
            cmd += ["-m", self.model]
        if self.effort:
            cmd += ["-c", f'model_reasoning_effort="{self.effort}"']
        # exec is non-interactive: never wait for a human approval prompt
        cmd += ["-c", 'approval_policy="never"']
        for k, v in self.extra_config.items():
            cmd += ["-c", f"{k}={json.dumps(v) if not isinstance(v, str) else v}"]
        if schema_path:
            cmd += ["--output-schema", schema_path]
        for img in images:
            cmd += ["-i", img]
        if session_id:
            cmd += ["resume", session_id]
        cmd.append("-")  # prompt from stdin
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
        if not self.binary:
            raise AgentConnectionError("codex binary not found")
        options = options or {}
        # role-specific override for THIS call only (never mutate instance state,
        # otherwise a later reviewer turn would inherit the executor's write access)
        sandbox = options.get("sandbox") or self.sandbox_mode
        self._turn_seq += 1
        turn_id = f"codex_turn_{self._turn_seq}_{uuid.uuid4().hex[:6]}"
        timeout = timeout or self.default_timeout
        started = time.time()

        images: List[str] = []
        for a in attachments or []:
            p = Path(a)
            if not p.exists():
                continue
            if cwd and not is_within(p, Path(cwd)):
                raise UnsupportedCapability(
                    f"attachment outside task workspace, refusing to hand it to the agent: {p}"
                )
            if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp"}:
                images.append(str(p))
            # non-image files are referenced by path inside the workspace instead

        schema_path = None
        if output_schema:
            schema_path = str(Path(cwd or ".").resolve() / f".codex_schema_{turn_id}.json")
            Path(schema_path).write_text(json.dumps(output_schema, ensure_ascii=False), encoding="utf-8")

        cmd = self._build_cmd(session_id, cwd, output_schema, schema_path, images,
                              sandbox=sandbox)
        log_event(log, "codex send", turn=turn_id, session=session_id, cwd=cwd,
                  sandbox=sandbox, prompt=summarize(message, 200))

        env = dict(os.environ)
        env.setdefault("CODEX_HOME", os.path.expanduser("~/.codex"))

        err_path = tempfile.mkstemp(prefix="dais_codex_stderr_", suffix=".log")[1]
        err_file = open(err_path, "wb")
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                # stderr goes to a temp file, NOT a pipe: orphaned MCP children keep
                # inherited pipes open forever and would block our reader.
                stderr=err_file,
                cwd=cwd or None,
                env=env,
                # own process group so we can clean up MCP/child processes reliably
                start_new_session=True,
            )
        except Exception as e:
            raise AgentConnectionError(f"failed to start codex: {e}") from e

        self._procs[turn_id] = proc
        result = TurnResult(ok=False, agent="chatgpt", session_id=session_id)
        text_parts: List[str] = []
        events: List[Dict[str, Any]] = []
        errors: List[str] = []
        thread_id: Optional[str] = session_id
        usage: Dict[str, Any] = {}

        async def _pump() -> None:
            nonlocal thread_id, usage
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
                if etype == "thread.started":
                    thread_id = evt.get("thread_id") or thread_id
                elif etype == "error":
                    errors.append(str(evt.get("message", "unknown error")))
                elif etype in ("item.completed", "item.updated"):
                    item = evt.get("item") or {}
                    itype = item.get("type")
                    if itype == "agent_message":
                        txt = item.get("text") or ""
                        if etype == "item.completed":
                            text_parts.append(txt)
                        if on_delta and txt:
                            await on_delta(txt)
                    elif itype in ("reasoning", "command_execution", "file_change",
                                   "mcp_tool_call", "web_search", "todo_list"):
                        events.append({"type": "trace", "item_type": itype,
                                       "text": (item.get("text") or item.get("command") or "")[:500]})
                elif etype == "turn.completed":
                    usage = evt.get("usage") or {}
                elif etype == "turn.failed":
                    errors.append(str(evt.get("error") or "turn failed"))

        try:
            await asyncio.wait_for(self._run(proc, message, _pump), timeout=timeout)
        except asyncio.TimeoutError:
            await self._terminate(proc)
            result.error = f"timeout after {timeout}s"
            result.error_kind = "timeout"
            result.duration = time.time() - started
            result.events = events
            raise AgentTimeout(result.error)
        finally:
            self._procs.pop(turn_id, None)
            if schema_path:
                try:
                    Path(schema_path).unlink(missing_ok=True)
                except Exception:
                    pass

        stderr_txt = ""
        try:
            err_file.close()
            with open(err_path, "rb") as fh:
                stderr_txt = fh.read().decode("utf-8", "replace")
        except Exception:
            stderr_txt = ""
        finally:
            try:
                os.unlink(err_path)
            except Exception:
                pass

        result.duration = time.time() - started
        result.events = events
        result.session_id = thread_id
        result.usage = usage
        result.text = "\n".join(p for p in text_parts if p).strip()
        rc = proc.returncode

        joined_err = " | ".join(errors) + " " + stderr_txt
        low = joined_err.lower()
        if any(m in low for m in QUOTA_MARKERS):
            result.error = "quota or rate limit reached"
            result.error_kind = "quota"
            raise QuotaExceeded(result.error + f": {joined_err[:300]}")
        if any(m in low for m in AUTH_MARKERS) and not result.text:
            result.error = "not authenticated"
            result.error_kind = "auth"
            raise AgentConnectionError(f"codex auth problem: {joined_err[:300]}")

        if result.text:
            result.ok = True
        else:
            result.ok = False
            result.error = (errors[-1] if errors else (stderr_txt[:300] or f"no answer (exit {rc})"))
            result.error_kind = "empty"

        if output_schema and result.text:
            result.structured = _try_json(result.text)

        log_event(log, "codex done", turn=turn_id, ok=result.ok, chars=len(result.text),
                  duration=round(result.duration, 1), session=result.session_id,
                  answer=summarize(result.text, 200))
        return result

    async def _run(self, proc, message: str, pump) -> None:
        assert proc.stdin is not None
        try:
            proc.stdin.write(message.encode("utf-8"))
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

        pump_task = asyncio.create_task(pump())
        # Do NOT wait for stdout EOF: MCP/child processes may inherit the pipe and
        # keep it open after the CLI exits, which would hang the turn forever.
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
            self._kill_group(proc, signal.SIGTERM)

    @staticmethod
    def _kill_group(proc, sig) -> None:
        """Kill the whole process group so orphaned MCP servers do not survive."""
        try:
            os.killpg(os.getpgid(proc.pid), sig)
        except Exception:
            try:
                proc.send_signal(sig)
            except Exception:
                pass

    async def _terminate(self, proc) -> None:
        self._kill_group(proc, signal.SIGINT)
        try:
            await asyncio.wait_for(proc.wait(), timeout=8)
        except Exception:
            self._kill_group(proc, signal.SIGKILL)
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except Exception:
                pass
        self._kill_group(proc, signal.SIGKILL)

    # ---------- control ----------
    async def cancel(self, turn_id: Optional[str] = None) -> bool:
        targets = [self._procs[turn_id]] if turn_id and turn_id in self._procs else list(self._procs.values())
        if not targets:
            return False
        for p in targets:
            await self._terminate(p)
        return True

    async def get_status(self, turn_id: str) -> Dict[str, Any]:
        return {"turn_id": turn_id, "running": turn_id in self._procs}

    async def recover_turn(self, session_id: str) -> Optional[str]:
        """Read the last agent answer for a thread from the local rollout files.

        Used when a turn was submitted but the process died before we saw the answer,
        so that we never blindly resubmit an expensive turn.
        """
        root = Path(os.environ.get("CODEX_HOME", os.path.expanduser("~/.codex"))) / "sessions"
        if not root.exists():
            return None
        best: Optional[tuple] = None
        for f in root.rglob("rollout-*.jsonl"):
            if session_id not in f.name:
                continue
            try:
                mtime = f.stat().st_mtime
            except OSError:
                continue
            if best is None or mtime > best[0]:
                best = (mtime, f)
        if not best:
            return None
        last_text = None
        try:
            with best[1].open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"agent_message"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    payload = obj.get("payload", obj)
                    item = payload.get("item") if isinstance(payload, dict) else None
                    if isinstance(item, dict) and item.get("type") == "agent_message":
                        last_text = item.get("text")
                    elif payload.get("type") == "agent_message":
                        last_text = payload.get("text") or payload.get("message")
        except Exception as e:
            log_event(log, "recover_turn failed", level=40, error=str(e))
            return None
        return last_text

    def capabilities(self) -> Capabilities:
        return Capabilities(
            streaming=True,
            file_upload=False,       # files are shared via the local workspace, not uploaded
            file_download=False,
            session_management=True,
            cancel=True,
            concurrency=True,
            structured_output=True,
            deep_research=bool(self.config.get("deep_research", False)),
            web_search=bool(self.config.get("web_search", True)),
            local_file_access=True,
            mcp=bool(self.config.get("mcp", True)),
            notes=("Official Codex CLI bundled with ChatGPT.app; uses the existing ChatGPT "
                   "subscription (no API key, no extra charge)."),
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
