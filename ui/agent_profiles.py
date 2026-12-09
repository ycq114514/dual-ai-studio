"""Manage named instances of the installed client adapters."""
from __future__ import annotations

import re
from copy import deepcopy

from PySide6 import QtCore, QtWidgets

from ui.i18n import tr

CLIENTS = {"chatgpt": "Codex", "workbuddy": "WorkBuddy"}
EFFORTS = {
    "chatgpt": ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"),
    "workbuddy": ("minimal", "low", "medium", "high", "xhigh", "max"),
}


def agent_label(name, config):
    return config.get(name, {}).get("label") or CLIENTS.get(name, name)


def model_picker(field, available):
    """Suggest saved models for this client while keeping custom model IDs editable."""
    container = QtWidgets.QWidget()
    layout = QtWidgets.QHBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(field, 1)
    menu = QtWidgets.QMenu(container)
    button = QtWidgets.QToolButton()
    button.setText("▾")
    button.setToolTip(tr("saved_models"))
    button.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
    button.setMenu(menu)
    layout.addWidget(button)

    def refresh():
        menu.clear()
        values = dict.fromkeys([*available(), field.text().strip()])
        menu.addAction(tr("effort_default"), field.clear)
        for value in filter(None, values):
            menu.addAction(value, lambda name=value: field.setText(name))

    menu.aboutToShow.connect(refresh)
    refresh()
    return container


def saved_models(profiles, client):
    key = "codex" if client == "chatgpt" else "cli"
    return sorted({model for name, cfg in profiles.items()
                   if cfg.get("type", name) == client
                   and (model := (cfg.get(key) or cfg).get("model"))})


class AgentProfiles(QtWidgets.QWidget):
    def __init__(self, agents, effort_picker, path_picker, parent=None):
        super().__init__(parent)
        self.profiles = deepcopy(agents)
        self.effort_picker = effort_picker
        self.path_picker = path_picker
        layout = QtWidgets.QVBoxLayout(self)
        self.list = QtWidgets.QListWidget()
        self.list.itemDoubleClicked.connect(lambda _: self.edit())
        layout.addWidget(self.list)
        row = QtWidgets.QHBoxLayout()
        for key, callback in (("add_agent", lambda: self.edit(add=True)),
                              ("edit_agent", self.edit), ("remove_agent", self.remove),
                              ("toggle_agent", self.toggle)):
            btn = QtWidgets.QPushButton(tr(key))
            btn.clicked.connect(lambda _checked=False, fn=callback: fn())
            row.addWidget(btn)
        layout.addLayout(row)
        layout.addWidget(QtWidgets.QLabel(tr("profile_hint")))
        self.refresh()

    def refresh(self, selected=None):
        self.list.clear()
        for name, cfg in self.profiles.items():
            if cfg.get("type", name) not in CLIENTS:
                continue
            item = QtWidgets.QListWidgetItem(
                f"{agent_label(name, self.profiles)}  ·  {name}" +
                ("" if cfg.get("enabled", True) else f"  ·  {tr('agent_disabled')}"))
            item.setData(QtCore.Qt.ItemDataRole.UserRole, name)
            self.list.addItem(item)
            if name == selected:
                self.list.setCurrentItem(item)
        if self.list.currentRow() < 0 and self.list.count():
            self.list.setCurrentRow(0)

    def selected(self):
        item = self.list.currentItem()
        return item.data(QtCore.Qt.ItemDataRole.UserRole) if item else None

    def toggle(self):
        name = self.selected()
        if name:
            cfg = self.profiles[name]
            cfg["enabled"] = not cfg.get("enabled", True)
            self.refresh(name)

    def remove(self):
        name = self.selected()
        if name in CLIENTS:
            self.profiles[name]["enabled"] = False
            self.refresh(name)
        elif name:
            del self.profiles[name]
            self.refresh()

    def edit(self, add=False):
        name = None if add else self.selected()
        if not add and not name:
            return
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(tr("add_agent" if add else "edit_agent"))
        form = QtWidgets.QFormLayout(dialog)
        cfg = deepcopy(self.profiles.get(name, {}))
        key = QtWidgets.QLineEdit(name or "")
        key.setReadOnly(bool(name))
        key.setObjectName("agentId")
        label = QtWidgets.QLineEdit(cfg.get("label", ""))
        client = QtWidgets.QComboBox()
        for type_name, title in CLIENTS.items():
            client.addItem(title, type_name)
        client.setCurrentIndex(max(0, client.findData(cfg.get("type", name))))
        client.setEnabled(add)
        model = QtWidgets.QLineEdit()
        model.setObjectName("agentModel")
        executable = QtWidgets.QLineEdit()
        effort_box = QtWidgets.QWidget()
        effort_layout = QtWidgets.QHBoxLayout(effort_box)
        effort_layout.setContentsMargins(0, 0, 0, 0)
        form.addRow(tr("agent_id"), key)
        form.addRow(tr("agent_label"), label)
        form.addRow(tr("adapter"), client)
        if name not in CLIENTS:
            form.addRow(tr("cli_path"), self.path_picker(executable))
            form.addRow(tr("model"), model_picker(
                model, lambda: saved_models(self.profiles, client.currentData())))
            form.addRow(tr("reasoning_effort"), effort_box)

        def options():
            if name:
                return cfg
            base = deepcopy(self.profiles.get(client.currentData(), {}))
            for field in ("name", "label", "enabled"):
                base.pop(field, None)
            return base

        def profile_values():
            values = options()
            type_name = client.currentData()
            if type_name == "chatgpt":
                return {**values, **(values.get("codex") or {})}, "binary", "reasoning_effort"
            return values.get("cli") or values, "cli_path", "effort"

        def refresh_fields():
            values, binary_key, effort_key = profile_values()
            model.setText(values.get("model") or "")
            executable.setText(values.get(binary_key) or "")
            while effort_layout.count():
                effort_layout.takeAt(0).widget().deleteLater()
            effort_layout.addWidget(self.effort_picker(values.get(effort_key), EFFORTS[client.currentData()]))

        client.currentIndexChanged.connect(refresh_fields)
        refresh_fields()
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Save |
            QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        form.addRow(buttons)

        def save():
            agent_id = key.text().strip()
            if (not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,39}", agent_id)
                    or (add and (agent_id in self.profiles or agent_id in {*CLIENTS, "mock", "system", "user"}))):
                QtWidgets.QMessageBox.warning(dialog, tr("settings"), tr("agent_id_invalid"))
                return
            values = options()
            type_name = client.currentData()
            values.update(type=type_name, name=agent_id, label=label.text().strip())
            if name not in CLIENTS:
                if type_name == "chatgpt":
                    target = values.setdefault("codex", {})
                    binary_key, effort_key = "binary", "reasoning_effort"
                else:
                    target = values.setdefault("cli", {})
                    values["adapter"] = "cli"
                    binary_key, effort_key = "cli_path", "effort"
                target.update({binary_key: executable.text().strip(), "model": model.text().strip() or None,
                               effort_key: effort_layout.itemAt(0).widget().currentData()})
            self.profiles[agent_id] = values
            dialog.accept()

        buttons.accepted.connect(save)
        buttons.rejected.connect(dialog.reject)
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self.refresh(key.text().strip())
