"""Which single identity field is enough to look like a new device?"""
import sys, time, uuid
import api_client as af

def freshval(k):
    if k == "device-id": return str(uuid.uuid4())
    if k == "weak-fpid": return uuid.uuid4().hex + uuid.uuid4().hex
    if k == "fpid": return "ZZ" + uuid.uuid4().hex[:18]
    if k == "device-ad-id": return f"{uuid.uuid4().int % 10**13}-{uuid.uuid4().int % 10**18}"

fields = [["fpid"], ["device-ad-id"], ["device-id"], ["weak-fpid"]]
base = int(sys.argv[1]) if len(sys.argv) > 1 else 40
n = 0
for fieldset in fields:
    for _ in range(3):
        n += 1
        dev = dict(af.DEVICE)
        for f in fieldset:
            dev[f] = freshval(f)
        phone = f"+6289999992{base + n:02d}"
        af.handshake(device=dev)
        st, js, _ = af.send_code(phone, "sms", device=dev)
        key = (js or {}).get("key") if isinstance(js, dict) else None
        print(f"{'+'.join(fieldset):24s} {phone} -> {st} {key}")
        time.sleep(2)
