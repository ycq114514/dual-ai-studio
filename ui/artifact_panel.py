"""Artifact table + log view."""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List

from PySide6 import QtCore, QtGui, QtWidgets

from ui.i18n import tr
from core.errors import DualAIError
from storage.artifact_manager import Workspace
from security.sandbox import TEXT_EXTENSIONS


class ArtifactPanel(QtWidgets.QWidget):
    file_restored = QtCore.Signal(str, str)
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        self.table = QtWidgets.QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([
            tr("artifact_name"), tr("artifact_agent"), tr("artifact_iter"),
            tr("artifact_size"), tr("artifact_hash"), tr("artifact_review")])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.doubleClicked.connect(self._open)
        self.table.itemSelectionChanged.connect(self._preview_current)
        layout.addWidget(self.table, 3)
        self.preview = QtWidgets.QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setPlaceholderText(tr("preview_empty"))
        layout.addWidget(self.preview, 2)
        buttons = QtWidgets.QHBoxLayout()
        self.open_file = QtWidgets.QPushButton(tr("open_file"))
        self.open_file.setEnabled(False)
        self.open_file.clicked.connect(self._open)
        self.open_folder = QtWidgets.QPushButton(tr("open_folder"))
        self.open_folder.setEnabled(False)
        self.open_folder.clicked.connect(self._open_workspace)
        buttons.addWidget(self.open_file)
        buttons.addWidget(self.open_folder)
        self.diff = QtWidgets.QPushButton(tr("view_diff"))
        self.diff.clicked.connect(self._show_diff)
        buttons.addWidget(self.diff)
        self.restore = QtWidgets.QPushButton(tr("restore_file"))
        self.restore.clicked.connect(self._restore)
        buttons.addWidget(self.restore)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.workspace: str = ""
        self.restore_enabled = False
        self._update_file_actions()

    def set_workspace(self, path: str) -> None:
        self.workspace = path
        self.open_folder.setEnabled(bool(path))
        self._update_file_actions()

    def set_rows(self, artifacts: List[Dict]) -> None:
        self.table.setRowCount(0)
        self.preview.clear()
        self.open_file.setEnabled(False)
        for a in artifacts:
            r = self.table.rowCount()
            self.table.insertRow(r)
            path = Path(a.get("path") or "")
            name = path.relative_to(self.workspace).as_posix() if self.workspace and path.is_relative_to(self.workspace) else a.get("name", "")
            vals = [name, a.get("agent", ""), str(a.get("iteration", 0)),
                    f"{a.get('size', 0)/1024:.1f} KB", str(a.get("sha256", ""))[:12],
                    a.get("review_status", "")]
            for c, v in enumerate(vals):
                item = QtWidgets.QTableWidgetItem(v)
                if c == 0:
                    item.setData(QtCore.Qt.ItemDataRole.UserRole, a.get("path", ""))
                self.table.setItem(r, c, item)
        self._update_file_actions()

    def _selected_path(self) -> Path | None:
        items = self.table.selectedItems()
        if not items or not self.workspace:
            return None
        raw = self.table.item(items[0].row(), 0).data(QtCore.Qt.ItemDataRole.UserRole)
        if raw:
            path = Path(raw).resolve()
            if path.is_relative_to(Path(self.workspace).resolve()) and path.is_file():
                return path
        return None

    def _preview_current(self) -> None:
        path = self._selected_path()
        self.open_file.setEnabled(path is not None)
        self._update_file_actions()
        self.preview.clear()
        if path and path.suffix.lower() in TEXT_EXTENSIONS:
            try:
                with path.open(encoding="utf-8", errors="replace") as stream:
                    data = stream.read(50_001)
                self.preview.setPlainText(data[:50_000] + ("\n…" if len(data) > 50_000 else ""))
            except OSError as exc:
                self.preview.setPlainText(str(exc))

    def set_restore_enabled(self, enabled):
        self.restore_enabled = enabled
        self._update_file_actions()

    def _update_file_actions(self):
        path = self._selected_path()
        available = bool(path and path.is_relative_to(Path(self.workspace) / "output")
                         and (Path(self.workspace) / "logs/output-history/original").is_dir())
        self.diff.setEnabled(available)
        self.restore.setEnabled(available and self.restore_enabled)

    def _workspace(self):
        root = Path(self.workspace)
        return Workspace(root.parent, root.name)

    def _show_diff(self):
        path = self._selected_path()
        if path:
            try:
                self.preview.setPlainText(self._workspace().output_diff(path))
            except (OSError, ValueError, DualAIError) as exc:
                self.preview.setPlainText(str(exc))

    def _restore(self):
        path = self._selected_path()
        if not self.restore_enabled or not path:
            return
        answer = QtWidgets.QMessageBox.question(self, tr("restore_file"), tr("restore_confirm"))
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        try:
            backup = self._workspace().restore_output(path)
        except (OSError, ValueError, DualAIError) as exc:
            QtWidgets.QMessageBox.warning(self, tr("restore_file"), str(exc))
            return
        self.file_restored.emit(str(path), str(backup))
        self.preview.setPlainText(f"{tr('restore_saved')} {backup}")

    def _open(self) -> None:
        path = self._selected_path()
        if path is not None:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(path)))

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
