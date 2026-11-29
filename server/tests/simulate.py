"""End-to-end check of the WayHome API: a parent, places, a child pairing, a walk home, ETA, chat, SOS."""
import json
import math
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
HOME = (33.7294, 73.0931)
SCHOOL = (33.7104, 73.0405)
OK = True


def call(method, path, body=None, token=None, device=None, expect=200):
    req = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if device:
        req.add_header("X-Device-Token", device)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            code, data = r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        code, data = e.code, json.loads(e.read() or b"{}")
    if code != expect:
        raise AssertionError(f"{method} {path} -> {code} {data} (expected {expect})")
    return data


def check(name, cond, detail=""):
    global OK
    print(("  PASS  " if cond else "  FAIL  ") + name + (f"  [{detail}]" if detail else ""))
    OK = OK and bool(cond)


def path_points(a, b, n):
    return [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(n + 1)]


email = f"test{int(time.time())}@example.com"
print("Parent account")
r = call("POST", "/api/auth/register", {"family_name": "Test Family", "email": email, "password": "secret123"})
tok = r["token"]
call("POST", "/api/auth/login", {"email": email, "password": "wrong"}, expect=401)
tok = call("POST", "/api/auth/login", {"email": email, "password": "secret123"})["token"]
check("register + login", bool(tok))
call("GET", "/api/overview", expect=401)

print("Places")
call("POST", "/api/places", {"name": "Home", "kind": "home", "lat": HOME[0], "lon": HOME[1], "radius": 150}, tok)
call("POST", "/api/places", {"name": "School", "kind": "school", "lat": SCHOOL[0], "lon": SCHOOL[1], "radius": 150}, tok)
ov = call("GET", "/api/overview", token=tok)
check("2 places saved", len(ov["places"]) == 2)
code = ov["family"]["code"]

print("Pairing")
call("POST", "/api/device/pair", {"code": "XXX-XXX", "name": "Nobody"}, expect=404)
p = call("POST", "/api/device/pair", {"code": code.lower().replace("-", " "), "name": "Ayaan"})
dev = p["token"]
s = call("POST", "/api/device/sync", {"pings": [{"lat": SCHOOL[0], "lon": SCHOOL[1], "t": int(time.time() * 1000)}]}, device=dev)
check("child waits for approval", s["approved"] is False)
ov = call("GET", "/api/overview", token=tok)
kid = ov["children"][0]
check("parent sees pending child", kid["state"] == "pending" and kid["name"] == "Ayaan")
call("POST", f"/api/children/{kid['id']}/approve", token=tok)
call("POST", "/api/device/sync", {"pings": []}, device="not-a-token", expect=401)

print("Yesterday: school -> home in 30 min (teaches the typical time)")
now = time.time()
t0 = now - 86400
pts = [(SCHOOL, t0 - 600)] + [(pt, t0 + i * 60) for i, pt in enumerate(path_points(SCHOOL, HOME, 30))]
call("POST", "/api/device/sync", {"pings": [{"lat": a[0], "lon": a[1], "acc": 10, "battery": 80, "t": int(t * 1000)} for a, t in pts]}, device=dev)
ov = call("GET", "/api/overview", token=tok)
check("arrived home yesterday", ov["children"][0]["state"] == "home", ov["children"][0]["state"])

print("Today: at school, then walking home (offline-cached batch)")
start = now - 12 * 60
route = path_points(SCHOOL, HOME, 30)
today = [(SCHOOL, start - 1200, 70)] + [(route[i], start + i * 60, 68) for i in range(13)]
s = call("POST", "/api/device/sync", {"pings": [{"lat": a[0], "lon": a[1], "acc": 12, "battery": b, "t": int(t * 1000)} for a, t, b in today], "battery": 64}, device=dev)
st = s["status"]
check("child is in transit", st["state"] == "transit", st["state"])
trip = st["trip"] or {}
check("destination guessed = Home", trip.get("to") == "Home", trip.get("to"))
check("uses past trip in ETA", "past trip" in (trip.get("basis") or ""), trip.get("basis"))
eta_min = (trip.get("eta_s") or 0) / 60
check("ETA about 17 min (30-min walk, 13 done)", 12 <= eta_min <= 22, f"{eta_min:.1f} min")
tm_ = trip.get("typical_min") or [0, 0]
check("typical time learned (~27 min zone-to-zone)", 24 <= tm_[0] <= 30, tm_)
check("progress ~40%", trip.get("progress") and 0.3 < trip["progress"] < 0.55, trip.get("progress"))
check("battery 64%", st["battery"] == 64)

