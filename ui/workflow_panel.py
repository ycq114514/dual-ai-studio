"""Workflow state diagram: 规划 → 执行 → 审核 → 修订 → 交付."""
from __future__ import annotations

from typing import Dict, Optional

from PySide6 import QtCore, QtWidgets

from ui.i18n import tr

PHASES = ["PLAN", "EXECUTE", "REVIEW", "REVISE", "DELIVER"]
LABELS = {
    "PLAN": "phase_plan", "EXECUTE": "phase_execute", "REVIEW": "phase_review",
    "REVISE": "phase_revise", "DELIVER": "phase_deliver",
}
COLORS = {"idle": "#9aa3b2", "running": "#2563eb", "done": "#16a34a",
          "failed": "#dc2626", "skipped": "#d97706"}


class WorkflowPanel(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.state: Dict[str, Dict] = {p: {"status": "idle", "duration": None, "error": None}
                                       for p in PHASES}
        layout = QtWidgets.QVBoxLayout(self)
        row = QtWidgets.QHBoxLayout()
        self.chips: Dict[str, QtWidgets.QFrame] = {}
        self.labels: Dict[str, QtWidgets.QLabel] = {}
        self.details: Dict[str, QtWidgets.QLabel] = {}
        for i, p in enumerate(PHASES):
            box = QtWidgets.QFrame()
            box.setMinimumWidth(120)
            v = QtWidgets.QVBoxLayout(box)
            lab = QtWidgets.QLabel(tr(LABELS[p]))
            lab.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            det = QtWidgets.QLabel("")
            det.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            det.setWordWrap(True)
            det.setStyleSheet("font-size:11px;color:#6b7280;")
            v.addWidget(lab)
            v.addWidget(det)
            row.addWidget(box)
            self.chips[p] = box
            self.labels[p] = lab
            self.details[p] = det
            if i < len(PHASES) - 1:
                arrow = QtWidgets.QLabel("→")
                arrow.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                row.addWidget(arrow)
        layout.addLayout(row)
        layout.addStretch(1)
        self.refresh()

    def reset(self) -> None:
        for p in PHASES:
            self.state[p] = {"status": "idle", "duration": None, "error": None}
        self.refresh()

    def set_phase(self, phase: str, status: str, duration: Optional[float] = None,
                  error: Optional[str] = None) -> None:
        if phase not in self.state:
            return
        self.state[phase] = {"status": status, "duration": duration, "error": error}
        self.refresh()

    def refresh(self) -> None:
        for p in PHASES:
            st = self.state[p]
            color = COLORS.get(st["status"], COLORS["idle"])
            self.chips[p].setStyleSheet(
                f"QFrame {{ border:2px solid {color}; border-radius:10px; padding:8px; }}"
                f"QLabel {{ color:{color}; }}")
            bits = []
            if st["duration"] is not None:
                bits.append(f"{st['duration']:.1f}s")
            if st["error"]:
                bits.append(f"⚠ {st['error'][:40]}")
            self.details[p].setText("<br/>".join(bits))
