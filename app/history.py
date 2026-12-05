"""Pre-war baseline and recent history for the daily excess-fires chart.

Method (similar to The Economist's war-fire tracker, simplified):
  * "now":    daily VIIRS NOAA-20 detections in a region (NRT, or standard
              processing for older dates), excluding known static heat sources
  * "normal": daily VIIRS S-NPP detections on the same calendar days in pre-war
              years (default 2015-2021), excluding archive rows NASA marks as
              static sources (type 2) or offshore (type 3)
  * both smoothed with a 7-day trailing mean; excess = now - mean(normal)

S-NPP and NOAA-20 carry the same VIIRS instrument in the same kind of orbit, so
one-satellite counts are comparable. Only NOAA-20 is counted for "now" (not
NOAA-21 or MODIS) so the two sides measure the same thing.

Run manually:  python -m app.history          (or it runs at server start + daily)
"""
import csv
import io
import logging
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import requests

from . import config, db, events, firms, scoring

log = logging.getLogger(__name__)

API = "https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/{source}/{bbox}/{days}/{start}"
STATUS = "https://firms.modaps.eosdis.nasa.gov/mapserver/mapkey_status/?MAP_KEY={key}"
AVAIL = "https://firms.modaps.eosdis.nasa.gov/api/data_availability/csv/{key}/ALL"

BASE_SOURCE = "VIIRS_SNPP_SP"
NOW_SOURCES = ("VIIRS_NOAA20_NRT", "VIIRS_NOAA20_SP")
WINDOW = 5  # days per request (API maximum)
SMOOTH = 7

_calls = 0


def _bbox() -> str:
    return ",".join(str(x) for x in config.BBOX)


def _wait_for_quota():
    """FIRMS allows 5000 transactions per 10 minutes per key; pause when near the limit."""
    for _ in range(15):
        try:
            s = requests.get(STATUS.format(key=config.FIRMS_MAP_KEY), timeout=30).json()
            if s.get("current_transactions", 0) < 0.8 * s.get("transaction_limit", 5000):
                return
        except Exception:
            return
        log.info("FIRMS quota nearly used (%s), waiting 60 s", s.get("current_transactions"))
        db.set_meta("history_status", "waiting for FIRMS quota")
        time.sleep(60)


def _get(source: str, start: date) -> list[dict]:
    global _calls
    if _calls % 10 == 0:
        _wait_for_quota()
    _calls += 1
    url = API.format(key=config.FIRMS_MAP_KEY, source=source, bbox=_bbox(), days=WINDOW, start=start.isoformat())
    r = requests.get(url, timeout=180)
    r.raise_for_status()
    text = r.text.strip()
    if not text.lower().startswith("latitude"):
        raise firms.FirmsError(f"{source} {start}: {text[:200]}")
    time.sleep(1)
    return list(csv.DictReader(io.StringIO(text)))


def _availability() -> dict[str, tuple[date, date]]:
    r = requests.get(AVAIL.format(key=config.FIRMS_MAP_KEY), timeout=60)
    r.raise_for_status()
    out = {}
    for row in csv.DictReader(io.StringIO(r.text.strip())):
        out[row["data_id"]] = (date.fromisoformat(row["min_date"]), date.fromisoformat(row["max_date"]))
    return out


def shift_year(d: date, year: int) -> date:
    """Same calendar day in another year (29 Feb -> 28 Feb). Keeps year offsets for ranges crossing New Year."""
    y = year + (d.year - date.today().year)
    try:
        return d.replace(year=y)
    except ValueError:
        return d.replace(year=y, day=28)


def chart_range(days: int) -> tuple[date, date, date]:
    """(first day loaded incl. smoothing lead-in, first shown day, last shown day)."""
    end = datetime.now(timezone.utc).date() - timedelta(days=1)   # yesterday: today is still incomplete
    start = end - timedelta(days=days - 1)
    return start - timedelta(days=SMOOTH - 1), start, end


