"""Typed errors and classification for AlloFresh responses."""
from __future__ import annotations

MAX_COOLDOWN = 300.0


class AlloFreshError(Exception):
    def __init__(self, key: str, status: int, message: str, *, retryable: bool = False, cooldown: float = 0.0):
        super().__init__(f"{key} ({status}): {message}")
        self.key = str(key)
        self.status = status
        self.message = str(message)
        self.retryable = retryable
        self.cooldown = max(0.0, float(cooldown or 0.0))


# key -> (retryable, cooldown seconds, human hint)
RULES: dict[str, tuple[bool, float, str]] = {
    "MaxRegistrationCountPerDeviceExceeded": (True, 0.0, "limit device, ganti identitas"),
    "ErrorSubmitRegistrationOTPRateLimitExceeded": (True, 80.0, "rate limit OTP, cooldown + ganti proxy"),
    "ErrorSubmitLoginOTPRateLimitExceeded": (True, 80.0, "rate limit OTP login, cooldown + ganti proxy"),
    "ErrorVerifyRegistrationUsingOTPExpiredFlow": (True, 0.0, "flow OTP kedaluwarsa, ulangi"),
    "ErrorVerifyLoginUsingOTPExpiredFlow": (True, 0.0, "flow login kedaluwarsa, ulangi"),
    "ErrorVerifyRegistrationUsingOTPInvalidCode": (True, 0.0, "kode salah, pakai kode terbaru"),
    "ErrorVerifyLoginUsingOTPInvalidCode": (True, 0.0, "kode salah, pakai kode terbaru"),
    "ErrorEmptyLoginID": (False, 0.0, "login_id kosong"),
    "ErrorEmptyRegistrationID": (False, 0.0, "registration_id kosong"),
    "no_registration_id": (True, 0.0, "registration_id tidak ada di respons"),
    "no_login_id": (True, 0.0, "login_id tidak ada di respons"),
    "no_token": (True, 0.0, "token tidak ada di respons"),
    "otp_timeout": (True, 0.0, "kode OTP tidak masuk"),
    "otp_exhausted": (True, 0.0, "percobaan OTP habis"),
    "transport": (True, 0.0, "koneksi gagal, periksa proxy/jaringan"),
}


def classify(status: int, payload: dict, *, retry_after: float | None = None) -> AlloFreshError:
    payload = payload if isinstance(payload, dict) else {}
    raw_key = payload.get("key")
    key = str(raw_key).strip() if raw_key else f"http_{status}"
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    raw_message = payload.get("message") or meta.get("message") or key
    message = raw_message if isinstance(raw_message, str) else str(raw_message)

    default_cooldown = 80.0 if status == 429 else 0.0
    retryable, cooldown, hint = RULES.get(key, (status >= 500 or status == 429, default_cooldown, ""))
    if key.startswith("http_") and 400 <= status < 500:
        retryable = True
    if retry_after and retry_after > 0:
        cooldown = max(cooldown, min(float(retry_after), MAX_COOLDOWN))
    cooldown = min(cooldown, MAX_COOLDOWN)
    return AlloFreshError(key, status, f"{message} — {hint}" if hint else message, retryable=retryable, cooldown=cooldown)


def is_device_limit(err: AlloFreshError) -> bool:
    return err.key == "MaxRegistrationCountPerDeviceExceeded"


def is_rate_limit(err: AlloFreshError) -> bool:
    if "RateLimit" in err.key or err.status == 429:
        return True
    text = err.message.lower()
    return "terlalu banyak" in text or "rate limit" in text


def is_otp_expired(err: AlloFreshError) -> bool:
    return "ExpiredFlow" in err.key or err.status == 410


def is_invalid_code(err: AlloFreshError) -> bool:
    return "InvalidCode" in err.key
