"""Main window: status, task input, dual chat, workflow diagram, artifacts, logs, history."""
from __future__ import annotations

import asyncio
import queue
import sys
import time
from concurrent.futures import CancelledError
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from core.config import AppContext, build_agents, build_app, make_spec
from core.events import BUS
from core.types import TaskSpec, WorkflowMode
from ui import theme as theme_mod
from ui.artifact_panel import ArtifactPanel, LogPanel
from ui.chat_panel import ChatPanel
from ui.i18n import set_language, tr
from ui.settings_panel import SettingsDialog
from ui.workflow_panel import WorkflowPanel


class LoopThread(QtCore.QThread):
    """Runs the asyncio event loop off the GUI thread."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.loop = asyncio.new_event_loop()

    def run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()
        pending = asyncio.all_tasks(self.loop)
        for task in pending:
            task.cancel()
        self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        self.loop.close()

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)


class Bridge(QtCore.QObject):
    event = QtCore.Signal(dict)
    health_finished = QtCore.Signal(str, int, dict)
    task_finished = QtCore.Signal(str, object)
    approval_requested = QtCore.Signal(object, object)
    manual_requested = QtCore.Signal(object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._q: "queue.Queue[dict]" = queue.Queue()

    async def consume(self) -> None:
        q = BUS.subscribe()
        try:
            while True:
                self._q.put(await q.get())
        finally:
            BUS.unsubscribe(q)

    def drain(self) -> None:
        while True:
            try:
                evt = self._q.get_nowait()
            except queue.Empty:
                return
            self.event.emit(evt)


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.ctx = ctx
        self.manager = ctx.manager
        self.task_id: Optional[str] = None
        self.started_at: Optional[float] = None
        self.task_state: str = "CREATED"
        self.attachments: List[str] = []
        self._running = False
        self._closing = False
        self._health_generation = 0

        self.setWindowTitle(tr("app_title"))
        self.resize(1250, 820)

        self.loop_thread = LoopThread(self)
        self.loop_thread.start()
        self.bridge = Bridge(self)
        self.bridge.event.connect(self._on_event)
        self.bridge.health_finished.connect(self._show_health)
        self.bridge.task_finished.connect(self._task_done)
        self.bridge.approval_requested.connect(self._on_approval)
        self.bridge.manual_requested.connect(self._on_manual)
        asyncio.run_coroutine_threadsafe(self.bridge.consume(), self.loop_thread.loop)

        self._wire_approval_and_manual()
        self._build_ui()
        self._apply_theme()

        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(1000)
        self.poll = QtCore.QTimer(self)
        self.poll.timeout.connect(self.bridge.drain)
        self.poll.start(120)

        QtCore.QTimer.singleShot(250, self.refresh_health)

    # ------------------------------------------------------------------ ui
    def _build_ui(self) -> None:
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        root = QtWidgets.QVBoxLayout(central)
        root.setContentsMargins(20, 16, 20, 14)
        root.setSpacing(12)

        # top bar
        top = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("Dual AI Studio")
        title.setObjectName("windowTitle")
        top.addWidget(title)
        top.addStretch(1)
        self.agent_chips: Dict[str, QtWidgets.QLabel] = {}
        for key in ("chatgpt", "workbuddy"):
            lab = QtWidgets.QLabel(f"● {tr(key)}: {tr('checking')}")
            lab.setStyleSheet("padding:4px 10px;border-radius:10px;")
            self.agent_chips[key] = lab
            top.addWidget(lab)
        top.addStretch(1)
        self.btn_refresh = QtWidgets.QPushButton(tr("test_connection"))
        self.btn_refresh.clicked.connect(lambda: self.refresh_health(deep=True))
        self.btn_settings = QtWidgets.QPushButton(tr("settings"))
        self.btn_settings.clicked.connect(self.open_settings)
        top.addWidget(self.btn_refresh)
        top.addWidget(self.btn_settings)
        root.addLayout(top)

        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        splitter.addWidget(self._build_task_panel())
        splitter.addWidget(self._build_tabs())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([360, 890])
        root.addWidget(splitter, 1)

        root.addLayout(self._build_controls())
        root.addLayout(self._build_status_bar())

    def _build_task_panel(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(0, 4, 12, 4)
        v.setSpacing(12)

        v.addWidget(QtWidgets.QLabel(f"<b>{tr('task_desc')}</b>"))
        self.desc = QtWidgets.QPlainTextEdit()
        self.desc.setPlaceholderText(tr("task_desc_ph"))
        self.desc.setMinimumHeight(160)
        v.addWidget(self.desc)

        form = QtWidgets.QFormLayout()
        self.mode = QtWidgets.QComboBox()
        for m, label in (("plan_execute_review", tr("mode_plan")),
                         ("reverse", tr("mode_reverse")),
                         ("debate", tr("mode_debate")),
                         ("parallel", tr("mode_parallel"))):
            self.mode.addItem(label, m)
        form.addRow(tr("mode"), self.mode)

        agents_row = QtWidgets.QHBoxLayout()
        self.cb_chatgpt = QtWidgets.QCheckBox(tr("chatgpt"))
        self.cb_chatgpt.setChecked(True)
        self.cb_workbuddy = QtWidgets.QCheckBox(tr("workbuddy"))
        self.cb_workbuddy.setChecked(True)
        agents_row.addWidget(self.cb_chatgpt)
        agents_row.addWidget(self.cb_workbuddy)
        form.addRow(tr("agents"), agents_row)

        self.max_iter = QtWidgets.QSpinBox()
        self.max_iter.setRange(1, 20)
        self.max_iter.setValue(3)
        form.addRow(tr("max_iter"), self.max_iter)

        self.threshold = QtWidgets.QSpinBox()
        self.threshold.setRange(0, 100)
        self.threshold.setValue(80)
        form.addRow(tr("threshold"), self.threshold)

        self.timeout = QtWidgets.QSpinBox()
        self.timeout.setRange(1, 600)
        self.timeout.setValue(60)
        self._use_task_defaults()
        form.addRow(tr("timeout"), self.timeout)

        self.attach_list = QtWidgets.QListWidget()
        self.attach_list.setMaximumHeight(90)
        btn_add = QtWidgets.QPushButton(tr("add_file"))
        btn_add.clicked.connect(self.add_attachment)
        form.addRow(tr("attachments"), self.attach_list)
        form.addRow("", btn_add)

        self.cb_approval = QtWidgets.QCheckBox(tr("human_approval"))
        self.cb_paid = QtWidgets.QCheckBox(tr("allow_paid"))
        defaults = self.ctx.settings.get("defaults", {})
        self.cb_approval.setChecked(bool(defaults.get("require_human_approval")))
        self.cb_paid.setChecked(bool(defaults.get("allow_paid_api")))
        self.cb_paid.toggled.connect(
            lambda on: self.lbl_warn.setText(tr("warn_paid") if on else ""))
        self.lbl_warn = QtWidgets.QLabel("")
        self.lbl_warn.setStyleSheet("color:#d97706;")
        form.addRow("", self.cb_approval)
        form.addRow("", self.cb_paid)
        form.addRow("", self.lbl_warn)
        v.addLayout(form)

        self.btn_start = QtWidgets.QPushButton(tr("start"))
        self.btn_start.setObjectName("primary")
        self.btn_start.clicked.connect(self.start_task)
        v.addWidget(self.btn_start)
        v.addStretch(1)
        return w

    def _build_tabs(self) -> QtWidgets.QWidget:
        self.tabs = QtWidgets.QTabWidget()

        chat = QtWidgets.QWidget()
        cv = QtWidgets.QVBoxLayout(chat)
        split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        self.chat_left = ChatPanel("chatgpt", tr("chatgpt"), self._theme_mode())
        self.chat_right = ChatPanel("workbuddy", tr("workbuddy"), self._theme_mode())
        split.addWidget(self.chat_left)
        split.addWidget(self.chat_right)
        cv.addWidget(split, 1)
        manual_row = QtWidgets.QHBoxLayout()
        self.manual_input = QtWidgets.QLineEdit()
        self.manual_input.setPlaceholderText(tr("manual_ph"))
        self.btn_manual = QtWidgets.QPushButton(tr("send_manual"))
        self.btn_manual.clicked.connect(self.send_manual)
        manual_row.addWidget(self.manual_input)
        manual_row.addWidget(self.btn_manual)
        cv.addLayout(manual_row)
        self.workflow = WorkflowPanel()
        self.tabs.addTab(self.workflow, tr("tab_workflow"))
        self.tabs.addTab(chat, tr("tab_chat"))

        self.artifacts = ArtifactPanel()
        self.tabs.addTab(self.artifacts, tr("tab_artifacts"))

        self.logs = LogPanel()
        self.tabs.addTab(self.logs, tr("tab_logs"))

        hist = QtWidgets.QWidget()
        hv = QtWidgets.QVBoxLayout(hist)
        self.history_table = QtWidgets.QTableWidget(0, 5)
        self.history_table.setHorizontalHeaderLabels(["ID", tr("state"), tr("iteration"),
                                                      tr("score"), tr("task_desc")])
        self.history_table.horizontalHeader().setStretchLastSection(True)
        self.history_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.doubleClicked.connect(self._load_history_task)
        hv.addWidget(self.history_table)
        btn = QtWidgets.QPushButton(tr("refresh"))
        btn.clicked.connect(self.reload_history)
        hv.addWidget(btn)
        self.tabs.addTab(hist, tr("tab_history"))
        self.reload_history()
        return self.tabs

    def _build_controls(self) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        self.btn_pause = QtWidgets.QPushButton(tr("pause"))
        self.btn_pause.clicked.connect(lambda: self._control("pause"))
        self.btn_resume = QtWidgets.QPushButton(tr("resume"))
        self.btn_resume.clicked.connect(lambda: self._control("resume"))
        self.btn_stop = QtWidgets.QPushButton(tr("stop"))
        self.btn_stop.clicked.connect(lambda: self._control("stop"))
        self.btn_rerun = QtWidgets.QPushButton(tr("rerun"))
        self.btn_rerun.clicked.connect(lambda: self._control("rerun"))
        self.btn_skip = QtWidgets.QPushButton(tr("skip"))
        self.btn_skip.clicked.connect(lambda: self._control("skip"))
        self.btn_cancel_remote = QtWidgets.QPushButton("中断远程生成")
        self.btn_cancel_remote.setToolTip("中断当前 AI 正在生成的回答；本地调度继续，随后按恢复策略处理")
        self.btn_cancel_remote.clicked.connect(self.cancel_remote)
        self.btn_force = QtWidgets.QPushButton(tr("force_end"))
        self.btn_force.clicked.connect(self.force_end)
        self.btn_save = QtWidgets.QPushButton(tr("save_state"))
        self.btn_save.clicked.connect(self.save_state)
        self.btn_export = QtWidgets.QPushButton(tr("export"))
        self.btn_export.clicked.connect(self.export_report)
        for b in (self.btn_pause, self.btn_resume, self.btn_stop, self.btn_rerun, self.btn_skip,
                  self.btn_cancel_remote, self.btn_force, self.btn_save, self.btn_export):
            row.addWidget(b)
        row.addStretch(1)
        self._set_controls_enabled(False)
        return row

    def _build_status_bar(self) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        self.lbl_task = QtWidgets.QLabel(tr("no_task"))
        self.lbl_state = QtWidgets.QLabel("")
        self.lbl_phase = QtWidgets.QLabel("")
        self.lbl_iter = QtWidgets.QLabel("")
        self.lbl_elapsed = QtWidgets.QLabel("")
        self.lbl_score = QtWidgets.QLabel("")
        for lab in (self.lbl_task, self.lbl_state, self.lbl_phase, self.lbl_iter,
                    self.lbl_elapsed, self.lbl_score):
            lab.setStyleSheet("padding:2px 8px;")
            row.addWidget(lab)
        row.addStretch(1)
        return row

    def _theme_mode(self) -> str:
        return (self.ctx.settings.get("app") or {}).get("theme", "auto")

    def _apply_theme(self) -> None:
        theme_mod.apply(QtWidgets.QApplication.instance(), self._theme_mode())
        self.chat_left.theme_mode = self._theme_mode()
        self.chat_right.theme_mode = self._theme_mode()
        self.chat_left.render()
        self.chat_right.render()

    def _set_controls_enabled(self, on: bool) -> None:
        for b in (self.btn_pause, self.btn_resume, self.btn_stop, self.btn_rerun, self.btn_skip,
                  self.btn_cancel_remote, self.btn_force):
            b.setEnabled(on)
        self.btn_export.setEnabled(bool(self.task_id))
        self.btn_save.setEnabled(bool(self.task_id))
        self.btn_start.setEnabled(not on)
        self.btn_settings.setEnabled(not on)
        self.btn_refresh.setEnabled(not on)
        self.btn_manual.setEnabled(on)
        self.manual_input.setEnabled(on)

    # ------------------------------------------------------------------ health
    def refresh_health(self, deep: bool = False) -> None:
        if self._closing:
            return
        self._health_generation += 1
        generation = self._health_generation

        async def check(name, agent):
            try:
                info = await agent.health_check(deep=deep)
            except Exception as exc:
                info = {"ok": False, "detail": str(exc)}
            self.bridge.health_finished.emit(name, generation, info)

        for name, lab in self.agent_chips.items():
            agent = self.ctx.agents.get(name)
            if agent is None:
                self._show_health(name, generation, {"ok": False, "detail": tr("client_not_configured")})
                continue
            lab.setText(f"{tr(name)} · {tr('checking')}")
            asyncio.run_coroutine_threadsafe(check(name, agent), self.loop_thread.loop)

    def _show_health(self, name: str, generation: int, info: Dict[str, Any]) -> None:
        if generation != self._health_generation or self._closing:
            return
        state, color = "disconnected", "#dc2626"
        if info.get("ok"):
            if info.get("auth_verified") is False:
                state, color = "connection_unverified", "#b45309"
            else:
                state, color = "connected", "#16803b"
        lab = self.agent_chips[name]
        lab.setText(f"{tr(name)} · {tr(state)}")
        detail = str(info.get("detail", ""))
        lab.setToolTip(detail)
        lab.setStyleSheet(f"color:{color};padding:4px 8px;")
        if detail:
            self.logs.append(f"[{tr(name)}] {detail}")

    # ------------------------------------------------------------------ actions
    def _use_task_defaults(self) -> None:
        defaults = self.ctx.settings.get("defaults", {})
        index = self.mode.findData(defaults.get("mode", "plan_execute_review"))
        if index >= 0:
            self.mode.setCurrentIndex(index)
        self.max_iter.setValue(int(defaults.get("max_iterations", 3)))
        self.threshold.setValue(int(defaults.get("review_threshold", 80)))
        self.timeout.setValue(int(defaults.get("timeout_minutes", 60)))

    def add_attachment(self) -> None:
        files, _ = QtWidgets.QFileDialog.getOpenFileNames(self, tr("add_file"))
        for f in files:
            self.attachments.append(f)
            self.attach_list.addItem(f)

    def _spec(self) -> TaskSpec:
        agents = []
        if self.cb_chatgpt.isChecked():
            agents.append("chatgpt")
        if self.cb_workbuddy.isChecked():
            agents.append("workbuddy")
        desc = self.desc.toPlainText().strip()
        spec = make_spec(desc or "（未填写任务）", self.ctx.settings,
                         mode=self.mode.currentData(),
                         agents=agents or ["chatgpt", "workbuddy"],
                         max_iterations=self.max_iter.value(),
                         review_threshold=self.threshold.value(),
                         timeout_minutes=self.timeout.value(),
                         require_human_approval=self.cb_approval.isChecked(),
                         allow_paid_api=self.cb_paid.isChecked())
        spec.attachments = list(self.attachments)
        return spec

    def start_task(self) -> None:
        if self._running:
            return
        if not self.desc.toPlainText().strip():
            QtWidgets.QMessageBox.warning(self, tr("app_title"), tr("task_required"))
            return
        if not (self.cb_chatgpt.isChecked() or self.cb_workbuddy.isChecked()):
            QtWidgets.QMessageBox.warning(self, tr("app_title"), tr("agent_required"))
            return
        spec = self._spec()
        if spec.mode in {WorkflowMode.PARALLEL, WorkflowMode.DEBATE} and len(spec.agents) < 2:
            QtWidgets.QMessageBox.warning(self, tr("app_title"), tr("two_agents_required"))
            return
        missing = [tr(name) for name in spec.agents if name not in self.ctx.agents]
        if missing:
            QtWidgets.QMessageBox.warning(
                self, tr("app_title"), f"{tr('client_not_configured')} · {', '.join(missing)}")
            return
        self.chat_left.clear()
        self.chat_right.clear()
        self.workflow.reset()
        self.logs.view.clear()
        self.started_at = time.time()
        self.task_id = spec.id
        self.task_state = "CREATED"
        self._running = True
        self.lbl_task.setText(spec.id)
        self.lbl_state.setText(tr("status_running"))
        for label in (self.lbl_elapsed, self.lbl_score, self.lbl_iter, self.lbl_phase):
            label.clear()
        self.tabs.setCurrentWidget(self.workflow)
        self.workflow.set_result(tr("status_running"))
        self._set_controls_enabled(True)
        self.btn_export.setEnabled(False)

        async def run_task():
            _, task = await self.manager.start(spec)
            return await task

        fut = asyncio.run_coroutine_threadsafe(run_task(), self.loop_thread.loop)
        fut.add_done_callback(lambda result: self.bridge.task_finished.emit(spec.id, result))

    def _task_done(self, task_id, result) -> None:
        if self._closing or task_id != self.task_id:
            return
        self.bridge.drain()
        self._running = False
        error = ""
        try:
            runtime = result.result()
            self.task_state = runtime.state.value
            error = runtime.last_error or ""
        except CancelledError:
            self.task_state = "CANCELLED"
        except Exception as exc:
            self.task_state = "FAILED"
            error = str(exc)
        label = self._state_label(self.task_state)
        self.lbl_state.setText(label)
        self.workflow.set_result(label, error)
        self._set_controls_enabled(False)
        saved = self.ctx.db.get_task(task_id)
        self.btn_export.setEnabled(bool(saved))
        if saved:
            self.artifacts.set_workspace(str(self.ctx.artifacts.workspace(task_id).root))
            self.artifacts.set_rows(self.ctx.db.list_artifacts(task_id))
        self.reload_history()

    @staticmethod
    def _state_label(state: str) -> str:
        key = {"COMPLETED": "status_done", "FAILED": "status_failed", "CANCELLED": "status_cancelled",
               "WAITING_FOR_USER": "status_waiting", "PAUSED": "status_paused"}.get(state)
        return tr(key) if key else tr("status_running")

    def _control(self, what: str) -> None:
        if not self.task_id:
            return
        tid = self.task_id
        loop = self.loop_thread.loop
        if what == "pause":
            loop.call_soon_threadsafe(self.manager.pause, tid)
            self.task_state = "PAUSED"
            self.workflow.set_result(tr("status_paused"))
        elif what == "resume":
            loop.call_soon_threadsafe(self.manager.resume, tid)
            self.workflow.set_result(tr("status_running"))
        elif what == "stop":
            loop.call_soon_threadsafe(self.manager.stop, tid)
        else:
            def adjust() -> None:
                controls = self.manager.controls(tid)
                if controls and what == "rerun":
                    controls.retry_phase = True
                if controls and what == "skip":
                    controls.skip_phase = True

            loop.call_soon_threadsafe(adjust)
        self.logs.append(f"[control] {what} -> {tid}")

    def cancel_remote(self) -> None:
        if not self.task_id:
            return
        asyncio.run_coroutine_threadsafe(self.manager.cancel_remote(self.task_id),
                                         self.loop_thread.loop)

    def force_end(self) -> None:
        if not self.task_id:
            return
        task_id = self.task_id

        def cancel() -> None:
            self.manager.stop(task_id)
            task = self.manager._tasks.get(task_id)
            if task and not task.done():
                task.cancel()

        self.loop_thread.loop.call_soon_threadsafe(cancel)
        self.logs.append("[control] force_end")

    def send_manual(self) -> None:
        note = self.manual_input.text().strip()
        if not note or not self.task_id:
            return
        self.loop_thread.loop.call_soon_threadsafe(self.manager.inject_instruction, self.task_id, note)
        self.manual_input.clear()
        self.logs.append(f"[manual] {note[:120]}")

    def save_state(self) -> None:
        if not self.task_id:
            return
        self.ctx.db.set_setting(f"ui_state:{self.task_id}", {
            "saved_at": time.time(), "state": self.task_state})
        self.logs.append(f"[save] {self.task_id}")

    def export_report(self) -> None:
        if not self.task_id:
            return
        p = self.manager.export(self.task_id, "markdown")
        self.logs.append(f"[export] {p}")
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(p)))

    def open_settings(self) -> None:
        cfg_path = self.ctx.config_path
        dlg = SettingsDialog(self.ctx.settings, self.ctx.agents_cfg, cfg_path, self,
                             prompts_dir=self.ctx.prompts_dir,
                             agents_config_path=self.ctx.agents_config_path)
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self.ctx.agents = build_agents(self.ctx.agents_cfg)
            self.manager.agents = self.ctx.agents
            self.manager.settings.update(self.ctx.settings)
            self._wire_approval_and_manual()
            self._use_task_defaults()
            defaults = self.ctx.settings.get("defaults", {})
            self.cb_approval.setChecked(bool(defaults.get("require_human_approval")))
            self.cb_paid.setChecked(bool(defaults.get("allow_paid_api")))
            set_language((self.ctx.settings.get("app") or {}).get("language", "zh"))
            self._apply_theme()
            self.refresh_health()
            self.logs.append("[settings] saved")

    def reload_history(self) -> None:
        rows = self.manager.history(100)
        self.history_table.setRowCount(0)
        for r in rows:
            i = self.history_table.rowCount()
            self.history_table.insertRow(i)
            for c, v in enumerate([r["id"], r.get("state", ""), str(r.get("iteration", 0)),
                                   str(r.get("last_score") or ""), r.get("title", "")]):
                self.history_table.setItem(i, c, QtWidgets.QTableWidgetItem(v))

    def _load_history_task(self) -> None:
        if self._running:
            return
        item = self.history_table.currentItem()
        if not item:
            return
        tid = self.history_table.item(item.row(), 0).text()
        detail = self.manager.detail(tid)
        self.chat_left.clear()
        self.chat_right.clear()
        for m in detail["messages"]:
            panel = self.chat_left if m.get("agent") == "chatgpt" else self.chat_right
            panel.add_message({
                "id": m.get("id"), "agent": m.get("agent"), "kind": m.get("kind"),
                "phase": m.get("phase"), "iteration": m.get("iteration", 0),
                "content": m.get("content", ""), "created_at": m.get("created_at", time.time()),
            })
        self.artifacts.set_rows(detail["artifacts"])
        self.artifacts.set_workspace(str(self.ctx.artifacts.workspace(tid).root))
        self.task_id = tid
        self.workflow.reset()
        for step in detail["steps"]:
            status = {"done": "done", "failed": "failed", "uncertain": "failed"}.get(step["state"], "idle")
            self.workflow.set_phase(step["phase"], status, step.get("duration"),
                                    step.get("error"), step.get("agent"))
        self.task_state = detail["task"]["state"]
        label = self._state_label(self.task_state)
        self.lbl_state.setText(label)
        self.workflow.set_result(label, detail["task"].get("last_error") or "")
        self.tabs.setCurrentWidget(self.workflow)
        self._set_controls_enabled(False)
        self.btn_export.setEnabled(True)
        self.lbl_task.setText(f"{tid}")

    # ------------------------------------------------------------------ events
    def _on_event(self, evt: Dict[str, Any]) -> None:
        if evt.get("task_id") != self.task_id:
            return
        t = evt.get("type")
        if t == "task_created":
            self.task_id = evt.get("task_id")
            ws = self.ctx.artifacts.workspace(self.task_id)
            self.artifacts.set_workspace(str(ws.root))
            self.artifacts.set_rows([])
            self.logs.append(f"[task] {self.task_id} roles={evt.get('roles')}")
        elif t == "task_state":
            self.task_state = evt.get("state", "")
            self.lbl_state.setText(self._state_label(self.task_state))
        elif t == "phase_start":
            phase, agent = evt.get("phase", ""), evt.get("agent", "")
            label = f"{self.workflow.phase_label(phase)} · {tr(agent)}"
            self.lbl_phase.setText(label)
            self.workflow.set_phase(phase, "running", agent=agent)
            self.workflow.add_activity(f"{time.strftime('%H:%M:%S')}  {label}")
            self.logs.append(f"[phase] {evt.get('phase')} ← {evt.get('agent')}")
        elif t == "phase_end":
            ok = bool(evt.get("ok"))
            self.workflow.set_phase(evt.get("phase", ""), "done" if ok else "failed",
                                    duration=evt.get("duration"),
                                    error=None if ok else str(evt.get("error", ""))[:60])
        elif t == "message":
            msg = evt.get("message", {})
            panel = self.chat_left if msg.get("agent") == "chatgpt" else self.chat_right
            panel.add_message(msg)
        elif t == "artifact":
            rows = self.manager.detail(evt["task_id"])["artifacts"]
            self.artifacts.set_rows(rows)
            name = evt.get("artifact", {}).get("name")
            if name:
                self.workflow.add_activity(f"{tr('artifact_name')}  {name}")
        elif t == "review":
            rev = evt.get("review", {})
            self.lbl_score.setText(f"{tr('score')}: {rev.get('score')}")
            self.lbl_iter.setText(f"{tr('iteration')}: {evt.get('iteration')}")
        elif t == "decision":
            self.logs.append(f"[decision] {evt.get('outcome')} — {evt.get('reason')}")
            self.workflow.add_activity(str(evt.get("reason", "")))
        elif t == "verification":
            outcome = "done" if evt.get("verified") else "failed"
            self.workflow.set_phase("VERIFY", outcome, error=evt.get("note"))
            self.workflow.add_activity(f"{tr('verify')} · {tr(f'phase_status_{outcome}')}")
            self.logs.append(f"[verify] verified={evt.get('verified')} {evt.get('note','')}")
        elif t == "injection_blocked":
            self.logs.append(f"[security] {tr('injection_blocked')}: {evt.get('patterns')}")
            QtWidgets.QMessageBox.warning(self, tr("app_title"), tr("injection_blocked"))
        elif t == "retry":
            self.logs.append(f"[retry] {evt.get('agent')} #{evt.get('attempt')} "
                             f"in {evt.get('delay')}s — {evt.get('error','')[:80]}")
        elif t in ("phase_skipped", "phase_rerun"):
            if t == "phase_skipped":
                self.workflow.set_phase(evt.get("phase", ""), "skipped")
            self.logs.append(f"[{t}] {evt.get('phase')}")
        elif t == "manual_prompt":
            self.logs.append(f"[manual] waiting for reply: {evt.get('prompt_file')}")
        elif t == "task_finished":
            self.task_state = evt.get("state", "")
            self.logs.append(f"[done] {self.task_state} in {evt.get('elapsed', 0):.1f}s")
        elif t == "agent_health":
            self.logs.append(f"[health] {evt.get('agent')}: {evt.get('info', {}).get('detail','')}")

    def _tick(self) -> None:
        if self.started_at and self._running:
            el = time.time() - self.started_at
            self.lbl_elapsed.setText(f"{tr('elapsed')}: {int(el//60)}m{int(el%60)}s")

    # ------------------------------------------------------------------ approval / manual
    def _wire_approval_and_manual(self) -> None:
        loop = self.loop_thread.loop

        async def approval_cb(req):
            fut = loop.create_future()
            self.bridge.approval_requested.emit(req, fut)
            return await fut

        if self.ctx.approval is not None:
            self.ctx.approval.callback = approval_cb

        for agent in self.ctx.agents.values():
            ad = getattr(agent, "adapter", None)
            if ad is not None and getattr(ad, "name", "") == "manual":
                async def provider(prompt, prompt_file, _loop=loop):
                    fut = _loop.create_future()
                    self.bridge.manual_requested.emit(prompt, fut)
                    return await fut
                ad.reply_provider = provider

    def _on_approval(self, req, fut) -> None:
        ans = QtWidgets.QMessageBox.question(
            self, tr("approval_needed"),
            f"{getattr(req, 'action', '')}\n\n{getattr(req, 'detail', '')[:500]}",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No)
        ok = ans == QtWidgets.QMessageBox.StandardButton.Yes
        self.loop_thread.loop.call_soon_threadsafe(
            lambda: fut.set_result(ok) if not fut.done() else None)

    def _on_manual(self, prompt, fut) -> None:
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(tr("manual"))
        dlg.resize(800, 600)
        v = QtWidgets.QVBoxLayout(dlg)
        v.addWidget(QtWidgets.QLabel("请在对应客户端中完成该请求，并把回答粘贴到下方："))
        view = QtWidgets.QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(prompt[:20000])
        v.addWidget(view)
        edit = QtWidgets.QPlainTextEdit()
        v.addWidget(edit)
        bb = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok |
            QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        v.addWidget(bb)
        ok = dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted
        text = edit.toPlainText().strip() if ok else None
        self.loop_thread.loop.call_soon_threadsafe(
            lambda: fut.set_result(text) if not fut.done() else None)

    def shutdown(self) -> None:
        if self._closing:
            return
        self._closing = True
        try:
            self.poll.stop()
            self.timer.stop()
            self.loop_thread.stop()
            self.loop_thread.wait(3000)
        except Exception:
            pass

    def closeEvent(self, event) -> None:
        self.shutdown()
        super().closeEvent(event)


def run_gui() -> int:
    app = QtWidgets.QApplication(sys.argv)
    ctx = build_app()
    set_language((ctx.settings.get("app") or {}).get("language", "zh"))
    theme_mod.apply(app, (ctx.settings.get("app") or {}).get("theme", "auto"))
    win = MainWindow(ctx)
    win.show()
    try:
        return app.exec()
    finally:
        win.shutdown()
