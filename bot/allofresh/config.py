"""Configuration loaded from YAML + environment.

The config file lives next to the package (``bot/config.yaml``) so the bot can be
started from any working directory. Environment variables override secrets.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, fields
from pathlib import Path

import yaml

BOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = BOT_DIR / "config.yaml"


@dataclass
class Settings:
    # AlloFresh
    store_code: str = "83504"
    otp_sender: str = "sms"

    # Queue
    concurrency: int = 3
    max_attempts: int = 3
    send_gap: float = 2.5
    rate_cooldown: float = 80.0
    manual_code_timeout: float = 300.0

    # OTP provider
    service_id: int = 103
    country_id: int = 91
    price_cap: int = 1500
    otp_timeout: float = 180.0
    otp_interval: float = 2.5
    min_balance: int = 500
    claudexis_key: str = ""

    # Proxies
    proxy_mode: str = "direct"  # direct | rotate
    proxies: list[str] = field(default_factory=list)
    proxy_fail_cooldown: float = 120.0

    # Account profile / identity
    auto_profile: bool = True
    identity_mode: str = "random"  # random | custom
    first_name: str = ""  # dipakai bila identity_mode=custom (kosong = random)
    last_name: str = ""
    name_gender: str = "any"  # male | female | any

    # Address (diisi saat registrasi)
    fill_address: bool = True
    address_mode: str = "none"  # none | keyword | manual (opt-in: set keyword + address_keyword)
    address_keyword: str = ""  # mis. "Lebak Bulus Jakarta Selatan"
    address_label: str = "Rumah"
    auto_store_from_address: bool = True  # tentukan store_code dari alamat
    geocoder: str = "nominatim"  # nominatim | google
    google_api_key: str = ""
    # Alamat manual eksplisit (dipakai bila address_mode=manual)
    address_manual: dict = field(default_factory=dict)

    # Token lifecycle
    token_ttl_days: float = 7.0
    refresh_margin_hours: float = 24.0  # refresh bila sisa < margin
    auto_refresh: bool = False  # loop refresh token di background
    refresh_interval: float = 1800.0  # jeda cek refresh (detik)
    auto_health: bool = False  # loop health check akun di background
    health_interval: float = 3600.0

    # Resume & ketahanan
    resume_on_start: bool = True
    global_backoff_threshold: int = 8  # rate-limit beruntun -> pause global
    global_backoff_cooldown: float = 120.0

    # Keamanan
    encrypt_tokens: bool = False
    encrypt_key: str = ""  # Fernet key; atau env BOT_ENC_KEY

    # Keep the rental active after registration so the account can auto-login
    # again during the rental window (finish disables further SMS).
    finish_orders: bool = False
    # Auto-finish held orders after this many seconds to free Claudexis slots.
    order_hold_seconds: float = 300.0

    # Telegram
    telegram_token: str = ""
    telegram_admins: list[int] = field(default_factory=list)

    # Storage
    db_path: str = str(BOT_DIR / "data" / "bot.sqlite3")
    export_dir: str = str(BOT_DIR / "data" / "exports")

    @staticmethod
    def load(path: str | os.PathLike | None = None) -> Settings:
        p = Path(path or os.environ.get("BOT_CONFIG") or DEFAULT_CONFIG)
        raw: dict = {}
        if p.exists():
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            if not isinstance(raw, dict):
                raw = {}
        env = os.environ
        if env.get("CLAUDEXIS_API_KEY"):
            raw["claudexis_key"] = env["CLAUDEXIS_API_KEY"]
        if env.get("TELEGRAM_BOT_TOKEN"):
            raw["telegram_token"] = env["TELEGRAM_BOT_TOKEN"]
        if env.get("BOT_DB"):
            raw["db_path"] = env["BOT_DB"]
        if env.get("GOOGLE_API_KEY"):
            raw["google_api_key"] = env["GOOGLE_API_KEY"]
        if env.get("BOT_ENC_KEY"):
            raw["encrypt_key"] = env["BOT_ENC_KEY"]
        if env.get("BOT_ADDRESS_KEYWORD"):
            raw["address_keyword"] = env["BOT_ADDRESS_KEYWORD"]
        if env.get("BOT_PROXIES"):
            raw["proxies"] = [x for x in env["BOT_PROXIES"].split(",") if x.strip()]
        if isinstance(raw.get("proxies"), str):
            raw["proxies"] = [x.strip() for x in re.split(r"[,\s]+", raw["proxies"]) if x.strip()]
        if isinstance(raw.get("telegram_admins"), str):
            raw["telegram_admins"] = [x.strip() for x in raw["telegram_admins"].replace(",", " ").split() if x.strip()]
        if isinstance(raw.get("telegram_admins"), list):
            admins = []
            for value in raw["telegram_admins"]:
                try:
                    admins.append(int(value))
                except (TypeError, ValueError):
                    pass
            raw["telegram_admins"] = admins
        for name in ("concurrency", "max_attempts", "price_cap", "service_id", "country_id", "min_balance", "global_backoff_threshold"):
            try:
                if name in raw and raw[name] is not None:
                    raw[name] = int(raw[name])
            except (TypeError, ValueError):
                raw.pop(name, None)
        for name in (
            "send_gap", "rate_cooldown", "manual_code_timeout", "otp_timeout", "otp_interval",
            "proxy_fail_cooldown", "order_hold_seconds", "token_ttl_days", "refresh_margin_hours",
            "refresh_interval", "health_interval", "global_backoff_cooldown",
        ):
            try:
                if name in raw and raw[name] is not None:
                    raw[name] = float(raw[name])
            except (TypeError, ValueError):
                raw.pop(name, None)
        for name in (
            "auto_profile", "finish_orders", "fill_address", "auto_store_from_address",
            "auto_refresh", "auto_health", "resume_on_start", "encrypt_tokens",
        ):
            if isinstance(raw.get(name), str):
                raw[name] = raw[name].strip().lower() in ("1", "true", "yes", "ya", "on")
        if not isinstance(raw.get("address_manual"), dict):
            raw.pop("address_manual", None)
        known = {f.name for f in fields(Settings)}
        cfg = Settings(**{k: v for k, v in raw.items() if k in known and v is not None})
        if not Path(cfg.db_path).is_absolute():
            cfg.db_path = str(BOT_DIR / cfg.db_path)
        if not Path(cfg.export_dir).is_absolute():
            cfg.export_dir = str(BOT_DIR / cfg.export_dir)
        return cfg

    def validate(self) -> list[str]:
        errors: list[str] = []
        warnings: list[str] = []
        if self.concurrency < 1:
            errors.append("concurrency minimal 1")
        if self.max_attempts < 1:
            errors.append("max_attempts minimal 1")
        if self.price_cap < 1:
            errors.append("price_cap minimal 1")
        if self.otp_timeout < 30:
            errors.append("otp_timeout minimal 30 detik")
        if self.send_gap < 0:
            errors.append("send_gap tidak boleh negatif")
        if self.proxy_mode not in ("direct", "rotate"):
            errors.append("proxy_mode harus direct atau rotate")
        if self.otp_sender not in ("sms",):
            errors.append("otp_sender harus sms (WhatsApp belum reliable)")
        if self.identity_mode not in ("random", "custom"):
            errors.append("identity_mode harus random atau custom")
        if self.name_gender not in ("male", "female", "any"):
            errors.append("name_gender harus male, female, atau any")
        if self.address_mode not in ("keyword", "manual", "none"):
            errors.append("address_mode harus keyword, manual, atau none")
        if self.geocoder not in ("nominatim", "google"):
            errors.append("geocoder harus nominatim atau google")
        if self.token_ttl_days <= 0:
            errors.append("token_ttl_days harus > 0")
        if self.global_backoff_threshold < 1:
            errors.append("global_backoff_threshold minimal 1")
        if self.proxy_mode == "rotate" and not self.proxies:
            warnings.append("proxy_mode rotate tapi proxies kosong; jatuh ke direct")
        if self.identity_mode == "custom" and not self.first_name:
            warnings.append("identity_mode custom tapi first_name kosong; nama tetap random")
        if self.address_mode == "keyword" and not self.address_keyword:
            warnings.append("address_mode keyword tapi address_keyword kosong; alamat tidak diisi")
        if self.address_mode == "manual" and not self.address_manual:
            warnings.append("address_mode manual tapi address_manual kosong; alamat tidak diisi")
        if self.geocoder == "google" and not self.google_api_key:
            warnings.append("geocoder google tapi google_api_key kosong; pakai nominatim")
        if self.encrypt_tokens and not self.encrypt_key:
            warnings.append("encrypt_tokens aktif tapi encrypt_key kosong; token disimpan polos")
        if self.telegram_token and not self.telegram_admins:
            warnings.append("telegram_admins kosong; semua pengguna bisa memakai bot")
        if self.concurrency > 8:
            warnings.append("concurrency > 8 bisa mendekati rate limit Claudexis")
        if errors:
            raise ValueError("; ".join(errors))
        return warnings

    def public(self) -> dict:
        data = self.__dict__.copy()
        data["claudexis_key"] = mask(self.claudexis_key)
        data["telegram_token"] = mask(self.telegram_token)
        data["google_api_key"] = mask(self.google_api_key)
        data["encrypt_key"] = mask(self.encrypt_key)
        return data


def mask(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 12:
        return value[:3] + "…"
    return value[:6] + "…" + value[-4:]
