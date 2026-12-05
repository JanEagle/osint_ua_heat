"""Fetch thermal anomalies from the NASA FIRMS area API."""
import csv
import io
import logging
from datetime import datetime, timezone

import requests

from . import config, db

log = logging.getLogger(__name__)

API = "https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/{source}/{bbox}/{days}"


class FirmsError(RuntimeError):
    pass


def fetch_source(source: str, days: int = 1) -> list[dict]:
    if not config.FIRMS_MAP_KEY:
        raise FirmsError("FIRMS_MAP_KEY is not set (see .env.example)")
    days = max(1, min(days, 5))  # the area API accepts 1-5 days
    bbox = ",".join(str(x) for x in config.BBOX)
    url = API.format(key=config.FIRMS_MAP_KEY, source=source, bbox=bbox, days=days)
    r = requests.get(url, timeout=60)
    r.raise_for_status()
    text = r.text.strip()
    # FIRMS answers errors with a plain-text line and HTTP 200
    if not text.lower().startswith("latitude"):
        raise FirmsError(f"{source}: {text[:200]}")
    return list(csv.DictReader(io.StringIO(text)))


def _normalise(row: dict, source: str) -> dict:
    t = str(row["acq_time"]).zfill(4)
    dt = datetime.strptime(f"{row['acq_date']} {t}", "%Y-%m-%d %H%M").replace(tzinfo=timezone.utc)
    brightness = row.get("bright_ti4") or row.get("brightness")
    return {
        "source": source,
        "satellite": row.get("satellite"),
        "instrument": row.get("instrument"),
        "latitude": round(float(row["latitude"]), 5),
        "longitude": round(float(row["longitude"]), 5),
        "acq_date": row["acq_date"],
        "acq_time": t,
        "acq_dt": dt.isoformat(),
        "brightness": float(brightness) if brightness else None,
        "frp": float(row["frp"]) if row.get("frp") else None,
        "confidence": str(row.get("confidence", "")),
        "daynight": row.get("daynight"),
    }


INSERT_SQL = """INSERT INTO detections
    (source, satellite, instrument, latitude, longitude, acq_date, acq_time,
     acq_dt, brightness, frp, confidence, daynight)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT (source, latitude, longitude, acq_date, acq_time) DO NOTHING"""
COLS = ("source", "satellite", "instrument", "latitude", "longitude", "acq_date", "acq_time",
        "acq_dt", "brightness", "frp", "confidence", "daynight")


def insert(c, rows: list[dict]) -> int:
    """Insert normalised detections, skipping duplicates. Returns how many were new."""
    before = db.count(c, "detections")
    c.executemany(INSERT_SQL, [tuple(r[k] for k in COLS) for r in rows])
    return db.count(c, "detections") - before


def ingest(days: int = 1) -> dict:
    """Fetch all configured sources and insert new detections. Returns counts per source."""
    result = {}
    with db.connect() as c:
        for source in config.FIRMS_SOURCES:
            try:
                rows = [_normalise(r, source) for r in fetch_source(source, days)]
            except Exception as e:  # keep going with other sources
                log.warning("FIRMS %s failed: %s", source, e)
                result[source] = f"error: {e}"
                continue
            result[source] = {"fetched": len(rows), "new": insert(c, rows)}
    return result
