"""WorkBuddy desktop app via the macOS Accessibility API (PyObjC).

Fallback for when the CLI is unavailable and CDP cannot be used.
Requires the user to grant Accessibility permission to the process running this code
(Dual AI Studio.app, or the terminal used to start it).

STATUS: implemented against the documented AX API; not yet verified on this machine
because Accessibility permission has not been granted (System Events returned -10004).
Run `python scripts/probe_workbuddy_ax.py` after granting permission.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional, Tuple

from adapters.base_adapter import BaseAdapter, DeltaCallback
from core.errors import AgentConnectionError, AgentTimeout, PermissionDenied, UnsupportedCapability
from core.logging import get_logger, log_event, summarize
from core.types import Capabilities, TurnResult

log = get_logger("dual-ai.workbuddy-ax")

SEND_TITLES = ("发送", "send", "提交", "submit")
STOP_TITLES = ("停止", "stop", "取消", "cancel")
INPUT_ROLES = ("AXTextArea", "AXTextField", "AXComboBox")


def _ax():
    import objc  # noqa: F401
    from ApplicationServices import (AXIsProcessTrusted, AXUIElementCopyAttributeValue,
                                    AXUIElementCreateApplication, AXUIElementSetAttributeValue,
                                    AXUIElementPerformAction, AXValueCreate, kAXValueCGPointType)
    return {
        "trusted": AXIsProcessTrusted,
        "copy": AXUIElementCopyAttributeValue,
        "create_app": AXUIElementCreateApplication,
        "set": AXUIElementSetAttributeValue,
        "perform": AXUIElementPerformAction,
        "value": AXValueCreate,
        "point_type": kAXValueCGPointType,
    }


def is_trusted() -> bool:
    try:
        return bool(_ax()["trusted"]())
    except Exception:
        return False


def find_pid(bundle_id: str) -> Optional[int]:
    try:
        from AppKit import NSRunningApplication
        for app in NSRunningApplication.runningApplications():
            if app.bundleIdentifier() == bundle_id:
                return int(app.processIdentifier())
    except Exception:
        pass
    return None


class WorkBuddyAxAdapter(BaseAdapter):
    name = "workbuddy_ax"
    requires_paid_api = False

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(config)
        self.bundle_id = self.config.get("bundle_id", "com.tencent.workbuddy.mac")
        self.max_depth = int(self.config.get("max_depth", 14))
        self.poll_interval = float(self.config.get("poll_interval", 2.0))
        self.stable_polls = int(self.config.get("stable_polls", 3))
        self.default_timeout = float(self.config.get("timeout", 1800))
        self._pid: Optional[int] = None
        self._cancel = False

    # ---------- tree walking ----------
    def _attr(self, ax, el, name: str):
        try:
            err, val = ax["copy"](el, name, None)
            if err == 0:
                return val
        except Exception:
            pass
        return None

    def _walk(self, ax, el, depth: int = 0) -> List[Tuple[Any, Dict[str, Any]]]:
        if depth > self.max_depth or el is None:
            return []
        role = self._attr(ax, el, "AXRole")
        title = self._attr(ax, el, "AXTitle")
        desc = self._attr(ax, el, "AXDescription")
        ident = self._attr(ax, el, "AXIdentifier")
        value = self._attr(ax, el, "AXValue")
        info = {
            "role": str(role) if role else "",
            "title": str(title) if title else "",
            "desc": str(desc) if desc else "",
            "ident": str(ident) if ident else "",
            "value": str(value) if value is not None else "",
            "depth": depth,
        }
        out = [(el, info)]
        children = self._attr(ax, el, "AXChildren")
        if children:
            try:
                for c in children:
                    out.extend(self._walk(ax, c, depth + 1))
            except Exception:
                pass
        return out

    def _snapshot(self) -> List[Tuple[Any, Dict[str, Any]]]:
        ax = _ax()
        if not self._pid:
            raise AgentConnectionError("WorkBuddy process not found")
        app = ax["create_app"](self._pid)
        return self._walk(ax, app)

    def _find_input(self, nodes) -> Optional[Any]:
        for el, info in nodes:
            if info["role"] in INPUT_ROLES and not info["value"].strip():
                return el
        for el, info in nodes:
            if info["role"] in INPUT_ROLES:
                return el
        return None

    def _find_button(self, nodes, titles) -> Optional[Any]:
        for el, info in nodes:
            if info["role"] != "AXButton":
                continue
            blob = (info["title"] + " " + info["desc"] + " " + info["ident"]).lower()
            if any(t in blob for t in titles):
                return el
        return None

    def _collect_text(self, nodes) -> str:
        chunks: List[str] = []
        for _el, info in nodes:
            if info["role"] in ("AXStaticText", "AXTextArea") and info["value"].strip():
                chunks.append(info["value"].strip())
            elif info["role"] == "AXStaticText" and info["title"].strip():
                chunks.append(info["title"].strip())
        return "\n".join(chunks)

    # ---------- lifecycle ----------
    async def connect(self) -> None:
        if not is_trusted():
            raise PermissionDenied(
                "Accessibility permission is not granted. Add this app (or your terminal) to "
                "System Settings > Privacy & Security > Accessibility, then retry."
            )
        self._pid = find_pid(self.bundle_id)
        if not self._pid:
            raise AgentConnectionError(f"no running app with bundle id {self.bundle_id}")
        self._connected = True

    async def disconnect(self) -> None:
        self._connected = False

    async def health_check(self, deep: bool = False) -> Dict[str, Any]:
        if not is_trusted():
            return {"ok": False, "detail": "accessibility permission not granted",
                    "adapter": self.name}
        pid = find_pid(self.bundle_id)
        if not pid:
            return {"ok": False, "detail": f"app not running ({self.bundle_id})",
                    "adapter": self.name}
        try:
            self._pid = pid
            nodes = await asyncio.to_thread(self._snapshot)
        except Exception as e:
            return {"ok": False, "detail": f"AX read failed: {e}", "adapter": self.name}
        has_input = self._find_input(nodes) is not None
        return {
            "ok": has_input,
            "detail": f"{len(nodes)} AX nodes, input={'yes' if has_input else 'no'}",
            "pid": pid, "adapter": self.name,
            "uses_subscription": True, "extra_cost": "none",
        }

    async def probe(self) -> Dict[str, Any]:
        nodes = await asyncio.to_thread(self._snapshot)
        roles: Dict[str, int] = {}
        for _el, info in nodes:
            roles[info["role"]] = roles.get(info["role"], 0) + 1
        buttons = [i["title"] or i["desc"] or i["ident"] for _e, i in nodes
                   if i["role"] == "AXButton"][:60]
        return {"node_count": len(nodes), "roles": roles, "buttons": buttons}

    # ---------- conversation ----------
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
        if attachments:
            raise UnsupportedCapability("AX adapter cannot attach files; use the workspace path")
        ax = _ax()
        started = time.time()
        timeout = timeout or self.default_timeout
        self._cancel = False

        nodes = await asyncio.to_thread(self._snapshot)
        inp = self._find_input(nodes)
        if inp is None:
            raise AgentConnectionError("AX: chat input not found")
        try:
            ax["set"](inp, "AXValue", message)
        except Exception as e:
            raise AgentConnectionError(f"AX: cannot set input value ({e})")

        nodes = await asyncio.to_thread(self._snapshot)
        btn = self._find_button(nodes, SEND_TITLES)
        if btn is None:
            raise AgentConnectionError("AX: send button not found")
        try:
            ax["perform"](btn, "AXPress")
        except Exception as e:
            raise AgentConnectionError(f"AX: cannot press send ({e})")

        log_event(log, "ax message submitted", chars=len(message), prompt=summarize(message, 160))

        last = ""
        stable = 0
        while time.time() - started < timeout:
            if self._cancel:
                return TurnResult(ok=False, agent="workbuddy", error="cancelled",
                                  error_kind="cancelled", duration=time.time() - started)
            nodes = await asyncio.to_thread(self._snapshot)
            text = self._collect_text(nodes)
            stop_btn = self._find_button(nodes, STOP_TITLES)
            generating = stop_btn is not None
            if on_delta and text and text != last:
                delta = text[len(last):] if text.startswith(last) else text
                if delta:
                    await on_delta(delta)
            stable = stable + 1 if (text == last and not generating) else 0
            last = text
            if not generating and stable >= self.stable_polls and text:
                return TurnResult(ok=True, text=text, agent="workbuddy",
                                  session_id=session_id or "ax-session",
                                  duration=time.time() - started, meta={"adapter": "ax"})
            await asyncio.sleep(self.poll_interval)

        raise AgentTimeout(f"AX: no completion detected within {timeout}s")

    async def cancel(self, turn_id: Optional[str] = None) -> bool:
        self._cancel = True
        try:
            ax = _ax()
            nodes = await asyncio.to_thread(self._snapshot)
            btn = self._find_button(nodes, STOP_TITLES)
            if btn is not None:
                ax["perform"](btn, "AXPress")
                return True
        except Exception:
            pass
        return False

    def capabilities(self) -> Capabilities:
        return Capabilities(
            streaming=False, file_upload=False, file_download=False,
            session_management=False, cancel=True, concurrency=False,
            structured_output=False, deep_research=True, web_search=True,
            local_file_access=False, mcp=True,
            notes=("macOS Accessibility API. Needs Accessibility permission and an unlocked, "
                   "non-minimised window. GUI lock prevents concurrency."),
        )
