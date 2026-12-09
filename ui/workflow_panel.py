"""Workflow state diagram: 规划 → 执行 → 审核 → 修订 → 交付."""
from __future__ import annotations

from typing import Dict, Optional

from PySide6 import QtCore, QtWidgets

from ui.i18n import tr

PHASES = ["DISCUSS", "PLAN", "SUBTASK", "MERGE", "EXECUTE", "TEST", "REVIEW", "REVISE", "VERIFY", "DELIVER"]
LABELS = {
    "DISCUSS": "phase_discuss", "SUBTASK": "phase_subtask", "MERGE": "phase_merge", "TEST": "phase_test",
    "PLAN": "phase_plan", "EXECUTE": "phase_execute", "REVIEW": "phase_review",
    "REVISE": "phase_revise", "VERIFY": "verify", "DELIVER": "phase_deliver",
}
COLORS = {"idle": "#9aa3b2", "running": "#2563eb", "done": "#16a34a",
          "failed": "#dc2626", "skipped": "#d97706"}


class WorkflowPanel(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.state: Dict[str, Dict] = {p: {"status": "idle"} for p in PHASES}
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(15, 18, 15, 14)
        layout.setSpacing(16)
        self.result = QtWidgets.QLabel()
        self.result.setObjectName("workflowResult")
        self.result.setWordWrap(True)
        self.result.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        layout.addWidget(self.result)
        grid = QtWidgets.QGridLayout()
        grid.setSpacing(10)
        self.chips: Dict[str, QtWidgets.QFrame] = {}
        self.labels: Dict[str, QtWidgets.QLabel] = {}
        self.details: Dict[str, QtWidgets.QLabel] = {}
        for i, p in enumerate(PHASES):
            box = QtWidgets.QFrame()
            box.setObjectName("phaseCard")
            box.setMinimumHeight(76)
            v = QtWidgets.QVBoxLayout(box)
            lab = QtWidgets.QLabel(tr(LABELS[p]))
            lab.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            det = QtWidgets.QLabel("")
            det.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            det.setWordWrap(True)
            det.setTextFormat(QtCore.Qt.TextFormat.PlainText)
            v.addWidget(lab)
            v.addWidget(det)
            grid.addWidget(box, i // 3, i % 3)
            self.chips[p] = box
            self.labels[p] = lab
            self.details[p] = det
        self.grid = grid
        layout.addLayout(grid)
        activity_label = QtWidgets.QLabel(tr("workflow_activity"))
        activity_label.setObjectName("sectionTitle")
        layout.addWidget(activity_label)
        self.activity = QtWidgets.QPlainTextEdit()
        self.activity.setReadOnly(True)
        self.activity.setMaximumBlockCount(100)
        layout.addWidget(self.activity, 1)
        self.configure(False, False)
        self.set_result(tr("no_task"))
        self.refresh()

    def configure(self, collaborative, tests):
        hidden = ({"EXECUTE"} if collaborative else {"DISCUSS", "SUBTASK", "MERGE"})
        if not tests:
            hidden.add("TEST")
        visible = [phase for phase in PHASES if phase not in hidden]
        for phase, widget in self.chips.items():
            widget.setVisible(phase in visible)
        for index, phase in enumerate(visible):
            self.grid.addWidget(self.chips[phase], index // 3, index % 3)

    def reset(self) -> None:
        for p in PHASES:
            self.state[p] = {"status": "idle"}
        self.refresh()
        self.activity.clear()

    def add_activity(self, text: str) -> None:
        self.activity.appendPlainText(text)

    @staticmethod
    def phase_label(phase: str) -> str:
        return tr(LABELS[phase]) if phase in LABELS else phase

    def set_result(self, status: str, detail: str = "") -> None:
        self.result.setText(f"{status}\n{detail}" if detail else status)

    def set_phase(self, phase: str, status: str, duration: Optional[float] = None,
                  error: Optional[str] = None, agent: Optional[str] = None) -> None:
        if phase not in self.state:
            return
        previous = self.state[phase]
        self.state[phase] = {"status": status, "agent": agent or previous.get("agent"),
                             "duration": previous.get("duration") if duration is None else duration,
                             "error": error}
        self.refresh()

    def refresh(self) -> None:
        for p in PHASES:
            st = self.state[p]
            color = COLORS.get(st["status"], COLORS["idle"])
            self.chips[p].setStyleSheet(f"QFrame#phaseCard {{ border-left: 3px solid {color}; }}")
            self.labels[p].setText(tr(LABELS[p]))
            bits = [tr(f"phase_status_{st['status']}")]
            if st.get("agent"):
                bits.append(tr(st["agent"]))
            if st.get("duration") is not None:
                bits.append(f"{st['duration']:.1f}s")
            self.details[p].setText(" · ".join(bits))
            self.chips[p].setToolTip(st.get("error") or "")
