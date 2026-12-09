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
from core.errors import DualAIError
from orchestrator.collaboration import pending_conflicts
from core.types import AgentRole, TaskSpec, WorkflowMode
from ui.agent_profiles import agent_label
from ui import theme as theme_mod
from ui.artifact_panel import ArtifactPanel, LogPanel
from ui.chat_panel import ChatPanel
from ui.i18n import set_language, tr
from ui.settings_panel import SettingsDialog
from ui.workflow_panel import WorkflowPanel
from ui.workspace_controls import edit_acceptance, edit_project_notes, resolve_file_conflicts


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
        self._queue_running = False
        self._acceptance = {}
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
        self.agent_health = QtWidgets.QComboBox()
        self.agent_health.setMinimumContentsLength(22)
        self.agent_health.setSizeAdjustPolicy(
            QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        top.addWidget(self.agent_health)
        self.btn_refresh = QtWidgets.QPushButton(tr("model_test"))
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
                         ("quick", tr("mode_quick")),
                         ("deep", tr("mode_deep")),
                         ("collaborative", tr("mode_collaborative")),
                         ("reverse", tr("mode_reverse")),
                         ("debate", tr("mode_debate")),
                         ("parallel", tr("mode_parallel"))):
            self.mode.addItem(label, m)
        form.addRow(tr("mode"), self.mode)
        project_row = QtWidgets.QHBoxLayout()
        self.project = QtWidgets.QComboBox()
        self.project.setEditable(True)
        self.project.setInsertPolicy(QtWidgets.QComboBox.InsertPolicy.NoInsert)
        self.project.lineEdit().setMaxLength(100)
        self.project.lineEdit().setPlaceholderText(tr("project_optional"))
        self.project.addItems(self.manager.projects.names())
        self.project.setCurrentIndex(-1)
        self.project.setMinimumWidth(128)
        project_row.addWidget(self.project, 1)
        notes = QtWidgets.QPushButton(tr("project_memory"))
        notes.clicked.connect(self._edit_project)
        project_row.addWidget(notes)
        form.addRow(tr("project"), project_row)
        self.acceptance_btn = QtWidgets.QPushButton(tr("acceptance_options"))
        self.acceptance_btn.clicked.connect(self._edit_acceptance)
        form.addRow(tr("acceptance"), self.acceptance_btn)

        self.agent_list = QtWidgets.QListWidget()
        self.agent_list.setMaximumHeight(94)
        self.agent_list.itemChanged.connect(self._refresh_roles)
        form.addRow(tr("agents"), self.agent_list)
        self.role_pickers = {}
        roles_group = QtWidgets.QWidget()
        roles_layout = QtWidgets.QFormLayout(roles_group)
        roles_layout.setContentsMargins(0, 0, 0, 0)
        for role in AgentRole:
            picker = QtWidgets.QComboBox()
            self.role_pickers[role] = picker
            roles_layout.addRow(tr(f"role_{role.value}"), picker)
        self.role_group = QtWidgets.QGroupBox(tr("role_assignment"))
        roles_box = QtWidgets.QVBoxLayout(self.role_group)
        roles_box.addWidget(roles_group)
        self.role_group.setCheckable(True)
        self.role_group.setChecked(False)
        roles_group.setVisible(False)
        self.role_group.toggled.connect(roles_group.setVisible)
        form.addRow(self.role_group)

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
        form.addRow(tr("timeout"), self.timeout)
        self.max_turns = QtWidgets.QSpinBox()
        self.max_turns.setRange(1, 1000)
        form.addRow(tr("max_turns"), self.max_turns)
        self._use_task_defaults()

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
        self.approve_delivery = QtWidgets.QCheckBox(tr("approve_delivery"))
        form.addRow("", self.approve_delivery)
        form.addRow("", self.cb_approval)
        form.addRow("", self.cb_paid)
        form.addRow("", self.lbl_warn)
        v.addLayout(form)

        self.btn_start = QtWidgets.QPushButton(tr("start"))
        self.btn_start.setObjectName("primary")
        self.btn_start.clicked.connect(self.start_task)
        actions = QtWidgets.QHBoxLayout()
        actions.addWidget(self.btn_start)
        enqueue = QtWidgets.QPushButton(tr("enqueue"))
        enqueue.clicked.connect(self._enqueue)
        actions.addWidget(enqueue)
        v.addLayout(actions)
        v.addStretch(1)
        self._reload_agents()
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self._mode_changed()
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(w)
        return scroll

    def _mode_changed(self):
        mode = self.mode.currentData()
        self.role_group.setEnabled(mode not in {"debate", "parallel"})
        self.approve_delivery.setEnabled(mode not in {"debate", "parallel"})
        self.threshold.setEnabled(mode != "quick")
        self.acceptance_btn.setEnabled(mode not in {"debate", "parallel"})

    def _agent_name(self, name):
        return agent_label(name, self.ctx.agents_cfg.get("agents") or {})

    def _reload_agents(self):
        previous = set(self._selected_agents())
        first = self.agent_list.count() == 0
        self.agent_health.clear()
        self.agent_list.blockSignals(True)
        self.agent_list.clear()
        for name, agent in self.ctx.agents.items():
            if agent.adapter.name == "mock":
                continue
            item = QtWidgets.QListWidgetItem(self._agent_name(name))
            item.setToolTip(name)
            item.setData(QtCore.Qt.ItemDataRole.UserRole, name)
            item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            enabled = name in previous or (first and name in {"chatgpt", "workbuddy"})
            item.setCheckState(QtCore.Qt.CheckState.Checked if enabled else QtCore.Qt.CheckState.Unchecked)
            self.agent_list.addItem(item)
            self.agent_health.addItem(self._agent_name(name), name)
        self.agent_list.blockSignals(False)
        self._refresh_roles()

    def _selected_agents(self):
        return [item.data(QtCore.Qt.ItemDataRole.UserRole)
                for i in range(self.agent_list.count())
                if (item := self.agent_list.item(i)).checkState() == QtCore.Qt.CheckState.Checked]

    def _refresh_roles(self):
        for picker in self.role_pickers.values():
            current = picker.currentData()
            picker.clear()
            picker.addItem(tr("role_auto"), None)
            for name in self._selected_agents():
                picker.addItem(self._agent_name(name), name)
            picker.setCurrentIndex(max(0, picker.findData(current)))

    def _chat_for(self, name):
        if name not in self.chat_panels:
            panel = ChatPanel(name, self._agent_name(name), self._theme_mode())
            self.chat_panels[name] = panel
            self.chat_tabs.addTab(panel, self._agent_name(name))
        return self.chat_panels[name]

    def _reset_chats(self, names=()):
        self.chat_tabs.clear()
        for panel in self.chat_panels.values():
            panel.deleteLater()
        self.chat_panels.clear()
        for name in names:
            self._chat_for(name)

    def _build_tabs(self) -> QtWidgets.QWidget:
        self.tabs = QtWidgets.QTabWidget()

        chat = QtWidgets.QWidget()
        cv = QtWidgets.QVBoxLayout(chat)
        self.chat_tabs = QtWidgets.QTabWidget()
        self.chat_panels = {}
        cv.addWidget(self.chat_tabs, 1)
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
        self.artifacts.file_restored.connect(self._file_restored)
        self.tabs.addTab(self.artifacts, tr("tab_artifacts"))

        self.logs = LogPanel()
        self.tabs.addTab(self.logs, tr("tab_logs"))

        self.queue_panel = QtWidgets.QWidget()
        queue_layout = QtWidgets.QVBoxLayout(self.queue_panel)
        self.queue_table = QtWidgets.QTableWidget(0, 3)
        self.queue_table.setHorizontalHeaderLabels([tr("task_desc"), tr("project"), tr("mode")])
        self.queue_table.horizontalHeader().setSectionResizeMode(
            0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.queue_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.queue_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.queue_table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        queue_layout.addWidget(self.queue_table)
        queue_actions = QtWidgets.QHBoxLayout()
        self.queue_toggle = QtWidgets.QPushButton(tr("run_queue"))
        self.queue_toggle.clicked.connect(self._toggle_queue)
        queue_actions.addWidget(self.queue_toggle)
        cancel = QtWidgets.QPushButton(tr("cancel_queued"))
        cancel.clicked.connect(self._cancel_queued)
        queue_actions.addWidget(cancel)
        queue_actions.addStretch(1)
        queue_layout.addLayout(queue_actions)
        self.tabs.addTab(self.queue_panel, tr("tab_queue"))
        self._reload_queue()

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
        history_actions = QtWidgets.QHBoxLayout()
        history_actions.addWidget(btn)
        self.btn_resume_history = QtWidgets.QPushButton(tr("resume_history"))
        self.btn_resume_history.clicked.connect(self._resume_history)
        self.btn_resume_history.setEnabled(False)
        self.history_table.itemSelectionChanged.connect(self._update_resume_history)
        history_actions.addWidget(self.btn_resume_history)
        self.btn_conflicts = QtWidgets.QPushButton(tr("merge_conflicts"))
        self.btn_conflicts.clicked.connect(self._resolve_conflicts)
        self.btn_conflicts.setEnabled(False)
        history_actions.addWidget(self.btn_conflicts)
        hv.addLayout(history_actions)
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
        for panel in self.chat_panels.values():
            panel.theme_mode = self._theme_mode()
            panel.render()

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
        self.artifacts.set_restore_enabled(not on)
        self._update_resume_history()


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

        names = self._selected_agents() if deep else list(self.ctx.agents)
        if deep and not names and self.agent_health.currentData():
            names = [self.agent_health.currentData()]
        for name in names:
            index = self.agent_health.findData(name)
            agent = self.ctx.agents.get(name)
            if index >= 0 and agent is not None:
                self.agent_health.setItemText(index, f"{self._agent_name(name)} · {tr('checking')}")
                asyncio.run_coroutine_threadsafe(check(name, agent), self.loop_thread.loop)

    def _show_health(self, name: str, generation: int, info: Dict[str, Any]) -> None:
        index = self.agent_health.findData(name)
        if generation != self._health_generation or self._closing or index < 0:
            return
        state, color = "disconnected", "#dc2626"
        if info.get("ok"):
            if info.get("auth_verified") is False:
                state, color = "connection_unverified", "#b45309"
            else:
                state, color = "connected", "#16803b"
        detail = str(info.get("detail", ""))
        self.agent_health.setItemText(index, f"{self._agent_name(name)} · {tr(state)}")
        self.agent_health.setItemData(index, detail, QtCore.Qt.ItemDataRole.ToolTipRole)
        self.agent_health.setItemData(index, QtGui.QColor(color), QtCore.Qt.ItemDataRole.ForegroundRole)
        if detail:
            self.logs.append(f"[{self._agent_name(name)}] {detail}")

    # ------------------------------------------------------------------ actions
    def _use_task_defaults(self) -> None:
        defaults = self.ctx.settings.get("defaults", {})
        index = self.mode.findData(defaults.get("mode", "plan_execute_review"))
        if index >= 0:
            self.mode.setCurrentIndex(index)
        self.max_iter.setValue(int(defaults.get("max_iterations", 3)))
        self.threshold.setValue(int(defaults.get("review_threshold", 80)))
        self.timeout.setValue(int(defaults.get("timeout_minutes", 60)))
        self.max_turns.setValue(int((self.ctx.settings.get("budget") or {}).get("max_turns", 60)))

    def add_attachment(self) -> None:
        files, _ = QtWidgets.QFileDialog.getOpenFileNames(self, tr("add_file"))
        for f in files:
            self.attachments.append(f)
            self.attach_list.addItem(f)

    def _edit_project(self):
        name = self.project.currentText().strip()
        if not name:
            QtWidgets.QMessageBox.warning(self, tr("project_memory"), tr("project_required"))
            return
        if edit_project_notes(self, self.manager.projects, name):
            self._reload_projects()

    def _reload_projects(self):
        current = self.project.currentText()
        self.project.clear()
        self.project.addItems(self.manager.projects.names())
        self.project.setEditText(current)

    def _edit_acceptance(self):
        self._acceptance = edit_acceptance(self, self._acceptance)
        self.acceptance_btn.setText(
            tr("acceptance_options") + (" ✓" if self._acceptance else ""))

    def _reload_queue(self):
        rows = self.ctx.db.queued_tasks()
        self.queue_table.setRowCount(0)
        for row in rows:
            spec = self.manager.spec_from_row(row)
            index = self.queue_table.rowCount()
            self.queue_table.insertRow(index)
            label = self.mode.itemText(self.mode.findData(spec.mode.value))
            for column, value in enumerate((spec.title, spec.project, label)):
                item = QtWidgets.QTableWidgetItem(value)
                item.setData(QtCore.Qt.ItemDataRole.UserRole, spec.id)
                self.queue_table.setItem(index, column, item)
        self.queue_toggle.setText(tr("pause_queue" if self._queue_running else "run_queue"))
        self.queue_toggle.setEnabled(bool(rows) or self._queue_running)

    def _enqueue(self):
        spec = self._validated_spec()
        if spec is None:
            return
        try:
            self.manager.enqueue(spec)
        except (OSError, ValueError, DualAIError) as exc:
            QtWidgets.QMessageBox.warning(self, tr("tab_queue"), str(exc))
            return
        self._reload_queue()
        self.reload_history()
        self.desc.clear()
        self.attach_list.clear()
        self.attachments.clear()
        self.tabs.setCurrentWidget(self.queue_panel)
        self._advance_queue()

    def _toggle_queue(self):
        self._queue_running = not self._queue_running
        self._reload_queue()
        self._advance_queue()

    def _advance_queue(self):
        if not self._queue_running or self._running or self._closing:
            return
        spec = self.manager.claim_next()
        if spec is None:
            self._queue_running = False
        else:
            self._run_task(spec, resume=False)
        self._reload_queue()

    def _cancel_queued(self):
        item = self.queue_table.currentItem()
        if item:
            self.ctx.db.cancel_queued_task(item.data(QtCore.Qt.ItemDataRole.UserRole))
            self._reload_queue()
            self.reload_history()

    def _spec(self) -> TaskSpec:
        agents = self._selected_agents()
        custom_roles = self.role_group.isChecked() and self.role_group.isEnabled()
        roles = {role.value: picker.currentData() for role, picker in self.role_pickers.items()
                 if custom_roles and picker.currentData()}
        desc = self.desc.toPlainText().strip()
        spec = make_spec(desc or "（未填写任务）", self.ctx.settings,
                         mode=self.mode.currentData(),
                         agents=agents, roles=roles, max_turns=self.max_turns.value(),
                         project=self.project.currentText().strip(),
                         acceptance=dict(self._acceptance) if self.acceptance_btn.isEnabled() else {},
                         extra={"approve_delivery": self.approve_delivery.isEnabled()
                                and self.approve_delivery.isChecked()},
                         max_iterations=self.max_iter.value(),
                         review_threshold=self.threshold.value(),
                         timeout_minutes=self.timeout.value(),
                         require_human_approval=self.cb_approval.isChecked(),
                         allow_paid_api=self.cb_paid.isChecked())
        spec.attachments = list(self.attachments)
        return spec

    def start_task(self) -> None:
        if not self._running and (spec := self._validated_spec()) is not None:
            self._run_task(spec, resume=False)

    def _validated_spec(self):
        if not self.desc.toPlainText().strip():
            QtWidgets.QMessageBox.warning(self, tr("app_title"), tr("task_required"))
            return
        if not self._selected_agents():
            QtWidgets.QMessageBox.warning(self, tr("app_title"), tr("agent_required"))
            return
        spec = self._spec()
        if spec.mode == WorkflowMode.DEBATE and len(spec.agents) != 2:
            QtWidgets.QMessageBox.warning(self, tr("app_title"), tr("exactly_two_agents"))
            return
        if spec.mode in {WorkflowMode.PARALLEL, WorkflowMode.COLLABORATIVE} and len(spec.agents) < 2:
            QtWidgets.QMessageBox.warning(self, tr("app_title"), tr("two_agents_required"))
            return
        missing = [tr(name) for name in spec.agents if name not in self.ctx.agents]
        if missing:
            QtWidgets.QMessageBox.warning(
                self, tr("app_title"), f"{tr('client_not_configured')} · {', '.join(missing)}")
            return
        return spec

    def _run_task(self, spec, resume):
        if not resume:
            self._reset_chats(spec.agents)
            self.workflow.reset()
            self.logs.view.clear()
        self.workflow.configure(spec.mode == WorkflowMode.COLLABORATIVE, bool(spec.acceptance))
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
            if resume:
                _, task = await self.manager.resume_task(spec.id)
            else:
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
            row = self.ctx.db.get_task(task_id)
            if row and row["state"] == "CREATED":
                self.ctx.db.update_task(task_id, state="FAILED", last_error=error, finished_at=time.time())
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
        self._reload_projects()
        if self._queue_running:
            QtCore.QTimer.singleShot(0, self._advance_queue)

    @staticmethod
    def _state_label(state: str) -> str:
        key = {"QUEUED": "queued", "COMPLETED": "status_done", "FAILED": "status_failed", "CANCELLED": "status_cancelled",
               "WAITING_FOR_USER": "status_waiting", "WAITING_FOR_APPROVAL": "status_waiting",
               "PAUSED": "status_paused"}.get(state)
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
            self._reload_agents()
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

    def _file_restored(self, path, backup):
        if self.task_id:
            for artifact in self.ctx.db.list_artifacts(self.task_id):
                if artifact["path"] == path:
                    self.ctx.artifacts.mark_review(artifact["id"], "rolled_back")
            self.artifacts.set_rows(self.ctx.db.list_artifacts(self.task_id))
            self.workflow.add_activity(f"{tr('restore_saved')} {backup}")

    def _selected_history(self):
        item = self.history_table.currentItem()
        if item is not None and (key := self.history_table.item(item.row(), 0)) is not None:
            return self.ctx.db.get_task(key.text())
        return None

    def _update_resume_history(self):
        row = self._selected_history()
        self.btn_resume_history.setEnabled(bool(
            not self._running and row and row["state"] not in {"COMPLETED", "CANCELLED", "QUEUED"}
            and row["mode"] not in {"debate", "parallel"}))
        self.btn_conflicts.setEnabled(bool(
            not self._running and row and row["state"] == "WAITING_FOR_USER"
            and row["mode"] == WorkflowMode.COLLABORATIVE.value
            and self._task_conflicts(row)))

    def _task_conflicts(self, row):
        try:
            ws = self.ctx.artifacts.workspace(row["id"])
            return pending_conflicts(ws, int(row.get("iteration") or 0))
        except (OSError, ValueError, DualAIError):
            return {}

    def _resolve_conflicts(self):
        row = self._selected_history()
        if self._running or not row or not (conflicts := self._task_conflicts(row)):
            return
        ws = self.ctx.artifacts.workspace(row["id"])
        if resolve_file_conflicts(self, ws, int(row.get("iteration") or 0), conflicts, self._agent_name):
            self._resume_history()

    def _resume_history(self):
        row = self._selected_history()
        if not row or self._running:
            return
        try:
            spec = self.manager.spec_from_row(row)
        except (ValueError, TypeError) as exc:
            QtWidgets.QMessageBox.warning(self, tr("resume_history"), str(exc))
            return
        self._load_history_task()
        self._run_task(spec, resume=True)

    def _load_history_task(self) -> None:
        if self._running:
            return
        item = self.history_table.currentItem()
        if not item:
            return
        tid = self.history_table.item(item.row(), 0).text()
        detail = self.manager.detail(tid)
        spec = self.manager.spec_from_row(detail["task"])
        self._reset_chats(spec.agents)
        for m in detail["messages"]:
            panel = self._chat_for(m.get("agent") or "system")
            panel.add_message({
                "id": m.get("id"), "agent": m.get("agent"), "kind": m.get("kind"),
                "phase": m.get("phase"), "iteration": m.get("iteration", 0),
                "content": m.get("content", ""), "created_at": m.get("created_at", time.time()),
            })
        self.artifacts.set_rows(detail["artifacts"])
        self.artifacts.set_workspace(str(self.ctx.artifacts.workspace(tid).root))
        self.task_id = tid
        self.workflow.reset()
        self.workflow.configure(spec.mode == WorkflowMode.COLLABORATIVE, bool(spec.acceptance))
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
            self.artifacts.set_rows(self.ctx.db.list_artifacts(self.task_id))
            self.logs.append(f"[task] {self.task_id} roles={evt.get('roles')}")
        elif t == "task_state":
            self.task_state = evt.get("state", "")
            self.lbl_state.setText(self._state_label(self.task_state))
        elif t == "phase_start":
            phase, agent = evt.get("phase", ""), evt.get("agent", "")
            label = f"{self.workflow.phase_label(phase)} · {self._agent_name(agent)}"
            self.lbl_phase.setText(label)
            self.workflow.set_phase(phase, "running", agent=agent)
            self.workflow.add_activity(f"{time.strftime('%H:%M:%S')}  {label}")
            self.logs.append(f"[phase] {evt.get('phase')} ← {evt.get('agent')}")
        elif t == "phase_end":
            ok = bool(evt.get("ok"))
            self.workflow.set_phase(evt.get("phase", ""), "done" if ok else "failed",
                                    duration=evt.get("duration"),
                                    error=None if ok else str(evt.get("error", ""))[:60])
            usage = evt.get("usage") or {}
            if usage:
                self.logs.append(f"[{evt.get('agent')}] {usage}")
        elif t == "message":
            msg = evt.get("message", {})
            panel = self._chat_for(msg.get("agent") or "system")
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
        elif t == "merge_conflict":
            self.workflow.set_phase("MERGE", "failed", error="、".join(evt.get("paths", [])))
            self.workflow.add_activity(tr("merge_conflicts") + " · " + "、".join(evt.get("paths", [])))
        elif t == "verification":
            outcome = "done" if evt.get("verified") else "failed"
            self.workflow.set_phase("VERIFY", outcome, error=evt.get("note"))
            kind = tr("verify") if evt.get("independent", True) else tr("self_check")
            self.workflow.add_activity(f"{kind} · {tr(f'phase_status_{outcome}')}")
            self.logs.append(f"[verify] verified={evt.get('verified')} {evt.get('note','')}")
        elif t == "injection_blocked":
            self.logs.append(f"[security] {tr('injection_blocked')}: {evt.get('patterns')}")
            QtWidgets.QMessageBox.warning(self, tr("app_title"), tr("injection_blocked"))
        elif t == "retry":
            self.logs.append(f"[retry] {evt.get('agent')} #{evt.get('attempt')} "
                             f"in {evt.get('delay')}s — {evt.get('error','')[:80]}")
        elif t == "phase_restored":
            self.workflow.set_phase(evt.get("phase", ""), "done")
            self.workflow.add_activity(f"{tr('phase_recovered')} · {self.workflow.phase_label(evt.get('phase', ''))}")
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
        if req.action == "approve_delivery":
            dialog = QtWidgets.QDialog(self)
            dialog.setWindowTitle(tr("approve_delivery"))
            dialog.resize(680, 440)
            layout = QtWidgets.QVBoxLayout(dialog)
            view = QtWidgets.QPlainTextEdit(req.detail)
            view.setReadOnly(True)
            layout.addWidget(view)
            buttons = QtWidgets.QDialogButtonBox(
                QtWidgets.QDialogButtonBox.StandardButton.Yes |
                QtWidgets.QDialogButtonBox.StandardButton.No)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Yes).setDefault(False)
            buttons.button(QtWidgets.QDialogButtonBox.StandardButton.No).setDefault(True)
            layout.addWidget(buttons)
            ok = dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted
        else:
            ans = QtWidgets.QMessageBox.question(
                self, tr("approval_needed"), f"{tr(req.action)}\n\n{req.detail[:1000]}",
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


def run_gui(smoke: bool = False) -> int:
    app = QtWidgets.QApplication(sys.argv)
    ctx = build_app()
    set_language((ctx.settings.get("app") or {}).get("language", "zh"))
    theme_mod.apply(app, (ctx.settings.get("app") or {}).get("theme", "auto"))
    win = MainWindow(ctx)
    win.show()
    if smoke:
        QtCore.QTimer.singleShot(0, lambda: app.exit(0 if win.isVisible() else 2))
    try:
        return app.exec()
    finally:
        win.shutdown()
