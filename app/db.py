"""Persistence sederhana berbasis SQLite untuk sesi & pesan.

Skema:
- sessions(id, title, created_at, updated_at)
- messages(id, session_id, role, content, tool_calls, tool_call_id, created_at)

Pesan disimpan dalam format yang siap dikirim kembali ke model OpenAI-compatible:
- role: "user" | "assistant" | "tool"
- content: teks (boleh kosong untuk assistant yang hanya memanggil tools)
- tool_calls: JSON list (hanya untuk assistant) — sesuai skema OpenAI
- tool_call_id: string (hanya untuk role=tool, mengacu ke tool_call yang dijawab)
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from typing import Iterator, Optional

from . import config

DB_PATH = config.PROJECT_ROOT / "data" / "minikiro.db"


def _init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id            TEXT PRIMARY KEY,
                title         TEXT NOT NULL,
                created_at    REAL NOT NULL,
                updated_at    REAL NOT NULL,
                system_prompt TEXT
            );
            CREATE TABLE IF NOT EXISTS messages (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id    TEXT NOT NULL,
                role          TEXT NOT NULL,
                content       TEXT,
                tool_calls    TEXT,
                tool_call_id  TEXT,
                created_at    REAL NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_messages_session
                ON messages(session_id, id);
            """
        )
        # Migrasi: tambahkan kolom system_prompt jika DB lama (dari Sprint 3)
        cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()
        }
        if "system_prompt" not in cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN system_prompt TEXT")


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------
def create_session(title: str = "Chat baru") -> dict:
    sid = uuid.uuid4().hex
    now = time.time()
    with _connect() as c:
        c.execute(
            "INSERT INTO sessions (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (sid, title, now, now),
        )
    return {"id": sid, "title": title, "created_at": now, "updated_at": now}


def get_session(session_id: str) -> Optional[dict]:
    with _connect() as c:
        row = c.execute(
            "SELECT id, title, created_at, updated_at, system_prompt "
            "FROM sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
    return dict(row) if row else None


def list_sessions() -> list[dict]:
    with _connect() as c:
        rows = c.execute(
            "SELECT id, title, created_at, updated_at FROM sessions ORDER BY updated_at DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def delete_session(session_id: str) -> bool:
    with _connect() as c:
        cur = c.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
    return cur.rowcount > 0


def rename_session(session_id: str, title: str) -> bool:
    with _connect() as c:
        cur = c.execute(
            "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
            (title, time.time(), session_id),
        )
    return cur.rowcount > 0


def set_system_prompt(session_id: str, prompt: Optional[str]) -> bool:
    """Setel system prompt khusus untuk sesi. Pass None untuk reset ke default."""
    with _connect() as c:
        cur = c.execute(
            "UPDATE sessions SET system_prompt = ?, updated_at = ? WHERE id = ?",
            (prompt, time.time(), session_id),
        )
    return cur.rowcount > 0


def touch_session(session_id: str) -> None:
    with _connect() as c:
        c.execute(
            "UPDATE sessions SET updated_at = ? WHERE id = ?",
            (time.time(), session_id),
        )


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------
def add_message(session_id: str, message: dict) -> None:
    """Simpan satu pesan format OpenAI ke DB."""
    role = message["role"]
    content = message.get("content")
    tool_calls = message.get("tool_calls")
    tool_call_id = message.get("tool_call_id")
    with _connect() as c:
        c.execute(
            "INSERT INTO messages (session_id, role, content, tool_calls, tool_call_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                session_id,
                role,
                content,
                json.dumps(tool_calls, ensure_ascii=False) if tool_calls else None,
                tool_call_id,
                time.time(),
            ),
        )
        c.execute(
            "UPDATE sessions SET updated_at = ? WHERE id = ?",
            (time.time(), session_id),
        )


def add_messages(session_id: str, messages: list[dict]) -> None:
    for m in messages:
        add_message(session_id, m)


def list_messages(session_id: str) -> list[dict]:
    """Kembalikan pesan dalam format OpenAI siap dikirim ke model."""
    with _connect() as c:
        rows = c.execute(
            "SELECT role, content, tool_calls, tool_call_id FROM messages "
            "WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
    out: list[dict] = []
    for r in rows:
        msg: dict = {"role": r["role"]}
        if r["content"] is not None:
            msg["content"] = r["content"]
        if r["tool_calls"]:
            msg["tool_calls"] = json.loads(r["tool_calls"])
            # OpenAI tetap memerlukan key content (boleh None) saat ada tool_calls
            msg.setdefault("content", None)
        if r["tool_call_id"]:
            msg["tool_call_id"] = r["tool_call_id"]
        out.append(msg)
    return out


def message_count(session_id: str) -> int:
    with _connect() as c:
        row = c.execute(
            "SELECT COUNT(*) AS n FROM messages WHERE session_id = ?",
            (session_id,),
        ).fetchone()
    return row["n"]


# Inisialisasi DB saat modul diimpor
_init_db()
