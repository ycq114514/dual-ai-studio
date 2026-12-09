"""Dialogs for project notes, acceptance requirements and conflicting files."""
from __future__ import annotations

import difflib
from pathlib import Path

from PySide6 import QtWidgets

from core.errors import DualAIError
from orchestrator.acceptance import isolated_python_available, required_paths
from orchestrator.collaboration import choose_versions
from ui.i18n import tr


def _buttons(dialog):
    buttons = QtWidgets.QDialogButtonBox(
        QtWidgets.QDialogButtonBox.StandardButton.Save | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Save).setText(tr("save"))
    buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Cancel).setText(tr("cancel"))
    buttons.rejected.connect(dialog.reject)
    return buttons


def edit_acceptance(parent, previous):
    dialog = QtWidgets.QDialog(parent)
    dialog.setWindowTitle(tr("acceptance_options"))
    dialog.resize(570, 405)
    layout = QtWidgets.QFormLayout(dialog)
    paths = QtWidgets.QPlainTextEdit("\n".join(previous.get("required_files") or []))
    paths.setPlaceholderText("docs/guide.md\nsrc/main.py")
    layout.addRow(tr("required_outputs"), paths)
    syntax = QtWidgets.QCheckBox(tr("check_syntax"))
    syntax.setChecked(bool(previous.get("syntax")))
    layout.addRow("", syntax)
    runner = QtWidgets.QComboBox()
    runner.addItem(tr("no_suite"), "")
    if isolated_python_available():
        runner.addItem("unittest", "unittest")
        runner.addItem("pytest", "pytest")
    runner.setCurrentIndex(max(0, runner.findData(previous.get("python_suite", ""))))
    layout.addRow(tr("python_suite"), runner)
    interpreter = QtWidgets.QLineEdit(previous.get("interpreter", ""))
    interpreter.setPlaceholderText(tr("interpreter_default"))
    interpreter.setEnabled(bool(runner.currentData()))
    runner.currentIndexChanged.connect(lambda _: interpreter.setEnabled(bool(runner.currentData())))
    layout.addRow(tr("python_interpreter"), interpreter)
    hint = QtWidgets.QLabel(tr("suite_hint" if isolated_python_available() else "suite_platform_limit"))
    hint.setWordWrap(True)
    layout.addRow(hint)
    buttons = _buttons(dialog)
    layout.addRow(buttons)
    config = {}

    def save():
        try:
            required = required_paths([p for p in paths.toPlainText().splitlines() if p.strip()])
            executable = interpreter.text().strip()
            if executable and runner.currentData() and not Path(executable).expanduser().is_file():
                raise ValueError(tr("cli_path_missing"))
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(dialog, tr("acceptance_options"), str(exc))
            return
        if required:
            config["required_files"] = required
        if syntax.isChecked():
            config["syntax"] = True
        if runner.currentData():
            config["python_suite"] = runner.currentData()
            if executable:
                config["interpreter"] = executable
        dialog.accept()

    buttons.accepted.connect(save)
    return config if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted else previous


def edit_project_notes(parent, memory, name):
    dialog = QtWidgets.QDialog(parent)
    dialog.setWindowTitle(tr("project_memory"))
    dialog.resize(660, 480)
    layout = QtWidgets.QVBoxLayout(dialog)
    display_name = QtWidgets.QLabel(name)
    layout.addWidget(display_name)
    notes = QtWidgets.QPlainTextEdit(memory.notes(name))
    notes.setPlaceholderText(tr("project_memory_hint"))
    layout.addWidget(notes, 2)
    layout.addWidget(QtWidgets.QLabel(tr("project_recent")))
    history = QtWidgets.QPlainTextEdit(memory.history(name))
    history.setReadOnly(True)
    layout.addWidget(history, 1)
    buttons = _buttons(dialog)
    layout.addWidget(buttons)

    def save():
        try:
            memory.save(name, notes.toPlainText())
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(dialog, tr("project_memory"), str(exc))
            return
        dialog.accept()

    buttons.accepted.connect(save)
    return dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted


def resolve_file_conflicts(parent, ws, iteration, conflicts, display_name):
    dialog = QtWidgets.QDialog(parent)
    dialog.setWindowTitle(tr("merge_conflicts"))
    dialog.resize(780, 590)
    layout = QtWidgets.QVBoxLayout(dialog)
    paths = QtWidgets.QComboBox()
    paths.addItems(sorted(conflicts))
    layout.addWidget(paths)
    versions = QtWidgets.QComboBox()
    layout.addWidget(versions)
    preview = QtWidgets.QPlainTextEdit()
    preview.setReadOnly(True)
    layout.addWidget(preview)
    buttons = _buttons(dialog)
    layout.addWidget(buttons)
    choices = {}

    def refresh_diff():
        relative = paths.currentText()
        selected = versions.currentData()
        if not selected:
            preview.clear()
            return
        versions_for_path = conflicts[relative]
        chosen = next(candidate for candidate in versions_for_path if candidate["agent"] == selected)
        other = next(candidate for candidate in versions_for_path if candidate["agent"] != selected)
        texts = []
        try:
            for candidate in (other, chosen):
                path = ws.root / candidate["path"]
                if not ws.contains(path) or not path.is_file():
                    raise ValueError(tr("merge_missing"))
                with path.open("rb") as source:
                    raw = source.read(96_001)
                if b"\0" in raw or len(raw) > 96_000:
                    raise ValueError(tr("merge_binary"))
                texts.append(raw.decode("utf-8").splitlines())
            diff = "\n".join(difflib.unified_diff(*texts, fromfile=display_name(other["agent"]),
                                                   tofile=display_name(selected), lineterm=""))
            preview.setPlainText(diff or tr("merge_identical"))
        except (OSError, ValueError) as exc:
            preview.setPlainText(str(exc))

    def reload_versions():
        versions.blockSignals(True)
        versions.clear()
        versions.addItem(tr("choose_version"), None)
        for candidate in conflicts[paths.currentText()]:
            name = candidate["agent"]
            versions.addItem(f"{display_name(name)} · {candidate['sha256'][:10]}", name)
        versions.setCurrentIndex(max(0, versions.findData(choices.get(paths.currentText()))))
        versions.blockSignals(False)
        refresh_diff()

    def select():
        relative = paths.currentText()
        if versions.currentData() is None:
            choices.pop(relative, None)
        else:
            choices[relative] = versions.currentData()
        refresh_diff()

    def save():
        try:
            choose_versions(ws, iteration, choices)
        except (OSError, ValueError, DualAIError) as exc:
            QtWidgets.QMessageBox.warning(dialog, tr("merge_conflicts"), str(exc))
            return
        dialog.accept()

    paths.currentIndexChanged.connect(reload_versions)
    versions.currentIndexChanged.connect(select)
    buttons.accepted.connect(save)
    reload_versions()
    return dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted
