"""SQLite persistence for accounts and job history.

Tokens may be encrypted at rest with a Fernet key (see ``Store(cipher=...)``);
encrypted values carry an ``enc:`` prefix so plaintext rows written by older
versions still decode.
"""
from __future__ import annotations

import csv
import json
import os
import time
from typing import Any

import aiosqlite

ENC_PREFIX = "enc:"

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    phone TEXT PRIMARY KEY,
    customer_id INTEGER,
    token TEXT,
    refresh_token TEXT,
    token_expires_at REAL,
    identity TEXT NOT NULL,
    firstname TEXT,
    lastname TEXT,
    address TEXT,
    store_code TEXT,
    proxy TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    health TEXT,
    health_at REAL,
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
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at);
"""

# Columns added after the first release; _migrate backfills them on open.
_ADDED_COLUMNS = (
    ("refresh_token", "TEXT"),
    ("token_expires_at", "REAL"),
    ("firstname", "TEXT"),
    ("lastname", "TEXT"),
    ("address", "TEXT"),
    ("health", "TEXT"),
    ("health_at", "REAL"),
    ("order_ref", "TEXT"),
    ("last_login_at", "REAL"),
    ("last_auth_id", "TEXT"),
    ("session", "TEXT"),
)


class Store:
    def __init__(self, path: str, *, cipher: Any | None = None):
        self.path = path
        self.cipher = cipher  # a cryptography Fernet, or None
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
        for column, ddl in _ADDED_COLUMNS:
            if column not in existing:
                await self._db.execute(f"ALTER TABLE accounts ADD COLUMN {column} {ddl}")

    async def close(self) -> None:
        if self._db:
            await self._db.close()
            self._db = None

    # -- encryption --------------------------------------------------------
    def _enc(self, value: str | None) -> str | None:
        if not value or not self.cipher:
            return value
        return ENC_PREFIX + self.cipher.encrypt(value.encode("utf-8")).decode("ascii")

    def _dec(self, value: str | None) -> str | None:
        if not value or not isinstance(value, str) or not value.startswith(ENC_PREFIX):
            return value
        if not self.cipher:
            return None  # encrypted but no key available
        try:
            return self.cipher.decrypt(value[len(ENC_PREFIX):].encode("ascii")).decode("utf-8")
        except Exception:
            return None

    def _decode(self, row: aiosqlite.Row | None) -> dict | None:
        if row is None:
            return None
        data = dict(row)
        for key in ("identity", "session", "address"):
            if data.get(key):
                try:
                    data[key] = json.loads(data[key])
                except (ValueError, TypeError):
                    data[key] = None
        for key in ("token", "refresh_token"):
            if data.get(key):
                data[key] = self._dec(data[key])
        return data

    # -- writes ------------------------------------------------------------
    async def save_account(self, account: dict[str, Any]) -> None:
        now = time.time()
        created = account.get("created_at") or now
        await self._db.execute(
            """INSERT INTO accounts(phone, customer_id, token, refresh_token, token_expires_at, identity,
                                    firstname, lastname, address, store_code, proxy, status,
                                    created_at, updated_at, last_error, order_ref, last_login_at, last_auth_id, session)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,'active',?,?,NULL,?,NULL,?,?)
               ON CONFLICT(phone) DO UPDATE SET
                 customer_id=COALESCE(excluded.customer_id, accounts.customer_id),
                 token=COALESCE(excluded.token, accounts.token),
                 refresh_token=COALESCE(excluded.refresh_token, accounts.refresh_token),
                 token_expires_at=COALESCE(excluded.token_expires_at, accounts.token_expires_at),
                 identity=excluded.identity,
                 firstname=COALESCE(excluded.firstname, accounts.firstname),
                 lastname=COALESCE(excluded.lastname, accounts.lastname),
                 address=COALESCE(excluded.address, accounts.address),
                 store_code=excluded.store_code, proxy=excluded.proxy, status='active',
                 updated_at=excluded.updated_at, last_error=NULL,
                 order_ref=COALESCE(excluded.order_ref, accounts.order_ref),
                 last_auth_id=COALESCE(excluded.last_auth_id, accounts.last_auth_id),
                 session=COALESCE(excluded.session, accounts.session)""",
            (
                account["phone"],
                account.get("customer_id"),
                self._enc(account.get("token")),
                self._enc(account.get("refresh_token")),
                account.get("token_expires_at"),
                json.dumps(account["identity"]),
                account.get("firstname"),
                account.get("lastname"),
                json.dumps(account["address"]) if account.get("address") else None,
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
        self,
        phone: str,
        token: str,
        *,
        session: dict | None = None,
        auth_id: str | None = None,
        customer_id: int | None = None,
        refresh_token: str | None = None,
        expires_at: float | None = None,
    ) -> None:
        await self._db.execute(
            """UPDATE accounts SET token=?, session=COALESCE(?, session), last_auth_id=COALESCE(?, last_auth_id),
                 refresh_token=COALESCE(?, refresh_token), token_expires_at=COALESCE(?, token_expires_at),
                 last_login_at=?, updated_at=?, status='active', last_error=NULL,
                 customer_id=COALESCE(?, customer_id) WHERE phone=?""",
            (
                self._enc(token),
                json.dumps(session) if session else None,
                auth_id,
                self._enc(refresh_token),
                expires_at,
                time.time(),
                time.time(),
                customer_id,
                phone,
            ),
        )
        await self._db.commit()

    async def set_account_error(self, phone: str, error: str, status: str = "error") -> None:
        await self._db.execute(
            "UPDATE accounts SET status=?, last_error=?, updated_at=? WHERE phone=?",
            (status, error[:500], time.time(), phone),
        )
        await self._db.commit()

    async def set_health(self, phone: str, health: str) -> None:
        await self._db.execute(
            "UPDATE accounts SET health=?, health_at=? WHERE phone=?",
            (health, time.time(), phone),
        )
        await self._db.commit()

    async def set_address(self, phone: str, address: dict) -> None:
        await self._db.execute(
            "UPDATE accounts SET address=?, updated_at=? WHERE phone=?",
            (json.dumps(address), time.time(), phone),
        )
        await self._db.commit()

    # -- reads -------------------------------------------------------------
    async def get_account(self, phone: str) -> dict | None:
        cur = await self._db.execute("SELECT * FROM accounts WHERE phone=?", (phone,))
        return self._decode(await cur.fetchone())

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

    async def accounts_with_token(self) -> list[dict]:
        cur = await self._db.execute(
            "SELECT * FROM accounts WHERE token IS NOT NULL AND status='active' ORDER BY created_at ASC"
        )
        return [self._decode(row) for row in await cur.fetchall()]  # type: ignore[list-item]

    async def expiring_accounts(self, before: float) -> list[dict]:
        """Active accounts whose token expires before ``before`` (unknown expiry included)."""
        cur = await self._db.execute(
            """SELECT * FROM accounts WHERE token IS NOT NULL AND status='active'
                 AND (token_expires_at IS NULL OR token_expires_at <= ?) ORDER BY token_expires_at ASC""",
            (before,),
        )
        return [self._decode(row) for row in await cur.fetchall()]  # type: ignore[list-item]

    async def held_order_refs(self, since: float) -> list[tuple[str, str]]:
        """(phone, order_ref) pairs with a live hold, for crash recovery."""
        cur = await self._db.execute(
            "SELECT phone, order_ref FROM accounts WHERE order_ref IS NOT NULL AND created_at >= ?",
            (since,),
        )
        return [(row["phone"], row["order_ref"]) for row in await cur.fetchall()]

    # -- metrics -----------------------------------------------------------
    async def metrics(self, window: float = 86400.0) -> dict:
        db = self._db
        now = time.time()
        out: dict[str, Any] = {}
        cur = await db.execute("SELECT COUNT(*), COALESCE(SUM(cost),0) FROM jobs")
        total, spent = await cur.fetchone()
        out["jobs_total"] = total
        out["spent_total"] = spent
        by_status: dict[str, int] = {}
        cur = await db.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status")
        for status, n in await cur.fetchall():
            by_status[status] = n
        out["by_status"] = by_status
        by_mode: dict[str, int] = {}
        cur = await db.execute("SELECT mode, COUNT(*) FROM jobs GROUP BY mode")
        for mode, n in await cur.fetchall():
            by_mode[mode] = n
        out["by_mode"] = by_mode
        success = by_status.get("success", 0)
        out["success"] = success
        out["failed"] = by_status.get("failed", 0)
        out["success_rate"] = (success / total) if total else 0.0
        cur = await db.execute("SELECT COALESCE(SUM(cost),0) FROM jobs WHERE status='success'")
        success_cost = (await cur.fetchone())[0]
        out["cost_per_success"] = (success_cost / success) if success else 0
        cur = await db.execute("SELECT COUNT(*) FROM jobs WHERE error LIKE '%otp_timeout%'")
        out["otp_timeouts"] = (await cur.fetchone())[0]
        cur = await db.execute("SELECT COUNT(*) FROM jobs WHERE created_at >= ?", (now - window,))
        out["jobs_window"] = (await cur.fetchone())[0]
        cur = await db.execute("SELECT COUNT(*) FROM accounts")
        out["accounts"] = (await cur.fetchone())[0]
        return out

    # -- export ------------------------------------------------------------
    async def export_csv(self, path: str) -> int:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        rows = await self.all_accounts()
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(
                [
                    "phone", "customer_id", "token", "status", "health", "firstname", "lastname",
                    "store_code", "proxy", "created_at", "last_login_at", "token_expires_at",
                    "order_ref", "last_error",
                ]
            )
            for row in rows:
                writer.writerow(
                    [
                        row["phone"],
                        row["customer_id"],
                        row["token"],
                        row["status"],
                        row.get("health") or "",
                        row.get("firstname") or "",
                        row.get("lastname") or "",
                        row["store_code"],
                        row["proxy"],
                        _fmt(row["created_at"]),
                        _fmt(row["last_login_at"]),
                        _fmt(row.get("token_expires_at")),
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


def _fmt(ts: float | None) -> str:
    if not ts:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def make_cipher(key: str):
    """Build a Fernet cipher from a key string, or None if unavailable."""
    if not key:
        return None
    from cryptography.fernet import Fernet

    return Fernet(key.encode("utf-8") if isinstance(key, str) else key)
