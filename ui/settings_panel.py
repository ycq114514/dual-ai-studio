"""Settings dialog for clients, models, and application defaults."""
from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Optional

import yaml
from PySide6 import QtCore, QtGui, QtWidgets

from ui.i18n import tr
from ui.agent_profiles import AgentProfiles, EFFORTS, model_picker, saved_models


class SettingsDialog(QtWidgets.QDialog):
    def __init__(self, settings: Dict[str, Any], agents_cfg: Dict[str, Any],
                 config_path: Optional[Path] = None, parent=None,
                 prompts_dir: Optional[Path] = None, agents_config_path: Optional[Path] = None):
        super().__init__(parent)
        self.settings = settings
        self.agents_cfg = agents_cfg
        self.config_path = config_path
        self.agents_config_path = agents_config_path
        self.prompts_dir = prompts_dir or (Path(__file__).resolve().parent.parent / "prompts")
        self.setWindowTitle(tr("settings"))
        self.resize(660, 530)

        form = QtWidgets.QFormLayout()
        app_cfg = settings.get("app", {})
        paths = settings.get("paths", {})
        defaults = settings.get("defaults", {})
        budget = settings.get("budget", {})
        retry = settings.get("retry", {})
        agents = agents_cfg.get("agents", {})
        wb = agents.get("workbuddy", {})
        cg = agents.get("chatgpt", {})
        codex = {**cg, **(cg.get("codex") or {})}
        workbuddy_cli = wb.get("cli") or wb

        self.language = QtWidgets.QComboBox()
        self.language.addItems(["zh", "en"])
        self.language.setCurrentText(app_cfg.get("language", "zh"))

        self.theme = QtWidgets.QComboBox()
        for key in ("auto", "light", "dark"):
            self.theme.addItem(tr(f"theme_{key}"), key)
        self.theme.setCurrentIndex(max(0, self.theme.findData(app_cfg.get("theme", "auto"))))

        self.log_level = QtWidgets.QComboBox()
        self.log_level.addItems(["DEBUG", "INFO", "WARNING", "ERROR"])
        self.log_level.setCurrentText(app_cfg.get("log_level", "INFO"))

        self.codex_path = QtWidgets.QLineEdit(codex.get("binary") or "")
        self.codex_path.setPlaceholderText(tr("cli_autodetect"))
        self.wb_cli = QtWidgets.QLineEdit(workbuddy_cli.get("cli_path") or "")
        self.wb_cli.setPlaceholderText(tr("cli_autodetect"))
        self.wb_adapter = QtWidgets.QComboBox()
        self.wb_adapter.addItems(["cli", "cdp", "ax", "manual"] if sys.platform == "darwin" else ["cli", "cdp", "manual"])
        self.wb_adapter.setCurrentText(wb.get("adapter", "cli"))
        self.codex_model = QtWidgets.QLineEdit(codex.get("model") or "")
        self.wb_model = QtWidgets.QLineEdit(workbuddy_cli.get("model") or "")
        for field in (self.codex_model, self.wb_model):
            field.setPlaceholderText(tr("model_placeholder"))
        self.codex_effort = self._effort_picker(
            codex.get("reasoning_effort"), EFFORTS["chatgpt"])
        self.wb_effort = self._effort_picker(
            workbuddy_cli.get("effort"), EFFORTS["workbuddy"])
        self.wb_adapter.currentTextChanged.connect(self._set_workbuddy_model_enabled)
        self._set_workbuddy_model_enabled(self.wb_adapter.currentText())

        self.workspaces = QtWidgets.QLineEdit(paths.get("workspaces_root", "workspaces"))
        self.timeout = QtWidgets.QSpinBox()
        self.timeout.setRange(1, 600)
        self.timeout.setValue(int(workbuddy_cli.get("timeout", 1800) // 60))
        self.retries = QtWidgets.QSpinBox()
        self.retries.setRange(0, 10)
        self.retries.setValue(int(retry.get("attempts", 3)))
        self.concurrency = QtWidgets.QSpinBox()
        self.concurrency.setRange(1, 8)
        self.concurrency.setValue(int(settings.get("concurrency", 1)))
        self.cost_limit = QtWidgets.QDoubleSpinBox()
        self.cost_limit.setRange(0.0, 1000.0)
        self.cost_limit.setDecimals(2)
        self.cost_limit.setValue(float(budget.get("max_cost_usd", 0.0)))
        self.approval = QtWidgets.QCheckBox(tr("human_approval"))
        self.approval.setChecked(bool(defaults.get("require_human_approval", False)))
        self.paid = QtWidgets.QCheckBox(tr("allow_paid"))
        self.paid.setChecked(bool(defaults.get("allow_paid_api", False)))
        self.mode = QtWidgets.QComboBox()
        for m in ("plan_execute_review", "quick", "deep", "collaborative", "reverse", "debate", "parallel"):
            self.mode.addItem(m)
        self.mode.setCurrentText(defaults.get("mode", "plan_execute_review"))

        form.addRow(tr("language"), self.language)
        form.addRow(tr("theme"), self.theme)
        form.addRow(tr("log_level"), self.log_level)
        form.addRow(tr("workdir"), self.workspaces)
        form.addRow(tr("retry"), self.retries)
        form.addRow(tr("concurrency"), self.concurrency)
        form.addRow(tr("cost_limit"), self.cost_limit)
        form.addRow("", self.approval)
        form.addRow("", self.paid)
        form.addRow("默认模式", self.mode)

        prompts_btn = QtWidgets.QPushButton(tr("open_prompts"))
        prompts_btn.clicked.connect(self._open_prompts)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Save |
            QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Save).setText(tr("save"))
        buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Cancel).setText(tr("cancel"))
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)

        general = QtWidgets.QWidget()
        general_layout = QtWidgets.QVBoxLayout(general)
        general_layout.addLayout(form)
        general_layout.addWidget(prompts_btn)
        general_layout.addStretch(1)

        clients = QtWidgets.QWidget()
        client_layout = QtWidgets.QVBoxLayout(clients)
        codex_group = QtWidgets.QGroupBox("Codex")
        codex_form = QtWidgets.QFormLayout(codex_group)
        codex_form.addRow(tr("cli_path"), self._path_picker(self.codex_path))
        codex_form.addRow(tr("model"), model_picker(self.codex_model,
                          lambda: saved_models(self.profiles.profiles if hasattr(self, "profiles") else agents, "chatgpt")))
        codex_form.addRow(tr("reasoning_effort"), self.codex_effort)
        workbuddy_group = QtWidgets.QGroupBox("WorkBuddy")
        workbuddy_form = QtWidgets.QFormLayout(workbuddy_group)
        workbuddy_form.addRow(tr("adapter"), self.wb_adapter)
        workbuddy_form.addRow(tr("cli_path"), self._path_picker(self.wb_cli))
        self.wb_model_picker = model_picker(self.wb_model,
                            lambda: saved_models(self.profiles.profiles if hasattr(self, "profiles") else agents, "workbuddy"))
        self.wb_model_picker.setEnabled(self.wb_adapter.currentText() == "cli")
        workbuddy_form.addRow(tr("model"), self.wb_model_picker)
        workbuddy_form.addRow(tr("reasoning_effort"), self.wb_effort)
        workbuddy_form.addRow(f"{tr('timeout')} (CLI)", self.timeout)
        client_layout.addWidget(codex_group)
        client_layout.addWidget(workbuddy_group)
        client_layout.addStretch(1)

        tabs = QtWidgets.QTabWidget()
        tabs.addTab(clients, tr("settings_clients"))
        self.profiles = AgentProfiles(agents, self._effort_picker, self._path_picker)
        tabs.addTab(self.profiles, tr("agent_profiles"))
        tabs.addTab(general, tr("settings_general"))
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(tabs, 1)
        layout.addWidget(buttons)

    def _open_prompts(self) -> None:
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(self.prompts_dir)))

    def _path_picker(self, field: QtWidgets.QLineEdit) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        button = QtWidgets.QPushButton(tr("browse"))

        def choose() -> None:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, tr("cli_path"), field.text())
            if path:
                field.setText(path)

        button.clicked.connect(choose)
        row.addWidget(field, 1)
        row.addWidget(button)
        return row

    @staticmethod
    def _effort_picker(current: Optional[str], levels: tuple[str, ...]) -> QtWidgets.QComboBox:
        picker = QtWidgets.QComboBox()
        picker.addItem(tr("client_default"), None)
        for level in levels:
            picker.addItem(tr(f"effort_{level}"), level)
        if current and picker.findData(current) < 0:
            picker.addItem(str(current), current)
        picker.setCurrentIndex(picker.findData(current) if current else 0)
        picker.setToolTip(tr("effort_hint"))
        return picker

    def _set_workbuddy_model_enabled(self, adapter: str) -> None:
        is_cli = adapter == "cli"
        if hasattr(self, "wb_model_picker"):
            self.wb_model_picker.setEnabled(is_cli)
        self.wb_model.setEnabled(is_cli)
        self.wb_effort.setEnabled(is_cli)

    def _save(self) -> None:
        try:
            self.apply_to()
        except (OSError, ValueError) as exc:
            QtWidgets.QMessageBox.warning(self, tr("settings"), str(exc))
            return
        self.accept()

    def values(self) -> Dict[str, Any]:
        return {
            "app": {"language": self.language.currentText(),
                    "theme": self.theme.currentData(),
                    "log_level": self.log_level.currentText()},
            "paths": {"workspaces_root": self.workspaces.text().strip() or "workspaces"},
            "defaults": {"mode": self.mode.currentText(),
                         "require_human_approval": self.approval.isChecked(),
                         "allow_paid_api": self.paid.isChecked()},
            "budget": {"max_cost_usd": self.cost_limit.value()},
            "retry": {"attempts": self.retries.value()},
            "concurrency": self.concurrency.value(),
            "workbuddy_adapter": self.wb_adapter.currentText(),
            "codex_binary": self.codex_path.text().strip(),
            "codex_model": self.codex_model.text().strip() or None,
            "codex_effort": self.codex_effort.currentData(),
            "workbuddy_cli": self.wb_cli.text().strip(),
            "workbuddy_model": self.wb_model.text().strip() or None,
            "workbuddy_effort": self.wb_effort.currentData(),
            "workbuddy_timeout_minutes": self.timeout.value(),
        }

    def apply_to(self) -> None:
        v = self.values()
        for key in ("codex_binary", "workbuddy_cli"):
            path = v[key]
            if path:
                candidate = Path(path).expanduser().resolve()
                if not candidate.is_file():
                    raise ValueError(f"{tr('cli_path_missing')}\n{candidate}")
                v[key] = str(candidate)

        settings = deepcopy(self.settings)
        agents_cfg = deepcopy(self.agents_cfg)
        for key in ("app", "paths", "defaults", "budget", "retry"):
            settings.setdefault(key, {}).update(v[key])
        settings["concurrency"] = v["concurrency"]
        agents = agents_cfg["agents"] = deepcopy(self.profiles.profiles)
        wb = agents.setdefault("workbuddy", {})
        wb["adapter"] = v["workbuddy_adapter"]
        workbuddy_cli = wb.get("cli") or wb
        workbuddy_cli.update(cli_path=v["workbuddy_cli"], timeout=v["workbuddy_timeout_minutes"] * 60,
                             model=v["workbuddy_model"], effort=v["workbuddy_effort"])
        codex = agents.setdefault("chatgpt", {}).setdefault("codex", {})
        codex.update(binary=v["codex_binary"], model=v["codex_model"], reasoning_effort=v["codex_effort"])

        for path, data in ((self.config_path, settings), (self.agents_config_path, agents_cfg)):
            if path:
                path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
        self.settings.update(settings)
        self.agents_cfg.update(agents_cfg)
