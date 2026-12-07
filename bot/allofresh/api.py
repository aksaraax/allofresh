"""Async AlloFresh auth client built from the captured 3.1.0 traffic."""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, Self
from urllib.parse import quote

import httpx

from .errors import AlloFreshError, classify

BASE_URL = "https://allofresh.id"
API = "/api/id_ID"
REST = "/rest/id_ID"

AUTH_HEADERS = {
    "user-agent": "Dart/3.5 (dart:io)",
    "mobile-version": "3.1.0 (30010001)",
    "mobile-build-number": "30010001",
    "mobile-os": "android",
    "appsflyer-campaign-name": "organic",
    "targeted_segment": "new_user",
    "accept-encoding": "gzip",
}


def new_identity() -> dict[str, str]:
    """A fingerprint that the backend accepts as a fresh device."""
    return {
        "device-id": str(uuid.uuid4()),
        "weak-fpid": uuid.uuid4().hex + uuid.uuid4().hex,
        "fpid": "ZZ" + uuid.uuid4().hex[:18],
        "device-ad-id": f"{uuid.uuid4().int % 10**13}-{uuid.uuid4().int % 10**18}",
        "device-model": "SM-A5560",
        "device-brand": "Samsung",
    }


class AlloFreshClient:
    def __init__(self, identity: dict[str, str], store_code: str, proxy: str | None = None, timeout: float = 30.0):
        self.identity = identity
        self.store_code = store_code
        self._client = httpx.AsyncClient(
            base_url=BASE_URL,
            timeout=timeout,
            proxy=proxy,
            follow_redirects=True,
            headers={"accept-encoding": "gzip"},
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    def _headers(self, token: str | None = None) -> dict[str, str]:
        h = {
            **AUTH_HEADERS,
            "source-code": self.store_code,
            "x-request-id": str(uuid.uuid4()),
            **self.identity,
        }
        if token:
            h["authorization"] = "Bearer " + token
        return h

    async def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        token: str | None = None,
        retries: int = 3,
    ) -> Any:
        headers = self._headers(token)
        data = None
        if body is not None:
            headers["content-type"] = "application/json"
            data = json.dumps(body)
        last: Exception | None = None
        for attempt in range(1, retries + 1):
            headers["x-request-id"] = str(uuid.uuid4())
            try:
                r = await self._client.request(method, path, headers=headers, content=data)
            except httpx.TransportError as exc:
                last = exc
                if attempt == retries:
                    raise AlloFreshError("transport", 0, str(exc), retryable=True) from exc
                await asyncio.sleep(1.5 * attempt)
                continue
            try:
                payload = r.json()
            except ValueError:
                payload = {"raw": r.text}
            if r.status_code >= 400:
                raise classify(r.status_code, payload if isinstance(payload, dict) else {})
            return payload
        raise last  # pragma: no cover

    # -- endpoints ---------------------------------------------------------
    async def handshake(self) -> Any:
        return await self._request("POST", f"{API}/v1/auth/handshake")

    async def customer_exists(self, phone: str) -> bool:
        q = quote(phone, safe="")
        payload = await self._request(
            "GET", f"{API}/v1/auth/customers/exists?phone_number={q}&source_code={self.store_code}"
        )
        return bool((payload.get("data") or {}).get("exists"))

    async def send_registration_code(self, phone: str, sender: str = "sms") -> str:
        payload = await self._request(
            "POST", f"{API}/v1/auth/registration/code", body={"phone": phone, "sender_type": sender}
        )
        return payload["data"]["registration_id"]

    async def verify_registration(self, registration_id: str, phone: str, code: str) -> dict:
        return await self._request(
            "POST",
            f"{API}/v1/auth/registration/code/verify",
            body={"registration_id": registration_id, "phone": phone, "code": code},
        )

    async def send_login_code(self, phone: str, sender: str = "sms") -> str:
        payload = await self._request(
            "POST", f"{API}/v1/auth/login/code", body={"phone": phone, "sender_type": sender}
        )
        return payload["data"]["login_id"]

    async def verify_login(self, login_id: str, phone: str, code: str) -> dict:
        return await self._request(
            "POST",
            f"{API}/v1/auth/login/code/verify",
            body={"login_id": login_id, "phone": phone, "code": code},
        )

    async def me(self, token: str) -> dict:
        return await self._request("GET", f"{REST}/V1/customers/me", token=token)

    async def save_profile(self, token: str, customer: dict, firstname: str) -> dict:
        customer = dict(customer)
        customer["firstname"] = firstname
        customer["lastname"] = ""
        return await self._request(
            "PUT", f"{REST}/V1/transcustomer/me", token=token, body={"customer": customer}
        )


def token_from(payload: dict) -> str | None:
    return ((payload or {}).get("data") or {}).get("access_token")
