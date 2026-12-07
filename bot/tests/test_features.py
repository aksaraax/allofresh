"""Tests for the new store columns, encryption, metrics, and runner wiring."""
import os
import sys
import tempfile
import unittest

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from bot.allofresh.config import Settings
from bot.allofresh.store import Store, make_cipher


def _account(phone="+6281111", **kw):
    base = {
        "phone": phone,
        "customer_id": 1,
        "token": "access-token",
        "identity": {"device-id": "x"},
        "store_code": "83504",
    }
    base.update(kw)
    return base


@pytest.mark.asyncio
async def test_new_columns_roundtrip():
    with tempfile.TemporaryDirectory() as d:
        store = Store(os.path.join(d, "a.sqlite3"))
        await store.open()
        await store.save_account(
            _account(
                refresh_token="refresh-1",
                token_expires_at=1234.0,
                firstname="Budi",
                lastname="Santoso",
                address={"postcode": "12430"},
            )
        )
        row = await store.get_account("+6281111")
        assert row["refresh_token"] == "refresh-1"
        assert row["token_expires_at"] == 1234.0
        assert row["firstname"] == "Budi"
        assert row["lastname"] == "Santoso"
        assert row["address"] == {"postcode": "12430"}
        await store.close()


@pytest.mark.asyncio
async def test_token_encryption_at_rest():
    pytest.importorskip("cryptography")
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode()
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "enc.sqlite3")
        cipher = make_cipher(key)
        store = Store(path, cipher=cipher)
        await store.open()
        await store.save_account(_account(token="secret-access", refresh_token="secret-refresh"))
        # raw column must not contain the plaintext
        cur = await store._db.execute("SELECT token, refresh_token FROM accounts WHERE phone=?", ("+6281111",))
        raw_token, raw_refresh = await cur.fetchone()
        assert raw_token.startswith("enc:")
        assert "secret-access" not in raw_token
        assert "secret-refresh" not in raw_refresh
        # decrypts transparently on read
        row = await store.get_account("+6281111")
        assert row["token"] == "secret-access"
        assert row["refresh_token"] == "secret-refresh"
        await store.close()
        # a reopened store with the same key still reads
        store2 = Store(path, cipher=make_cipher(key))
        await store2.open()
        row2 = await store2.get_account("+6281111")
        assert row2["token"] == "secret-access"
        await store2.close()


@pytest.mark.asyncio
async def test_encrypted_token_unreadable_without_key():
    pytest.importorskip("cryptography")
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode()
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "enc.sqlite3")
        store = Store(path, cipher=make_cipher(key))
        await store.open()
        await store.save_account(_account(token="secret"))
        await store.close()
        plain = Store(path)  # no cipher
        await plain.open()
        row = await plain.get_account("+6281111")
        assert row["token"] is None  # cannot decode without the key
        await plain.close()


@pytest.mark.asyncio
async def test_expiring_accounts_query():
    with tempfile.TemporaryDirectory() as d:
        store = Store(os.path.join(d, "a.sqlite3"))
        await store.open()
        await store.save_account(_account(phone="+620001", token_expires_at=100.0))
        await store.save_account(_account(phone="+620002", token_expires_at=10_000_000_000.0))
        await store.save_account(_account(phone="+620003"))  # unknown expiry -> included
        rows = await store.expiring_accounts(before=1000.0)
        phones = {r["phone"] for r in rows}
        assert "+620001" in phones
        assert "+620003" in phones
        assert "+620002" not in phones
        await store.close()


@pytest.mark.asyncio
async def test_metrics_and_health():
    with tempfile.TemporaryDirectory() as d:
        store = Store(os.path.join(d, "a.sqlite3"))
        await store.open()
        await store.save_account(_account(phone="+620001"))
        await store.set_health("+620001", "alive")
        row = await store.get_account("+620001")
        assert row["health"] == "alive"
        await store.log_job("+620001", "register", "success", 1, 274, None)
        await store.log_job("+620002", "register", "failed", 3, 0, "otp_timeout")
        m = await store.metrics()
        assert m["jobs_total"] == 2
        assert m["success"] == 1
        assert m["failed"] == 1
        assert m["otp_timeouts"] == 1
        assert m["spent_total"] == 274
        assert m["cost_per_success"] == 274
        assert 0.49 < m["success_rate"] < 0.51
        await store.close()


class ConfigFeatureTests(unittest.TestCase):
    def test_new_validation_rules(self):
        cfg = Settings(identity_mode="bogus")
        with self.assertRaises(ValueError):
            cfg.validate()
        cfg = Settings(address_mode="keyword", address_keyword="")
        warnings = cfg.validate()
        assert any("address_keyword kosong" in w for w in warnings)

    def test_custom_identity_warns_without_name(self):
        cfg = Settings(identity_mode="custom", first_name="")
        warnings = cfg.validate()
        assert any("first_name kosong" in w for w in warnings)

    def test_public_masks_new_secrets(self):
        cfg = Settings(google_api_key="AIzaSyVERYLONGKEYVALUE123", encrypt_key="k" * 50)
        pub = cfg.public()
        assert "…" in pub["google_api_key"]
        assert "…" in pub["encrypt_key"]