def _windows(lo: date, hi: date):
    d = lo
    while d <= hi:
        yield d
        d += timedelta(days=WINDOW)


def _logged(c, key: str) -> bool:
    return c.execute("SELECT 1 FROM fetch_log WHERE key = ?", (key,)).fetchone() is not None


def fetch_now(lo: date, hi: date, avail) -> int:
    """NOAA-20 history into the detections table (same as live polling)."""
    nrt_min = avail.get("VIIRS_NOAA20_NRT", (date(2100, 1, 1),))[0]
    recent = datetime.now(timezone.utc).date() - timedelta(days=3)
    new = 0
    for start in _windows(lo, hi):
        source = "VIIRS_NOAA20_NRT" if start >= nrt_min else "VIIRS_NOAA20_SP"
        key = f"{source}|{_bbox()}|{start}"
        with db.connect() as c:
            if _logged(c, key):
                continue
        rows = [firms._normalise(r, source) for r in _get(source, start)]
        with db.connect() as c:
            before = c.total_changes
            c.executemany(
                """INSERT OR IGNORE INTO detections
                   (source, satellite, instrument, latitude, longitude, acq_date, acq_time,
                    acq_dt, brightness, frp, confidence, daynight)
                   VALUES (:source, :satellite, :instrument, :latitude, :longitude, :acq_date,
                           :acq_time, :acq_dt, :brightness, :frp, :confidence, :daynight)""",
                rows,
            )
            new += c.total_changes - before
            if start + timedelta(days=WINDOW - 1) < recent:   # recent windows may still grow
                c.execute("INSERT OR REPLACE INTO fetch_log(key, rows) VALUES (?, ?)", (key, len(rows)))
    return new


