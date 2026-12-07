"""Job model and async orchestrator."""
from __future__ import annotations

import asyncio
import itertools
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any

from . import address as addr
from .api import AlloFreshClient, new_identity, refresh_token_from, token_from
from .catalog import Product, parse_products, total_count
from .claudexis import Claudexis, ClaudexisError, sms_items
from .config import Settings
from .identity import resolve_name
from .errors import (
    AlloFreshError,
    is_device_limit,
    is_invalid_code,
    is_otp_expired,
    is_rate_limit,
)
from .proxy import ProxyPool
from .store import Store

STATUS_COLORS = {
    "queued": "dim",
    "running": "cyan",
    "success": "green",
    "failed": "red",
    "cancelled": "yellow",
}


def _sms_codes(detail: dict | None) -> set[str]:
    """Collect OTP codes already on an order so a login does not reuse them."""
    codes: set[str] = set()
    for msg in sms_items(detail or {}):
        code = str(msg.get("code") or "").strip()
        if not code:
            match = re.search(r"\b(\d{6})\b", msg.get("text") or "")
            code = match.group(1) if match else ""
        if code:
            codes.add(code)
    return codes


@dataclass
class Job:
    id: int
    mode: str
    status: str = "queued"
    phone: str | None = None
    step: str = "menunggu"
    attempt: int = 0
    cost: int = 0
    proxy: str | None = None
    error: str | None = None
    customer_id: int | None = None
    order_ref: str | None = None
    identity: dict[str, str] | None = None
    firstname: str = ""
    lastname: str = ""
    waiting_code: bool = False
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    @property
    def color(self) -> str:
        return STATUS_COLORS.get(self.status, "white")

    @property
    def active(self) -> bool:
        return self.status in ("queued", "running")


EventCb = Callable[[dict], Awaitable[None] | None]


