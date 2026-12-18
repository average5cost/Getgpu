"""SQLite persistence for tasks, runtime settings, events, and snapshots."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any

from getgpu.config import RuntimeSettings
from getgpu.models import (
    EventRecord,
    MonitorTask,
    MonitorTaskCreate,
    TaskState,
    utc_now_iso,
)


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    level TEXT NOT NULL,
    event_type TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS market_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    region_sign TEXT NOT NULL,
    gpu_name TEXT NOT NULL,
    idle_gpus INTEGER NOT NULL,
    min_price REAL NOT NULL,
    captured_at TEXT NOT NULL
);
"""


class Storage:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def load_settings(self, default: RuntimeSettings) -> RuntimeSettings:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM settings WHERE key = 'runtime'"
            ).fetchone()
        if not row:
            return self.save_settings(default)
        data = json.loads(row["value_json"])
        had_sync_key = bool(data.get("sync_key"))
        settings = RuntimeSettings.model_validate(data)
        if not had_sync_key:
            self.save_settings(settings)
        return settings

    def save_settings(self, settings: RuntimeSettings) -> RuntimeSettings:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value_json, updated_at)
                VALUES ('runtime', ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (settings.model_dump_json(), now),
            )
        return settings

    def list_tasks(self) -> list[MonitorTask]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM tasks ORDER BY updated_at DESC"
            ).fetchall()
        return [MonitorTask.model_validate_json(r["payload_json"]) for r in rows]

    def get_task(self, task_id: str) -> MonitorTask | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
        return MonitorTask.model_validate_json(row["payload_json"]) if row else None

    def create_task(self, payload: MonitorTaskCreate) -> MonitorTask:
        now = utc_now_iso()
        initial_state = (
            TaskState.MONITOR_ONLY if payload.quota_cards == 0 else TaskState.ARMED
        )
        task = MonitorTask(
            id=f"task-{uuid.uuid4().hex[:8]}",
            state=initial_state,
            created_at=now,
            updated_at=now,
            **payload.model_dump(),
        )
        self.save_task(task)
        return task

    def save_task(self, task: MonitorTask) -> MonitorTask:
        task.updated_at = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tasks (id, payload_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (task.id, task.model_dump_json(), task.updated_at),
            )
        return task

    def delete_task(self, task_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        return cur.rowcount > 0

    def recover_stuck_acquiring(self) -> int:
        """On startup, avoid leaving tasks stuck in ACQUIRING; fail safe to PAUSED."""
        recovered = 0
        for task in self.list_tasks():
            if task.state == TaskState.ACQUIRING:
                task.state = TaskState.PAUSED
                task.last_error = "上次下单期间进程中断，已自动暂停防重复下单，请核对控制台实例后恢复。"
                self.save_task(task)
                recovered += 1
        return recovered

    def add_event(self, event: EventRecord) -> EventRecord:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO events (task_id, level, event_type, title, detail, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    event.task_id,
                    event.level,
                    event.event_type,
                    event.title,
                    event.detail,
                    event.created_at,
                ),
            )
            event.id = cur.lastrowid
        return event

    def list_events(self, limit: int = 100) -> list[EventRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [EventRecord(**dict(r)) for r in rows]

    def record_snapshots(self, rows: list[tuple[str, str, int, float]]) -> None:
        if not rows:
            return
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO market_snapshots (region_sign, gpu_name, idle_gpus, min_price, captured_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                [(r[0], r[1], r[2], r[3], now) for r in rows],
            )
            conn.execute(
                "DELETE FROM market_snapshots WHERE id NOT IN ("
                "SELECT id FROM market_snapshots ORDER BY id DESC LIMIT 5000)"
            )

    def list_snapshots(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT region_sign, gpu_name, idle_gpus, min_price, captured_at "
                "FROM market_snapshots ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
