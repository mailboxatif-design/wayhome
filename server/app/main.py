"""WayHome server: parent dashboard API + child app API."""
import datetime as dt
import hashlib
import hmac
import os
import random
import secrets
import time
from pathlib import Path
from typing import List, Optional

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from .db import (Child, Event, Family, LocateRequest, Message, Ping, Place, SessionLocal, delete_child_data,
                 init_db, utcnow)
from .tracking import apply_pings, haversine, iso, status_of

CONFIG_PROBLEMS: List[str] = []
SECRET = os.getenv("SECRET_KEY") or ""
if not SECRET:
    if os.getenv("DATABASE_URL") or os.getenv("VERCEL"):
        # Don't crash: report it clearly on every page instead (see middleware below)
        CONFIG_PROBLEMS.append("SECRET_KEY is missing. Add it in the hosting settings (Environment Variables) and redeploy.")
    SECRET = "dev-only-" + hashlib.sha256(b"wayhome-local").hexdigest()
if os.getenv("VERCEL") and not os.getenv("DATABASE_URL"):
    CONFIG_PROBLEMS.append("DATABASE_URL is missing. Add the Supabase connection string (port 6543) and redeploy.")
if "[" in os.getenv("DATABASE_URL", "") or "YOUR" in os.getenv("DATABASE_URL", ""):
    CONFIG_PROBLEMS.append("DATABASE_URL still contains the placeholder [YOUR-PASSWORD]. Put the real database password in.")
TOKEN_DAYS = 60
KEEP_PINGS_DAYS = 30
COLORS = ["#ea580c", "#2563eb", "#16a34a", "#9333ea", "#db2777", "#0891b2", "#ca8a04", "#4f46e5"]

app = FastAPI(title="WayHome", docs_url="/api/docs", redoc_url=None)
STATIC = Path(__file__).parent / "static"


@app.middleware("http")
async def _config_guard(request: Request, call_next):
    if CONFIG_PROBLEMS and request.url.path != "/api/health":
        return JSONResponse({"detail": "Server setup problem: " + " ".join(CONFIG_PROBLEMS)}, status_code=503)
    return await call_next(request)


_db_ready = False


def get_db():
    # Create tables on first use (serverless hosts like Vercel may not run startup events)
    global _db_ready
    if not _db_ready:
        init_db()
        _db_ready = True
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ---------------- helpers ----------------
def hash_pw(pw: str) -> str:
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000).hex()
    return f"pbkdf2${salt}${h}"


def check_pw(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
    except ValueError:
        return False
    calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000).hex()
    return hmac.compare_digest(calc, h)


def new_family_code(db: Session) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I confusion
    while True:
        code = "".join(random.SystemRandom().choice(alphabet) for _ in range(6))
        if not db.scalar(select(Family).where(Family.code == code)):
            return code


def norm_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def parent_family(authorization: Optional[str] = Header(None), db: Session = Depends(get_db)) -> Family:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Please log in")
    try:
        data = jwt.decode(authorization[7:], SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(401, "Session expired, please log in again")
    fam = db.get(Family, data.get("fid"))
    if not fam:
        raise HTTPException(401, "Account not found")
    return fam


def device_child(x_device_token: Optional[str] = Header(None), db: Session = Depends(get_db)) -> Child:
    if not x_device_token:
        raise HTTPException(401, "Not paired")
    child = db.scalar(select(Child).where(Child.token_hash == sha(x_device_token)))
    if not child:
        raise HTTPException(401, "This phone was removed by the parent. Please pair again.")
    return child


def msg_json(m: Message, names: dict) -> dict:
    return {"id": m.id, "child_id": m.child_id, "child_name": names.get(m.child_id), "sender": m.sender,
            "kind": m.kind, "text": m.text, "at": iso(m.created_at), "lat": m.lat, "lon": m.lon,
            "read": m.read_by_parent, "acked": m.acked, "broadcast": m.child_id is None}


_login_fails: dict = {}


def _throttle(key: str):
    now = time.time()
    fails = [t for t in _login_fails.get(key, []) if now - t < 300]
    _login_fails[key] = fails
    if len(fails) >= 8:
        raise HTTPException(429, "Too many attempts. Please wait 5 minutes.")


def _fail(key: str):
    _login_fails.setdefault(key, []).append(time.time())


# ---------------- parent: account ----------------
class RegisterIn(BaseModel):
    family_name: str = Field(min_length=1, max_length=100)
    email: str = Field(min_length=3, max_length=150)
    password: str = Field(min_length=6, max_length=200)


class LoginIn(BaseModel):
    email: str
    password: str


def _token(fam: Family) -> dict:
    exp = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=TOKEN_DAYS)
    return {"token": jwt.encode({"fid": fam.id, "exp": exp}, SECRET, algorithm="HS256"), "family": fam.name}


