"""
SQLite-backed storage for tasks and conversation history.

Replaces:
  ~/.atlas/tasks/*.json      → tasks table
  ~/.atlas/history/*.jsonl   → messages table

Agents/workflows remain as JSON files (config, rarely written).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

DATA_DIR = Path(os.getenv("ATLAS_HOME", Path.home() / ".atlas"))
DB_PATH = DATA_DIR / "atlas.db"

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT PRIMARY KEY,
    agent_id    TEXT,
    agent_name  TEXT,
    agent       TEXT,          -- JSON
    request     TEXT,
    status      TEXT,
    created     TEXT,
    model       TEXT,
    started     TEXT,
    finished    TEXT,
    result      TEXT,
    error       TEXT,
    steps       TEXT,          -- JSON array
    chain       TEXT,          -- JSON
    checkpoint  TEXT,          -- JSON
    partial     INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    conv_id     TEXT NOT NULL,
    role        TEXT,
    content     TEXT,
    tool_calls  TEXT,          -- JSON
    tool_call_id TEXT,
    name        TEXT,
    created_at  TEXT
);

CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conv_id, id);
"""


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


class Storage:
    _instance: "Storage | None" = None
    _lock = threading.Lock()

    def __init__(self, db_path: "Path | str" = DB_PATH):
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db_path = str(db_path)
        self._local = threading.local()
        self._init_db()

    @classmethod
    def shared(cls) -> "Storage":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        return conn

    @contextmanager
    def _tx(self):
        conn = self._conn()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def _init_db(self):
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        conn.executescript(SCHEMA)
        conn.commit()
        conn.close()

    # ------------------------------------------------------------------ #
    # Tasks
    # ------------------------------------------------------------------ #
    def save_task(self, task: dict):
        with self._tx() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO tasks
                   (id, agent_id, agent_name, agent, request, status, created,
                    model, started, finished, result, error, steps, chain, checkpoint, partial)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    task.get("id"), task.get("agent_id"), task.get("agent_name"),
                    _json(task.get("agent")), task.get("request"), task.get("status"),
                    task.get("created"), task.get("model"), task.get("started"),
                    task.get("finished"), task.get("result"), task.get("error"),
                    _json(task.get("steps", [])), _json(task.get("chain")),
                    _json(task.get("checkpoint")),
                    1 if task.get("partial") else 0,
                ),
            )

    def load_task(self, task_id: str) -> dict | None:
        row = self._conn().execute(
            "SELECT * FROM tasks WHERE id=?", (task_id,)
        ).fetchone()
        return _row_to_task(row) if row else None

    def list_tasks(self, limit: int = 100) -> list[dict]:
        rows = self._conn().execute(
            "SELECT * FROM tasks ORDER BY created DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_row_to_task(r) for r in rows]

    def delete_task(self, task_id: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
            return cur.rowcount > 0

    def prune_tasks(self, retention_days: int):
        cutoff = dt.datetime.now() - dt.timedelta(days=retention_days)
        cutoff_str = cutoff.isoformat(timespec="seconds")
        with self._tx() as conn:
            conn.execute(
                "DELETE FROM tasks WHERE created < ? AND status NOT IN ('running','queued')",
                (cutoff_str,),
            )

    # ------------------------------------------------------------------ #
    # Messages (conversation history)
    # ------------------------------------------------------------------ #
    def append_message(self, conv_id: str, msg: dict, **extra):
        rec = {"created_at": _now(), **{k: v for k, v in msg.items() if v is not None}, **extra}
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO messages (conv_id, role, content, tool_calls, tool_call_id, name, created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (
                    conv_id,
                    rec.get("role"), rec.get("content"),
                    _json(rec.get("tool_calls")),
                    rec.get("tool_call_id"), rec.get("name"),
                    rec.get("created_at") or rec.get("t") or _now(),
                ),
            )

    def load_conversation(self, conv_id: str) -> list[dict]:
        rows = self._conn().execute(
            "SELECT * FROM messages WHERE conv_id=? ORDER BY id", (conv_id,)
        ).fetchall()
        return [_row_to_msg(r) for r in rows]

    def list_conversations(self, query: str = "", limit: int = 300) -> list[dict]:
        q = (query or "").lower().strip()
        rows = self._conn().execute(
            """SELECT conv_id,
                      MIN(created_at) as started,
                      MAX(created_at) as updated,
                      COUNT(*) as count
               FROM messages
               WHERE role IN ('user','assistant')
               GROUP BY conv_id
               ORDER BY MAX(created_at) DESC
               LIMIT ?""",
            (limit * 3,),  # fetch more, then filter by query
        ).fetchall()
        items = []
        for row in rows:
            cid = row["conv_id"]
            msgs = self.load_conversation(cid)
            said = [m for m in msgs if m.get("role") in ("user", "assistant") and m.get("content")]
            if not said:
                continue
            snippet = ""
            if q:
                hit = next((m for m in said if q in (m.get("content") or "").lower()), None)
                if not hit:
                    continue
                c = hit["content"]
                i = c.lower().index(q)
                snippet = ("…" if i > 40 else "") + c[max(0, i - 40): i + 80] + ("…" if i + 80 < len(c) else "")
            first_user = next((m["content"] for m in said if m["role"] == "user"), said[0]["content"])
            items.append({
                "id": cid,
                "title": first_user[:80] + ("…" if len(first_user) > 80 else ""),
                "started": row["started"] or "",
                "updated": row["updated"] or "",
                "count": len(said),
                "snippet": snippet,
            })
            if len(items) >= limit:
                break
        return items

    def delete_conversation(self, conv_id: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM messages WHERE conv_id=?", (conv_id,))
            return cur.rowcount > 0

    def prune_conversations(self, retention_days: int):
        cutoff = dt.datetime.now() - dt.timedelta(days=retention_days)
        cutoff_str = cutoff.isoformat(timespec="seconds")
        with self._tx() as conn:
            conn.execute(
                """DELETE FROM messages WHERE conv_id IN (
                   SELECT conv_id FROM messages
                   GROUP BY conv_id HAVING MAX(created_at) < ?)""",
                (cutoff_str,),
            )


# ------------------------------------------------------------------ #
# Helpers
# ------------------------------------------------------------------ #
def _json(obj) -> str | None:
    if obj is None:
        return None
    return json.dumps(obj, ensure_ascii=False)


def _row_to_task(row: sqlite3.Row) -> dict:
    d = dict(row)
    for key in ("agent", "steps", "chain", "checkpoint"):
        raw = d.get(key)
        if raw:
            try:
                d[key] = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                pass
    d["partial"] = bool(d.get("partial"))
    return d


def _row_to_msg(row: sqlite3.Row) -> dict:
    d = dict(row)
    raw_tc = d.pop("tool_calls", None)
    if raw_tc:
        try:
            d["tool_calls"] = json.loads(raw_tc)
        except (json.JSONDecodeError, TypeError):
            pass
    d["t"] = d.pop("created_at", None)
    d.pop("id", None)
    d.pop("conv_id", None)
    return {k: v for k, v in d.items() if v is not None}


# ------------------------------------------------------------------ #
# One-time migration from old file-based storage
# ------------------------------------------------------------------ #
def migrate_from_files(data_dir: Path | None = None):
    """Read tasks/*.json and history/*.jsonl into the DB, then rename those dirs."""
    data_dir = data_dir or DATA_DIR
    db = Storage.shared()

    tasks_dir = data_dir / "tasks"
    if tasks_dir.exists():
        migrated = 0
        for p in tasks_dir.glob("*.json"):
            try:
                task = json.loads(p.read_text(encoding="utf-8"))
                if task.get("id"):
                    db.save_task(task)
                    migrated += 1
            except Exception:  # noqa: BLE001
                pass
        if migrated:
            print(f"  Migrated {migrated} task(s) from {tasks_dir}")
        try:
            tasks_dir.rename(data_dir / "tasks.bak")
        except OSError:
            pass

    history_dir = data_dir / "history"
    if history_dir.exists():
        migrated = 0
        for p in history_dir.glob("*.jsonl"):
            conv_id = p.stem
            try:
                for line in p.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                        db.append_message(conv_id, msg)
                        migrated += 1
                    except json.JSONDecodeError:
                        pass
            except Exception:  # noqa: BLE001
                pass
        if migrated:
            print(f"  Migrated {migrated} message(s) from {history_dir}")
        try:
            history_dir.rename(data_dir / "history.bak")
        except OSError:
            pass
