"""SQLite persistence: tasks, agents, sessions, messages, workflow runs/steps,
reviews, artifacts, checkpoints, errors, settings.

Thread-safe (GUI thread + asyncio worker both touch it) via a single lock.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from core.fsutil import ensure_dir

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  description TEXT NOT NULL,
  mode TEXT NOT NULL,
  spec_json TEXT NOT NULL,
  state TEXT NOT NULL,
  phase TEXT,
  iteration INTEGER DEFAULT 0,
  last_score INTEGER,
  last_error TEXT,
  workspace TEXT,
  created_at REAL NOT NULL,
  started_at REAL,
  finished_at REAL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS agents (
  name TEXT PRIMARY KEY,
  adapter TEXT NOT NULL,
  status_json TEXT NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  agent TEXT NOT NULL,
  task_id TEXT,
  title TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  meta_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_task ON sessions(task_id);

CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  agent TEXT NOT NULL,
  kind TEXT NOT NULL,
  role TEXT,
  phase TEXT,
  iteration INTEGER DEFAULT 0,
  content TEXT NOT NULL,
  meta_json TEXT,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_task ON messages(task_id, created_at);

CREATE TABLE IF NOT EXISTS workflow_runs (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  mode TEXT NOT NULL,
  state TEXT NOT NULL,
  started_at REAL NOT NULL,
  finished_at REAL,
  meta_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_task ON workflow_runs(task_id);

CREATE TABLE IF NOT EXISTS workflow_steps (
  id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL,
  task_id TEXT NOT NULL,
  phase TEXT NOT NULL,
  agent TEXT,
  iteration INTEGER DEFAULT 0,
  state TEXT NOT NULL,
  started_at REAL NOT NULL,
  finished_at REAL,
  duration REAL,
  error TEXT,
  meta_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_steps_task ON workflow_steps(task_id, started_at);

CREATE TABLE IF NOT EXISTS reviews (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  iteration INTEGER NOT NULL,
  agent TEXT NOT NULL,
  passed INTEGER NOT NULL,
  score INTEGER,
  confidence REAL,
  payload_json TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reviews_task ON reviews(task_id, iteration);

CREATE TABLE IF NOT EXISTS artifacts (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  name TEXT NOT NULL,
  path TEXT NOT NULL,
  agent TEXT NOT NULL,
  iteration INTEGER DEFAULT 0,
  size INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  review_status TEXT DEFAULT 'pending',
  kind TEXT DEFAULT 'file',
  meta_json TEXT,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_artifacts_task ON artifacts(task_id, created_at);

CREATE TABLE IF NOT EXISTS checkpoints (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  phase TEXT,
  iteration INTEGER DEFAULT 0,
  state_json TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_checkpoints_task ON checkpoints(task_id, created_at DESC);

CREATE TABLE IF NOT EXISTS errors (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT,
  agent TEXT,
  phase TEXT,
  operation TEXT,
  message TEXT NOT NULL,
  detail_json TEXT,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_errors_task ON errors(task_id, created_at);

CREATE INDEX IF NOT EXISTS idx_tasks_state_created ON tasks(state, created_at);

CREATE TABLE IF NOT EXISTS project_notes (
  project_key TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  markdown TEXT NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS project_deliveries (
  task_id TEXT PRIMARY KEY,
  project_key TEXT NOT NULL,
  name TEXT NOT NULL,
  title TEXT NOT NULL,
  files_json TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_project_deliveries
  ON project_deliveries(project_key, created_at DESC);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value_json TEXT NOT NULL,
  updated_at REAL NOT NULL
);
"""


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        ensure_dir(self.path.parent)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    # ---------- low level ----------
    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur

    def _query(self, sql: str, params: tuple = ()) -> List[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, params))

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------- tasks ----------
    def save_task(self, task_id: str, title: str, description: str, mode: str,
                  spec: Dict[str, Any], state: str, workspace: Optional[str] = None) -> None:
        now = time.time()
        self._exec(
            """INSERT INTO tasks(id,title,description,mode,spec_json,state,workspace,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 title=excluded.title, description=excluded.description, mode=excluded.mode,
                 spec_json=excluded.spec_json, state=excluded.state,
                 workspace=COALESCE(excluded.workspace, tasks.workspace), updated_at=excluded.updated_at""",
            (task_id, title, description, mode, json.dumps(spec, ensure_ascii=False), state, workspace, now, now),
        )

    def update_task(self, task_id: str, **fields: Any) -> None:
        if not fields:
            return
        allowed = {"state", "phase", "iteration", "last_score", "last_error", "started_at",
                   "finished_at", "workspace"}
        cols, vals = [], []
        for k, v in fields.items():
            if k in allowed:
                cols.append(f"{k}=?")
                vals.append(v)
        if not cols:
            return
        cols.append("updated_at=?")
        vals.extend([time.time(), task_id])
        self._exec(f"UPDATE tasks SET {', '.join(cols)} WHERE id=?", tuple(vals))

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        rows = self._query("SELECT * FROM tasks WHERE id=?", (task_id,))
        return dict(rows[0]) if rows else None

    def list_tasks(self, limit: int = 100) -> List[Dict[str, Any]]:
        rows = self._query("SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def find_task_by_fingerprint(self, fingerprint: str) -> Optional[Dict[str, Any]]:
        rows = self._query("SELECT * FROM tasks WHERE spec_json LIKE ? ORDER BY created_at DESC LIMIT 1",
                           (f"%{fingerprint}%",))
        return dict(rows[0]) if rows else None

    # ---------- agents / sessions ----------
    def save_agent(self, name: str, adapter: str, status: Dict[str, Any]) -> None:
        self._exec(
            """INSERT INTO agents(name,adapter,status_json,updated_at) VALUES(?,?,?,?)
               ON CONFLICT(name) DO UPDATE SET adapter=excluded.adapter,
                 status_json=excluded.status_json, updated_at=excluded.updated_at""",
            (name, adapter, json.dumps(status, ensure_ascii=False), time.time()),
        )

    def save_session(self, session_id: str, agent: str, task_id: Optional[str] = None,
                     title: Optional[str] = None, meta: Optional[Dict[str, Any]] = None) -> None:
        now = time.time()
        self._exec(
            """INSERT INTO sessions(id,agent,task_id,title,created_at,updated_at,meta_json)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET task_id=COALESCE(excluded.task_id,sessions.task_id),
                 title=COALESCE(excluded.title,sessions.title),
                 meta_json=COALESCE(excluded.meta_json,sessions.meta_json), updated_at=excluded.updated_at""",
            (session_id, agent, task_id, title, now, now, json.dumps(meta or {}, ensure_ascii=False)),
        )

    def get_session(self, agent: str, task_id: str) -> Optional[Dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM sessions WHERE agent=? AND task_id=? ORDER BY updated_at DESC LIMIT 1",
            (agent, task_id),
        )
        return dict(rows[0]) if rows else None

    # ---------- messages ----------
    def add_message(self, msg: Dict[str, Any]) -> None:
        self._exec(
            """INSERT OR REPLACE INTO messages
               (id,task_id,agent,kind,role,phase,iteration,content,meta_json,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (msg["id"], msg["task_id"], msg["agent"], msg["kind"], msg.get("role"),
             msg.get("phase"), msg.get("iteration", 0), msg["content"],
             json.dumps(msg.get("meta", {}), ensure_ascii=False), msg.get("created_at", time.time())),
        )

    def list_messages(self, task_id: str, limit: int = 1000) -> List[Dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM messages WHERE task_id=? ORDER BY created_at ASC LIMIT ?", (task_id, limit))
        return [dict(r) for r in rows]

    # ---------- workflow ----------
    def start_run(self, run_id: str, task_id: str, mode: str) -> None:
        self._exec(
            "INSERT OR REPLACE INTO workflow_runs(id,task_id,mode,state,started_at) VALUES(?,?,?,?,?)",
            (run_id, task_id, mode, "running", time.time()),
        )

    def finish_run(self, run_id: str, state: str, meta: Optional[Dict[str, Any]] = None) -> None:
        self._exec("UPDATE workflow_runs SET state=?, finished_at=?, meta_json=? WHERE id=?",
                   (state, time.time(), json.dumps(meta or {}, ensure_ascii=False), run_id))

    def start_step(self, step_id: str, run_id: str, task_id: str, phase: str,
                   agent: Optional[str], iteration: int) -> None:
        self._exec(
            """INSERT OR REPLACE INTO workflow_steps
               (id,run_id,task_id,phase,agent,iteration,state,started_at) VALUES(?,?,?,?,?,?,?,?)""",
            (step_id, run_id, task_id, phase, agent, iteration, "running", time.time()),
        )

    def finish_step(self, step_id: str, state: str, error: Optional[str] = None,
                    meta: Optional[Dict[str, Any]] = None) -> None:
        rows = self._query("SELECT started_at FROM workflow_steps WHERE id=?", (step_id,))
        started = rows[0]["started_at"] if rows else time.time()
        self._exec(
            "UPDATE workflow_steps SET state=?, finished_at=?, duration=?, error=?, meta_json=? WHERE id=?",
            (state, time.time(), time.time() - started, error,
             json.dumps(meta or {}, ensure_ascii=False), step_id),
        )

    def list_steps(self, task_id: str) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._query(
            "SELECT * FROM workflow_steps WHERE task_id=? ORDER BY started_at ASC", (task_id,))]

    # ---------- reviews / artifacts ----------
    def add_review(self, review_id: str, task_id: str, iteration: int, agent: str,
                   passed: bool, score: Optional[int], confidence: Optional[float],
                   payload: Dict[str, Any]) -> None:
        self._exec(
            """INSERT OR REPLACE INTO reviews
               (id,task_id,iteration,agent,passed,score,confidence,payload_json,created_at)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (review_id, task_id, iteration, agent, int(passed), score, confidence,
             json.dumps(payload, ensure_ascii=False), time.time()),
        )

    def list_reviews(self, task_id: str) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._query(
            "SELECT * FROM reviews WHERE task_id=? ORDER BY iteration ASC", (task_id,))]

    def add_artifact(self, art: Dict[str, Any]) -> None:
        self._exec(
            """INSERT OR REPLACE INTO artifacts
               (id,task_id,name,path,agent,iteration,size,sha256,review_status,kind,meta_json,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (art["id"], art["task_id"], art["name"], art["path"], art["agent"],
             art.get("iteration", 0), art["size"], art["sha256"],
             art.get("review_status", "pending"), art.get("kind", "file"),
             json.dumps(art.get("meta", {}), ensure_ascii=False), art.get("created_at", time.time())),
        )

    def list_artifacts(self, task_id: str) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._query(
            "SELECT * FROM artifacts WHERE task_id=? ORDER BY created_at ASC", (task_id,))]

    def update_artifact_review(self, artifact_id: str, status: str) -> None:
        self._exec("UPDATE artifacts SET review_status=? WHERE id=?", (status, artifact_id))

    # ---------- checkpoints / errors / settings ----------
    def add_checkpoint(self, cp_id: str, task_id: str, phase: Optional[str], iteration: int,
                       state: Dict[str, Any]) -> None:
        self._exec(
            "INSERT OR REPLACE INTO checkpoints(id,task_id,phase,iteration,state_json,created_at) VALUES(?,?,?,?,?,?)",
            (cp_id, task_id, phase, iteration, json.dumps(state, ensure_ascii=False), time.time()),
        )

    def latest_checkpoint(self, task_id: str) -> Optional[Dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM checkpoints WHERE task_id=? ORDER BY created_at DESC LIMIT 1", (task_id,))
        if not rows:
            return None
        d = dict(rows[0])
        try:
            d["state"] = json.loads(d["state_json"])
        except Exception:
            d["state"] = {}
        return d

    def add_error(self, task_id: Optional[str], agent: Optional[str], phase: Optional[str],
                  operation: str, message: str, detail: Optional[Dict[str, Any]] = None) -> None:
        self._exec(
            "INSERT INTO errors(task_id,agent,phase,operation,message,detail_json,created_at) VALUES(?,?,?,?,?,?,?)",
            (task_id, agent, phase, operation, message,
             json.dumps(detail or {}, ensure_ascii=False), time.time()),
        )

    def list_errors(self, task_id: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
        if task_id:
            rows = self._query("SELECT * FROM errors WHERE task_id=? ORDER BY created_at DESC LIMIT ?",
                               (task_id, limit))
        else:
            rows = self._query("SELECT * FROM errors ORDER BY created_at DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def queued_tasks(self):
        return [dict(row) for row in self._query(
            "SELECT * FROM tasks WHERE state='QUEUED' ORDER BY created_at, id")]

    def claim_next_task(self):
        with self._lock:
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                row = self._conn.execute(
                    "SELECT * FROM tasks WHERE state='QUEUED' ORDER BY created_at, id LIMIT 1"
                ).fetchone()
                if row is not None:
                    self._conn.execute(
                        "UPDATE tasks SET state='CREATED', updated_at=? WHERE id=?",
                        (time.time(), row["id"]))
                    return dict(row)
        return None

    def cancel_queued_task(self, task_id):
        now = time.time()
        cur = self._exec(
            "UPDATE tasks SET state='CANCELLED', finished_at=?, updated_at=? "
            "WHERE id=? AND state='QUEUED'", (now, now, task_id))
        return cur.rowcount == 1

    def project_names(self):
        return [row["name"] for row in self._query(
            """SELECT MIN(name) AS name FROM (
                 SELECT project_key, name FROM project_notes
                 UNION ALL SELECT project_key, name FROM project_deliveries
               ) GROUP BY project_key ORDER BY name COLLATE NOCASE""")]

    def project_notes(self, project_key):
        rows = self._query("SELECT markdown FROM project_notes WHERE project_key=?", (project_key,))
        return rows[0]["markdown"] if rows else ""

    def save_project_notes(self, project_key, name, markdown):
        self._exec(
            "INSERT INTO project_notes VALUES(?,?,?,?) ON CONFLICT(project_key) "
            "DO UPDATE SET name=excluded.name, markdown=excluded.markdown, updated_at=excluded.updated_at",
            (project_key, name, markdown, time.time()))

    def add_project_delivery(self, project_key, name, task_id, title, files):
        self._exec("INSERT OR REPLACE INTO project_deliveries VALUES(?,?,?,?,?,?)",
                   (task_id, project_key, name, title, json.dumps(files, ensure_ascii=False), time.time()))

    def project_deliveries(self, project_key):
        return self._query(
            "SELECT title, files_json FROM project_deliveries WHERE project_key=? "
            "ORDER BY created_at DESC LIMIT 5", (project_key,))

    def set_setting(self, key: str, value: Any) -> None:
        self._exec(
            "INSERT INTO settings(key,value_json,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), time.time()),
        )

    def get_setting(self, key: str, default: Any = None) -> Any:
        rows = self._query("SELECT value_json FROM settings WHERE key=?", (key,))
        if not rows:
            return default
        try:
            return json.loads(rows[0]["value_json"])
        except Exception:
            return default
