"""Durable outbox for edge events.

Booths sit on warehouse Wi-Fi that drops regularly. Every event is written to a
local SQLite outbox first and only removed once the server acknowledges it.

* network errors / 5xx  -> retried with exponential backoff
* 4xx (bad payload)      -> retried a few times, then *parked* so one broken
                            event cannot block the queue behind it
* events carry a client-generated ``event_uid`` so the server can de-duplicate
  retries (at-least-once delivery, idempotent ingestion).
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_uid TEXT UNIQUE NOT NULL,
    payload TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt REAL NOT NULL DEFAULT 0,
    parked INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS outbox_state (
    key TEXT PRIMARY KEY,
    value REAL NOT NULL
);
"""


class TransientError(Exception):
    """Network failure or 5xx: worth retrying."""


class PermanentError(Exception):
    """4xx: the payload itself is rejected."""


@dataclass
class DrainStats:
    sent: int = 0
    retried: int = 0
    parked: int = 0


class Outbox:
    def __init__(
        self,
        path: str = ":memory:",
        base_delay: float = 1.0,
        max_delay: float = 300.0,
        max_permanent_attempts: int = 3,
        clock: Callable[[], float] = time.time,
    ):
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.max_permanent_attempts = max_permanent_attempts
        self.clock = clock

    def enqueue(self, event: dict) -> str:
        event = dict(event)
        event.setdefault("event_uid", str(uuid.uuid4()))
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO outbox (event_uid, payload) VALUES (?, ?)",
                (event["event_uid"], json.dumps(event)),
            )
        return event["event_uid"]

    def pending(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM outbox WHERE parked = 0").fetchone()[0]

    def parked(self) -> list[dict]:
        rows = self.db.execute("SELECT payload, last_error FROM outbox WHERE parked = 1")
        return [{**json.loads(p), "_error": e} for p, e in rows]

    def _blocked_until(self) -> float:
        row = self.db.execute("SELECT value FROM outbox_state WHERE key='blocked_until'").fetchone()
        return row[0] if row else 0.0

    def _backoff(self, attempts: int) -> float:
        return min(self.max_delay, self.base_delay * 2 ** (attempts - 1))

    def drain(self, send: Callable[[dict], None], limit: int = 100) -> DrainStats:
        """Send due events in FIFO order. ``send`` raises on failure."""
        stats = DrainStats()
        now = self.clock()
        if now < self._blocked_until():
            return stats  # the link is down: the whole queue waits, order is preserved
        rows = self.db.execute(
            "SELECT id, payload, attempts FROM outbox WHERE parked = 0 AND next_attempt <= ? "
            "ORDER BY id LIMIT ?",
            (now, limit),
        ).fetchall()
        for row_id, payload, attempts in rows:
            try:
                send(json.loads(payload))
            except TransientError as exc:
                attempts += 1
                with self.db:
                    self.db.execute(
                        "UPDATE outbox SET attempts=?, last_error=? WHERE id=?",
                        (attempts, str(exc), row_id),
                    )
                    self.db.execute(
                        "INSERT OR REPLACE INTO outbox_state (key, value) VALUES ('blocked_until', ?)",
                        (now + self._backoff(attempts),),
                    )
                stats.retried += 1
                break  # network is down: keep order, stop hammering
            except PermanentError as exc:
                attempts += 1
                park = attempts >= self.max_permanent_attempts
                with self.db:
                    self.db.execute(
                        "UPDATE outbox SET attempts=?, next_attempt=?, parked=?, last_error=? "
                        "WHERE id=?",
                        (attempts, now + self._backoff(attempts), int(park), str(exc), row_id),
                    )
                if park:
                    stats.parked += 1
                else:
                    stats.retried += 1
            else:
                with self.db:
                    self.db.execute("DELETE FROM outbox WHERE id=?", (row_id,))
                stats.sent += 1
        return stats
