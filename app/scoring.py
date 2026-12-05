"""Heuristic anomaly score for each detection.

The score is NOT a probability of a strike. It ranks thermal anomalies that are
worth a closer look (imagery check, cross-reference with reports). Higher = more
unusual. Reasons are stored so every score can be explained.
"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from . import db

RESCORE_DAYS = 7
REPEAT_RADIUS_DEG = 0.01   # ~1 km
REPEAT_WINDOW_H = 48


def _score(det, neighbours: int, baseline_count: int | None, has_baseline: bool):
    score, reasons = 0, []

    if det["daynight"] == "N":
        score += 2
        reasons.append("night detection (+2)")

    frp = det["frp"] or 0
    if frp >= 100:
        score += 3
        reasons.append(f"very high FRP {frp:.0f} MW (+3)")
    elif frp >= 50:
        score += 2
        reasons.append(f"high FRP {frp:.0f} MW (+2)")
    elif frp >= 20:
        score += 1
        reasons.append(f"elevated FRP {frp:.0f} MW (+1)")

    if neighbours >= 3:
        score += 2
        reasons.append(f"persistent: {neighbours} other passes within ~1 km / 48 h (+2)")
    elif neighbours >= 1:
        score += 1
        reasons.append(f"repeated: {neighbours} other pass(es) within ~1 km / 48 h (+1)")

    if has_baseline:
        if not baseline_count:
            score += 2
            reasons.append("no fires here in this month historically (+2)")
        elif baseline_count <= 2:
            score += 1
            reasons.append(f"rare here historically ({baseline_count}) (+1)")
        elif baseline_count >= 20:
            score -= 1
            reasons.append(f"common fire area historically ({baseline_count}) (-1)")

    conf = (det["confidence"] or "").lower()
    if conf == "l" or (conf.isdigit() and int(conf) < 30):
        score -= 1
        reasons.append("low sensor confidence (-1)")

    return score, "; ".join(reasons)


def rescore(days: int = RESCORE_DAYS):
    """Recompute scores for recent detections (neighbours change as data arrives).

    Everything is computed in memory (one read, one batched write), so it stays fast
    against a remote database. Only rows whose score or reasons changed are written.
    """
    since_dt = datetime.now(timezone.utc) - timedelta(days=days)
    since = since_dt.isoformat()
    context_from = (since_dt - timedelta(hours=REPEAT_WINDOW_H)).isoformat()
    with db.connect() as c:
        rows = [dict(zip(r.keys(), r)) for r in c.execute(
            "SELECT id, acq_dt, latitude, longitude, daynight, frp, confidence, score, reasons "
            "FROM detections WHERE acq_dt >= ?", (context_from,))]
        baseline = {(r["cell"], r["month"]): r["count"]
                    for r in c.execute("SELECT cell, month, count FROM baseline")}
    has_baseline = bool(baseline)

    grid = defaultdict(list)
    times = {}
    for d in rows:
        times[d["id"]] = datetime.fromisoformat(d["acq_dt"])
        grid[db.fine_cell(d["latitude"], d["longitude"])].append(d)

    window = timedelta(hours=REPEAT_WINDOW_H)
    updates, n = [], 0
    for d in rows:
        if d["acq_dt"] < since:
            continue  # only loaded as neighbour context
        n += 1
        t = times[d["id"]]
        passes = set()
        for nb in db.around(db.fine_cell(d["latitude"], d["longitude"])):
            for o in grid.get(nb, ()):
                if (o["acq_dt"] != d["acq_dt"]
                        and abs(o["latitude"] - d["latitude"]) <= REPEAT_RADIUS_DEG
                        and abs(o["longitude"] - d["longitude"]) <= REPEAT_RADIUS_DEG
                        and abs(times[o["id"]] - t) <= window):
                    passes.add(o["acq_dt"])
        b = baseline.get((db.cell_id(d["latitude"], d["longitude"]), t.month), 0) if has_baseline else None
        s, r = _score(d, len(passes), b, has_baseline)
        if s != d["score"] or r != d["reasons"]:
            updates.append((s, r, d["id"]))
    if updates:
        with db.connect() as c:
            c.executemany("UPDATE detections SET score = ?, reasons = ? WHERE id = ?", updates)
    return n
