"""Edge-case tests for the runner and config with fakes only (no network/money).

Covers:
- repeated rate limits until the hard limit, then a clean failure,
- login on a completed/expired order via a manual code,
- stop when every cancel attempt fails (job stays cancelled, no hang),
- adoption limited to empty orders of the same service and not claimed elsewhere,
- a stale/invalid manual code followed by a good code on the next attempt,
- an OTP timeout during registration cancels the order and moves to a new number,
- config coercion/validation for wrong types, proxy strings and admin strings.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import tempfile
import time
import unittest
from collections import deque
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from bot.allofresh.claudexis import Claudexis, ClaudexisError
from bot.allofresh.config import Settings
from bot.allofresh.errors import AlloFreshError
from bot.allofresh.runner import Runner
from bot.allofresh.store import Store


def _detail(status: str = "active", *, expired: bool = False, sms_code: str | None = None) -> dict:
    detail = {
        "status": status,
        "is_expired": expired,
        "expired_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
        "sms": {},
    }
    if sms_code:
        detail["sms"] = {"1": {"code": sms_code, "timestamp": datetime.now(UTC).isoformat()}}
    return detail


@contextlib.contextmanager
def fast_sleep():
    """Collapse runner retry/cooldown sleeps so edge-case tests stay fast."""
    real_sleep = asyncio.sleep

    async def _sleep(_seconds, result=None):
        await real_sleep(0)
        return result

    with patch("asyncio.sleep", _sleep):
        yield


class FakeOtp:
    """Fake Claudexis with controllable orders, codes and cancel behaviour."""

    def __init__(self):
        self.finished: list[str] = []
        self.cancelled: list[str] = []
        self.cancel_calls = 0
        self.cancel_fail = False
        self.requests = 0
        self.wait_refs: list[str] = []
        self.wait_codes: deque = deque()
        self.default_wait = ("123456", "Kode verifikasi kamu: 123456")
        self.details: dict[str, dict] = {}
        self.orders: list[dict] = []
        self.order_calls = 0
        self._seq = 0

    async def balance(self):
        return 10_000

    async def cheapest_offer(self, service_id, price_cap=None):
        return {"id": 1, "final_price": 274}

    async def order(self, offer_id, quantity=1):
        self.order_calls += 1
        self._seq += 1
        return {"order_uuid": f"REF-{self._seq}", "number": {"value": f"+62811122233{self._seq}"}}

    async def recent_empty_order(self, service_id, *, max_age=600.0, exclude=None):
        exclude = exclude or set()
        for order in self.orders:
            ref = order.get("order_uuid")
            if not ref or ref in exclude:
                continue
            if order.get("sms_count") or order.get("is_expired") or order.get("status") != "active":
                continue
            if (order.get("service") or {}).get("id") != service_id:
                continue
            return order
        return None

    async def order_detail(self, ref):
        return self.details.get(ref)

    async def order_active(self, ref):
        detail = self.details.get(ref)
        if not detail:
            return False, None
        if detail.get("is_expired") or detail.get("status") != "active":
            return False, detail
        return True, detail

    async def sms(self, ref):
        return {}

    async def wait_code(self, ref, **kwargs):
        self.wait_refs.append(ref)
        item = self.wait_codes.popleft() if self.wait_codes else self.default_wait
        if item is None:
            return None, None
        if item[0] in kwargs.get("exclude", set()):
            return None, None
        return item

    async def request_sms(self, ref):
        self.requests += 1
        return {"success": True}

    async def finish(self, ref):
        self.finished.append(ref)

    async def cancel(self, ref, reason="no sms"):
        self.cancel_calls += 1
        if self.cancel_fail:
            if self.cancel_calls % 2:
                raise ClaudexisError("cancel down")
            return {"success": False, "message": "cancel gagal"}
        self.cancelled.append(ref)
        return {"success": True}


class FakeClient:
    instances: list["FakeClient"] = []
    rate_remaining = 0
    login_invalid: set[str] = set()
    verified_codes: list[str] = []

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

    @staticmethod
    def _rate_limit(key: str) -> None:
        if FakeClient.rate_remaining:
            FakeClient.rate_remaining -= 1
            raise AlloFreshError(key, 429, "rate", retryable=True, cooldown=0)

    async def send_registration_code(self, phone, sender="sms"):
        self._rate_limit("ErrorSubmitRegistrationOTPRateLimitExceeded")
        return "REG-1"

    async def send_login_code(self, phone, sender="sms"):
        self._rate_limit("ErrorSubmitLoginOTPRateLimitExceeded")
        return "LOGIN-1"

    async def verify_registration(self, ident, phone, code):
        FakeClient.verified_codes.append(code)
        return {"data": {"access_token": "token-reg", "session": {"id": "s"}}}

    async def verify_login(self, ident, phone, code):
        FakeClient.verified_codes.append(code)
        if code in FakeClient.login_invalid:
            FakeClient.login_invalid.discard(code)
            raise AlloFreshError("ErrorVerifyLoginUsingOTPInvalidCode", 400, "invalid", retryable=True)
        return {"data": {"access_token": "token-login", "session": {"id": "s2"}}}

    async def me(self, token):
        return {"id": 77}

    async def save_profile(self, token, me, name):
        return {}


class RunnerEdgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        self.store = Store(self.path)
        await self.store.open()
        FakeClient.instances = []
        FakeClient.rate_remaining = 0
        FakeClient.login_invalid = set()
        FakeClient.verified_codes = []
        self.cfg = Settings(
            db_path=self.path,
            concurrency=2,
            max_attempts=3,
            send_gap=0,
            rate_cooldown=0,
            otp_timeout=1,
            manual_code_timeout=5,
        )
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
        for _ in range(400):
            if not self.runner.busy:
                return
            await asyncio.sleep(0.01)
        raise AssertionError("runner tidak selesai")

    async def wait_until(self, predicate, timeout=3.0, message="kondisi tidak tercapai"):
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() > deadline:
                raise AssertionError(message)
            await asyncio.sleep(0.01)

    async def add_account(self, order_ref: str, detail: dict, phone: str = "+628111222333"):
        await self.store.save_account(
            {"phone": phone, "identity": {"device-id": "x"}, "token": "old", "order_ref": order_ref}
        )
        self.otp.details[order_ref] = detail
        return phone

    # -- rate limit --------------------------------------------------------
    async def test_register_rate_limit_gives_up_cleanly(self):
        FakeClient.rate_remaining = 99
        with fast_sleep():
            self.runner.enqueue_register(1)
            await self.wait_done()

        job = self.runner.jobs[1]
        self.assertEqual(job.status, "failed")
        self.assertEqual(job.error, "rate limit berulang")
        self.assertEqual(job.step, "gagal")
        self.assertIsNotNone(job.finished_at)
        self.assertFalse(self.runner.busy)
        self.assertEqual(self.runner.total_failed, 1)
        # six hits: five retries plus the order bought before giving up
        self.assertEqual(job.attempt, 6)
        self.assertEqual(self.otp.order_calls, 6)
        self.assertEqual(self.otp.cancel_calls, 6)
        self.assertEqual(self.otp.cancelled, [f"REF-{i}" for i in range(1, 7)])
        self.assertTrue(any("rate limit berulang" in line for _, _, line in self.runner.log))

    async def test_login_rate_limit_gives_up_cleanly(self):
        FakeClient.rate_remaining = 99
        phone = await self.add_account("ORD-RL", _detail())
        with fast_sleep():
            self.runner.enqueue_login([phone])
            await self.wait_done()

        job = self.runner.jobs[1]
        self.assertEqual(job.status, "failed")
        self.assertEqual(job.error, "rate limit berulang")
        self.assertIsNotNone(job.finished_at)
        self.assertFalse(self.runner.busy)
        # login does not own a fresh order, so nothing to cancel
        self.assertEqual(self.otp.cancel_calls, 0)
        self.assertEqual((await self.store.get_account(phone))["status"], "error")

    # -- login on dead orders / manual codes ------------------------------
    async def test_login_completed_order_uses_manual_code(self):
        phone = await self.add_account("ORD-DONE", _detail("completed", expired=True, sms_code="111111"))
        self.runner.enqueue_login([phone])
        await self.wait_until(lambda: self.runner.jobs[1].waiting_code)

        self.assertEqual(self.otp.requests, 0)  # completed order cannot request-sms
        self.assertTrue(self.runner.supply_code("222222"))
        await self.wait_done()

        job = self.runner.jobs[1]
        self.assertEqual(job.status, "success")
        self.assertEqual((await self.store.get_account(phone))["token"], "token-login")

    async def test_login_expired_order_uses_manual_code(self):
        phone = await self.add_account("ORD-EXP", _detail("active", expired=True))
        self.runner.enqueue_login([phone])
        await self.wait_until(lambda: self.runner.jobs[1].waiting_code)

        self.assertEqual(self.otp.requests, 0)
        self.assertTrue(self.runner.supply_code("333333"))
        await self.wait_done()
        self.assertEqual(self.runner.jobs[1].status, "success")

    async def test_stale_manual_code_then_good_code_next_attempt(self):
        phone = await self.add_account("ORD-OLD", _detail("completed", expired=True, sms_code="111111"))
        FakeClient.login_invalid = {"111111"}
        self.runner.enqueue_login([phone])

        await self.wait_until(lambda: self.runner.jobs[1].waiting_code)
        self.assertTrue(self.runner.supply_code("111111"))  # stale code from the old SMS
        await self.wait_until(lambda: "111111" in FakeClient.verified_codes)
        await self.wait_until(lambda: self.runner.jobs[1].waiting_code)

        self.assertTrue(self.runner.supply_code("444444"))
        await self.wait_done()

        job = self.runner.jobs[1]
        self.assertEqual(job.status, "success")
        self.assertEqual(job.attempt, 2)
        self.assertEqual(FakeClient.verified_codes, ["111111", "444444"])

    # -- stop with failing cancel -----------------------------------------
    async def test_stop_when_all_cancel_retries_fail(self):
        gate = asyncio.Event()

        async def blocked(*args, **kwargs):
            await gate.wait()
            return None, None

        self.otp.wait_code = blocked
        self.runner.enqueue_register(1)
        await self.wait_until(lambda: bool(self.runner.jobs.get(1) and self.runner.jobs[1].order_ref))
        self.otp.cancel_fail = True

        with fast_sleep():
            await asyncio.wait_for(self.runner.stop(), timeout=10)

        job = self.runner.jobs[1]
        self.assertEqual(job.status, "cancelled")
        self.assertEqual(job.step, "dihentikan")
        self.assertIsNotNone(job.finished_at)
        self.assertFalse(self.runner.busy)
        # 2 attempts in the job guard + 3 in stop, none hang the shutdown
        self.assertEqual(self.otp.cancel_calls, 5)
        self.assertTrue(any("gagal membatalkan" in line for _, _, line in self.runner.log))

    # -- adoption ----------------------------------------------------------
    async def test_adoption_ignores_other_service_used_and_dead_orders(self):
        self.otp.orders = [
            {
                "order_uuid": "OTHER-SERVICE",
                "number": "+628999000001",
                "price": 274,
                "status": "active",
                "sms_count": 0,
                "service": {"id": 999},
            },
            {
                "order_uuid": "USED",
                "number": "+628999000002",
                "price": 274,
                "status": "active",
                "sms_count": 2,
                "service": {"id": 103},
            },
            {
                "order_uuid": "DEAD",
                "number": "+628999000003",
                "price": 274,
                "status": "completed",
                "sms_count": 0,
                "service": {"id": 103},
            },
        ]
        self.runner.enqueue_register(1)
        await self.wait_done()

        job = self.runner.jobs[1]
        self.assertEqual(job.status, "success")
        self.assertEqual(job.order_ref, "REF-1")
        self.assertEqual(self.otp.order_calls, 1)

    async def test_adoption_skips_ref_already_claimed(self):
        self.otp.orders = [
            {
                "order_uuid": "ORPHAN-1",
                "number": "+628999888777",
                "price": 274,
                "status": "active",
                "sms_count": 0,
                "service": {"id": 103},
            }
        ]
        self.runner._claimed_refs.add("ORPHAN-1")

        offer = await self.runner._offer_cheapest()
        order, _, adopted = await self.runner._buy_number(offer)

        self.assertFalse(adopted)
        self.assertEqual(order["order_uuid"], "REF-1")
        self.assertEqual(self.otp.order_calls, 1)

    async def test_two_jobs_never_adopt_the_same_order(self):
        self.otp.orders = [
            {
                "order_uuid": "ORPHAN-ONLY",
                "number": "+628999888777",
                "price": 274,
                "status": "active",
                "sms_count": 0,
                "service": {"id": 103},
            }
        ]
        self.runner.enqueue_register(2)
        await self.wait_done()

        jobs = self.runner.jobs
        self.assertTrue(all(j.status == "success" for j in jobs.values()))
        refs = {jobs[1].order_ref, jobs[2].order_ref}
        self.assertEqual(refs, {"ORPHAN-ONLY", "REF-1"})
        self.assertEqual(self.otp.order_calls, 1)
        self.assertEqual(self.otp.cancelled, [])  # both orders stay held for login

    # -- OTP timeout -------------------------------------------------------
    async def test_registration_otp_timeout_cancels_then_buys_new_number(self):
        self.otp.wait_codes = deque([None])  # first wait times out
        with fast_sleep():
            self.runner.enqueue_register(1)
            await self.wait_done()

        job = self.runner.jobs[1]
        self.assertEqual(job.status, "success")
        self.assertEqual(job.attempt, 2)
        self.assertEqual(job.order_ref, "REF-2")
        self.assertEqual(job.phone, "+628111222332")
        self.assertEqual(self.otp.wait_refs, ["REF-1", "REF-2"])
        self.assertEqual(self.otp.cancelled, ["REF-1"])
        self.assertEqual(self.otp.order_calls, 2)
        self.assertEqual(self.runner.spent, 548)


class AdoptionFilterTests(unittest.IsolatedAsyncioTestCase):
    """Filtering rules inside the real Claudexis.recent_empty_order."""

    async def asyncSetUp(self):
        self.otp = Claudexis("test-key")
        self.rows: list[dict] = []

        async def active_orders():
            return self.rows

        self.otp.active_orders = active_orders  # type: ignore[method-assign]

    async def asyncTearDown(self):
        await self.otp._client.aclose()

    @staticmethod
    def order(ref: str, *, service: int = 103, sms_count: int = 0, status: str = "active", age: float = 0.0, expired: bool = False) -> dict:
        return {
            "order_uuid": ref,
            "number": "+628999888777",
            "price": 274,
            "status": status,
            "is_expired": expired,
            "sms_count": sms_count,
            "service": {"id": service},
            "created_at": (datetime.now(UTC) - timedelta(seconds=age)).isoformat(),
        }

    async def test_only_other_service_is_ignored(self):
        self.rows = [self.order("WRONG-SERVICE", service=999)]
        self.assertIsNone(await self.otp.recent_empty_order(103))

    async def test_non_empty_order_is_ignored(self):
        self.rows = [self.order("HAS-SMS", sms_count=1)]
        self.assertIsNone(await self.otp.recent_empty_order(103))

    async def test_expired_or_completed_order_is_ignored(self):
        self.rows = [
            self.order("EXPIRED", expired=True),
            self.order("COMPLETED", status="completed"),
        ]
        self.assertIsNone(await self.otp.recent_empty_order(103))

    async def test_too_old_order_is_ignored(self):
        self.rows = [self.order("OLD", age=3600)]
        self.assertIsNone(await self.otp.recent_empty_order(103))

    async def test_excluded_ref_is_skipped_for_next_candidate(self):
        self.rows = [self.order("CLAIMED"), self.order("FREE")]
        found = await self.otp.recent_empty_order(103, exclude={"CLAIMED"})
        self.assertIsNotNone(found)
        self.assertEqual(found["order_uuid"], "FREE")

    async def test_empty_active_order_of_same_service_is_returned(self):
        self.rows = [self.order("GOOD")]
        found = await self.otp.recent_empty_order(103)
        self.assertIsNotNone(found)
        self.assertEqual(found["order_uuid"], "GOOD")


class ConfigEdgeTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".yaml")
        os.close(fd)

    def tearDown(self):
        if os.path.exists(self.path):
            os.unlink(self.path)

    def write(self, text: str) -> None:
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_wrong_types_fall_back_to_defaults(self):
        self.write(
            "concurrency: [1, 2]\n"
            'max_attempts: "abc"\n'
            "price_cap: {a: 1}\n"
            "otp_timeout: nope\n"
            'send_gap: "x"\n'
            'rate_cooldown: "y"\n'
            "unknown_key: 1\n"
        )
        cfg = Settings.load(self.path)
        self.assertEqual(cfg.concurrency, 3)
        self.assertEqual(cfg.max_attempts, 3)
        self.assertEqual(cfg.price_cap, 1500)
        self.assertEqual(cfg.otp_timeout, 180.0)
        self.assertEqual(cfg.send_gap, 2.5)
        self.assertEqual(cfg.rate_cooldown, 80.0)
        self.assertEqual(cfg.validate(), [])

    def test_proxy_string_is_split(self):
        self.write('proxies: "a:1, b:2\nc:3"\n')
        cfg = Settings.load(self.path)
        self.assertEqual(cfg.proxies, ["a:1", "b:2", "c:3"])
        self.assertEqual(cfg.validate(), [])

    def test_admin_string_is_split_and_junk_dropped(self):
        self.write('telegram_admins: "1, 2 3, x"\n')
        cfg = Settings.load(self.path)
        self.assertEqual(cfg.telegram_admins, [1, 2, 3])
        self.assertEqual(cfg.validate(), [])

    def test_admin_list_values_are_coerced(self):
        self.write('telegram_admins: [7, "8", "nope"]\n')
        cfg = Settings.load(self.path)
        self.assertEqual(cfg.telegram_admins, [7, 8])

    def test_admin_string_only_junk_is_empty(self):
        self.write('telegram_admins: "abc"\n')
        cfg = Settings.load(self.path)
        self.assertEqual(cfg.telegram_admins, [])

    def test_bool_strings(self):
        self.write('auto_profile: "false"\nfinish_orders: "yes"\n')
        cfg = Settings.load(self.path)
        self.assertFalse(cfg.auto_profile)
        self.assertTrue(cfg.finish_orders)

    def test_env_proxies_override_and_drop_blanks(self):
        self.write("proxies: []\n")
        with patch.dict(os.environ, {"BOT_PROXIES": "p:1, ,p:2,", "BOT_CONFIG": self.path}):
            cfg = Settings.load()
        self.assertEqual(cfg.proxies, ["p:1", "p:2"])

    def test_validate_collects_all_errors(self):
        cfg = Settings(
            concurrency=0,
            max_attempts=0,
            price_cap=0,
            otp_timeout=1,
            send_gap=-1,
            proxy_mode="x",
            otp_sender="whatsapp",
        )
        with self.assertRaises(ValueError) as caught:
            cfg.validate()
        text = str(caught.exception)
        for hint in ("concurrency", "max_attempts", "price_cap", "otp_timeout", "send_gap", "proxy_mode", "otp_sender"):
            self.assertIn(hint, text)

    def test_validate_warnings(self):
        cfg = Settings(proxy_mode="rotate", telegram_token="tok")
        warnings = cfg.validate()
        self.assertTrue(any("proxies kosong" in w for w in warnings))
        self.assertTrue(any("telegram_admins" in w for w in warnings))

    def test_validate_high_concurrency_warns(self):
        cfg = Settings(concurrency=9)
        self.assertTrue(any("concurrency" in w for w in cfg.validate()))


if __name__ == "__main__":
    unittest.main()
