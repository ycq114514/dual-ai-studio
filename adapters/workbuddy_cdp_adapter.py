"""WorkBuddy desktop app via Chromium DevTools Protocol (GUI automation fallback).

Why this is legitimate: WorkBuddy ships its own debug switch. In its main process it does
    process.env.WORKBUDDY_REMOTE_DEBUGGING_PORT -> commandLine.appendSwitch('remote-debugging-port')
so attaching CDP to the local renderer is an app-supported local debugging path. We drive the
visible UI (semantic selectors only) with the user's own logged-in session; we never read or
copy cookies/tokens and never call private APIs.

Selectors below were mined from the shipped renderer bundle (data-testid values):
    conversation-input / conversation-input-area
    conversation-streaming-footer   (generation in progress)
    conversation-finished-footer    (generation finished)
    conversation-shell / conversation-topbar
    automation-conversation-create-card (new conversation)
STATUS: mechanism verified against the sibling build (same version 5.12.3); the exact
message-item selector still needs a live confirmation run (`scripts/probe_workbuddy_cdp.py`).
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from adapters.base_adapter import BaseAdapter, DeltaCallback
from core.errors import AgentConnectionError, AgentTimeout, UnsupportedCapability
from core.logging import get_logger, log_event, summarize
from core.types import Capabilities, TurnResult

log = get_logger("dual-ai.workbuddy-cdp")

DEFAULT_SELECTORS: Dict[str, List[str]] = {
    "input": [
        '[data-testid="conversation-input"] [contenteditable="true"]',
        '[data-testid="conversation-input"]',
        '[data-testid="conversation-input-area"] [contenteditable="true"]',
        'div[contenteditable="true"]',
        "textarea",
    ],
    "send": [
        '[data-testid*="send"]',
        'button[aria-label*="发送"]',
        'button[aria-label*="Send"]',
        'button[type="submit"]',
    ],
    "stop": [
        '[data-testid*="stop"]',
        'button[aria-label*="停止"]',
        'button[aria-label*="Stop"]',
    ],
    "streaming": ['[data-testid="conversation-streaming-footer"]'],
    "finished": ['[data-testid="conversation-finished-footer"]'],
    "shell": ['[data-testid="conversation-shell"]'],
    "new_conversation": ['[data-testid="automation-conversation-create-card"]'],
    "message_item": [
        '[data-testid*="assistant-message"]',
        '[data-testid*="message-item"]',
        '[data-testid*="message"]',
        '[class*="markdown"]',
        "article",
    ],
}

JS_LAST_MESSAGE = """
(args) => {
  const sels = args.selectors;
  const root = document.querySelector('[data-testid="conversation-shell"]') || document.body;
  let best = null;
  for (const sel of sels) {
    let nodes;
    try { nodes = root.querySelectorAll(sel); } catch (e) { continue; }
    if (nodes && nodes.length) { best = nodes[nodes.length - 1]; break; }
  }
  const streaming = !!document.querySelector('[data-testid="conversation-streaming-footer"]');
  const finished = !!document.querySelector('[data-testid="conversation-finished-footer"]');
  const text = best ? (best.innerText || best.textContent || '') : '';
  return { text, streaming, finished, found: !!best,
           count: best ? 1 : 0,
           allCount: (() => { try { return root.querySelectorAll(sels[0]).length; } catch(e) { return 0; } })() };
}
"""

JS_PROBE = """
() => {
  const out = { testids: [], roles: {}, editable: 0, buttons: [] };
  document.querySelectorAll('[data-testid]').forEach(e => {
    const t = e.getAttribute('data-testid');
    if (t && out.testids.length < 400) out.testids.push(t);
  });
  document.querySelectorAll('[contenteditable="true"]').forEach(() => out.editable++);
  document.querySelectorAll('button').forEach(b => {
    const label = b.getAttribute('aria-label') || b.getAttribute('data-testid') || b.innerText || '';
    if (label && out.buttons.length < 80) out.buttons.push(String(label).slice(0, 40));
  });
  return out;
}
"""


class WorkBuddyCdpAdapter(BaseAdapter):
    name = "workbuddy_cdp"
    requires_paid_api = False

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(config)
        self.port = int(self.config.get("port", 9333))
        self.app_path = self.config.get("app_path", "/Applications/WorkBuddy.app")
        self.selectors: Dict[str, List[str]] = {
            **DEFAULT_SELECTORS, **(self.config.get("selectors") or {})}
        self.poll_interval = float(self.config.get("poll_interval", 1.5))
        self.stable_polls = int(self.config.get("stable_polls", 3))
        self.default_timeout = float(self.config.get("timeout", 1800))
        self._pw = None
        self._browser = None
        self._page = None
        self._cancel = False

    # ---------- helpers ----------
    @property
    def cdp_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def _ensure_page(self):
        if self._page is not None:
            try:
                if not self._page.is_closed():
                    return self._page
            except Exception:
                self._page = None
        from playwright.async_api import async_playwright
        if self._pw is None:
            self._pw = await async_playwright().start()
        try:
            self._browser = await self._pw.chromium.connect_over_cdp(self.cdp_url, timeout=15000)
        except Exception as e:
            raise AgentConnectionError(
                f"cannot attach CDP at {self.cdp_url}: {e}. Launch the app with "
                f"WORKBUDDY_REMOTE_DEBUGGING_PORT={self.port} (see scripts/launch_workbuddy_debug.sh)"
            ) from e
        pages = []
        for ctx in self._browser.contexts:
            pages.extend(ctx.pages)
        if not pages:
            raise AgentConnectionError("CDP attached but no page found")
        # prefer the page that actually contains the conversation UI
        for p in pages:
            try:
                if await p.locator('[data-testid="conversation-input"]').count() > 0:
                    self._page = p
                    return p
            except Exception:
                continue
        self._page = pages[0]
        return self._page

    async def _first_existing(self, page, key: str):
        for sel in self.selectors.get(key, []):
            try:
                loc = page.locator(sel).first
                if await loc.count() > 0:
                    return loc
            except Exception:
                continue
        return None

    # ---------- lifecycle ----------
    async def connect(self) -> None:
        await self._ensure_page()
        self._connected = True

    async def disconnect(self) -> None:
        try:
            if self._browser:
                await self._browser.close()
        except Exception:
            pass
        try:
            if self._pw:
                await self._pw.stop()
        except Exception:
            pass
        self._browser = None
        self._pw = None
        self._page = None
        self._connected = False

    async def health_check(self, deep: bool = False) -> Dict[str, Any]:
        try:
            page = await self._ensure_page()
        except Exception as e:
            return {"ok": False, "detail": str(e)[:300], "adapter": self.name,
                    "cdp_url": self.cdp_url}
        try:
            has_input = await page.locator('[data-testid="conversation-input"]').count() > 0
            title = await page.title()
        except Exception as e:
            return {"ok": False, "detail": f"page error: {e}", "adapter": self.name}
        return {
            "ok": has_input,
            "detail": "conversation UI detected" if has_input else "attached but chat input not found",
            "title": title,
            "adapter": self.name,
            "cdp_url": self.cdp_url,
            "uses_subscription": True,
            "extra_cost": "none",
        }

    async def probe(self) -> Dict[str, Any]:
        """Dump live DOM landmarks so selectors can be confirmed/refined."""
        page = await self._ensure_page()
        data = await page.evaluate(JS_PROBE)
        data["url"] = page.url
        data["title"] = await page.title()
        return data

    # ---------- conversation ----------
    async def create_session(self) -> Optional[str]:
        page = await self._ensure_page()
        loc = await self._first_existing(page, "new_conversation")
        if loc is not None:
            await loc.click(timeout=5000)
            await page.wait_for_timeout(1200)
            return f"cdp-session-{int(time.time())}"
        return None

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
        page = await self._ensure_page()
        started = time.time()
        timeout = timeout or self.default_timeout
        self._cancel = False

        if attachments:
            raise UnsupportedCapability(
                "CDP adapter cannot upload files reliably; share them through the task "
                "workspace path instead, or use the CLI adapter.")

        inp = await self._first_existing(page, "input")
        if inp is None:
            raise AgentConnectionError("chat input not found in WorkBuddy UI")

        await inp.click(timeout=8000)
        try:
            await inp.fill(message, timeout=8000)
        except Exception:
            # Lexical contenteditable: fill() may fail, fall back to insert_text
            await page.keyboard.insert_text(message)
        await page.wait_for_timeout(300)

        send_btn = await self._first_existing(page, "send")
        if send_btn is not None:
            try:
                await send_btn.click(timeout=5000)
            except Exception:
                await page.keyboard.press("Enter")
        else:
            await page.keyboard.press("Enter")

        log_event(log, "cdp message submitted", chars=len(message), prompt=summarize(message, 160))

        last_text = ""
        stable = 0
        saw_activity = False
        while time.time() - started < timeout:
            if self._cancel:
                return TurnResult(ok=False, agent="workbuddy", error="cancelled",
                                  error_kind="cancelled", duration=time.time() - started)
            try:
                state = await page.evaluate(JS_LAST_MESSAGE, {"selectors": self.selectors["message_item"]})
            except Exception as e:
                log_event(log, "cdp read failed", level=40, error=str(e))
                await asyncio.sleep(self.poll_interval)
                continue

            text = (state.get("text") or "").strip()
            streaming = bool(state.get("streaming"))
            finished = bool(state.get("finished"))
            if streaming or text != last_text:
                saw_activity = True
            if on_delta and text and text != last_text:
                delta = text[len(last_text):] if text.startswith(last_text) else text
                if delta:
                    await on_delta(delta)
            if text == last_text and not streaming:
                stable += 1
            else:
                stable = 0
            last_text = text

            done = (not streaming) and (finished or stable >= self.stable_polls) and saw_activity
            if done and text:
                return TurnResult(
                    ok=True, text=text, agent="workbuddy",
                    session_id=session_id or "cdp-session",
                    duration=time.time() - started,
                    meta={"adapter": "cdp", "finished_marker": finished},
                )
            await asyncio.sleep(self.poll_interval)

        raise AgentTimeout(f"CDP: no completion detected within {timeout}s")

    async def cancel(self, turn_id: Optional[str] = None) -> bool:
        self._cancel = True
        try:
            page = await self._ensure_page()
            stop = await self._first_existing(page, "stop")
            if stop is not None:
                await stop.click(timeout=4000)
                return True
        except Exception:
            pass
        return False

    def capabilities(self) -> Capabilities:
        return Capabilities(
            streaming=True,
            file_upload=False,
            file_download=False,
            session_management=True,
            cancel=True,
            concurrency=False,   # a single GUI window cannot be driven concurrently
            structured_output=False,
            deep_research=True,
            web_search=True,
            local_file_access=False,
            mcp=True,
            notes=("GUI automation over the app's own CDP debug switch. Requires the app to be "
                   "relaunched with WORKBUDDY_REMOTE_DEBUGGING_PORT and an unlocked screen."),
        )


def launch_with_debug_port(app_path: str, port: int) -> Dict[str, Any]:
    """Relaunch a WorkBuddy build with its built-in CDP switch enabled.

    Uses AppleScript to quit gracefully; if the automation permission is missing the
    caller must ask the operator to quit the app manually.
    """
    name = Path(app_path).stem
    result: Dict[str, Any] = {"app": app_path, "port": port}
    try:
        subprocess.run(["osascript", "-e", f'tell application "{name}" to quit'],
                       capture_output=True, timeout=20)
        result["quit"] = "requested"
    except Exception as e:
        result["quit"] = f"failed: {e}"
    time.sleep(4)
    cmd = ["open", "-a", app_path, "--args",
           f"--remote-debugging-port={port}",
           f"--remote-allow-origins=http://127.0.0.1:{port}"]
    try:
        subprocess.run(cmd, capture_output=True, timeout=30)
        result["launch"] = "ok"
    except Exception as e:
        result["launch"] = f"failed: {e}"
    return result
