"""Minimal real test: send one message to a client, read the answer, detect completion.

Usage:
  python scripts/probe_agents.py workbuddy   # WorkBuddy official CLI
  python scripts/probe_agents.py chatgpt     # ChatGPT / Codex CLI
  python scripts/probe_agents.py both
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adapters.codex_cli_adapter import CodexCliAdapter  # noqa: E402
from adapters.workbuddy_cli_adapter import WorkBuddyCliAdapter  # noqa: E402

PROMPT = "只回复两个字符：OK。不要使用任何工具，不要解释。"


async def probe(name: str) -> dict:
    if name == "workbuddy":
        ad = WorkBuddyCliAdapter({"max_turns": 2})
    else:
        ad = CodexCliAdapter({"reasoning_effort": "low"})
    out = {"agent": name, "adapter": ad.name}
    out["health"] = await ad.health_check()
    await ad.connect()
    deltas = []
    res = await ad.send(PROMPT, on_delta=lambda c: _collect(deltas, c),
                        options={"role": "planner"}, timeout=600)
    out.update({
        "ok": res.ok,
        "text": res.text[:400],
        "session_id": res.session_id,
        "duration": round(res.duration, 1),
        "usage": res.usage,
        "event_types": sorted({e.get("type", "?") for e in res.events}),
        "event_count": len(res.events),
        "delta_chunks": len(deltas),
        "error": res.error,
        "raw_sample": res.events[:6],
    })
    await ad.disconnect()
    return out


async def _collect(buf, chunk):
    buf.append(chunk)


async def main() -> int:
    which = sys.argv[1] if len(sys.argv) > 1 else "both"
    targets = ["workbuddy", "chatgpt"] if which == "both" else [which]
    results = []
    for t in targets:
        try:
            results.append(await probe(t))
        except Exception as e:
            results.append({"agent": t, "error": f"{type(e).__name__}: {e}"})
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
