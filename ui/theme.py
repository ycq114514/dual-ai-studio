"""Light / dark theme handling for the Qt UI."""
from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

LIGHT = {
    "bg": "#f6f7f9", "panel": "#ffffff", "text": "#1c1e21", "muted": "#6b7280",
    "border": "#d9dde3", "accent": "#2563eb", "ok": "#16a34a", "warn": "#d97706",
    "err": "#dc2626", "chat_a": "#eef4ff", "chat_b": "#f1f8f3",
}

DARK = {
    "bg": "#16181d", "panel": "#1e2128", "text": "#e6e8ec", "muted": "#9aa3b2",
    "border": "#2c313a", "accent": "#5b8cff", "ok": "#34d399", "warn": "#fbbf24",
    "err": "#f87171", "chat_a": "#1c2536", "chat_b": "#1b2a22",
}


def is_dark() -> bool:
    app = QtWidgets.QApplication.instance()
    if app is None:
        return False
    pal = app.palette()
    bg = pal.color(QtGui.QPalette.ColorRole.Window)
    return bg.lightness() < 128


def palette_for(mode: str) -> dict:
    if mode == "dark":
        return DARK
    if mode == "light":
        return LIGHT
    return DARK if is_dark() else LIGHT


def stylesheet(mode: str = "auto") -> str:
    c = palette_for(mode)
    return f"""
    QWidget {{ background: {c['bg']}; color: {c['text']}; font-size: 13px; }}
    QLabel#windowTitle {{ font-size: 23px; font-weight: 700; }}
    QLabel#sectionTitle {{ font-weight: 600; }}
    QLabel#workflowResult {{ font-size: 18px; font-weight: 600; padding: 10px 0; }}
    QFrame#phaseCard {{ background: {c['panel']}; border: 1px solid {c['border']};
                       border-radius: 8px; }}
    QFrame#phaseCard QLabel {{ background: transparent; }}
    QGroupBox {{ border: 1px solid {c['border']}; border-radius: 8px; margin-top: 10px; padding: 10px; }}
    QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {c['muted']}; }}
    QPushButton {{ background: {c['panel']}; border: 1px solid {c['border']}; border-radius: 6px;
                   padding: 6px 12px; }}
    QPushButton:hover {{ border-color: {c['accent']}; }}
    QPushButton:disabled {{ color: {c['muted']}; border-color: {c['border']}; }}
    QPushButton#primary {{ background: {c['accent']}; color: #fff; border: none; }}
    QPushButton#primary:disabled {{ background: {c['border']}; color: {c['muted']}; }}
    QLineEdit, QPlainTextEdit, QTextBrowser, QComboBox, QSpinBox, QDoubleSpinBox, QTableWidget {{
        background: {c['panel']}; border: 1px solid {c['border']}; border-radius: 6px; padding: 4px; }}
    QTabBar::tab {{ padding: 6px 14px; border: 1px solid {c['border']}; border-bottom: none;
                    border-top-left-radius: 6px; border-top-right-radius: 6px; }}
    QTabBar::tab:selected {{ background: {c['panel']}; color: {c['accent']}; }}
    QHeaderView::section {{ background: {c['panel']}; border: none; border-bottom: 1px solid {c['border']};
                            padding: 4px; }}
    QScrollBar:vertical {{ width: 10px; background: transparent; }}
    QScrollBar::handle:vertical {{ background: {c['border']}; border-radius: 5px; min-height: 24px; }}
    """


def apply(app: QtWidgets.QApplication, mode: str = "auto") -> None:
    app.setStyleSheet(stylesheet(mode))


def chat_colors(mode: str = "auto"):
    c = palette_for(mode)
    return c["chat_a"], c["chat_b"], c["text"], c["muted"]
