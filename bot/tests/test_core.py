import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from bot.allofresh.claudexis import parse_time, sms_items
from bot.allofresh.config import Settings
from bot.allofresh.errors import (
    AlloFreshError,
    classify,
    is_device_limit,
    is_rate_limit,
)
from bot.allofresh.runner import normalize_phone
from bot.allofresh.store import Store


class PhoneTests(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(normalize_phone("085136388945"), "+6285136388945")
        self.assertEqual(normalize_phone("6285136388945"), "+6285136388945")
        self.assertEqual(normalize_phone("85136388945"), "+6285136388945")
        self.assertEqual(normalize_phone("+62 851-3638-8945"), "+6285136388945")


class SmsTests(unittest.TestCase):
    def test_items_order(self):
        body = {
            "sms": {
                "1": {"code": "111111", "timestamp": "2026-01-01T00:00:02Z"},
                "0": {"code": "000000", "timestamp": "2026-01-01T00:00:01Z"},
            }
        }
        self.assertEqual([m["code"] for m in sms_items(body)], ["000000", "111111"])

    def test_parse_time(self):
        self.assertGreater(parse_time("2026-01-01T00:00:00Z"), 0)
        self.assertEqual(parse_time("nope"), 0)
        self.assertEqual(parse_time(None), 0)


class ConfigTests(unittest.TestCase):
    def test_coercion_and_validation(self):
        import tempfile

        fd, path = tempfile.mkstemp(suffix=".yaml")
        os.close(fd)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('concurrency: "2"\nprice_cap: "900"\nproxies: "a:1, b:2"\ntelegram_admins: "1,2"\nauto_profile: "false"\n')
        cfg = Settings.load(path)
        os.unlink(path)
        self.assertEqual(cfg.concurrency, 2)
        self.assertEqual(cfg.price_cap, 900)
        self.assertEqual(cfg.proxies, ["a:1", "b:2"])
        self.assertEqual(cfg.telegram_admins, [1, 2])
        self.assertFalse(cfg.auto_profile)
        self.assertEqual(cfg.validate(), [])

    def test_bad_validation(self):
        cfg = Settings(concurrency=0, otp_sender="whatsapp", proxy_mode="x")
        with self.assertRaises(ValueError):
            cfg.validate()


class ErrorTests(unittest.TestCase):
    def test_device_limit(self):
        err = classify(429, {"key": "MaxRegistrationCountPerDeviceExceeded", "message": "limit"})
        self.assertTrue(is_device_limit(err))
        self.assertTrue(err.retryable)
        self.assertEqual(err.cooldown, 0)

    def test_rate_limit(self):
        err = classify(429, {"key": "ErrorSubmitRegistrationOTPRateLimitExceeded", "message": "rate"})
        self.assertTrue(is_rate_limit(err))
        self.assertEqual(err.cooldown, 80)

    def test_server(self):
        err = classify(502, {"message": "bad gateway"})
        self.assertTrue(err.retryable)

    def test_missing_token(self):
        err = AlloFreshError("x", 400, "y")
        self.assertFalse(err.retryable)


class StoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        self.store = Store(self.path)
        await self.store.open()

    async def asyncTearDown(self):
        await self.store.close()
        os.unlink(self.path)

    async def test_roundtrip_and_export(self):
        await self.store.save_account(
            {
                "phone": "+628111111111",
                "customer_id": 42,
                "token": "tok",
                "identity": {"device-id": "d"},
                "store_code": "83504",
                "proxy": None,
                "order_ref": "REF",
            }
        )
        account = await self.store.get_account("+628111111111")
        self.assertEqual(account["customer_id"], 42)
        self.assertEqual(account["identity"]["device-id"], "d")
        self.assertEqual(await self.store.counts(), {"active": 1, "error": 0, "jobs": 0})

        await self.store.update_token("+628111111111", "tok2", session={"id": "s"}, auth_id="a")
        account = await self.store.get_account("+628111111111")
        self.assertEqual(account["token"], "tok2")
        self.assertEqual(account["session"]["id"], "s")

        out = self.path + ".csv"
        self.assertEqual(await self.store.export_csv(out), 1)
        with open(out, encoding="utf-8") as fh:
            self.assertIn("+628111111111", fh.read())
        os.unlink(out)


class JobLogTests(unittest.IsolatedAsyncioTestCase):
    async def test_log(self):
        fd, path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        store = Store(path)
        await store.open()
        await store.log_job("+62", "register", "success", 1, 274, None)
        self.assertEqual((await store.counts())["jobs"], 1)
        await store.close()
        os.unlink(path)


if __name__ == "__main__":
    unittest.main()
