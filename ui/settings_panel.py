"""Settings dialog: client paths, adapter, workspace, timeouts, retries, theme, cost cap."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Optional

import yaml
from PySide6 import QtCore, QtGui, QtWidgets

from ui.i18n import tr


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
        self.resize(620, 520)

        form = QtWidgets.QFormLayout()
        app_cfg = settings.get("app", {})
        paths = settings.get("paths", {})
        defaults = settings.get("defaults", {})
        budget = settings.get("budget", {})
        retry = settings.get("retry", {})
        agents = agents_cfg.get("agents", {})
        wb = agents.get("workbuddy", {})
        cg = agents.get("chatgpt", {})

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

        self.codex_path = QtWidgets.QLineEdit(cg.get("codex", {}).get("binary", ""))
        self.codex_path.setPlaceholderText("留空自动探测 ChatGPT.app 内置 codex")
        self.wb_cli = QtWidgets.QLineEdit(wb.get("cli", {}).get("cli_path", ""))
        self.wb_cli.setPlaceholderText("留空自动探测 WorkBuddy.app 内置 CLI")
        self.wb_adapter = QtWidgets.QComboBox()
        self.wb_adapter.addItems(["cli", "cdp", "ax", "manual"])
        self.wb_adapter.setCurrentText(wb.get("adapter", "cli"))

        self.workspaces = QtWidgets.QLineEdit(paths.get("workspaces_root", "workspaces"))
        self.timeout = QtWidgets.QSpinBox()
        self.timeout.setRange(1, 600)
        self.timeout.setValue(int(wb.get("cli", {}).get("timeout", 1800) // 60))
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
        for m in ("plan_execute_review", "reverse", "debate", "parallel"):
            self.mode.addItem(m)
        self.mode.setCurrentText(defaults.get("mode", "plan_execute_review"))

        form.addRow(tr("language"), self.language)
        form.addRow(tr("theme"), self.theme)
        form.addRow(tr("log_level"), self.log_level)
        form.addRow("Codex CLI", self._path_picker(self.codex_path))
        form.addRow("WorkBuddy CLI", self._path_picker(self.wb_cli))
        form.addRow(f"WorkBuddy {tr('adapter')}", self.wb_adapter)
        form.addRow(tr("workdir"), self.workspaces)
        form.addRow(f"{tr('timeout')} (CLI)", self.timeout)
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

        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(prompts_btn)
        layout.addStretch(1)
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
            "workbuddy_cli": self.wb_cli.text().strip(),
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
        agents = agents_cfg.setdefault("agents", {})
        wb = agents.setdefault("workbuddy", {})
        wb["adapter"] = v["workbuddy_adapter"]
        wb.setdefault("cli", {})["cli_path"] = v["workbuddy_cli"]
        wb["cli"]["timeout"] = v["workbuddy_timeout_minutes"] * 60
        agents.setdefault("chatgpt", {}).setdefault("codex", {})["binary"] = v["codex_binary"]

        for path, data in ((self.config_path, settings), (self.agents_config_path, agents_cfg)):
            if path:
                path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
        self.settings.update(settings)
        self.agents_cfg.update(agents_cfg)
