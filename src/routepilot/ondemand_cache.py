"""Dedicated JSON cache and cooperative provider quota gate; never imports data."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import time
from typing import Any


class OnDemandCache:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            existing = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if existing - {"od_cache", "od_gate", "od_leases", "od_flights"}:
                raise ValueError("按需缓存必须使用独立数据库，不能写入现有导入数据数据库")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS od_cache (
                    source_id TEXT NOT NULL, namespace TEXT NOT NULL, query_key TEXT NOT NULL,
                    kind TEXT NOT NULL, fetched_at TEXT NOT NULL, valid_until TEXT NOT NULL,
                    payload TEXT NOT NULL, PRIMARY KEY(source_id,namespace,query_key,kind));
                CREATE TABLE IF NOT EXISTS od_gate (source_id TEXT PRIMARY KEY, next_start REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS od_leases (
                    token TEXT PRIMARY KEY, source_id TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS od_flights (
                    query_key TEXT PRIMARY KEY, token TEXT NOT NULL, expires REAL NOT NULL);
            """)

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def get(self, source: str, namespace: str, key: str, kind: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("SELECT payload FROM od_cache WHERE source_id=? AND namespace=? AND query_key=? AND kind=?",
                             (source, namespace, key, kind)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, source: str, namespace: str, key: str, kind: str, batch: dict[str, Any]) -> None:
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO od_cache VALUES (?,?,?,?,?,?,?)",
                       (source, namespace, key, kind, batch["fetched_at"], batch["valid_until"],
                        json.dumps(batch, ensure_ascii=False, allow_nan=False)))

    def invalidate(self, source: str, namespace: str, key: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM od_cache WHERE source_id=? AND namespace=? AND query_key=?", (source, namespace, key))

    def acquire(self, source: str, token: str, interval: float, concurrency: int,
                lease_seconds: float) -> float:
        """Return delay, or zero with a lease. Shared by processes using THIS cache.

        Reserve actual start time, rather than scheduling future slots (which
        could bunch up after event-loop delays). Adapter transport must enforce
        the declared timeout and cancellation before its lease expires.
        """
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            db.execute("DELETE FROM od_leases WHERE expires <= ?", (now,))
            count = db.execute("SELECT COUNT(*) FROM od_leases WHERE source_id=?", (source,)).fetchone()[0]
            row = db.execute("SELECT next_start FROM od_gate WHERE source_id=?", (source,)).fetchone()
            delay = max(0.0, row[0] - now) if row else 0.0
            if count >= concurrency:
                return max(delay, 0.01)
            if delay > 0:
                return delay
            db.execute("INSERT OR REPLACE INTO od_gate VALUES (?,?)", (source, now + interval))
            db.execute("INSERT INTO od_leases VALUES (?,?,?)", (token, source, now + lease_seconds))
        return 0.0

    def release(self, token: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM od_leases WHERE token=?", (token,))

    def acquire_flight(self, key: str, token: str, seconds: float) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM od_flights WHERE expires <= ?", (time.time(),))
            if db.execute("SELECT 1 FROM od_flights WHERE query_key=?", (key,)).fetchone():
                return False
            db.execute("INSERT INTO od_flights VALUES (?,?,?)", (key, token, time.time() + seconds))
        return True

    def release_flight(self, token: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM od_flights WHERE token=?", (token,))
