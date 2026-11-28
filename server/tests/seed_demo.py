"""Creates a demo family (for screenshots / trying the dashboard locally). Prints the parent token."""
import json
import sys
import time
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
HOME = (33.7294, 73.0931)
SCHOOL = (33.7104, 73.0405)


def call(method, path, body=None, token=None, device=None):
    req = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if device:
        req.add_header("X-Device-Token", device)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def path_points(a, b, n):
    return [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(n + 1)]

email = f"demo{int(time.time())}@example.com"
tok = call("POST", "/api/auth/register", {"family_name": "Khan Family", "email": email, "password": "demo1234"})["token"]
call("POST", "/api/places", {"name": "Home", "kind": "home", "lat": HOME[0], "lon": HOME[1], "radius": 150}, tok)
call("POST", "/api/places", {"name": "School", "kind": "school", "lat": SCHOOL[0], "lon": SCHOOL[1], "radius": 150}, tok)
code = call("GET", "/api/overview", token=tok)["family"]["code"]
now = time.time()
route = path_points(SCHOOL, HOME, 30)


def kid(name, pings, battery):
    dev = call("POST", "/api/device/pair", {"code": code, "name": name})["token"]
    cid = [c for c in call("GET", "/api/overview", token=tok)["children"] if c["name"] == name][0]["id"]
    call("POST", f"/api/children/{cid}/approve", token=tok)
    call("POST", "/api/device/sync", {"pings": pings, "battery": battery}, device=dev)
    return dev, cid


yday = [{"lat": SCHOOL[0], "lon": SCHOOL[1], "acc": 10, "t": int((now - 86400 - 600) * 1000)}] + \
       [{"lat": p[0], "lon": p[1], "acc": 10, "t": int((now - 86400 + i * 60) * 1000)} for i, p in enumerate(route)]
start = now - 18 * 60
today = [{"lat": SCHOOL[0], "lon": SCHOOL[1], "acc": 10, "t": int((start - 900) * 1000)}] + \
        [{"lat": p[0], "lon": p[1], "acc": 9, "t": int((start + i * 60) * 1000)} for i, p in enumerate(route[:19])]
dev_a, cid_a = kid("Ayaan", yday + today, 64)
kid("Sara", [{"lat": SCHOOL[0] + 0.0004, "lon": SCHOOL[1] + 0.0003, "acc": 15, "t": int((now - 60) * 1000)}], 81)
kid("Zain", [{"lat": HOME[0] - 0.0003, "lon": HOME[1] + 0.0002, "acc": 12, "t": int((now - 120) * 1000)}], 45)
call("POST", "/api/messages", {"child_id": cid_a, "text": "Come straight home after school 🙂"}, tok)
call("POST", "/api/device/message", {"text": "OK! Leaving now", "kind": "text"}, device=dev_a)
call("POST", "/api/messages", {"child_id": None, "text": "Dinner at 7, be home by 6:30!"}, tok)
call("POST", "/api/device/message", {"text": "I'm on my way", "kind": "quick"}, device=dev_a)
call("POST", "/api/device/pair", {"code": code, "name": "Hamza"})  # pending approval
print(tok)
print(code)
