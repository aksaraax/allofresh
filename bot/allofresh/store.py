"""SQLite persistence for accounts and job history."""
from __future__ import annotations

import csv
import json
import os
import time
from typing import Any

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    phone TEXT PRIMARY KEY,
    customer_id INTEGER,
    token TEXT,
    identity TEXT NOT NULL,
    store_code TEXT,
    proxy TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    last_error TEXT,
    order_ref TEXT,
    last_login_at REAL,
    last_auth_id TEXT,
    session TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    phone TEXT,
    mode TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    cost INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at REAL NOT NULL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_accounts_created ON accounts(created_at);
"""


class Store:
    def __init__(self, path: str):
        self.path = path
        self._db: aiosqlite.Connection | None = None

    async def open(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self._db = await aiosqlite.connect(self.path)
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA journal_mode=WAL")
        await self._db.execute("PRAGMA busy_timeout=5000")
        await self._db.executescript(SCHEMA)
        await self._migrate()
        await self._db.commit()

    async def _migrate(self) -> None:
        cur = await self._db.execute("PRAGMA table_info(accounts)")
        existing = {row["name"] for row in await cur.fetchall()}
        for column, ddl in (
            ("order_ref", "TEXT"),
            ("last_login_at", "REAL"),
            ("last_auth_id", "TEXT"),
            ("session", "TEXT"),
        ):
            if column not in existing:
                await self._db.execute(f"ALTER TABLE accounts ADD COLUMN {column} {ddl}")

    async def close(self) -> None:
        if self._db:
            await self._db.close()
            self._db = None

    @staticmethod
    def _decode(row: aiosqlite.Row | None) -> dict | None:
        if row is None:
            return None
        data = dict(row)
        for key in ("identity", "session"):
            if data.get(key):
                try:
                    data[key] = json.loads(data[key])
                except ValueError:
                    data[key] = None
        return data

    async def save_account(self, account: dict[str, Any]) -> None:
        now = time.time()
        created = account.get("created_at") or now
        await self._db.execute(
            """INSERT INTO accounts(phone, customer_id, token, identity, store_code, proxy, status,
                                    created_at, updated_at, last_error, order_ref, last_login_at, last_auth_id, session)
               VALUES(?,?,?,?,?,?,'active',?,?,NULL,?,NULL,?,?)
               ON CONFLICT(phone) DO UPDATE SET
                 customer_id=COALESCE(excluded.customer_id, accounts.customer_id),
                 token=COALESCE(excluded.token, accounts.token),
                 identity=excluded.identity, store_code=excluded.store_code, proxy=excluded.proxy, status='active',
                 updated_at=excluded.updated_at, last_error=NULL,
                 order_ref=COALESCE(excluded.order_ref, accounts.order_ref),
                 last_auth_id=COALESCE(excluded.last_auth_id, accounts.last_auth_id),
                 session=COALESCE(excluded.session, accounts.session)""",
            (
                account["phone"],
                account.get("customer_id"),
                account.get("token"),
                json.dumps(account["identity"]),
                account.get("store_code"),
                account.get("proxy"),
                created,
                now,
                account.get("order_ref"),
                account.get("last_auth_id"),
                json.dumps(account["session"]) if account.get("session") else None,
            ),
        )
        await self._db.commit()

    async def update_token(
        self, phone: str, token: str, *, session: dict | None, auth_id: str | None, customer_id: int | None = None
    ) -> None:
        await self._db.execute(
            "UPDATE accounts SET token=?, session=?, last_auth_id=?, last_login_at=?, updated_at=?, status='active', last_error=NULL, customer_id=COALESCE(?, customer_id) WHERE phone=?",
            (token, json.dumps(session) if session else None, auth_id, time.time(), time.time(), customer_id, phone),
        )
        await self._db.commit()

    async def get_account(self, phone: str) -> dict | None:
        cur = await self._db.execute("SELECT * FROM accounts WHERE phone=?", (phone,))
        return self._decode(await cur.fetchone())

    async def set_account_error(self, phone: str, error: str, status: str = "error") -> None:
        await self._db.execute(
            "UPDATE accounts SET status=?, last_error=?, updated_at=? WHERE phone=?",
            (status, error[:500], time.time(), phone),
        )
        await self._db.commit()

    async def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for status in ("active", "error"):
            cur = await self._db.execute("SELECT COUNT(*) FROM accounts WHERE status=?", (status,))
            out[status] = (await cur.fetchone())[0]
        cur = await self._db.execute("SELECT COUNT(*) FROM jobs")
        out["jobs"] = (await cur.fetchone())[0]
        return out

    async def all_accounts(self) -> list[dict]:
        cur = await self._db.execute("SELECT * FROM accounts ORDER BY created_at DESC")
        return [self._decode(row) for row in await cur.fetchall()]  # type: ignore[list-item]

    async def recent_accounts(self, since: float) -> list[dict]:
        cur = await self._db.execute("SELECT * FROM accounts WHERE created_at >= ? ORDER BY created_at ASC", (since,))
        return [self._decode(row) for row in await cur.fetchall()]  # type: ignore[list-item]

    async def export_csv(self, path: str) -> int:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        rows = await self.all_accounts()
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(
                ["phone", "customer_id", "token", "status", "store_code", "proxy", "created_at", "last_login_at", "order_ref", "last_error"]
            )
            for row in rows:
                writer.writerow(
                    [
                        row["phone"],
                        row["customer_id"],
                        row["token"],
                        row["status"],
                        row["store_code"],
                        row["proxy"],
                        time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row["created_at"])),
                        time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row["last_login_at"])) if row["last_login_at"] else "",
                        row["order_ref"],
                        row["last_error"],
                    ]
                )
        return len(rows)

    async def log_job(self, phone: str | None, mode: str, status: str, attempts: int, cost: int, error: str | None) -> int:
        now = time.time()
        cur = await self._db.execute(
            "INSERT INTO jobs(phone, mode, status, attempts, cost, error, created_at, finished_at) VALUES(?,?,?,?,?,?,?,?)",
            (phone, mode, status, attempts, cost, (error or "")[:500], now, now),
        )
        await self._db.commit()
        return cur.lastrowid
