"""Proxy pool with rotation and cooldown."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass


@dataclass
class ProxyEntry:
    url: str
    fails: int = 0
    in_use: int = 0
    cooldown_until: float = 0.0

    @property
    def ready(self) -> bool:
        return time.monotonic() >= self.cooldown_until


def normalize(raw: str) -> str:
    raw = raw.strip()
    if not raw or raw.startswith("#"):
        return ""
    if "://" not in raw:
        raw = "http://" + raw
    return raw


class ProxyPool:
    def __init__(self, entries: list[str], cooldown: float = 120.0, mode: str = "direct"):
        self.mode = mode
        self.cooldown = cooldown
        self._entries = [ProxyEntry(url) for url in (normalize(e) for e in entries or []) if url]
        self._lock = asyncio.Lock()

    def __len__(self) -> int:
        return len(self._entries)

    @property
    def enabled(self) -> bool:
        return self.mode == "rotate" and bool(self._entries)

    async def acquire(self) -> str | None:
        if not self.enabled:
            return None
        while True:
            async with self._lock:
                ready = [e for e in self._entries if e.ready]
                if ready:
                    entry = min(ready, key=lambda e: (e.in_use, e.fails, e.cooldown_until))
                    entry.in_use += 1
                    return entry.url
                wait = min(e.cooldown_until for e in self._entries) - time.monotonic()
                if wait <= 0:
                    entry = min(self._entries, key=lambda e: (e.in_use, e.fails, e.cooldown_until))
                    entry.in_use += 1
                    return entry.url
            await asyncio.sleep(min(wait + 0.2, 15))

    async def release(self, url: str | None, *, ok: bool = True) -> None:
        if not url:
            return
        async with self._lock:
            for e in self._entries:
                if e.url == url:
                    e.in_use = max(0, e.in_use - 1)
                    if ok:
                        e.fails = max(0, e.fails - 1)
                    else:
                        e.fails += 1
                        e.cooldown_until = time.monotonic() + self.cooldown
                    break

    def stats(self) -> dict:
        now = time.monotonic()
        return {
            "total": len(self._entries),
            "ready": sum(1 for e in self._entries if e.ready),
            "cooling": sum(1 for e in self._entries if not e.ready),
            "in_use": sum(e.in_use for e in self._entries),
            "now": now,
        }
