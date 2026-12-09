import time

from PySide6 import QtWidgets

from core.config import AppContext
from core.types import WorkflowMode
from orchestrator.task_manager import TaskManager
from tests.test_simulation import build
from ui.main_window import MainWindow


def test_desktop_queue_starts_and_advances_to_next_task(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    db, artifacts, agents, _ = build(tmp_path)
    for agent in agents.values():
        monkeypatch.setattr(agent.adapter, "name", "desktop_test")
    manager = TaskManager(db, artifacts, agents)
    context = AppContext({}, {}, db, artifacts, agents, manager)
    window = MainWindow(context)
    try:
        window.mode.setCurrentIndex(window.mode.findData(WorkflowMode.QUICK.value))
        window.project.setEditText("Queue project")
        for title in ("First delivery", "Second delivery"):
            window.desc.setPlainText(title)
            window._enqueue()
        assert window.queue_table.rowCount() == 2
        assert not window._running
        window.queue_toggle.click()
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline and (window._running or window._queue_running):
            app.processEvents()
            time.sleep(0.02)
        assert window.queue_table.rowCount() == 0
        assert not window._running
        tasks = manager.history()
        assert [(row["title"], row["state"]) for row in reversed(tasks)] == [
            ("First delivery", "COMPLETED"), ("Second delivery", "COMPLETED")]
        assert "Second delivery" in manager.projects.history("Queue project")
    finally:
        window.shutdown()
        window.close()
        app.processEvents()
