import asyncio
import os
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from bot.allofresh.config import Settings
from bot.allofresh.errors import AlloFreshError
from bot.allofresh.runner import Runner
from bot.allofresh.store import Store


class FakeOtp:
    def __init__(self):
        self.finished = []
        self.cancelled = []
        self.requests = 0
        self.active = True
        self.wait_code_value = ("123456", "Kode verifikasi kamu: 123456")
        self.verify_code = "123456"
        self.empty_order = None
        self.order_calls = 0

    async def balance(self):
        return 10_000

    async def cheapest_offer(self, service_id, price_cap=None):
        return {"id": 1, "final_price": 274}

    async def order(self, offer_id, quantity=1):
        self.order_calls += 1
        return {"order_uuid": "REF-1", "number": {"value": "+628111222333"}}

    async def recent_empty_order(self, service_id, **kwargs):
        return self.empty_order

    async def order_detail(self, ref):
        return self._detail()

    async def order_active(self, ref):
        return self.active, self._detail()

    def _detail(self):
        future = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
        return {"status": "active" if self.active else "completed", "is_expired": not self.active, "expired_at": future, "sms": {}}

    async def sms(self, ref):
        return {}

    async def wait_code(self, ref, **kwargs):
        code = self.wait_code_value[0]
        if code and code not in kwargs.get("exclude", set()):
            return self.wait_code_value
        return None, None

    async def request_sms(self, ref):
        self.requests += 1
        return {"success": True}

    async def finish(self, ref):
        self.finished.append(ref)

    async def cancel(self, ref, reason="no sms"):
        self.cancelled.append(ref)
        return {"success": True}


