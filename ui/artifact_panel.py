"""Artifact table + log view."""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List

from PySide6 import QtCore, QtGui, QtWidgets

from ui.i18n import tr


class ArtifactPanel(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        self.table = QtWidgets.QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([
            tr("artifact_name"), tr("artifact_agent"), tr("artifact_iter"),
            tr("artifact_size"), tr("artifact_hash"), tr("artifact_review")])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.doubleClicked.connect(self._open)
        layout.addWidget(self.table)
        btn = QtWidgets.QPushButton(tr("open_folder"))
        btn.clicked.connect(self._open_workspace)
        layout.addWidget(btn)
        self.workspace: str = ""

    def set_workspace(self, path: str) -> None:
        self.workspace = path

    def set_rows(self, artifacts: List[Dict]) -> None:
        self.table.setRowCount(0)
        for a in artifacts:
            r = self.table.rowCount()
            self.table.insertRow(r)
            vals = [a.get("name", ""), a.get("agent", ""), str(a.get("iteration", 0)),
                    f"{a.get('size', 0)/1024:.1f} KB", str(a.get("sha256", ""))[:12],
                    a.get("review_status", "")]
            for c, v in enumerate(vals):
                item = QtWidgets.QTableWidgetItem(v)
                if c == 0:
                    item.setData(QtCore.Qt.ItemDataRole.UserRole, a.get("path", ""))
                self.table.setItem(r, c, item)

    def _open(self) -> None:
        item = self.table.currentItem()
        if not item:
            return
        path = self.table.item(item.row(), 0).data(QtCore.Qt.ItemDataRole.UserRole)
        if path:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))

    def _open_workspace(self) -> None:
        if self.workspace:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(self.workspace))


class LogPanel(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        self.view = QtWidgets.QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(5000)
        layout.addWidget(self.view)
        row = QtWidgets.QHBoxLayout()
        btn = QtWidgets.QPushButton(tr("copy"))
        btn.clicked.connect(lambda: QtWidgets.QApplication.clipboard().setText(self.view.toPlainText()))
        clear = QtWidgets.QPushButton("清空")
        clear.clicked.connect(self.view.clear)
        row.addWidget(btn)
        row.addWidget(clear)
        row.addStretch(1)
        layout.addLayout(row)

    def append(self, line: str) -> None:
        self.view.appendPlainText(line)