def fetch_baseline(lo: date, hi: date, progress) -> int:
    total = 0
    for year in config.BASELINE_YEARS:
        for start in _windows(shift_year(lo, year), shift_year(hi, year)):
            key = f"{BASE_SOURCE}|{_bbox()}|{start}"
            with db.connect() as c:
                if _logged(c, key):
                    continue
            progress(f"baseline {year}: {start}")
            rows = _get(BASE_SOURCE, start)
            with db.connect() as c:
                c.executemany(
                    """INSERT OR IGNORE INTO baseline_detections
                       (latitude, longitude, acq_date, acq_time, daynight, frp, type)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    [(round(float(r["latitude"]), 5), round(float(r["longitude"]), 5), r["acq_date"],
                      str(r["acq_time"]).zfill(4), r.get("daynight"),
                      float(r["frp"]) if r.get("frp") else None, (r.get("type") or "").strip())
                     for r in rows],
                )
                c.execute("INSERT OR REPLACE INTO fetch_log(key, rows) VALUES (?, ?)", (key, len(rows)))
            total += len(rows)
    return total


def update_static_sources():
    """Archive rows of type 2 (static land source) and 3 (offshore) -> static_sources (~1 km cells)."""
    with db.connect() as c:
        counts = Counter(
            db.fine_key(db.fine_cell(r["latitude"], r["longitude"]))
            for r in c.execute("SELECT latitude, longitude FROM baseline_detections WHERE type IN ('2', '3')")
        )
        c.execute("DELETE FROM static_sources WHERE origin = 'api'")
        c.executemany("INSERT INTO static_sources(cell, origin, count) VALUES (?, 'api', ?)", counts.items())
    return len(counts)


def run(days: int | None = None) -> dict:
    days = days or config.HISTORY_DAYS
    lo, _, hi = chart_range(days)
    progress = lambda s: db.set_meta("history_status", s)  # noqa: E731
    try:
        progress("checking FIRMS data availability")
        avail = _availability()
        progress("fetching recent NOAA-20 history")
        new_now = fetch_now(lo, hi, avail)
        new_base = fetch_baseline(lo, hi, progress)
        n_static = update_static_sources()
        progress("rescoring")
        scoring.rescore(days + SMOOTH)
        events.build()
        done = datetime.now(timezone.utc).isoformat(timespec="minutes")
        progress(f"ready (updated {done})")
        result = {"ok": True, "new_recent": new_now, "baseline_rows": new_base, "static_cells": n_static}
    except Exception as e:
        log.exception("History update failed")
        progress(f"error: {e}")
        result = {"ok": False, "error": str(e)}
    log.info("History update: %s", result)
    return result


def _in(box, lat, lon):
    w, s, e, n = box
    return s <= lat <= n and w <= lon <= e


def excess(region: str = "area", days: int | None = None) -> dict:
    days = days or config.HISTORY_DAYS
    box = config.REGIONS.get(region, config.BBOX)
    lo, start, end = chart_range(days)

    with db.connect() as c:
        static = {r["cell"] for r in c.execute("SELECT DISTINCT cell FROM static_sources")}

        def not_static(lat, lon):
            cell = db.fine_cell(lat, lon)
            return not any(db.fine_key(nb) in static for nb in db.around(cell))

        now = Counter(
            r["acq_date"] for r in c.execute(
                f"SELECT acq_date, latitude, longitude FROM detections WHERE source IN "
                f"({','.join('?' * len(NOW_SOURCES))}) AND acq_date BETWEEN ? AND ?",
                (*NOW_SOURCES, lo.isoformat(), end.isoformat()))
            if _in(box, r["latitude"], r["longitude"]) and not_static(r["latitude"], r["longitude"])
        )
        base = {}
        for year in config.BASELINE_YEARS:
            blo, bhi = shift_year(lo, year), shift_year(end, year)
            fetched = c.execute(
                "SELECT COUNT(*) FROM fetch_log WHERE key LIKE ? AND substr(key, -10) BETWEEN ? AND ?",
                (f"{BASE_SOURCE}|{_bbox()}|%", (blo - timedelta(days=WINDOW - 1)).isoformat(), bhi.isoformat()),
            ).fetchone()[0]
            if not fetched:
                continue
            base[year] = Counter(
                r["acq_date"] for r in c.execute(
                    "SELECT acq_date, latitude, longitude, type FROM baseline_detections "
                    "WHERE acq_date BETWEEN ? AND ?", (blo.isoformat(), bhi.isoformat()))
                if r["type"] not in ("2", "3") and _in(box, r["latitude"], r["longitude"])
            )

    def mean7(counter, d, year=None):
        vals = []
        for k in range(SMOOTH):
            day = d - timedelta(days=k)
            if year:
                day = shift_year(day, year)
            vals.append(counter.get(day.isoformat(), 0))
        return sum(vals) / SMOOTH

    series = []
    d = start
    while d <= end:
        b = [mean7(cnt, d, y) for y, cnt in base.items()]
        b_mean = sum(b) / len(b) if b else None
        cur = mean7(now, d)
        series.append({
            "date": d.isoformat(),
            "count": now.get(d.isoformat(), 0),
            "now_7d": round(cur, 2),
            "normal_7d": round(b_mean, 2) if b is not None and b else None,
            "normal_min": round(min(b), 2) if b else None,
            "normal_max": round(max(b), 2) if b else None,
            "excess_7d": round(cur - b_mean, 2) if b else None,
        })
        d += timedelta(days=1)

    total_now = sum(p["count"] for p in series)
    expected = None
    if base:
        expected = sum(
            sum(cnt.get(shift_year(date.fromisoformat(p["date"]), y).isoformat(), 0) for y, cnt in base.items())
            / len(base) for p in series
        )
    return {
        "region": region, "box": box, "start": start.isoformat(), "end": end.isoformat(),
        "baseline_years": sorted(base), "series": series,
        "total_now": total_now,
        "total_expected": round(expected, 1) if expected is not None else None,
        "status": db.get_meta().get("history_status", "not run yet"),
        "method": "NOAA-20 VIIRS now vs S-NPP VIIRS same days in baseline years; static sources removed; 7-day trailing mean",
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    db.init()
    print(run())
