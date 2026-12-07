"""Probe the WorkBuddy desktop UI over CDP and dump semantic landmarks.

Usage:
  python scripts/probe_workbuddy_cdp.py [port]

Requires the app to be running with its built-in debug switch enabled
(see scripts/launch_workbuddy_debug.sh).
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adapters.workbuddy_cdp_adapter import WorkBuddyCdpAdapter  # noqa: E402


async def main() -> int:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9333
    ad = WorkBuddyCdpAdapter({"port": port})
    out = {"port": port}
    try:
        out["health"] = await ad.health_check()
        out["probe"] = await ad.probe()
        # try to locate the composer and the streaming/finished markers
        page = await ad._ensure_page()
        out["landmarks"] = {}
        for key, sels in ad.selectors.items():
            found = []
            for s in sels:
                try:
                    n = await page.locator(s).count()
                except Exception:
                    n = 0
                if n:
                    found.append({"selector": s, "count": n})
            out["landmarks"][key] = found
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    finally:
        await ad.disconnect()
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
