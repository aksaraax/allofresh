"""Async Claudexis client: cheapest OTP number, order, poll, finish/cancel."""
from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime
from typing import Any, Self

import httpx

BASE = "https://claudexis.com"
SERVICE_ALLOFRESH = 103
COUNTRY_ID = 91  # Indonesia


class ClaudexisError(Exception):
    def __init__(self, message: str, *, retryable: bool = True, retry_after: float = 0.0):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


def sms_items(body: dict) -> list[dict]:
    """Normalize the message containers the API uses (all_messages, new_messages, sms)."""
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    for key in ("all_messages", "new_messages", "sms"):
        raw = body.get(key) or data.get(key) or []
        if isinstance(raw, dict):
            rows = [v for k, v in raw.items() if str(k).isdigit()]
            rows.sort(key=lambda m: str(m.get("timestamp") or ""))
            return rows
        if raw:
            return raw
    return []


def parse_time(value: str | None) -> float:
    if not value or not isinstance(value, str):
        return 0.0
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return 0.0


class Claudexis:
    def __init__(self, api_key: str, timeout: float = 30.0):
        self._client = httpx.AsyncClient(
            base_url=BASE,
            timeout=timeout,
            headers={"X-API-KEY": api_key, "accept": "application/json"},
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def _get(self, path: str, *, retries: int = 3, **params: Any) -> dict:
        if params.get("_retry") is None:
            params.pop("_retry", None)
        for attempt in range(retries):
            try:
                r = await self._client.get(path, params=params)
            except httpx.TransportError as exc:
                if attempt == retries - 1:
                    raise ClaudexisError(f"transport Claudexis: {exc}") from exc
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            try:
                payload = r.json()
            except ValueError:
                payload = {"raw": r.text}
            if r.status_code == 401:
                raise ClaudexisError("API key Claudexis ditolak", retryable=False)
            if r.status_code == 403:
                raise ClaudexisError("akun Claudexis diblokir", retryable=False)
            if r.status_code == 429:
                payload = payload if isinstance(payload, dict) else {}
                wait = float(payload.get("retry_after") or 5)
                raise ClaudexisError(f"rate limit Claudexis ({wait:.0f}s)", retryable=True, retry_after=wait)
            if r.status_code >= 500:
                raise ClaudexisError(f"Claudexis HTTP {r.status_code}", retryable=True)
            return payload if isinstance(payload, dict) else {"data": payload}
        raise ClaudexisError("Claudexis tidak merespons")

    async def profile(self) -> dict:
        return await self._get("/api/profile")

    async def balance(self) -> int:
        payload = await self.profile()
        raw = (payload.get("user") or {}).get("active_balance", "0")
        digits = re.sub(r"\D", "", str(raw or "0"))
        return int(digits or 0)

    async def offers(self, service_id: int = SERVICE_ALLOFRESH, country_id: int = COUNTRY_ID) -> list[dict]:
        payload = await self._get("/api/otp-services", service_id=service_id, country_id=country_id)
        return payload.get("countries") or []

    async def cheapest_offer(self, service_id: int, price_cap: int | None = None) -> dict:
        rows = [o for o in await self.offers(service_id) if o.get("can_order") and o.get("available", True)]
        if price_cap:
            rows = [o for o in rows if int(o.get("final_price") or 10**9) <= price_cap]
        rows.sort(key=lambda o: (int(o.get("final_price") or 10**9), -float(o.get("delivery_percent") or 0)))
        if not rows:
            raise ClaudexisError("tidak ada nomor tersedia di bawah harga cap", retryable=False)
        return rows[0]

    async def order(self, otp_service_id: int, quantity: int = 1) -> dict:
        # Non-idempotent: a lost response must not create a silent duplicate.
        # The runner adopts orphaned empty orders on the next attempt.
        payload = await self._get("/api/order-v2", retries=1, otp_service_id=otp_service_id, quantity=quantity)
        results = ((payload.get("data") or {}).get("results") or [])
        for row in results:
            if row.get("success") and row.get("order"):
                return row["order"]
        message = results[0].get("message") if results else payload.get("message")
        text = str(message).lower()
        retryable = any(word in text for word in ("available", "stock", "limit", "maksimal", "maks", "sementara"))
        raise ClaudexisError(f"order gagal: {message}", retryable=retryable)

    async def active_orders(self) -> list[dict]:
        payload = await self._get("/api/virtual-number/orders/active")
        return payload.get("orders") or []

    async def recent_empty_order(self, service_id: int, *, max_age: float = 600.0, exclude: set[str] | None = None) -> dict | None:
        """Find an active order that was created but never received an SMS.

        Used to recover from a lost order response instead of buying again.
        """
        exclude = exclude or set()
        now = time.time()
        for order in await self.active_orders():
            ref = order.get("order_uuid")
            if not ref or ref in exclude:
                continue
            if order.get("sms_count") or order.get("is_expired") or order.get("status") != "active":
                continue
            if (order.get("service") or {}).get("id") != service_id:
                continue
            created = parse_time(order.get("created_at"))
            if created and now - created > max_age:
                continue
            return order
        return None

    async def order_detail(self, order_uuid: str) -> dict | None:
        payload = await self._get(f"/api/virtual-number/orders/{order_uuid}")
        if not payload.get("success"):
            return None
        return payload.get("data")

    async def order_active(self, order_uuid: str | None) -> tuple[bool, dict | None]:
        """Return (usable, detail) for a stored order ref.

        Only active orders can receive a new SMS; completed orders are kept but
        cannot consume ``request-sms`` anymore.
        """
        if not order_uuid:
            return False, None
        detail = await self.order_detail(order_uuid)
        if not detail:
            return False, None
        if detail.get("is_expired") or detail.get("status") != "active":
            return False, detail
        if parse_time(detail.get("expired_at")) and parse_time(detail.get("expired_at")) < time.time():
            return False, detail
        return True, detail

    async def sms(self, order_uuid: str) -> dict:
        return await self._get(f"/api/virtual-number/orders/{order_uuid}/sms")

    async def wait_code(
        self,
        order_uuid: str,
        *,
        timeout: float = 240.0,
        interval: float = 2.5,
        exclude: set[str] | None = None,
        stop: asyncio.Event | None = None,
    ) -> tuple[str, str] | tuple[None, None]:
        exclude = exclude or set()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stop and stop.is_set():
                return None, None
            body = await self.sms(order_uuid)
            for msg in reversed(sms_items(body)):
                code = str(msg.get("code") or "").strip()
                text = msg.get("text") or ""
                if not code:
                    m = re.search(r"\b(\d{6})\b", text)
                    code = m.group(1) if m else ""
                if code and code not in exclude:
                    return code, text
            if body.get("success") is False:
                message = str(body.get("message") or "").lower()
                if "not found" in message or "not active" in message:
                    return None, None
            await asyncio.sleep(interval)
        return None, None

    async def finish(self, order_uuid: str) -> dict:
        return await self._get(f"/api/virtual-number/orders/{order_uuid}/finish")

    async def cancel(self, order_uuid: str, reason: str = "no sms") -> dict:
        return await self._get(f"/api/virtual-number/orders/{order_uuid}/cancel", reason=reason)

    async def request_sms(self, order_uuid: str) -> dict:
        return await self._get(f"/api/virtual-number/orders/{order_uuid}/request-sms")
