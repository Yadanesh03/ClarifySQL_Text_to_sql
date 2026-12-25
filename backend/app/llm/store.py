"""Disk cache of LLM replies and a log of every request, in one SQLite file.

The request log is what the rate limiter reads, so the limits hold across processes and restarts. Limits belong to an API key,
so every request is logged under a fingerprint of its key; the cache is shared.
"""

import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.config import ModelConfig
from app.llm.errors import QuotaExhausted

PACIFIC = ZoneInfo("America/Los_Angeles")  # Gemini daily quotas reset at midnight Pacific time
WINDOW_S = 60.0

TABLES = """
CREATE TABLE IF NOT EXISTS replies (key TEXT PRIMARY KEY, reply TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY, model TEXT NOT NULL, at REAL NOT NULL, tokens INTEGER NOT NULL, status TEXT NOT NULL,
    account TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS requests_by_model ON requests (model, at);
"""


class Store:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, account: str = ""):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path, self.clock, self.sleep, self.account = path, clock, sleep, account
        with self._connect() as db:
            db.executescript(TABLES)
            if not any(column[1] == "account" for column in db.execute("PRAGMA table_info(requests)")):
                db.execute("ALTER TABLE requests ADD COLUMN account TEXT NOT NULL DEFAULT ''")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            yield db
        finally:
            db.close()

    # Cache

    def get_reply(self, key: str) -> dict | None:
        with self._connect() as db:
            row = db.execute("SELECT reply FROM replies WHERE key = ?", [key]).fetchone()
        return json.loads(row[0]) if row else None

    def put_reply(self, key: str, reply: dict) -> None:
        with self._connect() as db:
            db.execute("INSERT OR REPLACE INTO replies VALUES (?, ?)", [key, json.dumps(reply)])

    # Rate limits

    def day_start(self) -> float:
        now = datetime.fromtimestamp(self.clock(), PACIFIC)
        return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    def reset_time(self) -> datetime:
        """When the daily quota resets, in the computer's own time zone."""
        today = datetime.fromtimestamp(self.clock(), PACIFIC).date()
        midnight = datetime.combine(today + timedelta(days=1), datetime.min.time(), PACIFIC)
        return midnight.astimezone()

    def remaining_today(self, model: str, limits: ModelConfig) -> int:
        with self._connect() as db:
            return self._remaining(db, model, limits)

    def _remaining(self, db, model: str, limits: ModelConfig) -> int:
        used, exhausted = db.execute(
            "SELECT count(*), coalesce(sum(status = 'daily_limit'), 0) FROM requests "
            "WHERE model = ? AND account = ? AND at >= ?", [model, self.account, self.day_start()]).fetchone()
        return 0 if exhausted else max(0, limits.rpd - used)

    def acquire(self, model: str, limits: ModelConfig, tokens: int) -> int:
        """Wait until a request of this size fits the limits, record it and return its ID."""
        while True:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")  # one process at a time decides
                try:
                    if self._remaining(db, model, limits) == 0:
                        raise QuotaExhausted(model, self.reset_time())
                    wait = self._wait(db, model, limits, tokens)
                    if wait <= 0:
                        return db.execute("INSERT INTO requests (model, account, at, tokens, status) VALUES (?, ?, ?, ?, 'sent')",
                                          [model, self.account, self.clock(), tokens]).lastrowid
                finally:
                    db.execute("COMMIT")
            self.sleep(wait)

    def _wait(self, db, model: str, limits: ModelConfig, tokens: int) -> float:
        now = self.clock()
        recent = db.execute("SELECT at, tokens FROM requests WHERE model = ? AND account = ? AND at > ? ORDER BY at",
                            [model, self.account, now - WINDOW_S]).fetchall()
        requests, used, wait = len(recent), sum(size for _, size in recent), 0.0
        for at, size in recent:
            if requests < limits.rpm and used + tokens <= limits.tpm:
                break
            # Not yet: wait until this one, the oldest left, is more than a minute old.
            requests, used, wait = requests - 1, used - size, at + WINDOW_S - now + 0.05
        return wait

    def finish(self, request_id: int, status: str, tokens: int | None = None) -> None:
        with self._connect() as db:
            db.execute("UPDATE requests SET status = ?, tokens = coalesce(?, tokens) WHERE id = ?",
                       [status, tokens, request_id])
