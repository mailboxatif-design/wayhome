"""Temporary family on the live server for the emulator test.
Usage: live_family.py create | approve | status | delete"""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = "https://wayhome-one.vercel.app"
STATE = __file__ + ".state"


def call(method, path, body=None, token=None):
    req = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"{}")


cmd = sys.argv[1]
if cmd == "create":
    email = f"emulator{int(time.time())}@example.com"
    tok = call("POST", "/api/auth/register", {"family_name": "Emulator Test", "email": email, "password": "temp12345"})["token"]
    call("POST", "/api/places", {"name": "Home", "kind": "home", "lat": 33.7294, "lon": 73.0931, "radius": 150}, tok)
    call("POST", "/api/places", {"name": "School", "kind": "school", "lat": 33.7104, "lon": 73.0405, "radius": 150}, tok)
    code = call("GET", "/api/overview", token=tok)["family"]["code"]
    json.dump({"tok": tok}, open(STATE, "w"))
    print(code.replace("-", ""))
else:
    tok = json.load(open(STATE))["tok"]
    ov = call("GET", "/api/overview", token=tok)
    if cmd == "approve":
        for c in ov["children"]:
            call("POST", f"/api/children/{c['id']}/approve", token=tok)
        print("approved", [c["name"] for c in ov["children"]])
    elif cmd == "status":
        for c in ov["children"]:
            print(c["name"], c["state"], "battery", c["battery"], "seen", c["seconds_ago"], "s ago",
                  "trip to", (c["trip"] or {}).get("to"), "eta_s", (c["trip"] or {}).get("eta_s"))
        print("alerts:", [a["text"] for a in ov["alerts"]])
    elif cmd == "message":
        for c in ov["children"]:
            call("POST", "/api/messages", {"child_id": c["id"], "text": sys.argv[2]}, tok)
        print("sent")
    elif cmd == "delete":
        call("POST", "/api/account/delete", {"password": "temp12345"}, tok)
        print("deleted")
