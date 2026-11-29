"""Location processing: places (geofences), trips, and arrival-time prediction."""
import datetime as dt
import math
from collections import Counter
from typing import List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Child, Event, Ping, Place, Trip, utcnow

ROUTE_FACTOR = 1.25        # real streets are longer than a straight line
ENTER_MARGIN = 30          # metres added to a place radius to count as "arrived"
EXIT_MARGIN = 80           # must be this far outside the radius to count as "left" (avoids GPS jitter)
OFFLINE_AFTER = dt.timedelta(minutes=15)
DEFAULT_WALK = 1.3         # m/s (~4.7 km/h) when nothing else is known


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def iso(t: Optional[dt.datetime]) -> Optional[str]:
    return t.replace(microsecond=0).isoformat() + "Z" if t else None


def _place_at(places: List[Place], lat: float, lon: float, current_id: Optional[int]) -> Optional[Place]:
    """Which place the point is in. Uses a bigger exit radius for the current place (hysteresis)."""
    best, best_d = None, None
    for p in places:
        d = haversine(lat, lon, p.lat, p.lon)
        limit = p.radius + (EXIT_MARGIN if p.id == current_id else ENTER_MARGIN)
        if d <= limit and (best_d is None or d < best_d):
            best, best_d = p, d
    return best


def _guess_destination(db: Session, child: Child, places: List[Place], from_id: Optional[int]) -> Optional[int]:
    """Where is the child probably going? Learned from past trips, else Home <-> School."""
    if from_id is not None:
        past = db.scalars(select(Trip.to_id).where(Trip.child_id == child.id, Trip.from_id == from_id)
                          .order_by(Trip.ended_at.desc()).limit(20)).all()
        valid = {p.id for p in places}
        past = [p for p in past if p in valid and p != from_id]
        if past:
            return Counter(past).most_common(1)[0][0]
    home = next((p for p in places if p.kind == "home"), None)
    school = next((p for p in places if p.kind == "school"), None)
    origin = next((p for p in places if p.id == from_id), None)
    if origin and origin.kind == "home" and school:
        return school.id
    if home and (origin is None or origin.id != home.id):
        return home.id
    return school.id if school else None


def apply_pings(db: Session, child: Child, pings: List[dict]) -> int:
    """Store pings (sorted by time) and update place / trip state. Returns how many were stored."""
    places = db.scalars(select(Place).where(Place.family_id == child.family_id)).all()
    by_id = {p.id: p for p in places}
    stored = 0
    for pg in sorted(pings, key=lambda x: x["t"]):
        t = pg["t"]
        db.add(Ping(child_id=child.id, lat=pg["lat"], lon=pg["lon"], acc=pg.get("acc"),
                    battery=pg.get("battery"), recorded_at=t))
        stored += 1
        if child.last_fix_at and t < child.last_fix_at:
            continue  # an old (offline-cached) point: keep it in history but don't move the child back
        child.last_lat, child.last_lon, child.last_acc = pg["lat"], pg["lon"], pg.get("acc")
        if pg.get("battery") is not None:
            child.last_battery = pg["battery"]
        child.last_fix_at = t
        if (pg.get("acc") or 0) > 250:
            continue  # rough Wi-Fi/tower position: show it on the map, but don't decide arrived/left from it

        here = _place_at(places, pg["lat"], pg["lon"], child.at_place_id)
        if here is not None and here.id != child.at_place_id:
            # arrived somewhere
            if child.trip_from_id and child.trip_started_at and child.trip_from_id != here.id:
                origin = by_id.get(child.trip_from_id)
                dist = haversine(origin.lat, origin.lon, here.lat, here.lon) * ROUTE_FACTOR if origin else 0
                dur = int((t - child.trip_started_at).total_seconds())
                if 60 <= dur <= 4 * 3600:
                    db.add(Trip(child_id=child.id, from_id=child.trip_from_id, to_id=here.id,
                                started_at=child.trip_started_at, ended_at=t, duration_s=dur, distance_m=dist))
            child.at_place_id, child.at_place_since = here.id, t
            child.trip_from_id = child.trip_dest_id = child.trip_started_at = None
            db.add(Event(child_id=child.id, kind="arrive", place_name=here.name, at=t))
        elif here is None and child.at_place_id is not None:
            # left a place
            left = by_id.get(child.at_place_id)
            child.trip_from_id, child.trip_started_at = child.at_place_id, t
            child.trip_dest_id = _guess_destination(db, child, places, child.at_place_id)
            child.at_place_id = child.at_place_since = None
            if left:
                db.add(Event(child_id=child.id, kind="leave", place_name=left.name, at=t))
        elif here is None and child.trip_dest_id is None:
            child.trip_dest_id = _guess_destination(db, child, places, None)
    return stored


