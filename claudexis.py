"""Claudexis API client (virtual numbers + OTP) used by the AlloFresh tooling."""
import os, time
import requests

BASE = "https://claudexis.com"
KEY = os.environ.get("CLAUDEXIS_API_KEY", "80892796e27a4a9c1a29c04221b9219ee3f5867a3f3278ba7d010916fa5ee4fd")

def _h():
    return {"X-API-KEY": KEY}

def get(path, **params):
    r = requests.get(BASE + path, headers=_h(), params=params, timeout=30)
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {"raw": r.text}

def profile():
    return get("/api/profile")

def services(q):
    return get("/api/services", q=q)

def offers(service_id, country_id=91):
    return get("/api/otp-services", service_id=service_id, country_id=country_id)

def cheapest_offer(service_id, country_id=91, max_price=None):
    st, js = offers(service_id, country_id)
    rows = [c for c in (js or {}).get("countries", []) if c.get("can_order")]
    if max_price is not None:
        rows = [c for c in rows if c.get("final_price", 10**9) <= max_price]
    rows.sort(key=lambda c: (c.get("final_price") or 10**9))
    return rows[0] if rows else None

def order(otp_service_id, quantity=1):
    return get("/api/order-v2", otp_service_id=otp_service_id, quantity=quantity)

def order_status(order_uuid, check_sms=True):
    st, js = get(f"/api/virtual-number/orders/{order_uuid}")
    return st, js

def sms(order_ref):
    return get(f"/api/virtual-number/orders/{order_ref}/sms")

def finish(order_ref):
    return get(f"/api/virtual-number/orders/{order_ref}/finish")

def cancel(order_ref, reason="no sms"):
    return get(f"/api/virtual-number/orders/{order_ref}/cancel", reason=reason)

def request_sms(order_ref):
    return get(f"/api/virtual-number/orders/{order_ref}/request-sms")

def _sms_items(body):
    """Normalize the message containers the API uses (all_messages, new_messages, sms)."""
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    for key in ("all_messages", "new_messages", "sms"):
        raw = body.get(key) or data.get(key) or []
        if isinstance(raw, dict):
            return [raw[k] for k in sorted(raw, key=lambda x: int(x) if str(x).isdigit() else 0)]
        if raw:
            return raw
    return []


def wait_for_code(order_ref, timeout=300, interval=3, exclude=()):
    """Poll an order until an SMS with a 4-8 digit code arrives. Returns (code, message)."""
    import re
    deadline = time.time() + timeout
    while time.time() < deadline:
        st, js = sms(order_ref)
        body = js or {}
        for msg in _sms_items(body):
            code = str(msg.get("code") or "").strip()
            text = msg.get("text") or msg.get("message") or msg.get("body") or ""
            if not code:
                m = re.search(r"\b(\d{4,8})\b", text)
                code = m.group(1) if m else ""
            if code and code not in exclude:
                return code, text
        if body.get("has_sms") is False and (body.get("status") in ("canceled", "expired", "finished")):
            break
        time.sleep(interval)
    return None, None

if __name__ == "__main__":
    import json, sys
    cmd = sys.argv[1]
    if cmd == "offers":
        print(json.dumps(cheapest_offer(int(sys.argv[2])), indent=1))
    elif cmd == "order":
        print(json.dumps(order(int(sys.argv[2])), indent=1))
