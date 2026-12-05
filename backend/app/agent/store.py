"""Append-only event log on SQLite (ADR-0002).

Each append is its own committed transaction, so once append() returns the
event survives a kill -9. Events are never updated; only a run's status row
changes. Resume rebuilds everything else by replaying events in order.
"""

import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id      TEXT PRIMARY KEY,
    goal        TEXT NOT NULL,
    agent       TEXT NOT NULL,
    status      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    run_id           TEXT NOT NULL REFERENCES runs(run_id),
    seq              INTEGER NOT NULL,
    kind             TEXT NOT NULL,
    payload          TEXT NOT NULL,
    idempotency_key  TEXT UNIQUE,
    created_at       TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS artifacts (
    run_id      TEXT NOT NULL,
    key         TEXT NOT NULL,
    value       TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (run_id, key)
);
CREATE TABLE IF NOT EXISTS audit (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id       TEXT NOT NULL,
    tool         TEXT NOT NULL,
    decision     TEXT NOT NULL,
    args_digest  TEXT NOT NULL,
    duration_ms  INTEGER NOT NULL,
    detail       TEXT NOT NULL,
    created_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sdk_sessions (
    run_id      TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class Event:
    run_id: str
    seq: int
    kind: str
    payload: dict[str, Any]
    idempotency_key: str | None
    created_at: str


class EventStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None: autocommit; we open explicit transactions where needed.
        self._conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        self._conn.close()

    # --- runs ----------------------------------------------------------------

    def create_run(self, goal: str, *, run_id: str | None = None, agent: str = "moderator") -> str:
        run_id = run_id or f"run-{uuid.uuid4().hex[:12]}"
        now = _now()
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO runs (run_id, goal, agent, status, created_at, updated_at) "
                "VALUES (?, ?, ?, 'running', ?, ?)",
                (run_id, goal, agent, now, now),
            )
        return run_id

    def get_run(self, run_id: str) -> dict | None:
        row = self._conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def list_runs(self, limit: int = 20) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM runs ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def set_status(self, run_id: str, status: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE runs SET status = ?, updated_at = ? WHERE run_id = ?", (status, _now(), run_id)
            )

    # --- events --------------------------------------------------------------

    def append(
        self, run_id: str, kind: str, payload: dict[str, Any], *, idempotency_key: str | None = None
    ) -> Event:
        """Append one event. A repeated idempotency_key returns the original event unchanged."""
        with self._lock:
            if idempotency_key is not None:
                existing = self._event_by_key(idempotency_key)
                if existing is not None:
                    return existing
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                seq = self._conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM events WHERE run_id = ?", (run_id,)
                ).fetchone()[0]
                created_at = _now()
                self._conn.execute(
                    "INSERT INTO events (run_id, seq, kind, payload, idempotency_key, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (run_id, seq, kind, json.dumps(payload), idempotency_key, created_at),
                )
                self._conn.execute("COMMIT")
            except sqlite3.IntegrityError:
                # Another process appended the same key between our check and insert.
                self._conn.execute("ROLLBACK")
                existing = self._event_by_key(idempotency_key) if idempotency_key else None
                if existing is None:
                    raise
                return existing
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
        return Event(run_id, seq, kind, payload, idempotency_key, created_at)

    def events(self, run_id: str) -> list[Event]:
        rows = self._conn.execute(
            "SELECT * FROM events WHERE run_id = ? ORDER BY seq", (run_id,)
        ).fetchall()
        return [self._to_event(r) for r in rows]

    def _event_by_key(self, key: str) -> Event | None:
        row = self._conn.execute("SELECT * FROM events WHERE idempotency_key = ?", (key,)).fetchone()
        return self._to_event(row) if row else None

    @staticmethod
    def _to_event(row: sqlite3.Row) -> Event:
        return Event(
            row["run_id"], row["seq"], row["kind"], json.loads(row["payload"]),
            row["idempotency_key"], row["created_at"],
        )

    # --- artifacts -----------------------------------------------------------

    def put_artifact(self, run_id: str, key: str, value: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO artifacts (run_id, key, value, created_at) VALUES (?, ?, ?, ?)",
                (run_id, key, json.dumps(value), _now()),
            )

    def get_artifact(self, run_id: str, key: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT value FROM artifacts WHERE run_id = ? AND key = ?", (run_id, key)
        ).fetchone()
        return json.loads(row["value"]) if row else None

    # --- audit (the AuditSink the tool registry writes to) ------------------

    def audit(
        self, run_id: str, tool: str, decision: str, args_digest: str, duration_ms: int, detail: str = ""
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO audit (run_id, tool, decision, args_digest, duration_ms, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (run_id, tool, decision, args_digest, duration_ms, detail, _now()),
            )

    def audit_rows(self, run_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT tool, decision, args_digest, duration_ms, detail FROM audit WHERE run_id = ? ORDER BY id",
            (run_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    # --- Claude Agent SDK sessions (ADR-0005) -------------------------------

    def save_sdk_session(self, run_id: str, session_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO sdk_sessions (run_id, session_id, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(run_id) DO UPDATE SET session_id = excluded.session_id, updated_at = excluded.updated_at",
                (run_id, session_id, _now()),
            )

    def get_sdk_session(self, run_id: str) -> str | None:
        row = self._conn.execute("SELECT session_id FROM sdk_sessions WHERE run_id = ?", (run_id,)).fetchone()
        return row["session_id"] if row else None
