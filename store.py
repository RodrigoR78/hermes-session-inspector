"""Per-session counters in the plugin's own SQLite file. Numbers only."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from typing import Any

MAX_SESSIONS = 1_000
COUNTERS = (
    "turns", "calls", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
    "model_ms", "gen_ms", "gen_tokens", "ttft_ms", "ttft_calls", "tool_ms", "tool_calls",
)
_SCHEMA = f"""CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    {", ".join(f"{name} INTEGER NOT NULL DEFAULT 0" for name in COUNTERS)},
    last_turn_id TEXT,
    max_tokens INTEGER,
    composition TEXT,
    updated_at REAL NOT NULL
)"""


class Store:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=2.0, isolation_level=None)
        try:
            from hermes_sdk.services import configure_sqlite

            configure_sqlite(conn, label="session-inspector.db")
        except ImportError:  # unit tests outside Hermes
            pass
        conn.row_factory = sqlite3.Row
        conn.execute(_SCHEMA)
        return conn

    def add(self, session_id: str, **deltas: int) -> None:
        unknown = set(deltas) - set(COUNTERS)
        if unknown:
            raise ValueError(f"Unknown counters: {sorted(unknown)}")
        names = list(deltas)
        with closing(self._connect()) as conn:
            conn.execute(
                f"INSERT INTO sessions (session_id, updated_at{''.join(', ' + n for n in names)}) "
                f"VALUES (?, ?{', ?' * len(names)}) ON CONFLICT(session_id) DO UPDATE SET "
                f"updated_at = excluded.updated_at{''.join(f', {n} = {n} + excluded.{n}' for n in names)}",
                (session_id, time.time(), *(int(deltas[n]) for n in names)),
            )

    def begin_call(self, session_id: str, turn_id: str | None, composition: dict[str, int],
                   max_tokens: int | None) -> None:
        """Note the request's makeup, and count the turn the first time its id is seen."""
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT last_turn_id FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            new_turn = row is None or (turn_id is not None and row["last_turn_id"] != turn_id)
            conn.execute(
                "INSERT INTO sessions (session_id, updated_at, turns, last_turn_id, max_tokens, composition) "
                "VALUES (?, ?, 1, ?, ?, ?) ON CONFLICT(session_id) DO UPDATE SET updated_at = excluded.updated_at, "
                "turns = turns + ?, last_turn_id = COALESCE(excluded.last_turn_id, last_turn_id), "
                "max_tokens = excluded.max_tokens, composition = excluded.composition",
                (session_id, time.time(), turn_id, max_tokens, json.dumps(composition), int(new_turn)),
            )
            if row is None:
                conn.execute(
                    "DELETE FROM sessions WHERE session_id NOT IN "
                    "(SELECT session_id FROM sessions ORDER BY updated_at DESC LIMIT ?)", (MAX_SESSIONS,))
            conn.execute("COMMIT")

    def grow_composition(self, session_id: str, extra: dict[str, int]) -> None:
        """Add a finished reply to the makeup of the request that produced it."""
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT composition FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            if row is not None and row["composition"]:
                current = json.loads(row["composition"])
                merged = {k: current.get(k, 0) + extra.get(k, 0) for k in {*current, *extra}}
                conn.execute("UPDATE sessions SET composition = ? WHERE session_id = ?",
                             (json.dumps(merged), session_id))
            conn.execute("COMMIT")

    def compacted(self, session_id: str, old_session_id: str | None) -> None:
        """The measured makeup is gone; the running turn may continue under a new session id."""
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            ids = [i for i in (session_id, old_session_id) if i]
            conn.executemany("UPDATE sessions SET composition = NULL WHERE session_id = ?", [(i,) for i in ids])
            if old_session_id and old_session_id != session_id:
                conn.execute(
                    "INSERT OR IGNORE INTO sessions (session_id, last_turn_id, updated_at) "
                    "SELECT ?, last_turn_id, ? FROM sessions WHERE session_id = ?",
                    (session_id, time.time(), old_session_id))
            conn.execute("COMMIT")

    def delete(self, session_ids: Iterable[str]) -> None:
        with closing(self._connect()) as conn:
            conn.executemany("DELETE FROM sessions WHERE session_id = ?", [(i,) for i in session_ids])

    def read(self, session_ids: Iterable[str]) -> dict[str, Any] | None:
        """Counters summed over one conversation's compression chain, oldest id first."""
        ids = list(dict.fromkeys(session_ids))
        if not ids or not self.path.exists():
            return None
        with closing(self._connect()) as conn:
            found = {r["session_id"]: r for r in conn.execute(
                f"SELECT * FROM sessions WHERE session_id IN ({', '.join('?' * len(ids))})", ids)}
        rows = [found[i] for i in ids if i in found]
        if not rows:
            return None
        latest = rows[-1]
        return {
            **{name: sum(r[name] for r in rows) for name in COUNTERS},
            "max_tokens": latest["max_tokens"],
            "composition": json.loads(latest["composition"]) if latest["composition"] else None,
            "updated_at": latest["updated_at"],
        }
