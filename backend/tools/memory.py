"""
backend/tools/memory.py

What Angizo remembers about each project, kept across restarts.

Every command you give, every answer Angizo speaks, and every thing it notices on its own
(an error, a change made outside the editor, a commit) is written down as one short line,
per project. When you ask something, the recent lines go to the planner, so "commit those",
"explain that error" or "push it" mean what you meant. When VS Code opens again, the
greeting can say where you left off.

Only the sentences that were already said or typed are kept, never code or file contents.
Lines older than RETENTION_DAYS go, and each project keeps at most MAX_PER_PROJECT.

Stored in SQLite: ~/.angizo/memory.db, or ANGIZO_MEMORY_DB. ANGIZO_MEMORY=off keeps nothing.
"Forget" (the angizo.forgetMemory command) deletes one project's lines.
"""

import contextlib
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger("angizo.memory")

RETENTION_DAYS = 30
MAX_PER_PROJECT = 500
PROMPT_TURNS = 12               # lines shown to the planner
PROMPT_MAX_AGE_S = 6 * 3600     # older lines are a past session, not "this conversation"
LINE_MAX_CHARS = 400

YOU, ANGIZO, NOTICED = "you", "angizo", "noticed"
LABEL = {YOU: "You", ANGIZO: "Angizo", NOTICED: "Noticed"}


@dataclass
class Turn:
    at: float
    role: str
    text: str
    kind: str = ""


def project_key(path: str) -> str:
    """One key per project folder, whatever the case or slashes VS Code sent."""
    if not path:
        return ""
    key = os.path.normpath(os.path.abspath(path))
    return key.lower() if os.name == "nt" else key


class Memory:
    def __init__(self, path: Optional[str] = None):
        self.enabled = os.getenv("ANGIZO_MEMORY", "on").strip().lower() not in ("off", "0", "false", "no")
        self.path = path or os.getenv("ANGIZO_MEMORY_DB") or str(Path.home() / ".angizo" / "memory.db")
        self._lock = threading.Lock()
        self._ready = False

    # ── Storage ──────────────────────────────────────────────────────────────

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5)
        if not self._ready:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            conn.execute("PRAGMA journal_mode=WAL")  # several windows (sessions) write at once
            conn.execute("""CREATE TABLE IF NOT EXISTS turns (
                                id INTEGER PRIMARY KEY AUTOINCREMENT,
                                project TEXT NOT NULL,
                                at REAL NOT NULL,
                                role TEXT NOT NULL,
                                kind TEXT NOT NULL DEFAULT '',
                                text TEXT NOT NULL)""")
            conn.execute("CREATE INDEX IF NOT EXISTS turns_by_project ON turns (project, at)")
            conn.commit()
            self._ready = True
        return conn

    @contextlib.contextmanager
    def _db(self):
        """One connection for one operation: committed, then closed, under the lock."""
        with self._lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()

    def add(self, project: str, role: str, text: str, kind: str = "") -> None:
        """Write one line. Never raises: memory must not break a command."""
        text = " ".join((text or "").split())[:LINE_MAX_CHARS]
        key = project_key(project)
        if not (self.enabled and key and text):
            return
        try:
            with self._db() as conn:
                conn.execute("INSERT INTO turns (project, at, role, kind, text) VALUES (?, ?, ?, ?, ?)",
                             (key, time.time(), role, kind, text))
                self._prune(conn, key)
        except Exception as e:
            logger.warning(f"[Memory] Could not save a line: {e}")

    def _prune(self, conn: sqlite3.Connection, key: str) -> None:
        conn.execute("DELETE FROM turns WHERE at < ?", (time.time() - RETENTION_DAYS * 86400,))
        conn.execute("""DELETE FROM turns WHERE project = ? AND id NOT IN
                        (SELECT id FROM turns WHERE project = ? ORDER BY at DESC, id DESC LIMIT ?)""",
                     (key, key, MAX_PER_PROJECT))

    def recent(self, project: str, limit: int = PROMPT_TURNS, max_age_s: Optional[float] = None) -> list[Turn]:
        """The latest lines of a project, oldest first."""
        key = project_key(project)
        if not (self.enabled and key):
            return []
        since = time.time() - max_age_s if max_age_s else 0.0
        try:
            with self._db() as conn:
                rows = conn.execute("""SELECT at, role, text, kind FROM turns WHERE project = ? AND at >= ?
                                       ORDER BY at DESC, id DESC LIMIT ?""", (key, since, limit)).fetchall()
        except Exception as e:
            logger.warning(f"[Memory] Could not read: {e}")
            return []
        return [Turn(at, role, text, kind) for at, role, text, kind in reversed(rows)]

    def forget(self, project: Optional[str] = None) -> int:
        """Delete one project's lines (or everything); returns how many went."""
        if not self.enabled:
            return 0
        try:
            with self._db() as conn:
                if project is None:
                    return conn.execute("DELETE FROM turns").rowcount
                return conn.execute("DELETE FROM turns WHERE project = ?", (project_key(project),)).rowcount
        except Exception as e:
            logger.warning(f"[Memory] Could not forget: {e}")
            return 0

    # ── What the rest of Angizo reads ────────────────────────────────────────

    def conversation(self, project: str) -> str:
        """The recent lines as plain text for the planner, or "" when there are none."""
        turns = self.recent(project, PROMPT_TURNS, PROMPT_MAX_AGE_S)
        return "\n".join(f"{LABEL.get(t.role, t.role)}: {t.text}" for t in turns)

    def last_request(self, project: str, before: float) -> Optional[Turn]:
        """The last thing you asked in this project before `before` (an earlier session)."""
        for turn in reversed(self.recent(project, 50)):
            if turn.role == YOU and turn.at < before:
                return turn
        return None


memory = Memory()
