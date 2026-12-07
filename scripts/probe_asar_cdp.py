"""Probe: locate WorkBuddy's built-in CDP remote-debugging switch and its trigger conditions.

Read-only inspection of the local app bundle. Prints surrounding context for
keywords so we can determine whether an official/debug switch exists.
"""
import re
import sys

ASAR = sys.argv[1] if len(sys.argv) > 1 else "/Applications/WorkBuddy AI.app/Contents/Resources/app.asar"
KEYWORDS = [
    b"remote-debugging-port",
    b"WORKBUDDY_DEVTOOLS_AUTH_TOKEN",
    b"WORKBUDDY_CDP",
    b"CDP remote",
    b"remote-allow-origins",
]

data = open(ASAR, "rb").read()
print("asar size:", len(data))
for kw in KEYWORDS:
    idxs = [m.start() for m in re.finditer(re.escape(kw), data)]
    print("\n=== %s hits=%d" % (kw.decode(), len(idxs)))
    for i in idxs[:2]:
        s = max(0, i - 1500)
        e = min(len(data), i + 900)
        seg = data[s:e].decode("utf-8", "replace")
        seg = re.sub(r"\s+", " ", seg)
        print("--- ctx:", seg)
        print()
