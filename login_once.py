"""End-to-end login for a saved account using a Claudexis number."""
import json, sys
import api_client as af
import claudexis as cx

path = sys.argv[1]
order_ref = sys.argv[2]
acct = json.load(open(path, encoding="utf-8"))
dev = acct["device"]
phone = acct["phone"]

# Codes already in the order (from registration) must not be reused.
_, seed = cx.sms(order_ref)
known = {m.get("code") for m in cx._sms_items(seed or {}) if m.get("code")}
print("known codes:", known, flush=True)

st, js, _ = af.login_code(phone, "sms", device=dev)
auth_id = (js or {}).get("data", {}).get("login_id")
print("login code requested:", st, auth_id, flush=True)

code, text = cx.wait_for_code(order_ref, timeout=240, interval=3, exclude=known)
print("sms:", text, flush=True)
if not code:
    sys.exit(2)

st, js, _ = af.call(
    "POST",
    "/api/id_ID/v1/auth/login/code/verify",
    body={"login_id": auth_id, "phone": phone, "code": code},
    device=dev,
)
print("verify:", st, flush=True)
token = ((js or {}).get("data") or {}).get("access_token")
if not token:
    print(json.dumps(js, indent=1))
    sys.exit(3)

acct["token"] = token
acct["last_auth_id"] = auth_id
json.dump(acct, open(path, "w", encoding="utf-8"), indent=1)
print("token updated", flush=True)
