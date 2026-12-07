"""End-to-end single account registration using a Claudexis number."""
import json, os, sys, time, uuid
import api_client as af
import claudexis as cx

OUT = os.path.join(os.path.dirname(__file__), "accounts")
os.makedirs(OUT, exist_ok=True)

def fresh_device():
    return {
        "device-id": str(uuid.uuid4()),
        "weak-fpid": uuid.uuid4().hex + uuid.uuid4().hex,
        "fpid": "ZZ" + uuid.uuid4().hex[:18],
        "device-ad-id": f"{uuid.uuid4().int % 10**13}-{uuid.uuid4().int % 10**18}",
    }

phone = sys.argv[1]
order_ref = sys.argv[2]
exclude = set(sys.argv[3:])
dev = fresh_device()

af.handshake(device=dev)
st, js, _ = af.exists(phone, device=dev)
exists = bool((js or {}).get("data", {}).get("exists"))
print("exists:", st, exists, flush=True)

if exists:
    st, js, _ = af.login_code(phone, "sms", device=dev)
    flow = "login"
    ident = (js or {}).get("data", {}).get("login_id")
else:
    st, js, _ = af.send_code(phone, "sms", device=dev)
    flow = "register"
    ident = (js or {}).get("data", {}).get("registration_id")
print(f"{flow} code requested:", st, ident, flush=True)

code, text = cx.wait_for_code(order_ref, timeout=300, interval=3, exclude=exclude)
print("sms:", text, flush=True)
if not code:
    print("NO CODE")
    sys.exit(2)

if flow == "login":
    st, js, _ = af.login_verify(ident, phone, code, device=dev)
else:
    st, js, _ = af.verify(ident, phone, code, device=dev)
print("verify:", st, flush=True)
token = ((js or {}).get("data") or {}).get("access_token")
if not token:
    print(json.dumps(js, indent=1))
    sys.exit(3)

st, me, _ = af.me(token, device=dev)
print("me:", st, me.get("id"), me.get("phonenumber"), flush=True)

acct = {
    "phone": phone,
    "flow": flow,
    "token": token,
    "device": dev,
    "customer_id": (me or {}).get("id"),
    "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    "order_ref": order_ref,
    "session": ((js or {}).get("data") or {}).get("session"),
}
path = os.path.join(OUT, phone.lstrip("+") + ".json")
with open(path, "w", encoding="utf-8") as f:
    json.dump(acct, f, indent=1)
print("saved", path, flush=True)
