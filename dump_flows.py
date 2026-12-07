import json, sys, os
from mitmproxy.io import FlowReader

src = sys.argv[1]
out = sys.argv[2]
tmp = src + ".copy"
with open(src, "rb") as f, open(tmp, "wb") as g:
    g.write(f.read())

rows = []
with open(tmp, "rb") as f:
    for flow in FlowReader(f).stream():
        if flow.request is None:
            continue
        r = flow.request
        rec = {
            "method": r.method,
            "url": r.pretty_url,
            "req_headers": dict(r.headers),
            "req_body": None,
            "status": None,
            "resp_headers": None,
            "resp_body": None,
        }
        try:
            t = r.get_text(strict=False)
            if t is not None:
                rec["req_body"] = t[:6000]
        except Exception:
            pass
        if flow.response is not None:
            resp = flow.response
            rec["status"] = resp.status_code
            rec["resp_headers"] = dict(resp.headers)
            ct = resp.headers.get("content-type", "")
            if any(k in ct for k in ("json", "text", "xml", "javascript")):
                try:
                    t = resp.get_text(strict=False)
                    if t is not None:
                        rec["resp_body"] = t[:12000]
                except Exception:
                    pass
            else:
                rec["resp_body"] = f"<{ct} {len(resp.content or b'')} bytes>"
        rows.append(rec)

with open(out, "w", encoding="utf-8") as f:
    json.dump(rows, f, ensure_ascii=False, indent=1)
print(f"flows={len(rows)} -> {out}")