class FakeClient:
    instances = []
    fail_device_once = False
    fail_rate_once = False
    invalid_code_once = False

    def __init__(self, identity, store_code, proxy=None):
        self.identity = identity
        self.store_code = store_code
        FakeClient.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def handshake(self):
        return {}

    async def customer_exists(self, phone):
        return False

    async def send_registration_code(self, phone, sender="sms"):
        if FakeClient.fail_device_once:
            FakeClient.fail_device_once = False
            raise AlloFreshError("MaxRegistrationCountPerDeviceExceeded", 429, "limit", retryable=True)
        if FakeClient.fail_rate_once:
            FakeClient.fail_rate_once = False
            raise AlloFreshError("ErrorSubmitRegistrationOTPRateLimitExceeded", 429, "rate", retryable=True, cooldown=0)
        return "REG-1"

    async def send_login_code(self, phone, sender="sms"):
        return "LOGIN-1"

    async def verify_registration(self, ident, phone, code):
        return {"data": {"access_token": "token-reg", "session": {"id": "s"}}}

    async def verify_login(self, ident, phone, code):
        if FakeClient.invalid_code_once:
            FakeClient.invalid_code_once = False
            raise AlloFreshError("ErrorVerifyLoginUsingOTPInvalidCode", 400, "invalid", retryable=True)
        return {"data": {"access_token": "token-login", "session": {"id": "s2"}}}

    async def me(self, token):
        return {"id": 77}

    async def save_profile(self, token, me, name):
        return {}


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        self.store = Store(self.path)
        await self.store.open()
        FakeClient.instances = []
        FakeClient.fail_device_once = False
        FakeClient.fail_rate_once = False
        FakeClient.invalid_code_once = False
        self.cfg = Settings(db_path=self.path, concurrency=1, max_attempts=3, send_gap=0, rate_cooldown=0, otp_timeout=1)
        self.otp = FakeOtp()
        self.runner = Runner(self.cfg, self.store, self.otp)
        self._patch = patch("bot.allofresh.runner.AlloFreshClient", FakeClient)
        self._patch.start()

    async def asyncTearDown(self):
        await self.runner.stop()
        self._patch.stop()
        await self.store.close()
        os.unlink(self.path)

    async def wait_done(self):
        for _ in range(200):
            if not self.runner.busy:
                return
            await asyncio.sleep(0.02)
        raise AssertionError("runner tidak selesai")

    async def test_register_success_holds_order(self):
        self.runner.enqueue_register(1)
        await self.wait_done()
        job = self.runner.jobs[1]
        self.assertEqual(job.status, "success")
        account = await self.store.get_account("+628111222333")
        self.assertEqual(account["token"], "token-reg")
        self.assertEqual(account["customer_id"], 77)
        self.assertEqual(self.otp.finished, [])  # order ditahan untuk login

    async def test_device_limit_rotates_identity(self):
        FakeClient.fail_device_once = True
        self.runner.enqueue_register(1)
        await self.wait_done()
        self.assertEqual(self.runner.jobs[1].status, "success")
        self.assertGreaterEqual(len(FakeClient.instances), 2)
        self.assertNotEqual(FakeClient.instances[0].identity["device-id"], FakeClient.instances[1].identity["device-id"])

    async def test_rate_limit_retries(self):
        FakeClient.fail_rate_once = True
        self.runner.enqueue_register(1)
        await self.wait_done()
        self.assertEqual(self.runner.jobs[1].status, "success")

    async def test_login_automatic(self):
        await self.store.save_account(
            {"phone": "+628111222333", "identity": {"device-id": "x"}, "token": "old"}
        )
        await self._set_order("+628111222333", "REF-1")
        self.runner.enqueue_login(["+628111222333"])
        await self.wait_done()
        self.assertEqual(self.runner.jobs[1].status, "success")
        self.assertGreaterEqual(self.otp.requests, 1)
        self.assertEqual((await self.store.get_account("+628111222333"))["token"], "token-login")

    async def test_adopts_orphan_empty_order(self):
        self.otp.empty_order = {
            "order_uuid": "ORPHAN-1",
            "number": "+628999888777",
            "price": 274,
            "status": "active",
            "sms_count": 0,
            "service": {"id": 103},
        }
        self.runner.enqueue_register(1)
        await self.wait_done()
        job = self.runner.jobs[1]
        self.assertEqual(job.status, "success")
        self.assertEqual(job.order_ref, "ORPHAN-1")
        self.assertEqual(self.otp.order_calls, 0)

    async def test_manual_code(self):
        await self.store.save_account(
            {"phone": "+628111222333", "identity": {"device-id": "x"}, "token": "old"}
        )
        self.otp.active = False
        self.runner.enqueue_login(["+628111222333"])
        for _ in range(200):
            if self.runner.jobs[1].waiting_code:
                break
            await asyncio.sleep(0.02)
        self.assertTrue(self.runner.supply_code("654321"))
        await self.wait_done()
        self.assertEqual(self.runner.jobs[1].status, "success")

    async def test_stop_cancels_queued(self):
        gate = asyncio.Event()

        async def slow_order(offer_id, quantity=1):
            await gate.wait()
            return {"order_uuid": "REF-X", "number": {"value": "+628111222333"}}

        self.otp.order = slow_order
        self.runner.enqueue_register(3)
        await asyncio.sleep(0.05)
        await self.runner.stop()
        self.assertFalse(self.runner.busy)
        self.assertTrue(all(j.status == "cancelled" for j in self.runner.jobs.values()))

    async def test_stop_cancels_bought_order(self):
        gate = asyncio.Event()

        async def blocked_wait(*args, **kwargs):
            await gate.wait()
            return None, None

        self.otp.wait_code = blocked_wait
        self.runner.enqueue_register(1)
        for _ in range(200):
            if self.runner.jobs.get(1) and self.runner.jobs[1].order_ref:
                break
            await asyncio.sleep(0.02)
        await self.runner.stop()
        self.assertEqual(self.runner.jobs[1].status, "cancelled")
        self.assertIn("REF-1", self.otp.cancelled)

    async def _set_order(self, phone, ref):
        account = await self.store.get_account(phone)
        account["order_ref"] = ref
        await self.store.save_account(account)


if __name__ == "__main__":
    unittest.main()
