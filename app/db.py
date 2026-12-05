"""SQLite storage. One small file in the data folder; no database server needed."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
    role TEXT NOT NULL, display_name TEXT, club TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, club TEXT NOT NULL, event_date TEXT,
    description TEXT, created_by INTEGER, created_at TEXT, status TEXT DEFAULT 'draft',
    manifest_sha256 TEXT, summary TEXT);
CREATE TABLE IF NOT EXISTS samples (
    id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL, filename TEXT, sha256 TEXT, path TEXT,
    recipient_name TEXT, uploaded_by INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY, label TEXT, created_by INTEGER, created_at TEXT, status TEXT,
    total INTEGER DEFAULT 0, done INTEGER DEFAULT 0, finished_at TEXT, next_position INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY, batch_id INTEGER, position INTEGER, filename TEXT, sha256 TEXT,
    student_name TEXT, student_usn TEXT, event_id INTEGER, event_name TEXT, verdict TEXT,
    risk INTEGER, summary TEXT, data TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, at TEXT, username TEXT, action TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS idx_results_batch ON results(batch_id);
CREATE INDEX IF NOT EXISTS idx_samples_event ON samples(event_id);
"""

_lock = threading.RLock()


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _connect() -> sqlite3.Connection:
    path = settings.path() / "certiguard.db"
    conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


_conn: sqlite3.Connection | None = None


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = _connect()
    return _conn


@contextmanager
def tx():
    with _lock:
        c = conn()
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise


MIGRATIONS = [  # (table, column, definition) added to databases created by older versions
    ("users", "demo", "INTEGER DEFAULT 0"),
    ("users", "demo_password", "TEXT"),
    ("batches", "next_position", "INTEGER DEFAULT 0"),
    ("events", "detected", "TEXT"),
    ("events", "locked", "INTEGER DEFAULT 0"),     # demo data: read-only for everyone but the admin
    ("batches", "locked", "INTEGER DEFAULT 0"),
    ("results", "locked", "INTEGER DEFAULT 0"),
]


def init() -> None:
    with tx() as c:
        c.executescript(SCHEMA)
        for table, column, definition in MIGRATIONS:
            cols = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
            if column not in cols:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def one(sql: str, *args) -> dict | None:
    with _lock:
        row = conn().execute(sql, args).fetchone()
    return dict(row) if row else None


def all_(sql: str, *args) -> list[dict]:
    with _lock:
        return [dict(r) for r in conn().execute(sql, args).fetchall()]


def run(sql: str, *args) -> int:
    with tx() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


def audit(username: str, action: str, detail: dict | str = "") -> None:
    run("INSERT INTO audit(at, username, action, detail) VALUES (?,?,?,?)", now(), username, action,
        detail if isinstance(detail, str) else json.dumps(detail))
