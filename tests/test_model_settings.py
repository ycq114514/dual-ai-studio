import yaml
from PySide6 import QtWidgets

from core.config import build_agents
from ui.settings_panel import SettingsDialog


def test_model_settings_update_the_cli_and_restore_client_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    cli = tmp_path / "client"
    cli.touch()
    config_path = tmp_path / "agents.yaml"
    agents = {"agents": {
        "chatgpt": {"type": "chatgpt", "codex": {"binary": str(cli), "sandbox": "read-only"}},
        "workbuddy": {"type": "workbuddy", "adapter": "cli",
                      "cli": {"cli_path": str(cli), "node_path": "node"}},
    }}
    dialog = SettingsDialog({}, agents, agents_config_path=config_path)
    dialog.codex_model.setText(" codex-test-model ")
    dialog.codex_effort.setCurrentIndex(dialog.codex_effort.findData("high"))
    dialog.wb_model.setText("workbuddy-test-model")
    dialog.wb_effort.setCurrentIndex(dialog.wb_effort.findData("low"))
    dialog.wb_adapter.setCurrentText("manual")
    assert not dialog.wb_model.isEnabled()
    assert not dialog.wb_effort.isEnabled()
    dialog.wb_adapter.setCurrentText("cli")
    assert dialog.wb_effort.isEnabled()
    dialog.findChild(QtWidgets.QDialogButtonBox).button(
        QtWidgets.QDialogButtonBox.StandardButton.Save).click()
    assert dialog.result() == QtWidgets.QDialog.DialogCode.Accepted

    saved = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    configured = build_agents(saved)
    codex = configured["chatgpt"].adapter
    workbuddy = configured["workbuddy"].adapter
    codex_command = codex._build_cmd("previous-session", str(tmp_path), None, None, [])
    assert codex_command[codex_command.index("-m") + 1] == "codex-test-model"
    assert 'model_reasoning_effort="high"' in codex_command
    workbuddy_command = workbuddy._build_cmd("Task", None, str(tmp_path), None, {"role": "executor"}, None)
    assert workbuddy_command[workbuddy_command.index("--model") + 1] == "workbuddy-test-model"
    assert workbuddy_command[workbuddy_command.index("--effort") + 1] == "low"

    reopened = SettingsDialog({}, saved, agents_config_path=config_path)
    assert reopened.codex_model.text() == "codex-test-model"
    assert reopened.codex_effort.currentData() == "high"
    assert reopened.wb_model.text() == "workbuddy-test-model"
    assert reopened.wb_effort.currentData() == "low"
    for field in (reopened.codex_model, reopened.wb_model):
        field.clear()
    for picker in (reopened.codex_effort, reopened.wb_effort):
        picker.setCurrentIndex(0)
    reopened.apply_to()
    defaults = build_agents(yaml.safe_load(config_path.read_text(encoding="utf-8")))
    for agent in defaults.values():
        assert agent.adapter.model is None
        assert agent.adapter.effort is None
    app.processEvents()
