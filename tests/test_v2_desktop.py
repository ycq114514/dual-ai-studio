from PySide6 import QtCore, QtWidgets

from core.config import AppContext, build_agents
from orchestrator.task_manager import TaskManager
from storage.artifact_manager import ArtifactManager
from storage.database import Database
from ui.main_window import MainWindow
from ui.settings_panel import SettingsDialog


def test_create_and_assign_third_agent_in_desktop(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    config = {"agents": {"chatgpt": {"type": "chatgpt"}, "workbuddy": {"type": "workbuddy"}}}
    settings = SettingsDialog({}, config)
    profiles = settings.profiles

    def enter_profile():
        editor = QtWidgets.QApplication.activeModalWidget()
        editor.findChild(QtWidgets.QLineEdit, "agentId").setText("third")
        editor.findChild(QtWidgets.QLineEdit, "agentModel").setText("example-model")
        editor.findChild(QtWidgets.QDialogButtonBox).button(
            QtWidgets.QDialogButtonBox.StandardButton.Save).click()

    QtCore.QTimer.singleShot(0, enter_profile)
    profiles.edit(add=True)
    settings.apply_to()
    agents = build_agents(config)
    assert agents["third"].adapter.model == "example-model"
    assert agents["third"].adapter is not agents["chatgpt"].adapter
    db = Database(tmp_path / "desktop.db")
    artifacts = ArtifactManager(db, tmp_path / "workspaces")
    manager = TaskManager(db, artifacts, agents)
    window = MainWindow(AppContext({}, config, db, artifacts, agents, manager))
    try:
        for index in range(window.agent_list.count()):
            item = window.agent_list.item(index)
            if item.data(QtCore.Qt.ItemDataRole.UserRole) == "third":
                item.setCheckState(QtCore.Qt.CheckState.Checked)
        from core.types import AgentRole
        window.role_group.setChecked(True)
        picker = window.role_pickers[AgentRole.REVIEWER]
        picker.setCurrentIndex(picker.findData("third"))
        assert window._spec().roles["reviewer"] == "third"
        assert window._spec().agents == ["chatgpt", "workbuddy", "third"]
        for name in window._spec().agents:
            window._chat_for(name)
        assert window.chat_tabs.count() == 3
    finally:
        window.shutdown()
        window.close()
        app.processEvents()
