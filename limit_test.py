"""Probe which device identity field the registration limit is keyed on."""
import json, sys, uuid
import api_client as af

def variant(name, **over):
    dev = dict(af.DEVICE)
    for k, v in over.items():
        dev[k] = v
    return name, dev

variants = [
    variant("baseline", device_id=None),
    variant("new-device-id", **{"device-id": str(uuid.uuid4())}),
    variant("new-weak-fpid", **{"weak-fpid": uuid.uuid4().hex * 2}),
    variant("new-fpid", fpid="ZZ" + uuid.uuid4().hex[:18]),
    variant("new-ad-id", **{"device-ad-id": f"{uuid.uuid4().int % 10**13}-{uuid.uuid4().int % 10**18}"}),
    variant("all-new", **{
        "device-id": str(uuid.uuid4()),
        "weak-fpid": uuid.uuid4().hex + uuid.uuid4().hex,
        "fpid": "ZZ" + uuid.uuid4().hex[:18],
        "device-ad-id": f"{uuid.uuid4().int % 10**13}-{uuid.uuid4().int % 10**18}",
    }),
]

start = int(sys.argv[1]) if len(sys.argv) > 1 else 2
for i, (name, dev) in enumerate(variants, start):
    phone = f"+6289999990{i:02d}"
    af.handshake(device=dev)
    st, js, _ = af.send_code(phone, "sms", device=dev)
    key = (js or {}).get("key") if isinstance(js, dict) else None
    print(f"{name:14s} {phone} -> {st} key={key}")
