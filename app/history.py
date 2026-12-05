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
            new += firms.insert(c, rows)
            if start + timedelta(days=WINDOW - 1) < recent:   # recent windows may still grow
                _log(c, key, len(rows))
    return new


def _log(c, key: str, n: int):
    c.execute("INSERT INTO fetch_log(key, rows) VALUES (?, ?) "
              "ON CONFLICT(key) DO UPDATE SET rows = excluded.rows", (key, n))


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
                    """INSERT INTO baseline_detections
                       (latitude, longitude, acq_date, acq_time, daynight, frp, type)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT (latitude, longitude, acq_date, acq_time) DO NOTHING""",
                    [(round(float(r["latitude"]), 5), round(float(r["longitude"]), 5), r["acq_date"],
                      str(r["acq_time"]).zfill(4), r.get("daynight"),
                      float(r["frp"]) if r.get("frp") else None, (r.get("type") or "").strip())
                     for r in rows],
                )
                _log(c, key, len(rows))
            total += len(rows)
    return total


def prune() -> dict:
    """Delete data no longer needed, so the database stays small (Neon free tier: 0.5 GB).

    * detections older than events + persistence window need (130 days)
    * baseline rows of download windows that no longer overlap the chart's dates in
      any baseline year (the window moves daily; next year it is downloaded again).
      Static-source rows (type 2/3) are kept: they mark gas flares and industry.
    """
    lo, _, end = chart_range(config.HISTORY_DAYS)
    keep_det = (datetime.now(timezone.utc) - timedelta(days=130))
    needed = [(shift_year(lo, y) - timedelta(days=WINDOW - 1), shift_year(end, y)) for y in config.BASELINE_YEARS]
    out = {}
    with db.connect() as c:
        out["detections"] = c.execute("DELETE FROM detections WHERE acq_dt < ?", (keep_det.isoformat(),)).rowcount
        old_now = [r["key"] for r in c.execute("SELECT key FROM fetch_log WHERE key NOT LIKE ?", (f"{BASE_SOURCE}|%",))
                   if date.fromisoformat(r["key"].rsplit("|", 1)[1]) < keep_det.date() - timedelta(days=WINDOW)]
        drop, ranges = [], []
        for r in c.execute("SELECT key FROM fetch_log WHERE key LIKE ?", (f"{BASE_SOURCE}|%",)):
            s0 = date.fromisoformat(r["key"].rsplit("|", 1)[1])
            if not any(s0 <= b and s0 + timedelta(days=WINDOW - 1) >= a for a, b in needed):
                drop.append(r["key"])
                ranges.append((s0.isoformat(), (s0 + timedelta(days=WINDOW - 1)).isoformat()))
        n = 0
        for a, b in sorted(set(ranges)):
            n += c.execute("DELETE FROM baseline_detections WHERE acq_date BETWEEN ? AND ? "
                           "AND type NOT IN ('2', '3')", (a, b)).rowcount
        out["baseline_rows"] = n
        c.executemany("DELETE FROM fetch_log WHERE key = ?", [(k,) for k in drop + old_now])
        out["log_keys"] = len(drop) + len(old_now)
    log.info("Pruned: %s", out)
    return out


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
        compute_daily_counts()
        progress("pruning old data")
        prune()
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


