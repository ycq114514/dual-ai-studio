"""One side of the dual-agent chat (left = ChatGPT, right = WorkBuddy)."""
from __future__ import annotations

import time
from typing import Dict, List, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from ui.i18n import tr
from ui.theme import chat_colors

COLLAPSE_CHARS = 1200


class ChatPanel(QtWidgets.QWidget):
    def __init__(self, agent_key: str, title: str, theme_mode: str = "auto", parent=None):
        super().__init__(parent)
        self.agent_key = agent_key
        self.messages: List[Dict] = []
        self.collapsed: Dict[str, bool] = {}
        self.expand_all = False
        self.theme_mode = theme_mode

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)

        head = QtWidgets.QHBoxLayout()
        self.title = QtWidgets.QLabel(f"<b>{title}</b>")
        self.dot = QtWidgets.QLabel("●")
        self.status = QtWidgets.QLabel("")
        head.addWidget(self.title)
        head.addWidget(self.dot)
        head.addWidget(self.status)
        head.addStretch(1)
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText(tr("search"))
        self.search.setMaximumWidth(180)
        self.search.textChanged.connect(self.render)
        self.btn_copy = QtWidgets.QPushButton(tr("copy"))
        self.btn_copy.clicked.connect(self.copy_all)
        self.btn_toggle = QtWidgets.QPushButton(tr("expand"))
        self.btn_toggle.clicked.connect(self.toggle_expand)
        head.addWidget(self.search)
        head.addWidget(self.btn_copy)
        head.addWidget(self.btn_toggle)
        layout.addLayout(head)

        self.view = QtWidgets.QTextBrowser()
        self.view.setOpenExternalLinks(True)
        self.view.setReadOnly(True)
        layout.addWidget(self.view, 1)

    # ---------- status ----------
    def set_status(self, ok: Optional[bool], text: str = "") -> None:
        c = chat_colors(self.theme_mode)
        color = c[2] if ok is None else ("#16a34a" if ok else "#dc2626")
        self.dot.setStyleSheet(f"color:{color};")
        self.status.setText(text)

    # ---------- messages ----------
    def add_message(self, msg: Dict) -> None:
        self.messages.append(msg)
        self.render()

    def clear(self) -> None:
        self.messages.clear()
        self.collapsed.clear()
        self.render()

    def toggle_expand(self) -> None:
        self.expand_all = not self.expand_all
        self.btn_toggle.setText(tr("collapse") if self.expand_all else tr("expand"))
        self.render()

    def copy_all(self) -> None:
        QtWidgets.QApplication.clipboard().setText(self.view.toPlainText())

    def render(self) -> None:
        q = (self.search.text() or "").strip().lower()
        bg_a, bg_b, text, muted = chat_colors(self.theme_mode)
        bg = bg_a if self.agent_key == "chatgpt" else bg_b
        parts: List[str] = []
        for m in self.messages:
            body = m.get("content", "")
            if q and q not in body.lower() and q not in str(m.get("kind", "")).lower():
                continue
            mid = m.get("id", "")
            collapsed = self.collapsed.get(mid, False)
            if not self.expand_all and len(body) > COLLAPSE_CHARS:
                shown = body[:COLLAPSE_CHARS] + f"\n\n…（已折叠，共 {len(body)} 字符，点击「{tr('expand')}」查看全文）"
            else:
                shown = body
            ts = time.strftime("%H:%M:%S", time.localtime(m.get("created_at", time.time())))
            head = (f"<span style='color:{muted}'><b>{m.get('agent','')}</b> · "
                    f"{m.get('kind','')}"
                    + (f" · {m.get('phase')}" if m.get("phase") else "")
                    + f" · #{m.get('iteration',0)} · {ts}</span>")
            html_body = _markdown_to_html(shown)
            parts.append(
                f"<div style='background:{bg};border-radius:8px;padding:10px;margin:6px 0;'>"
                f"<div>{head}</div><hr/>"
                f"<div style='color:{text}'>{html_body}</div></div>")
        self.view.setHtml("".join(parts) or
                          f"<div style='color:{muted}'>{tr('no_task')}</div>")
        self.view.verticalScrollBar().setValue(self.view.verticalScrollBar().maximum())


def _markdown_to_html(text: str) -> str:
    """Very small markdown subset → HTML (code blocks, headings, bold, lists)."""
    import html
    import re
    out: List[str] = []
    in_code = False
    buf: List[str] = []
    for line in text.split("\n"):
        if line.strip().startswith("```"):
            if in_code:
                out.append("<pre style='background:#00000022;padding:8px;border-radius:6px;'>"
                           + html.escape("\n".join(buf)) + "</pre>")
                buf = []
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            buf.append(line)
            continue
        esc = html.escape(line)
        esc = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", esc)
        esc = re.sub(r"`([^`]+)`", r"<code>\1</code>", esc)
        if esc.startswith("### "):
            out.append(f"<h4>{esc[4:]}</h4>")
        elif esc.startswith("## "):
            out.append(f"<h3>{esc[3:]}</h3>")
        elif esc.startswith("# "):
            out.append(f"<h2>{esc[2:]}</h2>")
        elif esc.strip().startswith(("- ", "* ")):
            out.append(f"<li>{esc.strip()[2:]}</li>")
        elif esc.strip() == "":
            out.append("<br/>")
        else:
            out.append(f"<div>{esc}</div>")
    if in_code and buf:
        out.append("<pre>" + html.escape("\n".join(buf)) + "</pre>")
    return "".join(out)