@app.post("/api/auth/register")
def register(body: RegisterIn, db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    if "@" not in email:
        raise HTTPException(400, "Please enter a valid email")
    if db.scalar(select(Family).where(Family.email == email)):
        raise HTTPException(400, "This email already has an account. Please log in.")
    fam = Family(name=body.family_name.strip(), email=email, pw_hash=hash_pw(body.password), code=new_family_code(db))
    db.add(fam)
    db.commit()
    return _token(fam)


@app.post("/api/auth/login")
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    key = "login:" + (request.client.host if request.client else "?")
    _throttle(key)
    fam = db.scalar(select(Family).where(Family.email == body.email.strip().lower()))
    if not fam or not check_pw(body.password, fam.pw_hash):
        _fail(key)
        raise HTTPException(401, "Wrong email or password")
    return _token(fam)


# ---------------- parent: overview ----------------
@app.get("/api/overview")
def overview(fam: Family = Depends(parent_family), db: Session = Depends(get_db)):
    places = db.scalars(select(Place).where(Place.family_id == fam.id).order_by(Place.id)).all()
    children = db.scalars(select(Child).where(Child.family_id == fam.id).order_by(Child.id)).all()
    names = {c.id: c.name for c in children}
    kids = []
    alerts = []
    since_day = utcnow() - dt.timedelta(hours=24)
    for c in children:
        st = status_of(db, c, places)
        # straight-line distance (metres) from each place, for "≈ 850 yards from School"
        st["dist"] = {str(p.id): round(haversine(c.last_lat, c.last_lon, p.lat, p.lon))
                      for p in places} if c.last_lat is not None else {}
        st["unread"] = db.query(Message).filter(Message.child_id == c.id, Message.sender == "child",
                                                Message.read_by_parent.is_(False)).count()
        kids.append(st)
        if st["state"] == "offline" and st["seconds_ago"] is not None:
            alerts.append({"level": "warn", "child_id": c.id, "text": f"{c.name}: no location for {st['seconds_ago'] // 60} min"
                           + (f", battery {c.last_battery}%" if c.last_battery is not None else "")})
        if c.approved and c.last_battery is not None and c.last_battery <= 15 and st["state"] != "offline":
            alerts.append({"level": "warn", "child_id": c.id, "text": f"{c.name}: phone battery low ({c.last_battery}%)"})
    for m in db.scalars(select(Message).where(Message.family_id == fam.id, Message.kind == "sos",
                                              Message.acked.is_(False), Message.created_at >= since_day)).all():
        alerts.insert(0, {"level": "sos", "child_id": m.child_id, "message_id": m.id, "lat": m.lat, "lon": m.lon,
                          "at": iso(m.created_at), "text": f"🆘 SOS from {names.get(m.child_id, 'a child')}: {m.text}"})
    lr = db.get(LocateRequest, fam.id)
    return {
        "locating_until": iso(lr.until) if lr and lr.until > utcnow() else None,
        "family": {"name": fam.name, "code": fam.code[:3] + "-" + fam.code[3:]},
        "places": [{"id": p.id, "name": p.name, "kind": p.kind, "lat": p.lat, "lon": p.lon, "radius": p.radius} for p in places],
        "children": kids, "alerts": alerts, "server_time": iso(utcnow()),
    }


class DeleteAccountIn(BaseModel):
    password: str


@app.post("/api/account/delete")
def delete_account(body: DeleteAccountIn, fam: Family = Depends(parent_family), db: Session = Depends(get_db)):
    """Permanently delete the family account and everything recorded about its children."""
    if not check_pw(body.password, fam.pw_hash):
        raise HTTPException(401, "Wrong password")
    for cid in db.scalars(select(Child.id).where(Child.family_id == fam.id)).all():
        delete_child_data(db, cid)
    db.execute(delete(Message).where(Message.family_id == fam.id))
    db.execute(delete(Place).where(Place.family_id == fam.id))
    db.execute(delete(LocateRequest).where(LocateRequest.family_id == fam.id))
    db.execute(delete(Family).where(Family.id == fam.id))
    db.commit()
    return {"ok": True}


LOCATE_SECONDS = 180


@app.post("/api/locate-all")
def locate_all(fam: Family = Depends(parent_family), db: Session = Depends(get_db)):
    """Refresh button: ask every phone to send a fresh location at its next check-in, then every few seconds."""
    until = utcnow() + dt.timedelta(seconds=LOCATE_SECONDS)
    lr = db.get(LocateRequest, fam.id)
    if lr:
        lr.until = until
    else:
        db.add(LocateRequest(family_id=fam.id, until=until))
    db.commit()
    return {"until": iso(until)}


@app.post("/api/family/new-code")
def regenerate_code(fam: Family = Depends(parent_family), db: Session = Depends(get_db)):
    fam.code = new_family_code(db)
    db.commit()
    return {"code": fam.code[:3] + "-" + fam.code[3:]}


# ---------------- parent: places ----------------
class PlaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    kind: str = "other"
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    radius: int = Field(150, ge=30, le=2000)

    @field_validator("kind")
    @classmethod
    def _kind(cls, v):
        return v if v in ("home", "school", "other") else "other"


@app.post("/api/places")
def add_place(body: PlaceIn, fam: Family = Depends(parent_family), db: Session = Depends(get_db)):
    p = Place(family_id=fam.id, **body.model_dump())
    db.add(p)
    db.commit()
    return {"id": p.id}


@app.put("/api/places/{pid}")
def edit_place(pid: int, body: PlaceIn, fam: Family = Depends(parent_family), db: Session = Depends(get_db)):
    p = db.get(Place, pid)
    if not p or p.family_id != fam.id:
        raise HTTPException(404, "Place not found")
    for k, v in body.model_dump().items():
        setattr(p, k, v)
    db.commit()
    return {"ok": True}


@app.delete("/api/places/{pid}")
def delete_place(pid: int, fam: Family = Depends(parent_family), db: Session = Depends(get_db)):
    p = db.get(Place, pid)
    if not p or p.family_id != fam.id:
        raise HTTPException(404, "Place not found")
    for c in db.scalars(select(Child).where(Child.family_id == fam.id)).all():
        if c.at_place_id == pid:
            c.at_place_id = c.at_place_since = None
        if c.trip_dest_id == pid:
            c.trip_dest_id = None
        if c.trip_from_id == pid:
            c.trip_from_id = None
    db.delete(p)
    db.commit()
    return {"ok": True}


# ---------------- parent: children ----------------
def _own_child(cid: int, fam: Family, db: Session) -> Child:
    c = db.get(Child, cid)
    if not c or c.family_id != fam.id:
        raise HTTPException(404, "Child not found")
    return c


@app.post("/api/children/{cid}/approve")
def approve_child(cid: int, fam: Family = Depends(parent_family), db: Session = Depends(get_db)):
    c = _own_child(cid, fam, db)
    c.approved = True
    db.commit()
    return {"ok": True}


class ChildEdit(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    color: Optional[str] = None


@app.put("/api/children/{cid}")
def edit_child(cid: int, body: ChildEdit, fam: Family = Depends(parent_family), db: Session = Depends(get_db)):
    c = _own_child(cid, fam, db)
    c.name = body.name.strip()
    if body.color:
        c.color = body.color
    db.commit()
    return {"ok": True}


@app.delete("/api/children/{cid}")
def remove_child(cid: int, fam: Family = Depends(parent_family), db: Session = Depends(get_db)):
    c = _own_child(cid, fam, db)
    delete_child_data(db, c.id)
    db.commit()
    return {"ok": True}


@app.get("/api/children/{cid}/trail")
def trail(cid: int, hours: int = 12, fam: Family = Depends(parent_family), db: Session = Depends(get_db)):
    c = _own_child(cid, fam, db)
    since = utcnow() - dt.timedelta(hours=max(1, min(hours, 72)))
    pts = db.scalars(select(Ping).where(Ping.child_id == c.id, Ping.recorded_at >= since)
                     .order_by(Ping.recorded_at)).all()
    events = db.scalars(select(Event).where(Event.child_id == c.id, Event.at >= since).order_by(Event.at)).all()
    return {"points": [[p.lat, p.lon, iso(p.recorded_at)] for p in pts if (p.acc or 0) <= 150],
            "events": [{"kind": e.kind, "place": e.place_name, "at": iso(e.at)} for e in events]}


# ---------------- parent: messages ----------------
class ParentMsgIn(BaseModel):
    child_id: Optional[int] = None  # None = all children
    text: str = Field(min_length=1, max_length=500)


@app.get("/api/messages")
def parent_messages(child_id: int, fam: Family = Depends(parent_family), db: Session = Depends(get_db)):
    c = _own_child(child_id, fam, db)
    rows = db.scalars(select(Message).where(Message.family_id == fam.id,
                                            or_(Message.child_id == c.id, Message.child_id.is_(None)),
                                            Message.created_at >= c.created_at)
                      .order_by(Message.id.desc()).limit(100)).all()
    for m in rows:
        if m.sender == "child" and not m.read_by_parent:
            m.read_by_parent = True
    db.commit()
    names = {c.id: c.name}
    return [msg_json(m, names) for m in reversed(rows)]


@app.post("/api/messages")
def parent_send(body: ParentMsgIn, fam: Family = Depends(parent_family), db: Session = Depends(get_db)):
    if body.child_id is not None:
        _own_child(body.child_id, fam, db)
    m = Message(family_id=fam.id, child_id=body.child_id, sender="parent", kind="text", text=body.text.strip())
    db.add(m)
    db.commit()
    return {"id": m.id}


@app.post("/api/messages/{mid}/ack")
def ack_sos(mid: int, fam: Family = Depends(parent_family), db: Session = Depends(get_db)):
    m = db.get(Message, mid)
    if not m or m.family_id != fam.id:
        raise HTTPException(404, "Message not found")
    m.acked = True
    if m.child_id:
        db.add(Message(family_id=fam.id, child_id=m.child_id, sender="parent", kind="text",
                       text="✅ We got your SOS. Help is coming. Stay where you are if it is safe."))
    db.commit()
    return {"ok": True}


# ---------------- child device ----------------
class PairIn(BaseModel):
    code: str
    name: str = Field(min_length=1, max_length=60)


@app.post("/api/device/pair")
def pair(body: PairIn, request: Request, db: Session = Depends(get_db)):
    key = "pair:" + (request.client.host if request.client else "?")
    _throttle(key)
    fam = db.scalar(select(Family).where(Family.code == norm_code(body.code)))
    if not fam:
        _fail(key)
        raise HTTPException(404, "Family code not found. Check the code on your parent's screen.")
    token = secrets.token_urlsafe(32)
    used = {c.color for c in db.scalars(select(Child).where(Child.family_id == fam.id)).all()}
    color = next((c for c in COLORS if c not in used), random.choice(COLORS))
    child = Child(family_id=fam.id, name=body.name.strip(), color=color, token_hash=sha(token), approved=False)
    db.add(child)
    db.commit()
    return {"token": token, "child_id": child.id, "family": fam.name}


class PingIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    acc: Optional[float] = None
    battery: Optional[int] = None
    t: int  # unix time in milliseconds, from the phone


class SyncIn(BaseModel):
    pings: List[PingIn] = []
    battery: Optional[int] = None
    after_msg_id: int = 0


def _device_view(db: Session, child: Child, after_msg_id: int) -> dict:
    fam = db.get(Family, child.family_id)
    places = db.scalars(select(Place).where(Place.family_id == child.family_id)).all()
    msgs = []
    if child.approved:
        rows = db.scalars(select(Message).where(Message.family_id == child.family_id,
                                                or_(Message.child_id == child.id, Message.child_id.is_(None)),
                                                Message.created_at >= child.created_at,
                                                Message.id > after_msg_id)
                          .order_by(Message.id).limit(100)).all()
        msgs = [msg_json(m, {child.id: child.name}) for m in rows]
    lr = db.get(LocateRequest, child.family_id) if child.approved else None
    locate_s = int((lr.until - utcnow()).total_seconds()) if lr and lr.until > utcnow() else 0
    return {"approved": child.approved, "name": child.name, "family": fam.name if fam else "",
            "locate_s": locate_s,
            "status": status_of(db, child, places), "messages": msgs, "server_time": iso(utcnow())}


@app.post("/api/device/sync")
def device_sync(body: SyncIn, child: Child = Depends(device_child), db: Session = Depends(get_db)):
    """Child phone sends its (possibly offline-cached) locations and gets status + new messages back."""
    child.last_seen = utcnow()
    if child.approved and body.pings:
        now = utcnow()
        pings = []
        for p in body.pings[:2000]:
            t = dt.datetime.fromtimestamp(p.t / 1000, dt.timezone.utc).replace(tzinfo=None)
            if t > now + dt.timedelta(minutes=5):
                t = now  # phone clock is wrong; don't trust future times
            if t < now - dt.timedelta(days=7):
                continue
            pings.append({"lat": p.lat, "lon": p.lon, "acc": p.acc, "battery": p.battery, "t": t})
        apply_pings(db, child, pings)
        if random.random() < 0.02:  # occasional cleanup keeps the free database small
            db.execute(delete(Ping).where(Ping.recorded_at < now - dt.timedelta(days=KEEP_PINGS_DAYS)))
            db.execute(delete(Event).where(Event.at < now - dt.timedelta(days=KEEP_PINGS_DAYS)))
    if body.battery is not None:  # the phone's battery right now beats older cached readings
        child.last_battery = body.battery
    db.commit()
    return _device_view(db, child, body.after_msg_id)


class ChildMsgIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    kind: str = "text"  # text | quick | sos
    lat: Optional[float] = None
    lon: Optional[float] = None


@app.post("/api/device/message")
def device_message(body: ChildMsgIn, child: Child = Depends(device_child), db: Session = Depends(get_db)):
    if not child.approved:
        raise HTTPException(403, "Waiting for your parent to approve this phone")
    kind = body.kind if body.kind in ("text", "quick", "sos") else "text"
    lat = body.lat if body.lat is not None else child.last_lat
    lon = body.lon if body.lon is not None else child.last_lon
    m = Message(family_id=child.family_id, child_id=child.id, sender="child", kind=kind, text=body.text.strip(),
                lat=lat, lon=lon)
    child.last_seen = utcnow()
    db.add(m)
    db.commit()
    return {"id": m.id}


@app.post("/api/device/unpair")
def device_unpair(child: Child = Depends(device_child), db: Session = Depends(get_db)):
    delete_child_data(db, child.id)
    db.commit()
    return {"ok": True}


# ---------------- misc ----------------
@app.get("/api/health")
def health():
    """Shows whether the server and the database are working (no secrets are shown)."""
    out = {"app": "WayHome", "config_problems": CONFIG_PROBLEMS, "database": "not checked"}
    if not CONFIG_PROBLEMS:
        try:
            db = SessionLocal()
            try:
                global _db_ready
                if not _db_ready:
                    init_db()
                    _db_ready = True
                db.execute(select(Family.id).limit(1))
                out["database"] = "ok"
            finally:
                db.close()
        except Exception as e:  # report the kind of problem, never the password
            msg = str(e).split("\n")[0]
            if "password authentication failed" in msg:
                msg = "wrong database password in DATABASE_URL"
            elif "could not translate host name" in msg or "Name or service not known" in msg:
                msg = "database host name in DATABASE_URL is wrong"
            elif "Tenant or user not found" in msg:
                msg = "database user name in DATABASE_URL is wrong (should be postgres.<project-id>)"
            out["database"] = "error: " + msg[:200]
    out["ok"] = not CONFIG_PROBLEMS and out["database"] == "ok"
    return out


@app.exception_handler(Exception)
def _unhandled(request: Request, exc: Exception):
    print("[error]", repr(exc))
    return JSONResponse({"detail": "Server error, please try again"}, status_code=500)


app.mount("/static", StaticFiles(directory=STATIC, check_dir=False), name="static")


@app.get("/app")
def download_child_app():
    """Short link for the child's phone: wayhome-one.vercel.app/app"""
    return FileResponse(STATIC / "WayHome.apk", media_type="application/vnd.android.package-archive",
                        filename="WayHome.apk")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")