def compute_daily_counts(baseline: bool = True) -> int:
    """Precompute daily counts per region into daily_counts (read by the chart API).

    'now' rows are keyed by their own date; baseline-year rows are keyed by the matching
    date in the current period, so the API can line them up without date arithmetic.
    baseline=False only refreshes 'now' (the baseline changes only in the daily run).
    """
    lo, _, end = chart_range(config.HISTORY_DAYS)
    out = []
    with db.connect() as c:
        static = {r["cell"] for r in c.execute("SELECT DISTINCT cell FROM static_sources")}

        def not_static(lat, lon):
            return not any(db.fine_key(nb) in static for nb in db.around(db.fine_cell(lat, lon)))

        now_rows = [(r["acq_date"], r["latitude"], r["longitude"]) for r in c.execute(
            f"SELECT acq_date, latitude, longitude FROM detections WHERE source IN "
            f"({','.join('?' * len(NOW_SOURCES))}) AND acq_date BETWEEN ? AND ?",
            (*NOW_SOURCES, lo.isoformat(), end.isoformat()))]
        now_rows = [x for x in now_rows if not_static(x[1], x[2])]

        logged = {r["key"].rsplit("|", 1)[1] for r in c.execute(
            "SELECT key FROM fetch_log WHERE key LIKE ?", (f"{BASE_SOURCE}|{_bbox()}|%",))}
        base_rows, base_back = {}, {}
        for year in (config.BASELINE_YEARS if baseline else ()):
            blo, bhi = shift_year(lo, year), shift_year(end, year)
            starts = [date.fromisoformat(s) for s in logged]
            back = {}  # baseline-year date -> current date, only for downloaded days
            for k in range((end - lo).days + 1):
                d = lo + timedelta(days=k)
                b = shift_year(d, year)
                if any(s0 <= b < s0 + timedelta(days=WINDOW) for s0 in starts):
                    back[b.isoformat()] = d.isoformat()
            if not back:
                continue  # this year was not downloaded
            base_back[year] = back
            base_rows[year] = [(back[r["acq_date"]], r["latitude"], r["longitude"]) for r in c.execute(
                "SELECT acq_date, latitude, longitude, type FROM baseline_detections WHERE acq_date BETWEEN ? AND ?",
                (blo.isoformat(), bhi.isoformat())) if r["type"] not in ("2", "3") and r["acq_date"] in back]

        for region, box in config.REGIONS.items():
            series = {"now": now_rows, **{str(y): rows for y, rows in base_rows.items()}}
            for name, rows in series.items():
                cnt = Counter(d for d, la, lo_ in rows if _in(box, la, lo_))
                covered = set(base_back[int(name)].values()) if name != "now" else None
                for k in range((end - lo).days + 1):
                    day = (lo + timedelta(days=k)).isoformat()
                    if covered is None or day in covered:   # no row = not downloaded
                        out.append((region, name, day, cnt.get(day, 0)))
        c.execute("DELETE FROM daily_counts" if baseline else "DELETE FROM daily_counts WHERE series = 'now'")
        c.executemany("INSERT INTO daily_counts(region, series, date, count) VALUES (?, ?, ?, ?)", out)
    return len(out)


def excess(region: str = "area", days: int | None = None) -> dict:
    days = min(days or config.HISTORY_DAYS, config.HISTORY_DAYS)
    box = config.REGIONS.get(region, config.BBOX)
    lo, start, end = chart_range(days)

    now, base = Counter(), {}
    with db.connect() as c:
        for r in c.execute("SELECT series, date, count FROM daily_counts WHERE region = ? AND date BETWEEN ? AND ?",
                           (region, lo.isoformat(), end.isoformat())):
            if r["series"] == "now":
                now[r["date"]] = r["count"]
            else:
                base.setdefault(int(r["series"]), Counter())[r["date"]] = r["count"]

    def mean7(counter, d, strict=False):
        days_ = [(d - timedelta(days=k)).isoformat() for k in range(SMOOTH)]
        if strict and any(x not in counter for x in days_):
            return None   # baseline year not downloaded for this whole week
        return sum(counter.get(x, 0) for x in days_) / SMOOTH

    series = []
    d = start
    while d <= end:
        b = [m for m in (mean7(cnt, d, strict=True) for cnt in base.values()) if m is not None]
        b_mean = sum(b) / len(b) if b else None
        cur = mean7(now, d)
        series.append({
            "date": d.isoformat(),
            "count": now.get(d.isoformat(), 0),
            "now_7d": round(cur, 2),
            "normal_7d": round(b_mean, 2) if b else None,
            "normal_min": round(min(b), 2) if b else None,
            "normal_max": round(max(b), 2) if b else None,
            "excess_7d": round(cur - b_mean, 2) if b else None,
        })
        d += timedelta(days=1)

    total_now = sum(p["count"] for p in series)
    expected = None
    if base:
        expected = 0.0
        for p in series:
            have = [cnt[p["date"]] for cnt in base.values() if p["date"] in cnt]
            expected += sum(have) / len(have) if have else 0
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
