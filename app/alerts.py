"""Official Ukrainian air-raid alerts, matched to fire events by raion and time.

Data: "Ukrainian air raid sirens dataset" (official alerts, updated daily),
https://github.com/Vadimkin/ukrainian-air-raid-sirens-dataset
Boundaries: OCHA COD-AB Ukraine ADM2 (raions after the 2020 reform, HDX, CC BY-IGO),
simplified to ~200 m in app/data/ukraine_raions.geojson

Since 2023 almost all alerts are issued per raion (sometimes per hromada, rarely the
whole oblast), so an event is matched against alerts for its own raion.
"""
import csv
import io
import json
import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import requests

from . import db

log = logging.getLogger(__name__)

URL = ("https://raw.githubusercontent.com/Vadimkin/ukrainian-air-raid-sirens-dataset/"
       "main/datasets/official_data_en.csv")
BOUNDARIES = Path(__file__).parent / "data" / "ukraine_raions.geojson"
LEAD_MIN = 60   # an alert that ended up to 60 min before the first detection still counts
KEEP_DAYS = 120  # only recent alerts are stored (events cover at most 90 days)
# Alerts longer than this are ignored: the dataset has "stuck" alerts that were never closed
# (e.g. 11 days in one raion while neighbours ended after 49 min), and near-permanent
# front-line alerts carry no information about a specific fire either.
MAX_ALERT_H = 12
NO_DATA = {"Crimea", "Sevastopol", "Luhanska oblast"}  # occupied: the official system sends no alerts
# Raions renamed in 2024: boundary file has the new name, the alert dataset may use the old one
RENAMED = {
    "Berestynskyi raion": "Krasnohradskyi raion",
    "Samarivskyi raion": "Novomoskovskyi raion",
    "Sheptytskyi raion": "Chervonohradskyi raion",
    "Volodymyrskyi raion": "Volodymyr-Volynskyi raion",
    "Zviahelskyi raion": "Novohrad-Volynskyi raion",
}


def _names(raion: str) -> set[str]:
    return {raion, RENAMED.get(raion, raion)}


@lru_cache(maxsize=1)
def _shapes():
    out = []
    for f in json.loads(BOUNDARIES.read_text(encoding="utf-8"))["features"]:
        polys = f["geometry"]["coordinates"]
        xs = [x for p in polys for ring in p for x, _ in ring]
        ys = [y for p in polys for ring in p for _, y in ring]
        out.append((f["properties"]["oblast"], f["properties"]["raion"],
                    (min(xs), min(ys), max(xs), max(ys)), polys))
    return out


def _in_ring(x, y, ring):
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


@lru_cache(maxsize=50000)
def place_at(lat: float, lon: float) -> tuple[str, str] | None:
    """(oblast, raion) containing the point, or None outside Ukraine."""
    for oblast, raion, (x0, y0, x1, y1), polys in _shapes():
        if not (x0 <= lon <= x1 and y0 <= lat <= y1):
            continue
        for p in polys:
            if _in_ring(lon, lat, p[0]) and not any(_in_ring(lon, lat, h) for h in p[1:]):
                return oblast, raion
    return None


def oblast_at(lat: float, lon: float) -> str | None:
    p = place_at(lat, lon)
    return p[0] if p else None


def _iso(s: str) -> str:
    return s.strip().replace(" ", "T") if s and s.strip() else ""


