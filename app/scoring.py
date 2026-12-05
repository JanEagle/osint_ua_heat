"""Heuristic anomaly score for each detection.

The score is NOT a probability of a strike. It ranks thermal anomalies that are
worth a closer look (imagery check, cross-reference with reports). Higher = more
unusual. Reasons are stored so every score can be explained.
"""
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
    """Recompute scores for recent detections (neighbours change as data arrives)."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with db.connect() as c:
        dets = c.execute("SELECT * FROM detections WHERE acq_dt >= ?", (since,)).fetchall()
        has_baseline = c.execute("SELECT 1 FROM baseline LIMIT 1").fetchone() is not None
        updates = []
        for d in dets:
            t = datetime.fromisoformat(d["acq_dt"])
            lo = (t - timedelta(hours=REPEAT_WINDOW_H)).isoformat()
            hi = (t + timedelta(hours=REPEAT_WINDOW_H)).isoformat()
            neighbours = c.execute(
                """SELECT COUNT(DISTINCT acq_dt) FROM detections
                   WHERE id != ? AND acq_dt != ? AND acq_dt BETWEEN ? AND ?
                   AND ABS(latitude - ?) <= ? AND ABS(longitude - ?) <= ?""",
                (d["id"], d["acq_dt"], lo, hi,
                 d["latitude"], REPEAT_RADIUS_DEG, d["longitude"], REPEAT_RADIUS_DEG),
            ).fetchone()[0]
            b = None
            if has_baseline:
                row = c.execute(
                    "SELECT count FROM baseline WHERE cell = ? AND month = ?",
                    (db.cell_id(d["latitude"], d["longitude"]), t.month),
                ).fetchone()
                b = row["count"] if row else 0
            s, r = _score(d, neighbours, b, has_baseline)
            updates.append((s, r, d["id"]))
        c.executemany("UPDATE detections SET score = ?, reasons = ? WHERE id = ?", updates)
    return len(updates)