class Runner:
    def __init__(self, settings: Settings, store: Store, otp: Claudexis):
        self.s = settings
        self.store = store
        self.otp = otp
        self.pool = ProxyPool(settings.proxies, settings.proxy_fail_cooldown, settings.proxy_mode)
        self.jobs: dict[int, Job] = {}
        self._ids = itertools.count(1)
        self._sem = asyncio.Semaphore(max(1, settings.concurrency))
        self._send_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self._bg: set[asyncio.Task] = set()
        self._code_waiters: dict[int, asyncio.Future[str]] = {}
        self._janitor: asyncio.Task | None = None
        self._claimed_refs: set[str] = set()
        self._closed_refs: set[str] = set()
        self._order_lock = asyncio.Lock()
        self._stop_lock = asyncio.Lock()
        self._stop_done = False
        self.paused = False
        self.stopped = False
        self.stop_event = asyncio.Event()
        self.log: deque[tuple[float, str, str]] = deque(maxlen=500)
        self.listeners: list[EventCb] = []
        self.spent = 0
        self.started_at = time.time()
        self._offer: tuple[dict, float] | None = None
        self.total_queued = 0
        self.total_success = 0
        self.total_failed = 0
        # Resolved location (geocoded once from address_keyword) + store override.
        self._geo: addr.GeoResult | None = None
        self._location_done = False
        self._location_lock = asyncio.Lock()
        # Global backoff: consecutive rate-limit hits across all jobs.
        self._rate_streak = 0
        self._refresher: asyncio.Task | None = None
        self._healther: asyncio.Task | None = None

    # -- events ------------------------------------------------------------
    def _background(self, coro: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.create_task(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    def on_event(self, cb: EventCb) -> None:
        self.listeners.append(cb)

    def emit(self, level: str, text: str, job: Job | None = None) -> None:
        prefix = f"#{job.id} " if job else ""
        line = prefix + text
        self.log.append((time.time(), level, line))
        for cb in list(self.listeners):
            try:
                res = cb({"level": level, "text": line, "job": job.id if job else None})
                if asyncio.iscoroutine(res):
                    self._background(res)
            except Exception:
                pass

    # -- queue -------------------------------------------------------------
    def _new(self, mode: str, phone: str | None = None) -> Job:
        if self.stopped:
            self.stopped = False
            self._stop_done = False
            self.paused = False
            self.stop_event = asyncio.Event()
        job = Job(id=next(self._ids), mode=mode, phone=phone)
        self.jobs[job.id] = job
        self.total_queued += 1
        if self._janitor is None or self._janitor.done():
            self._janitor = asyncio.create_task(self._expire_loop())
        return job

    def enqueue_register(self, count: int) -> list[int]:
        ids = []
        for _ in range(count):
            job = self._new("register")
            ids.append(job.id)
            self._spawn(job)
        self.emit("info", f"{count} job registrasi ditambahkan")
        return ids

    def enqueue_login(self, phones: list[str]) -> list[int]:
        active = {j.phone for j in self.jobs.values() if j.mode == "login" and j.active}
        ids = []
        seen: set[str] = set()
        skipped = 0
        for phone in phones:
            phone = normalize_phone(phone)
            if phone in active or phone in seen:
                skipped += 1
                continue
            seen.add(phone)
            job = self._new("login", phone)
            ids.append(job.id)
            self._spawn(job)
        msg = f"{len(ids)} job login ditambahkan"
        if skipped:
            msg += f" ({skipped} duplikat dilewati)"
        self.emit("info", msg)
        return ids

    def _spawn(self, job: Job) -> None:
        task = asyncio.create_task(self._guard(job))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _absorb(self, awaitable: Awaitable[Any]) -> Any:
        """Await cleanup work; one late cancellation skips one step, not all of them."""
        try:
            return await awaitable
        except asyncio.CancelledError:
            return None

    async def _guard(self, job: Job) -> None:
        try:
            async with self._sem:
                await self._pause_gate(job)
                if self.stopped or job.status == "cancelled":
                    job.status = "cancelled"
                    job.step = "dihentikan"
                    return
                job.status = "running"
                await self._process(job)
        except asyncio.CancelledError:
            job.status = "cancelled"
            job.step = "dihentikan"
        except Exception as exc:  # safety net
            job.status = "failed"
            job.error = str(exc)
            job.step = "gagal"
            self.total_failed += 1
            self.emit("error", f"gagal tak terduga: {exc}", job)
        finally:
            if job.status == "queued":
                job.status = "cancelled"
                job.step = "dihentikan"
            job.waiting_code = False
            job.finished_at = time.time()
            # Cleanup survives a second cancellation (shutdown, stop twice) and the
            # refund runs before the job row is written, so a failure leaves no trace loss.
            refund = job.mode == "register" and job.status in ("failed", "cancelled") and bool(job.order_ref)
            account = None
            if refund and job.phone:
                account = await self._absorb(self.store.get_account(job.phone))
            if refund and (not account or account.get("order_ref") != job.order_ref):
                await self._absorb(self._cancel(job.order_ref))
            if job.proxy:
                await self._absorb(self.pool.release(job.proxy, ok=job.status == "success"))
            await self._absorb(self.store.log_job(job.phone, job.mode, job.status, job.attempt, job.cost, job.error))

    # -- helpers -----------------------------------------------------------
    async def _pause_gate(self, job: Job) -> None:
        while self.paused and not self.stopped:
            job.step = "pause"
            await asyncio.sleep(0.4)

    async def balance(self) -> int:
        try:
            return await self.otp.balance()
        except Exception:
            return 0

    async def _offer_cheapest(self, refresh: bool = False) -> dict:
        now = time.monotonic()
        if not refresh and self._offer and now - self._offer[1] < 30:
            return self._offer[0]
        offer = await self.otp.cheapest_offer(self.s.service_id, self.s.price_cap)
        self._offer = (offer, now)
        return offer

    async def _pace(self) -> None:
        async with self._send_lock:
            await asyncio.sleep(self.s.send_gap)

    def _rotate_proxy(self, job: Job) -> None:
        if job.proxy:
            self._background(self.pool.release(job.proxy, ok=False))
            job.proxy = None

    async def _ensure_proxy(self, job: Job) -> None:
        if job.proxy is None:
            job.proxy = await self.pool.acquire()

    async def _buy_number(self, offer: dict) -> tuple[dict, int, bool]:
        """Buy a number, or adopt an orphaned empty order from a lost response.

        Returns (order, price, adopted).
        """
        async with self._order_lock:
            # Never adopt an order another job or an existing account still uses:
            # a login polling the same ref would otherwise steal OTPs from a register.
            exclude = set(self._claimed_refs)
            exclude.update(j.order_ref for j in self.jobs.values() if j.active and j.order_ref)
            try:
                for account in await self.store.recent_accounts(time.time() - 24 * 3600):
                    if account.get("order_ref"):
                        exclude.add(account["order_ref"])
            except Exception:
                pass
            adopted = await self.otp.recent_empty_order(self.s.service_id, exclude=exclude)
            if adopted:
                ref = adopted["order_uuid"]
                self._claimed_refs.add(ref)
                price = int(adopted.get("price") or offer.get("final_price") or 0)
                return adopted, price, True
            order = await self.otp.order(offer["id"])
            ref = order["order_uuid"]
            self._claimed_refs.add(ref)
            price = int((order.get("pricing") or {}).get("price") or order.get("price") or offer.get("final_price") or 0)
            return order, price, False

    async def _manual_code(self, job: Job) -> str | None:
        """Wait for an operator-supplied code (TUI / Telegram / CLI)."""
        job.waiting_code = True
        job.step = "butuh kode manual"
        fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._code_waiters[job.id] = fut
        self.emit("code", f"butuh kode OTP untuk {job.phone} (job #{job.id})", job)
        try:
            return await asyncio.wait_for(fut, timeout=self.s.manual_code_timeout)
        except TimeoutError:
            return None
        finally:
            job.waiting_code = False
            self._code_waiters.pop(job.id, None)

    def supply_code(self, code: str, job_id: int | None = None) -> Job | None:
        code = code.strip()
        if not code:
            return None
        if job_id is not None:
            job = self.jobs.get(job_id)
            fut = self._code_waiters.get(job_id)
        else:
            job = next((j for j in self.jobs.values() if j.waiting_code), None)
            fut = self._code_waiters.get(job.id) if job else None
        if not job or not fut or fut.done():
            return None
        fut.set_result(code)
        self.emit("info", f"kode manual diterima: {code}", job)
        return job

    def waiting_jobs(self) -> list[Job]:
        return [j for j in self.jobs.values() if j.waiting_code]

    # -- location + identity ----------------------------------------------
    async def ensure_location(self, force: bool = False) -> addr.GeoResult | None:
        """Geocode address_keyword once and, if enabled, pin the nearest store.

        Overrides ``self.s.store_code`` with the resolved coverage store so every
        later client call targets the right outlet. Returns the GeoResult or None.
        """
        if self.s.address_mode == "none":
            return None
        async with self._location_lock:
            if self._location_done and not force:
                return self._geo
            geo: addr.GeoResult | None = None
            if self.s.address_mode == "manual" and self.s.address_manual:
                m = self.s.address_manual
                try:
                    geo = addr.GeoResult(
                        lat=float(m.get("latitude") or m.get("lat") or 0.0),
                        lng=float(m.get("longitude") or m.get("lng") or 0.0),
                        display_name=m.get("street") or m.get("display_name") or "",
                        street=m.get("street", ""),
                        city=m.get("city", ""),
                        district=m.get("district", ""),
                        postcode=str(m.get("postcode") or ""),
                        region=m.get("region", ""),
                        place_name=m.get("place_name") or m.get("city") or "",
                    )
                except (TypeError, ValueError):
                    geo = None
            elif self.s.address_mode == "keyword" and self.s.address_keyword:
                try:
                    geo = await addr.geocode(
                        self.s.address_keyword,
                        geocoder=self.s.geocoder,
                        google_api_key=self.s.google_api_key,
                    )
                except Exception as exc:
                    self.emit("warn", f"geocode gagal: {exc}")
            if geo and self.s.auto_store_from_address and geo.lat and geo.lng:
                try:
                    async with AlloFreshClient(new_identity(), self.s.store_code) as af:
                        await af.handshake()
                        resp = await af.store_for_location(geo.lat, geo.lng)
                    store = resp.get("store") or {}
                    code = resp.get("selected_store") or store.get("source_code")
                    if code:
                        self.s.store_code = str(code)
                        name = store.get("name") or "toko"
                        cover = "" if resp.get("is_coverage", True) else " (DI LUAR cakupan!)"
                        self.emit("info", f"toko terdekat: {name} [{code}]{cover}")
                        if not resp.get("is_coverage", True):
                            self.emit("warn", "alamat di luar cakupan AlloFresh")
                except Exception as exc:
                    self.emit("warn", f"store-selection gagal: {exc}")
            self._geo = geo
            self._location_done = True
            if geo:
                self.emit("info", f"alamat: {geo.display_name or self.s.address_keyword}")
            return geo

    def _job_name(self, job: Job) -> tuple[str, str]:
        if not job.firstname:
            first, last = resolve_name(
                self.s.identity_mode, self.s.first_name, self.s.last_name, self.s.name_gender
            )
            job.firstname, job.lastname = first, last
        return job.firstname, job.lastname

    def _expiry(self) -> float:
        return time.time() + self.s.token_ttl_days * 86400.0

    async def _apply_address(self, af: AlloFreshClient, token: str, job: Job, me: dict) -> dict | None:
        """PUT the shipping address after a successful registration."""
        if not self.s.fill_address or not self._geo:
            return None
        first, last = self._job_name(job)
        payload = addr.build_address_payload(
            self._geo, first, last, job.phone or "", me.get("id"), label=self.s.address_label
        )
        try:
            await af.put_address(token, payload)
            job.step = "alamat disimpan"
            return payload
        except Exception as exc:
            self.emit("warn", f"simpan alamat gagal: {exc}", job)
            return None

    # -- global backoff ----------------------------------------------------
    def _note_rate(self) -> None:
        self._rate_streak += 1
        if self._rate_streak >= self.s.global_backoff_threshold and not self.paused:
            self.emit("warn", f"rate-limit beruntun {self._rate_streak}x — backoff global {int(self.s.global_backoff_cooldown)}s")
            self.pause()
            self._background(self._global_backoff())

    def _note_ok(self) -> None:
        self._rate_streak = 0

    async def _global_backoff(self) -> None:
        await asyncio.sleep(self.s.global_backoff_cooldown)
        self._rate_streak = 0
        self.resume()

    # -- token refresh + health + resume -----------------------------------
    async def refresh_account(self, phone: str) -> bool:
        """Renew an account's access token via the refresh endpoint, else re-login."""
        account = await self.store.get_account(phone)
        if not account or not account.get("token"):
            return False
        identity = account["identity"]
        refresh_tok = account.get("refresh_token")
        if refresh_tok:
            try:
                async with AlloFreshClient(identity, self.s.store_code) as af:
                    await af.handshake()
                    payload = await af.refresh(refresh_tok)
                token = token_from(payload)
                if token:
                    await self.store.update_token(
                        phone, token,
                        refresh_token=refresh_token_from(payload),
                        expires_at=self._expiry(),
                    )
                    self.emit("success", f"token {phone} diperpanjang")
                    return True
            except Exception as exc:
                self.emit("warn", f"refresh {phone} gagal ({exc}); coba login ulang")
        # fallback: re-login (only works inside the rental window / real number)
        self.enqueue_login([phone])
        return False

    async def refresh_expiring(self) -> int:
        margin = time.time() + self.s.refresh_margin_hours * 3600.0
        accounts = await self.store.expiring_accounts(margin)
        done = 0
        for account in accounts:
            if self.stopped:
                break
            if await self.refresh_account(account["phone"]):
                done += 1
            await asyncio.sleep(0.5)
        if accounts:
            self.emit("info", f"refresh: {done}/{len(accounts)} token diperpanjang")
        return done

    async def check_account(self, phone: str) -> str:
        """Ping customers/me with the stored token; set health alive|dead|unknown."""
        account = await self.store.get_account(phone)
        if not account or not account.get("token"):
            await self.store.set_health(phone, "unknown")
            return "unknown"
        try:
            async with AlloFreshClient(account["identity"], account.get("store_code") or self.s.store_code) as af:
                await af.handshake()
                me = await af.me(account["token"])
            health = "alive" if me and me.get("id") else "dead"
        except AlloFreshError as err:
            health = "dead" if err.status in (401, 403) else "unknown"
        except Exception:
            health = "unknown"
        await self.store.set_health(phone, health)
        return health

    async def check_all(self) -> dict[str, int]:
        out = {"alive": 0, "dead": 0, "unknown": 0}
        for account in await self.store.accounts_with_token():
            if self.stopped:
                break
            out[await self.check_account(account["phone"])] += 1
            await asyncio.sleep(0.4)
        self.emit("info", f"health: {out['alive']} hidup, {out['dead']} mati, {out['unknown']} ragu")
        return out

    async def reconcile(self) -> None:
        """Crash recovery: cancel/finish Claudexis holds with no owning job.

        Called at startup. In-memory jobs are gone after a restart, so any order
        still held from a previous run leaks a slot; free it unless the account
        row is fresh enough to still want auto-login.
        """
        if not self.s.resume_on_start:
            return
        try:
            held = await self.store.held_order_refs(time.time() - 30 * 60)
        except Exception:
            return
        for phone, ref in held:
            if not ref:
                continue
            try:
                async with self._order_lock:
                    usable, _ = await self.otp.order_active(ref)
                    if usable:
                        await self.otp.finish(ref)
                        self._closed_refs.add(ref)
                        self.emit("info", f"reconcile: order lama {phone} diselesaikan")
            except Exception:
                pass
            await asyncio.sleep(0.3)

    def start_background(self) -> None:
        """Start optional refresh / health loops (call once after open)."""
        if self.s.auto_refresh and (self._refresher is None or self._refresher.done()):
            self._refresher = asyncio.create_task(self._refresh_loop())
        if self.s.auto_health and (self._healther is None or self._healther.done()):
            self._healther = asyncio.create_task(self._health_loop())

    async def _refresh_loop(self) -> None:
        while not self.stopped:
            await asyncio.sleep(self.s.refresh_interval)
            try:
                await self.refresh_expiring()
            except Exception:
                pass

    async def _health_loop(self) -> None:
        while not self.stopped:
            await asyncio.sleep(self.s.health_interval)
            try:
                await self.check_all()
            except Exception:
                pass

    # -- catalog -----------------------------------------------------------
    async def browse_catalog(
        self, *, keyword: str | None = None, subcategory_id: int | str | None = None, limit: int = 20, order: str | None = None
    ) -> tuple[list[Product], int]:
        """Products + total for the resolved store (resolves location first)."""
        await self.ensure_location()
        async with AlloFreshClient(new_identity(), self.s.store_code) as af:
            await af.handshake()
            resp = await af.search_products(
                keyword=keyword, subcategory_id=subcategory_id, limit=limit, order=order
            )
        return parse_products(resp), total_count(resp)

    async def address_preview(self, keyword: str | None = None) -> dict | None:
        """Resolve a keyword to {store, geo} for preview without registering."""
        if keyword:
            self.s.address_keyword = keyword
            self._location_done = False
        geo = await self.ensure_location(force=True)
        if not geo:
            return None
        return {
            "store_code": self.s.store_code,
            "display_name": geo.display_name,
            "city": geo.city,
            "district": geo.district,
            "postcode": geo.postcode,
            "lat": geo.lat,
            "lng": geo.lng,
        }

    # -- processing --------------------------------------------------------
    async def _process(self, job: Job) -> None:
        if job.mode == "login":
            await self._process_login(job)
        else:
            await self._process_register(job)

    async def _process_register(self, job: Job) -> None:
        await self.ensure_location()
        self._job_name(job)
        attempt = 0
        rate_hits = 0
        while attempt < self.s.max_attempts:
            await self._pause_gate(job)
            if self.stopped:
                job.status = "cancelled"
                return
            attempt += 1
            job.attempt += 1
            job.error = None
            order_ref = job.order_ref
            try:
                await self._ensure_proxy(job)
                if order_ref is None:
                    offer = await self._offer_cheapest(refresh=attempt > 1 or self._offer is None)
                    price = int(offer.get("final_price") or 0)
                    bal = await self.otp.balance()
                    if bal < price:
                        job.status = "failed"
                        job.error = "saldo Claudexis habis"
                        job.step = "saldo habis"
                        self.total_failed += 1
                        self.emit("error", f"saldo Rp{bal:,} < Rp{price:,}", job)
                        return
                    if bal < self.s.min_balance:
                        self.emit("warn", f"saldo rendah: Rp{bal:,}", job)
                        self.pause()

                    job.step = "beli nomor"
                    order, price, adopted = await self._buy_number(offer)
                    order_ref = order["order_uuid"]
                    job.order_ref = order_ref
                    phone = order["number"]["value"] if isinstance(order.get("number"), dict) else order["number"]
                    job.phone = normalize_phone(phone)
                    job.cost += price
                    self.spent += price
                    if adopted:
                        self.emit("info", f"pakai order menggantung {job.phone} (Rp{price:,})", job)
                    else:
                        self.emit("info", f"nomor {job.phone} (Rp{price:,})", job)
                else:
                    # Device-limit retry: the same number gets a new identity instead
                    # of paying for a second order.
                    job.step = "ganti identitas"

                token, customer_id, session, auth_id, refresh_tok, address = await self._run_auth(
                    job, order_ref, new_account=True
                )

                job.customer_id = customer_id
                await self.store.save_account(
                    {
                        "phone": job.phone,
                        "customer_id": customer_id,
                        "token": token,
                        "refresh_token": refresh_tok,
                        "token_expires_at": self._expiry(),
                        "identity": job.identity,
                        "firstname": job.firstname,
                        "lastname": job.lastname,
                        "address": address,
                        "store_code": self.s.store_code,
                        "proxy": job.proxy,
                        "order_ref": order_ref,
                        "last_auth_id": auth_id,
                        "session": session,
                    }
                )
                try:
                    if self.s.finish_orders:
                        await self.otp.finish(order_ref)
                        self._claimed_refs.discard(order_ref)
                except ClaudexisError:
                    pass
                job.status = "success"
                job.step = "sukses"
                self.total_success += 1
                self._note_ok()
                self.emit("success", f"akun {job.phone} siap (id {customer_id})", job)
                return

            except AlloFreshError as err:
                job.error = err.key
                if is_device_limit(err):
                    job.step = "ganti identitas"
                    self.emit("warn", "limit device, identitas baru", job)
                    attempt -= 1  # device retry is free
                    continue
                if is_rate_limit(err):
                    rate_hits += 1
                    self._note_rate()
                    if rate_hits > 5:
                        job.status = "failed"
                        job.step = "gagal"
                        job.error = "rate limit berulang"
                        self.total_failed += 1
                        self.emit("error", "rate limit berulang, menyerah", job)
                        await self._cancel(order_ref)
                        return
                    cooldown = err.cooldown or self.s.rate_cooldown
                    job.step = f"cooldown {int(cooldown)}s"
                    self.emit("warn", "rate limit, cooldown + rotasi proxy", job)
                    self._rotate_proxy(job)
                    await self._cancel(order_ref)
                    job.order_ref = None
                    await asyncio.sleep(cooldown)
                    attempt -= 1
                    continue
                if err.retryable and attempt < self.s.max_attempts:
                    self.emit("warn", f"retry: {err.key}", job)
                    await self._cancel(order_ref)
                    job.order_ref = None
                    await asyncio.sleep(2 + attempt)
                    continue
                job.status = "failed"
                job.step = "gagal"
                self.total_failed += 1
                self.emit("error", err.message, job)
                await self._cancel(order_ref)
                return
            except ClaudexisError as err:
                job.error = str(err)
                if attempt < self.s.max_attempts and err.retryable:
                    job.step = "retry OTP"
                    self.emit("warn", f"Claudexis: {err}", job)
                    await self._cancel(order_ref)
                    job.order_ref = None
                    await asyncio.sleep(max(3 * attempt, err.retry_after))
                    continue
                job.status = "failed"
                job.step = "gagal"
                self.total_failed += 1
                self.emit("error", str(err), job)
                return
            except Exception as err:  # transport etc.
                job.error = type(err).__name__
                if attempt < self.s.max_attempts:
                    job.step = "retry"
                    self.emit("warn", f"{type(err).__name__}: {err}", job)
                    self._rotate_proxy(job)
                    await self._cancel(order_ref)
                    job.order_ref = None
                    await asyncio.sleep(2 * attempt)
                    continue
                job.status = "failed"
                job.step = "gagal"
                self.total_failed += 1
                self.emit("error", f"{type(err).__name__}: {err}", job)
                return

        if job.status == "running":
            job.status = "failed"
            job.step = "habis percobaan"
            job.error = job.error or "habis percobaan"
            self.total_failed += 1

    async def _run_auth(
        self, job: Job, order_ref: str, *, new_account: bool
    ) -> tuple[str, int | None, dict | None, str | None, str | None, dict | None]:
        """Run send-code -> OTP -> verify for a rented number.

        Returns (token, customer_id, session, auth_id, refresh_token, address).
        Raises AlloFreshError for classification by the caller.
        """
        assert job.phone
        excluded: set[str] = set()
        for _send_round in range(1, 4):
            await self._pause_gate(job)
            if self.stopped:
                raise asyncio.CancelledError
            identity = job.identity or new_identity()
            job.identity = identity
            async with AlloFreshClient(identity, self.s.store_code, job.proxy) as af:
                await af.handshake()
                exists = await af.customer_exists(job.phone)
                flow = "login" if exists else "register"
                if new_account and exists:
                    job.step = "nomor terpakai, login"
                else:
                    job.step = "kirim OTP" if flow == "register" else "kirim OTP login"

                try:
                    await self._pace()
                    if flow == "login":
                        ident = await af.send_login_code(job.phone, self.s.otp_sender)
                    else:
                        ident = await af.send_registration_code(job.phone, self.s.otp_sender)
                except AlloFreshError as err:
                    if is_device_limit(err) and flow == "register":
                        job.identity = new_identity()
                        continue
                    raise

                job.step = "menunggu OTP"
                code, _ = await self.otp.wait_code(
                    order_ref,
                    timeout=self.s.otp_timeout,
                    interval=self.s.otp_interval,
                    exclude=excluded,
                    stop=self.stop_event,
                )
                if not code:
                    raise AlloFreshError("otp_timeout", 0, "OTP tidak masuk", retryable=True)
                excluded.add(code)

                job.step = "verifikasi"
                try:
                    if flow == "login":
                        payload = await af.verify_login(ident, job.phone, code)
                    else:
                        payload = await af.verify_registration(ident, job.phone, code)
                except AlloFreshError as err:
                    if is_device_limit(err) and flow == "register":
                        job.identity = new_identity()
                        continue
                    if is_invalid_code(err):
                        job.step = "kode salah, tunggu kode baru"
                        continue
                    if is_otp_expired(err):
                        job.step = "flow kedaluwarsa, kirim ulang"
                        continue
                    raise

                token = token_from(payload)
                if not token:
                    raise AlloFreshError("no_token", 0, "token tidak ada di respons", retryable=True)
                session = ((payload or {}).get("data") or {}).get("session")
                refresh_tok = refresh_token_from(payload)
                auth_id = ident
                me: dict = {}
                try:
                    me = await af.me(token)
                except Exception:
                    pass
                customer_id = me.get("id")
                address: dict | None = None
                if me and new_account and flow == "register":
                    first, last = self._job_name(job)
                    if self.s.auto_profile:
                        try:
                            await af.save_profile(token, me, first, last)
                        except Exception:
                            pass
                    address = await self._apply_address(af, token, job, me)
                return token, customer_id, session, auth_id, refresh_tok, address

        raise AlloFreshError("otp_exhausted", 0, "percobaan OTP habis", retryable=True)

    async def _initial_order_state(self, order_ref: str | None) -> tuple[bool, dict | None]:
        """Check a stored order under the order lock so the janitor cannot finish it
        between this check and the login's first ``request-sms``."""
        if not order_ref:
            return False, None
        async with self._order_lock:
            try:
                return await self.otp.order_active(order_ref)
            except ClaudexisError:
                return False, None

    async def _process_login(self, job: Job) -> None:
        assert job.phone
        account = await self.store.get_account(job.phone)
        if not account:
            job.status = "failed"
            job.error = "akun tidak ada di database"
            job.step = "gagal"
            self.total_failed += 1
            self.emit("error", job.error, job)
            return

        job.identity = account["identity"]
        job.customer_id = account.get("customer_id")
        order_ref = account.get("order_ref")
        job.order_ref = order_ref
        usable, detail = await self._initial_order_state(order_ref)

        if not usable:
            self.emit(
                "warn",
                f"order {job.phone} tidak aktif; login butuh kode manual (nomor virtual hanya bisa dalam 20 menit)",
                job,
            )

        excluded = _sms_codes(detail)

        attempt = 0
        rate_hits = 0
        while attempt < self.s.max_attempts:
            await self._pause_gate(job)
            if self.stopped:
                job.status = "cancelled"
                return
            attempt += 1
            job.attempt += 1
            job.error = None
            if attempt > 1 and order_ref and usable:
                # The order may have expired or been finished while we retried.
                try:
                    usable, detail = await self.otp.order_active(order_ref)
                except ClaudexisError:
                    pass
                else:
                    excluded.update(_sms_codes(detail))
            try:
                await self._ensure_proxy(job)
                async with AlloFreshClient(job.identity, self.s.store_code, job.proxy) as af:
                    await af.handshake()
                    if usable and order_ref:
                        try:
                            await self.otp.request_sms(order_ref)
                        except ClaudexisError:
                            pass
                    await self._pace()
                    job.step = "kirim OTP login"
                    ident = await af.send_login_code(job.phone, self.s.otp_sender)
                    job.step = "verifikasi"
                    code = await self._wait_login_code(
                        job,
                        usable and bool(order_ref),
                        order_ref,
                        excluded,
                        manual_fallback=(not usable) or attempt >= self.s.max_attempts,
                    )
                    if not code:
                        raise AlloFreshError("otp_timeout", 0, "kode tidak diterima", retryable=True)
                    excluded.add(code)
                    job.step = "verifikasi"
                    payload = await af.verify_login(ident, job.phone, code)
                    token = token_from(payload)
                    if not token:
                        raise AlloFreshError("no_token", 0, "token tidak ada di respons", retryable=True)
                    session = ((payload or {}).get("data") or {}).get("session")
                    refresh_tok = refresh_token_from(payload)
                    try:
                        me = await af.me(token)
                        job.customer_id = me.get("id") or job.customer_id
                    except Exception:
                        pass
                    await self.store.update_token(
                        job.phone, token, session=session, auth_id=ident, customer_id=job.customer_id,
                        refresh_token=refresh_tok, expires_at=self._expiry(),
                    )
                    job.status = "success"
                    job.step = "login sukses"
                    self.total_success += 1
                    self._note_ok()
                    self.emit("success", f"login {job.phone} berhasil", job)
                    return
            except AlloFreshError as err:
                job.error = err.key
                if is_rate_limit(err):
                    rate_hits += 1
                    self._note_rate()
                    if rate_hits > 5:
                        await self.store.set_account_error(job.phone, "rate limit berulang")
                        job.status = "failed"
                        job.step = "gagal"
                        job.error = "rate limit berulang"
                        self.total_failed += 1
                        self.emit("error", "rate limit berulang, menyerah", job)
                        return
                    cooldown = err.cooldown or self.s.rate_cooldown
                    job.step = f"cooldown {int(cooldown)}s"
                    self.emit("warn", "rate limit login, cooldown", job)
                    self._rotate_proxy(job)
                    await asyncio.sleep(cooldown)
                    attempt -= 1
                    continue
                if is_invalid_code(err):
                    job.step = "kode salah, tunggu kode baru"
                    continue
                if is_otp_expired(err):
                    continue
                if err.retryable and attempt < self.s.max_attempts:
                    self.emit("warn", f"retry: {err.key}", job)
                    await asyncio.sleep(2 + attempt)
                    continue
                await self.store.set_account_error(job.phone, err.message)
                job.status = "failed"
                job.step = "gagal"
                self.total_failed += 1
                self.emit("error", err.message, job)
                return
            except ClaudexisError as err:
                job.error = str(err)
                if attempt < self.s.max_attempts and err.retryable:
                    job.step = "retry OTP"
                    self.emit("warn", f"Claudexis: {err}", job)
                    await asyncio.sleep(max(3 * attempt, err.retry_after))
                    continue
                await self.store.set_account_error(job.phone, str(err))
                job.status = "failed"
                job.step = "gagal"
                self.total_failed += 1
                self.emit("error", str(err), job)
                return
            except Exception as err:
                job.error = type(err).__name__
                if attempt < self.s.max_attempts:
                    job.step = "retry"
                    self.emit("warn", f"{type(err).__name__}: {err}", job)
                    self._rotate_proxy(job)
                    await asyncio.sleep(2 * attempt)
                    continue
                await self.store.set_account_error(job.phone, f"{type(err).__name__}: {err}")
                job.status = "failed"
                job.step = "gagal"
                self.total_failed += 1
                self.emit("error", f"{type(err).__name__}: {err}", job)
                return

        await self.store.set_account_error(job.phone, job.error or "habis percobaan")
        job.status = "failed"
        job.step = "habis percobaan"
        self.total_failed += 1

    async def _wait_login_code(
        self,
        job: Job,
        automatic: bool,
        order_ref: str | None,
        excluded: set[str],
        *,
        manual_fallback: bool,
    ) -> str | None:
        if automatic and order_ref:
            code, _ = await self.otp.wait_code(
                order_ref,
                timeout=min(self.s.otp_timeout, 90),
                interval=self.s.otp_interval,
                exclude=excluded,
                stop=self.stop_event,
            )
            if code:
                excluded.add(code)
                return code
            if not manual_fallback:
                return None
        return await self._manual_code(job)

    async def _cancel(self, order_ref: str | None, retries: int = 2) -> bool:
        if not order_ref:
            return False
        self._claimed_refs.discard(order_ref)
        if order_ref in self._closed_refs:
            return True
        for attempt in range(retries):
            try:
                payload = await self.otp.cancel(order_ref, "bot retry")
                if payload.get("success") or "already" in str(payload.get("message", "")).lower():
                    self._closed_refs.add(order_ref)
                    return True
            except Exception:
                pass
            if attempt < retries - 1:
                await asyncio.sleep(1 + attempt)
        self.emit("warn", f"gagal membatalkan order {order_ref}")
        return False

    async def _expire_loop(self) -> None:
        if self.s.finish_orders or self.s.order_hold_seconds <= 0:
            return
        while not self.stopped:
            await asyncio.sleep(30)
            try:
                await self._expire_held()
            except Exception:
                pass

    def _login_holds(self, order_ref: str | None, phone: str | None) -> bool:
        for job in self.jobs.values():
            if job.mode != "login" or not job.active:
                continue
            if (order_ref and job.order_ref == order_ref) or (phone and job.phone == phone):
                return True
        return False

    async def _expire_held(self) -> None:
        cutoff = time.time() - self.s.order_hold_seconds
        try:
            accounts = await self.store.recent_accounts(time.time() - 30 * 60)
        except Exception:
            return
        for account in accounts:
            if self.stopped:
                return
            ref = account.get("order_ref")
            phone = account["phone"]
            if not ref or account["created_at"] > cutoff:
                continue
            if self._login_holds(ref, phone):
                continue
            try:
                async with self._order_lock:
                    # Re-check under the lock: a login can pass its own check while
                    # order_active is in flight. Finish only when nobody took it.
                    if self._login_holds(ref, phone):
                        continue
                    usable, _ = await self.otp.order_active(ref)
                    if usable:
                        await self.otp.finish(ref)
                        self._closed_refs.add(ref)
                        self._claimed_refs.discard(ref)
                        self.emit("info", f"order lama {phone} diselesaikan")
                    else:
                        self._claimed_refs.discard(ref)
            except Exception:
                pass
            await asyncio.sleep(0.4)

    # -- controls ----------------------------------------------------------
    def pause(self) -> None:
        if not self.paused:
            self.paused = True
            self.emit("info", "queue dipause")

    def resume(self) -> None:
        if self.paused:
            self.paused = False
            self.emit("info", "queue dilanjutkan")

    @property
    def busy(self) -> bool:
        return any(j.active for j in self.jobs.values())

    async def stop(self) -> None:
        was_busy = self.busy
        self.stopped = True
        self.paused = False
        self.stop_event.set()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for loop_task in (self._janitor, self._refresher, self._healther):
            if loop_task:
                loop_task.cancel()
                await asyncio.gather(loop_task, return_exceptions=True)
        self._janitor = self._refresher = self._healther = None
        if self._bg:
            await asyncio.gather(*list(self._bg), return_exceptions=True)
        for job in list(self.jobs.values()):
            if job.mode != "register" or not job.order_ref:
                continue
            if job.status not in ("failed", "cancelled"):
                continue
            account = await self.store.get_account(job.phone) if job.phone else None
            if not account or account.get("order_ref") != job.order_ref:
                await self._cancel(job.order_ref, retries=3)
        if was_busy:
            self.emit("info", "semua job dihentikan")

    def stats(self) -> dict:
        counts: dict[str, int] = {}
        for j in self.jobs.values():
            counts[j.status] = counts.get(j.status, 0) + 1
        return {
            "counts": counts,
            "spent": self.spent,
            "success": self.total_success,
            "failed": self.total_failed,
            "queued": self.total_queued,
            "uptime": time.time() - self.started_at,
            "proxy": self.pool.stats(),
            "paused": self.paused,
            "waiting_code": len(self.waiting_jobs()),
            "store_code": self.s.store_code,
            "rate_streak": self._rate_streak,
        }

    def recent_jobs(self, limit: int = 200) -> list[Job]:
        return sorted(self.jobs.values(), key=lambda j: j.id, reverse=True)[:limit]


def normalize_phone(phone: str) -> str:
    phone = (phone or "").strip().replace(" ", "").replace("-", "")
    if phone.startswith("0"):
        phone = "+62" + phone[1:]
    elif phone.startswith("62"):
        phone = "+" + phone
    elif phone.startswith("8"):
        phone = "+62" + phone
    elif not phone.startswith("+"):
        phone = "+" + phone
    return phone
