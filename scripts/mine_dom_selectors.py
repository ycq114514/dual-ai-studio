"""Mine semantic DOM selectors from a WorkBuddy app.asar (read-only static analysis).

Goal: find stable, semantic locators for
  - chat composer / input box
  - send button
  - stop / cancel-generation button (completion detection)
  - message list container and individual messages
  - task status indicators

Output: a compact report on stdout.
"""
import re
import sys
from collections import Counter

ASAR = sys.argv[1] if len(sys.argv) > 1 else "/Applications/WorkBuddy.app/Contents/Resources/app.asar"

data = open(ASAR, "rb").read()
text = data.decode("utf-8", "replace")
print("asar chars:", len(text))

KEYWORDS = re.compile(
    r"(chat|composer|input|send|message|msg|task|stop|cancel|generate|stream|"
    r"assistant|user|conversation|prompt|editor|submit|loading|running|status)",
    re.I,
)


def show(title, items, limit=60):
    print("\n===== %s (%d) =====" % (title, len(items)))
    for it in list(items)[:limit]:
        print(" ", it)


# 1) data-testid values
testids = set(re.findall(r'data-testid\s*=\s*["\'`]([^"\'`]{2,60})["\'`]', text))
testids |= set(re.findall(r'["\']data-testid["\']\s*:\s*["\'`]([^"\'`]{2,60})["\'`]', text))
show("data-testid (filtered)", sorted(t for t in testids if KEYWORDS.search(t)))

# 2) aria-label values
aria = set(re.findall(r'aria-label\s*=\s*["\'`]([^"\'`]{2,60})["\'`]', text))
aria |= set(re.findall(r'["\']aria-label["\']\s*:\s*["\'`]([^"\'`]{2,60})["\'`]', text))
show("aria-label (filtered)", sorted(a for a in aria if KEYWORDS.search(a)))

# 3) placeholder strings
ph = set(re.findall(r'placeholder\s*=\s*["\'`]([^"\'`]{2,80})["\'`]', text))
ph |= set(re.findall(r'["\']placeholder["\']\s*:\s*["\'`]([^"\'`]{2,80})["\'`]', text))
show("placeholder", sorted(ph))

# 4) editor frameworks
for name, pat in [
    ("ProseMirror", r"ProseMirror"),
    ("Lexical", r"lexical|contenteditable"),
    ("TipTap", r"tiptap|@tiptap"),
    ("Slate", r"slate-react|slatejs"),
    ("CodeMirror", r"CodeMirror|codemirror"),
    ("Monaco", r"monaco-editor"),
]:
    c = len(re.findall(pat, text, re.I))
    print("framework %-12s hits=%d" % (name, c))

# 5) roles used
roles = Counter(re.findall(r'role\s*=\s*["\']([a-z-]{3,20})["\']', text))
show("role= values", ["%s x%d" % (r, c) for r, c in roles.most_common(30)])

# 6) aria-live / log regions
show("aria-live", sorted(set(re.findall(r'aria-live\s*=\s*["\']([a-z-]{3,12})["\']', text))))

# 7) i18n keys about task status / stop / send
keys = set(re.findall(r'["\']([a-z][a-zA-Z0-9_.]{3,60})["\']\s*:', text))
status_keys = sorted(
    k for k in keys
    if re.search(r"(task|chat|message|composer)\.[a-zA-Z0-9_.]*(status|state|stop|send|running|generating|done|complete|error|idle)", k, re.I)
)
show("i18n status/stop/send keys", status_keys, 80)

# 8) likely send-button class names
cls = Counter(re.findall(r'className\s*:\s*["\']([^"\']{3,60})["\']', text))
show("className candidates", ["%s x%d" % (c, n) for c, n in cls.most_common(40)])