def _recent_speed(db: Session, child: Child) -> Optional[float]:
    """Average speed (m/s) over the last ~10 minutes of pings, or None if not enough data."""
    if not child.last_fix_at:
        return None
    since = child.last_fix_at - dt.timedelta(minutes=10)
    pts = db.scalars(select(Ping).where(Ping.child_id == child.id, Ping.recorded_at >= since)
                     .order_by(Ping.recorded_at)).all()
    pts = [p for p in pts if (p.acc or 0) <= 100]
    if len(pts) < 2:
        return None
    span = (pts[-1].recorded_at - pts[0].recorded_at).total_seconds()
    if span < 60:
        return None
    dist = sum(haversine(a.lat, a.lon, b.lat, b.lon) for a, b in zip(pts, pts[1:]))
    return dist / span


def status_of(db: Session, child: Child, places: List[Place]) -> dict:
    """Everything the dashboard / child app shows about one child."""
    now = utcnow()
    by_id = {p.id: p for p in places}
    out = {
        "id": child.id, "name": child.name, "color": child.color, "approved": child.approved,
        "lat": child.last_lat, "lon": child.last_lon, "acc": child.last_acc, "battery": child.last_battery,
        "last_seen": iso(child.last_seen), "last_fix": iso(child.last_fix_at),
        "seconds_ago": int((now - child.last_seen).total_seconds()) if child.last_seen else None,
        "state": "nodata", "place": None, "since": None, "trip": None,
    }
    if not child.approved:
        out["state"] = "pending"
        return out
    if child.last_lat is None:
        return out
    offline = child.last_seen is None or now - child.last_seen > OFFLINE_AFTER
    if child.at_place_id and child.at_place_id in by_id:
        p = by_id[child.at_place_id]
        out.update(state=p.kind if p.kind in ("home", "school") else "place", place=p.name, since=iso(child.at_place_since))
        if offline:
            out["stale"] = True
        return out
    if offline:
        out["state"] = "offline"
        return out

    out["state"] = "transit"
    dest = by_id.get(child.trip_dest_id) if child.trip_dest_id else None
    if dest is None:
        dest = next((p for p in places if p.kind == "home"), None)
    if dest is None:
        return out
    origin = by_id.get(child.trip_from_id) if child.trip_from_id else None

    straight = haversine(child.last_lat, child.last_lon, dest.lat, dest.lon)
    remaining = straight * ROUTE_FACTOR

    # learn from past trips to this destination
    trips = db.scalars(select(Trip).where(Trip.child_id == child.id, Trip.to_id == dest.id)
                       .order_by(Trip.ended_at.desc()).limit(10)).all()
    hist_speed = None
    if trips:
        tot_d = sum(t.distance_m for t in trips)
        tot_s = sum(t.duration_s for t in trips)
        hist_speed = tot_d / tot_s if tot_s > 0 and tot_d > 0 else None
    recent = _recent_speed(db, child)
    moving = recent is not None and recent >= 0.4

    if moving and hist_speed:
        speed, basis = 0.6 * recent + 0.4 * hist_speed, f"current speed + {len(trips)} past trip{'s' if len(trips) != 1 else ''}"
    elif moving:
        speed, basis = recent, "current speed"
    elif hist_speed:
        speed, basis = hist_speed, f"{len(trips)} past trip{'s' if len(trips) != 1 else ''}"
    else:
        speed, basis = DEFAULT_WALK, "normal walking speed"
    speed = max(speed, 0.5)
    eta_s = int(remaining / speed)
    mode = "stopped" if (recent is not None and recent < 0.4) else ("vehicle" if speed > 3.0 else "walking")

    total = haversine(origin.lat, origin.lon, dest.lat, dest.lon) if origin else None
    progress = max(0.0, min(1.0, 1 - straight / total)) if total and total > 0 else None
    typical = None
    if trips:
        mins = sorted(round(t.duration_s / 60) for t in trips)
        typical = [mins[0], mins[-1]]

    out["trip"] = {
        "from": origin.name if origin else None, "to": dest.name, "to_kind": dest.kind,
        "started_at": iso(child.trip_started_at),
        "remaining_m": round(remaining), "done_m": round(total * ROUTE_FACTOR - remaining) if total else None,
        "speed_kmh": round(speed * 3.6, 1), "mode": mode, "eta_s": eta_s,
        "arrival": iso(now + dt.timedelta(seconds=eta_s)), "progress": progress,
        "basis": basis, "typical_min": typical, "dest_lat": dest.lat, "dest_lon": dest.lon,
    }
    return out