def update() -> dict:
    """Download the dataset (skipped if unchanged since last time) into the alerts table."""
    meta = db.get_meta()
    headers = {"User-Agent": "thermal-anomaly-study-app/0.3"}
    if meta.get("alerts_etag"):
        headers["If-None-Match"] = meta["alerts_etag"]
    r = requests.get(URL, headers=headers, timeout=300)
    if r.status_code == 304:
        return {"ok": True, "changed": False}
    r.raise_for_status()
    keep_from = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).isoformat()
    rows = []
    for a in csv.DictReader(io.StringIO(r.content.decode("utf-8"))):
        started = _iso(a.get("started_at", ""))
        if not started or started < keep_from:
            continue
        rows.append((a["oblast"], a.get("raion") or None, a.get("hromada") or None, a.get("level"),
                     started, _iso(a.get("finished_at", "")) or None, a.get("alert_level") or None))
    with db.connect() as c:
        c.execute("DELETE FROM alerts")
        c.executemany("INSERT INTO alerts(oblast, raion, hromada, level, started_at, finished_at, alert_level) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    db.set_meta("alerts_etag", r.headers.get("ETag", ""))
    db.set_meta("alerts_rows", str(len(rows)))
    db.set_meta("alerts_latest", max(x[4] for x in rows) if rows else "")
    log.info("Air-raid alerts: %d rows, latest %s", len(rows), rows and max(x[4] for x in rows))
    return {"ok": True, "changed": True, "rows": len(rows)}


def load(c, since_iso: str) -> dict[str, list[dict]]:
    """All alerts that were still running at or after `since_iso`, grouped by oblast."""
    index = defaultdict(list)
    for r in c.execute(
        "SELECT oblast, level, raion, hromada, started_at, finished_at FROM alerts "
        "WHERE COALESCE(finished_at, '9999') >= ? ORDER BY started_at", (since_iso,)):
        index[r["oblast"]].append({k: r[k] for k in ("level", "raion", "hromada", "started_at", "finished_at")})
    return index


def match(index: dict, lat: float, lon: float, pass_times: list[str]) -> dict:
    """Alerts in the event's oblast active at one of its satellite passes (or ended < LEAD_MIN before)."""
    place = place_at(round(lat, 3), round(lon, 3))
    if place is None:
        return {"oblast": None}
    oblast, raion = place
    times = sorted(pass_times)
    lo = (datetime.fromisoformat(times[0]) - timedelta(minutes=LEAD_MIN)).isoformat()
    cand = [r for r in index.get(oblast, ())
            if r["started_at"] <= times[-1] and (r["finished_at"] or "9999") >= lo]
    lead = timedelta(minutes=LEAD_MIN)
    active = [r for r in cand if any(
        r["started_at"] <= t and (r["finished_at"] or "9999") >= (datetime.fromisoformat(t) - lead).isoformat()
        for t in times)]

    def too_long(r):
        if not r["finished_at"]:
            return False
        h = (datetime.fromisoformat(r["finished_at"]) - datetime.fromisoformat(r["started_at"])).total_seconds() / 3600
        return h > MAX_ALERT_H

    names = _names(raion)
    long_here = sum(1 for r in active if too_long(r) and (r["level"] == "oblast" or r["raion"] in names))
    rows = [r for r in active if not too_long(r)]
    here = [r for r in rows if r["level"] == "oblast" or (r["level"] == "raion" and r["raion"] in names)]
    part = [r for r in rows if r["level"] == "hromada" and r["raion"] in names]
    first = (here or part or [None])[0]
    return {
        "oblast": oblast, "raion": raion,
        "here": len(here), "hromada": len(part), "long_ignored": long_here,
        "elsewhere": sorted({r["raion"] for r in rows if r not in here and r not in part and r["raion"]})[:5],
        "hromadas": sorted({r["hromada"] for r in part if r["hromada"]})[:3],
        "first_start": first["started_at"] if first else None,
        "first_end": first["finished_at"] if first else None,
    }


def adjust(m: dict) -> tuple[int, list[str]]:
    if m.get("oblast") is None:
        return 0, ["outside Ukraine (no alert data)"]
    where = f"{m['raion']}, {m['oblast']}"
    if m["oblast"] in NO_DATA:
        return 0, [f"{where}: no official alert data (occupied territory)"]
    s, e = m["first_start"] or "", m["first_end"] or ""
    t = f"{s[5:10]} {s[11:16]}–{e[11:16] if e else 'ongoing'} UTC"
    if m["here"]:
        return 2, [f"air-raid alert in {where} during the event ({t}) (+2)"]
    if m["hromada"]:
        return 1, [f"air-raid alert in part of {where} ({', '.join(m['hromadas'])}) during the event ({t}) (+1)"]
    note = (f" (ignored an alert lasting > {MAX_ALERT_H} h: stuck or near-permanent)"
            if m.get("long_ignored") else "")
    if m["elsewhere"]:
        return 0, [f"no alert in {m['raion']}; alerts elsewhere in {m['oblast']} "
                   f"({', '.join(m['elsewhere'])}){note}"]
    return 0, [f"no air-raid alert in {where} around this time{note}"]


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    db.init()
    print(update())
    from . import events
    events.build()
    print("Events rebuilt")
