"""Measure the registration OTP rate limit with rotating device identities."""
import json, sys, time, uuid
import api_client as af

def fresh():
    return {
        "device-id": str(uuid.uuid4()),
        "weak-fpid": uuid.uuid4().hex + uuid.uuid4().hex,
        "fpid": "ZZ" + uuid.uuid4().hex[:18],
        "device-ad-id": f"{uuid.uuid4().int % 10**13}-{uuid.uuid4().int % 10**18}",
    }

delay = float(sys.argv[1]) if len(sys.argv) > 1 else 2
count = int(sys.argv[2]) if len(sys.argv) > 2 else 8
base = int(sys.argv[3]) if len(sys.argv) > 3 else 20

for i in range(count):
    phone = f"+6289999991{i + base:02d}"
    dev = fresh()
    af.handshake(device=dev)
    st, js, txt = af.send_code(phone, "sms", device=dev)
    key = (js or {}).get("key") if isinstance(js, dict) else None
    msg = (js or {}).get("message") if isinstance(js, dict) else None
    print(f"{i+1:02d} {phone} -> {st} {key} {msg}")
    if st == 200:
        print("   registration_id:", (js.get("data") or {}).get("registration_id"))
    time.sleep(delay)