print("Old cached ping must not move the child backwards")
call("POST", "/api/device/sync", {"pings": [{"lat": SCHOOL[0], "lon": SCHOOL[1], "t": int((start - 3000) * 1000)}]}, device=dev)
st2 = call("GET", "/api/overview", token=tok)["children"][0]
check("still in transit", st2["state"] == "transit")

print("Distance + Refresh")
ov = call("GET", "/api/overview", token=tok)
k0 = ov["children"][0]
school_id = str([p for p in ov["places"] if p["kind"] == "school"][0]["id"])
check("distance from School given in metres", 1500 < k0["dist"][school_id] < 3000, k0["dist"])
s = call("POST", "/api/device/sync", {"pings": []}, device=dev)
check("no locate request before Refresh", s["locate_s"] == 0)
call("POST", "/api/locate-all", {}, tok)
s = call("POST", "/api/device/sync", {"pings": []}, device=dev)
check("phone told to send location now (~180 s window)", 150 < s["locate_s"] <= 180, s["locate_s"])
check("dashboard shows 'asking phones'", call("GET", "/api/overview", token=tok)["locating_until"] is not None)

print("Chat + broadcast + SOS")
call("POST", "/api/messages", {"child_id": kid["id"], "text": "Come straight home"}, tok)
call("POST", "/api/messages", {"child_id": None, "text": "Dinner at 7"}, tok)
s = call("POST", "/api/device/sync", {"after_msg_id": 0}, device=dev)
texts = [m["text"] for m in s["messages"]]
check("child receives direct + broadcast", "Come straight home" in texts and "Dinner at 7" in texts, texts)
last = max(m["id"] for m in s["messages"])
s = call("POST", "/api/device/sync", {"after_msg_id": last}, device=dev)
check("no duplicates after cursor", s["messages"] == [])
call("POST", "/api/device/message", {"text": "I'm on my way", "kind": "quick"}, device=dev)
call("POST", "/api/device/message", {"text": "I need help", "kind": "sos"}, device=dev)
ov = call("GET", "/api/overview", token=tok)
sos = [a for a in ov["alerts"] if a["level"] == "sos"]
check("parent sees SOS alert with location", len(sos) == 1 and sos[0]["lat"] is not None)
check("unread count 2", ov["children"][0]["unread"] == 2, ov["children"][0]["unread"])
call("POST", f"/api/messages/{sos[0]['message_id']}/ack", token=tok)
ov = call("GET", "/api/overview", token=tok)
check("SOS cleared after ack", not [a for a in ov["alerts"] if a["level"] == "sos"])
s = call("POST", "/api/device/sync", {"after_msg_id": last}, device=dev)
check("child told help is coming", any("SOS" in m["text"] for m in s["messages"]))
msgs = call("GET", f"/api/messages?child_id={kid['id']}", token=tok)
check("parent chat thread has 5 messages", len(msgs) == 5, len(msgs))

print("Arrive home today")
rest = [(route[i], start + i * 60) for i in range(13, 31)]
s = call("POST", "/api/device/sync", {"pings": [{"lat": a[0], "lon": a[1], "acc": 10, "t": int(min(t, now) * 1000)} for a, t in rest]}, device=dev)
check("state = home", s["status"]["state"] == "home", s["status"]["state"])
s = call("POST", "/api/device/sync", {"pings": [{"lat": HOME[0] + 0.01, "lon": HOME[1], "acc": 1500, "t": int(now * 1000) + 1000}]}, device=dev)
check("rough tower position does not count as leaving home", s["status"]["state"] == "home", s["status"]["state"])
tr = call("GET", f"/api/children/{kid['id']}/trail?hours=30", token=tok)
check("timeline has leave + arrive events", [e["kind"] for e in tr["events"]][-2:] == ["leave", "arrive"])

print("Security")
other = call("POST", "/api/auth/register", {"family_name": "Other", "email": "o" + email, "password": "secret123"})["token"]
call("GET", f"/api/children/{kid['id']}/trail", token=other, expect=404)
call("GET", f"/api/messages?child_id={kid['id']}", token=other, expect=404)
check("other families cannot see this child", True)
call("DELETE", f"/api/children/{kid['id']}", token=tok)
call("POST", "/api/device/sync", {"pings": []}, device=dev, expect=401)
check("removed phone is rejected", True)

print("Clean up test accounts")
call("POST", "/api/account/delete", {"password": "wrong"}, token=tok, expect=401)
call("POST", "/api/account/delete", {"password": "secret123"}, token=tok)
call("POST", "/api/account/delete", {"password": "secret123"}, token=other)
call("POST", "/api/auth/login", {"email": email, "password": "secret123"}, expect=401)
check("test accounts deleted", True)

print("\nALL PASSED" if OK else "\nSOME CHECKS FAILED")
sys.exit(0 if OK else 1)
