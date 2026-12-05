"""Group single detections into fire events and score each event.

Two detections belong to the same event when they are within EPS_KM of each
other and EPS_H hours apart (chains are allowed, like DBSCAN with min_samples=1).
An event's score starts from its strongest detection and is then adjusted for:
  * persistence: heat at the same spot on many different days -> likely a
    permanent source such as a gas flare or industrial plant
  * NASA archive static-source flags (if the archive was loaded)
  * OpenStreetMap context (farmland, forest, industry, energy), see context.py
"""
import json
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from . import alerts, context, db

EVENT_DAYS = 90          # events are kept for this many days (the chart's maximum range)
EPS_KM = 1.5
EPS_H = 24
GRID_DEG = 0.03          # bucket size for neighbour search, must exceed EPS_KM
PERSIST_WINDOW_DAYS = 30
PERSIST_MIN_DAYS = 5


def km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


def _cluster(dets, times):
    parent = list(range(len(dets)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    grid = defaultdict(list)
    for i, d in enumerate(dets):
        grid[(int(d["latitude"] // GRID_DEG), int(d["longitude"] // GRID_DEG))].append(i)

    for (gy, gx), idxs in grid.items():
        cand = [j for dy in (-1, 0, 1) for dx in (-1, 0, 1) for j in grid.get((gy + dy, gx + dx), ())]
        for i in idxs:
            for j in cand:
                if j <= i:
                    continue
                if abs((times[i] - times[j]).total_seconds()) > EPS_H * 3600:
                    continue
                if km(dets[i]["latitude"], dets[i]["longitude"],
                      dets[j]["latitude"], dets[j]["longitude"]) <= EPS_KM:
                    parent[find(i)] = find(j)

    groups = defaultdict(list)
    for i in range(len(dets)):
        groups[find(i)].append(i)
    return list(groups.values())


def build() -> list[dict]:
    """Rebuild events for the last EVENT_DAYS. Returns events that still need an OSM lookup.

    Reads everything it needs in one go and writes in batches, so it stays fast
    against a remote database.
    """
    now = datetime.now(timezone.utc)
    ev_from = (now - timedelta(days=EVENT_DAYS)).isoformat()
    ctx_from = (now - timedelta(days=EVENT_DAYS + PERSIST_WINDOW_DAYS)).isoformat()
    with db.connect() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT id, latitude, longitude, acq_dt, acq_date, frp, daynight, source, score, reasons "
            "FROM detections WHERE acq_dt >= ? ORDER BY acq_dt", (ctx_from,))]
        static = {r["cell"] for r in c.execute("SELECT DISTINCT cell FROM static_sources")}
        cache = {r["key"]: json.loads(r["data"]) for r in c.execute("SELECT key, data FROM context_cache")}
        alert_index = alerts.load(c, (now - timedelta(days=EVENT_DAYS + 2)).isoformat())

    # older detections only count towards persistence; events are built from the window
    days_by_cell = defaultdict(set)
    for d in rows:
        days_by_cell[db.fine_cell(d["latitude"], d["longitude"])].add(d["acq_date"])
    dets = [d for d in rows if d["acq_dt"] >= ev_from]
    times = [datetime.fromisoformat(d["acq_dt"]) for d in dets]

    events, membership, need_context = [], [], []
    has_alerts = bool(alert_index)
    for members in _cluster(dets, times):
        ms = [dets[i] for i in members]
        w = [max(m["frp"] or 0, 0.1) for m in ms]
        lat = sum(m["latitude"] * wi for m, wi in zip(ms, w)) / sum(w)
        lon = sum(m["longitude"] * wi for m, wi in zip(ms, w)) / sum(w)
        start = min(times[i] for i in members)
        end = max(times[i] for i in members)
        top = max(ms, key=lambda m: (m["score"], m["frp"] or 0))

        score = top["score"]
        reasons = [f"strongest detection: {top['reasons']}"] if top["reasons"] else []

        # Persistence: distinct days with heat within ~1 km over the 30 days up to this event
        lo_day = (end - timedelta(days=PERSIST_WINDOW_DAYS)).date().isoformat()
        hi_day = end.date().isoformat()
        cell = db.fine_cell(lat, lon)
        days = set()
        for nb in db.around(cell):
            days |= {x for x in days_by_cell.get(nb, ()) if lo_day <= x <= hi_day}
        persistent = len(days) >= PERSIST_MIN_DAYS
        if persistent:
            score -= 2
            reasons.append(f"heat seen here on {len(days)} different days in 30 days: "
                           "likely a permanent source such as a gas flare (-2)")

        if static and any(db.fine_key(nb) in static for nb in db.around(cell)):
            score -= 3
            reasons.append("NASA archive marks this spot as a static heat source "
                           "(industry / gas flare) (-3)")

        ctx = cache.get(context.key(lat, lon))
        if ctx is not None:
            adj, why = context.adjust(ctx, persistent)
            score += adj
            reasons += why

        alert = None
        if has_alerts:
            alert = alerts.match(alert_index, lat, lon, list({m["acq_dt"] for m in ms}))
            adj, why = alerts.adjust(alert)
            score += adj
            reasons += why

        ev = {
            "latitude": round(lat, 5), "longitude": round(lon, 5),
            "start_dt": start.isoformat(), "end_dt": end.isoformat(),
            "n_detections": len(ms), "n_passes": len({m["acq_dt"] for m in ms}),
            "sensors": ",".join(sorted({m["source"].replace("_NRT", "") for m in ms})),
            "peak_frp": max((m["frp"] or 0) for m in ms),
            "total_frp": round(sum((m["frp"] or 0) for m in ms), 1),
            "night": int(any(m["daynight"] == "N" for m in ms)),
            "persist_days": len(days), "score": score,
            "reasons": json.dumps(reasons), "context": json.dumps(ctx) if ctx is not None else None,
            "oblast": alert.get("oblast") if alert else alerts.oblast_at(round(lat, 3), round(lon, 3)),
            "alert": json.dumps(alert) if alert else None,
        }
        events.append(ev)
        membership.append([m["id"] for m in ms])
        if ctx is None:
            need_context.append(ev)

    order = sorted(range(len(events)), key=lambda k: events[k]["start_dt"])
    cols = ("id", "latitude", "longitude", "start_dt", "end_dt", "n_detections", "n_passes", "sensors",
            "peak_frp", "total_frp", "night", "persist_days", "score", "reasons", "context", "oblast", "alert")
    ev_rows, links = [], []
    for new_id, k in enumerate(order, start=1):
        ev = events[k] | {"id": new_id}
        ev_rows.append(tuple(ev[col] for col in cols))
        links += [(new_id, did) for did in membership[k]]
    with db.connect() as c:
        c.execute("DELETE FROM events")
        c.executemany(f"INSERT INTO events ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", ev_rows)
        c.executemany("UPDATE detections SET event_id = ? WHERE id = ?", links)
    return need_context
