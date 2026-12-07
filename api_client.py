"""Minimal AlloFresh auth client derived from captured traffic.

Device identity values come from the capture so behavior matches the emulator.
"""
import json, sys, uuid, time, gzip
import requests

BASE = "https://allofresh.id"
SOURCE = "83504"  # store/auth source code observed in captures
DEVICE = {
    "device-id": "3bb6ed67-00fe-4837-803e-6c123fd99ffa",
    "device-model": "SM-A5560",
    "device-brand": "Samsung",
    "device-ad-id": "1793947346406-339157627033892749",
    "weak-fpid": "307d5fc6a59216acdfeb02f2056279262140c46cedf34531beb62d4dacfbbf16",
    "fpid": "B8d0UBGwhaYrAXYHnVR3",
}

def headers(extra=None, device=None):
    h = {
        "user-agent": "Dart/3.5 (dart:io)",
        "mobile-version": "3.1.0 (30010001)",
        "mobile-build-number": "30010001",
        "mobile-os": "android",
        "source-code": SOURCE,
        "appsflyer-campaign-name": "organic",
        "targeted_segment": "new_user",
        "x-request-id": str(uuid.uuid4()),
        "accept-encoding": "gzip",
    }
    h.update(device or DEVICE)
    if extra:
        h.update(extra)
    return h

def call(method, path, *, body=None, token=None, extra_headers=None, device=None, timeout=30):
    h = headers(extra_headers, device)
    if token:
        h["authorization"] = "Bearer " + token
    data = None
    if body is not None:
        h["content-type"] = "application/json"
        data = json.dumps(body)
    r = requests.request(method, BASE + path, headers=h, data=data, timeout=timeout)
    txt = r.text
    try:
        j = r.json()
    except Exception:
        j = None
    return r.status_code, j, txt

def handshake(token=None, device=None):
    return call("POST", "/api/id_ID/v1/auth/handshake", token=token, device=device)

def exists(phone, device=None):
    return call("GET", "/api/id_ID/v1/auth/customers/exists?phone_number=" + requests.utils.quote(phone) + "&source_code=" + SOURCE, device=device)

def send_code(phone, sender="sms", device=None):
    return call("POST", "/api/id_ID/v1/auth/registration/code", body={"phone": phone, "sender_type": sender}, device=device)

def verify(registration_id, phone, code, device=None):
    return call("POST", "/api/id_ID/v1/auth/registration/code/verify", body={"registration_id": registration_id, "phone": phone, "code": code}, device=device)

def login_code(phone, sender="sms", device=None):
    return call("POST", "/api/id_ID/v1/auth/login/code", body={"phone": phone, "sender_type": sender}, device=device)

def login_verify(auth_id, phone, code, device=None):
    return call("POST", "/api/id_ID/v1/auth/login/code/verify", body={"auth_id": auth_id, "phone": phone, "code": code}, device=device)

def me(token, device=None):
    return call("GET", "/rest/id_ID/V1/customers/me", token=token, device=device)

if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "probe":
        phone = sys.argv[2] if len(sys.argv) > 2 else "+628999999001"
        print("handshake:", handshake()[0:2])
        print("exists:", exists(phone)[0:2])
        print("send_code(sms):", send_code(phone)[0:2])
    elif cmd == "send":
        phone = sys.argv[2]
        sender = sys.argv[3] if len(sys.argv) > 3 else "sms"
        print(json.dumps(send_code(phone, sender)[1], indent=1))
    elif cmd == "verify":
        print(json.dumps(verify(sys.argv[2], sys.argv[3], sys.argv[4])[1], indent=1))
