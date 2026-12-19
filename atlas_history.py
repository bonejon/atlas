"""
Conversation history, backed by SQLite via atlas_storage.

Public API is unchanged from the JSONL version; callers need no edits.
"""

import datetime as dt
import os
import secrets
import threading
import time
from pathlib import Path

import atlas_storage

DATA_DIR = Path(os.getenv("ATLAS_HOME", Path.home() / ".atlas"))
RETENTION_DAYS = int(os.getenv("ATLAS_HISTORY_DAYS", "90"))
API_KEYS = ("role", "content", "tool_calls", "tool_call_id")


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


class HistoryStore:
    def __init__(self):
        self._db = atlas_storage.Storage.shared()
        self.lock = threading.Lock()
        self.current_id: str | None = None
        self.prune()
        threading.Thread(target=self._daily_prune, daemon=True).start()

    # -- writing -------------------------------------------------------------
    def new_conversation(self):
        self.current_id = None

    def append(self, msg: dict, **extra):
        with self.lock:
            if self.current_id is None:
                self.current_id = (dt.datetime.now().strftime("%Y%m%d-%H%M%S")
                                   + "-" + secrets.token_hex(2))
            self._db.append_message(self.current_id, msg, **extra)

    # -- reading -------------------------------------------------------------
    def load(self, conv_id: str) -> list[dict]:
        return self._db.load_conversation(conv_id)

    @staticmethod
    def to_api(records: list[dict]) -> list[dict]:
        return [{k: r[k] for k in API_KEYS if k in r} for r in records]

    def resume(self, conv_id: str) -> list[dict]:
        records = self._db.load_conversation(conv_id)
        if records:
            self.current_id = conv_id
        return records

    def delete(self, conv_id: str) -> bool:
        ok = self._db.delete_conversation(conv_id)
        if ok and self.current_id == conv_id:
            self.current_id = None
        return ok

    def list(self, query: str = "", limit: int = 300) -> list[dict]:
        items = self._db.list_conversations(query, limit)
        for item in items:
            item["current"] = item["id"] == self.current_id
        return items

    # -- retention -----------------------------------------------------------
    def prune(self) -> int:
        self._db.prune_conversations(RETENTION_DAYS)
        return 0  # count not tracked (SQLite handles it atomically)

    def _daily_prune(self):
        while True:
            time.sleep(6 * 3600)
            try:
                self.prune()
            except OSError:
                pass

    # -- tool for the assistant ------------------------------------------------
    def search_tool(self, query: str = "", days: int = 30) -> str:
        since = dt.datetime.now() - dt.timedelta(days=max(1, min(int(days), RETENTION_DAYS)))
        q = (query or "").lower().strip()
        lines = []
        for item in self.list():
            if item["id"] == self.current_id:
                continue
            updated_str = item.get("updated", "")
            if updated_str:
                try:
                    if dt.datetime.fromisoformat(updated_str) < since:
                        continue
                except ValueError:
                    pass
            taken = 0
            for r in self._db.load_conversation(item["id"]):
                if r.get("role") not in ("user", "assistant") or not r.get("content"):
                    continue
                if q and q not in r["content"].lower():
                    continue
                who = "User" if r["role"] == "user" else "You"
                t = (r.get("t") or "")[:16].replace("T", " ")
                lines.append(f"[{t}] {who}: {r['content'][:200]}")
                taken += 1
                if not q and taken >= 6:
                    break
            if len(lines) >= 40:
                break
        if not lines:
            return "No matching past conversations." if q else "No earlier conversations in that period."
        return "\n".join(lines[:40])


TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "search_history",
        "description": ("Look through earlier conversations with the user (kept for "
                        f"{RETENTION_DAYS} days). Use when they refer to something discussed before. "
                        "Leave query empty to see what was discussed recently."),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "word or phrase to look for"},
            "days": {"type": "integer", "description": "how many days back to look (default 30)"},
        }},
    },
}
