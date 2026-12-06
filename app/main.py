"""FastAPI server: GeoJSON API + static map.

Locally it also runs the data jobs on a schedule. With READ_ONLY (always on Vercel)
it only serves what the worker (python -m app.worker, e.g. via GitHub Actions) stored.
"""
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import config, db, history, war
from .worker import poll, run_history, update_alerts, update_war

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("osint")

STATIC = config.ROOT / "static"
scheduler = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global scheduler
    if config.READ_ONLY:
        log.info("Read-only mode: no scheduled jobs (data comes from the worker)")
        yield
        return
    from apscheduler.schedulers.background import BackgroundScheduler
    db.init()
    if not config.SCHEDULER:
        log.info("No local schedule (shared database: the GitHub Actions worker updates it). "
                 "'Fetch now' still works.")
        yield
        return
    scheduler = BackgroundScheduler(timezone="UTC")
    if config.FIRMS_MAP_KEY:
        # first run backfills 5 days, then polls the last day on a schedule
        scheduler.add_job(poll, "date", kwargs={"days": 5}, id="backfill")
        scheduler.add_job(poll, "interval", minutes=config.POLL_MINUTES, id="poll")
        # baseline + history for the excess chart: shortly after start, then daily
        scheduler.add_job(run_history, "date", id="history_start",
                          run_date=datetime.now(timezone.utc) + timedelta(seconds=20))
        scheduler.add_job(run_history, "cron", hour=3, minute=15, id="history_daily")
    else:
        log.warning("FIRMS_MAP_KEY not set - polling disabled. Copy .env.example to .env.")
    # air-raid alerts (no FIRMS key needed): at start, then every 6 hours
    scheduler.add_job(update_alerts, "date", id="alerts_start",
                      run_date=datetime.now(timezone.utc) + timedelta(seconds=5))
    scheduler.add_job(update_alerts, "interval", hours=6, id="alerts")
    # VIINA war events + occupied territory: shortly after start, then daily after VIINA's release
    scheduler.add_job(update_war, "date", id="war_start",
                      run_date=datetime.now(timezone.utc) + timedelta(seconds=40))
    scheduler.add_job(update_war, "cron", hour=5, minute=30, id="war_daily")
    scheduler.start()
    yield
    if scheduler.running:
        scheduler.shutdown(wait=False)


app = FastAPI(title="Thermal Anomaly Monitor (study)", lifespan=lifespan)


@app.get("/api/detections")
def detections(
    hours: float = Query(72, ge=1, le=24 * 60),
    min_score: int = Query(-5),
):
    now = datetime.now(timezone.utc)
    newest = (now - timedelta(hours=config.PUBLISH_DELAY_HOURS)).isoformat()
    oldest = (now - timedelta(hours=hours + config.PUBLISH_DELAY_HOURS)).isoformat()
    with db.connect() as c:
        rows = c.execute(
            """SELECT * FROM detections
               WHERE acq_dt BETWEEN ? AND ? AND score >= ?
               ORDER BY acq_dt DESC""",
            (oldest, newest, min_score),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [r["longitude"], r["latitude"]]},
                "properties": {k: r[k] for k in r.keys() if k not in ("latitude", "longitude")}
                | {"latitude": r["latitude"], "longitude": r["longitude"]},
            }
            for r in rows
        ],
    }


@app.get("/api/events")
def list_events(
    hours: float = Query(72, ge=1, le=24 * 60),
    min_score: int = Query(-10),
):
    now = datetime.now(timezone.utc)
    newest = (now - timedelta(hours=config.PUBLISH_DELAY_HOURS)).isoformat()
    oldest = (now - timedelta(hours=hours + config.PUBLISH_DELAY_HOURS)).isoformat()
    with db.connect() as c:
        rows = c.execute(
            """SELECT * FROM events
               WHERE end_dt BETWEEN ? AND ? AND score >= ?
               ORDER BY score DESC, peak_frp DESC""",
            (oldest, newest, min_score),
        ).fetchall()
    features = []
    for r in rows:
        p = dict(r)
        p["reasons"] = json.loads(p["reasons"] or "[]")
        p["context"] = json.loads(p["context"]) if p["context"] else None
        p["alert"] = json.loads(p["alert"]) if p["alert"] else None
        p["war"] = json.loads(p["war"]) if p.get("war") else None
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [r["longitude"], r["latitude"]]},
            "properties": p,
        })
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/war_events")
def war_events(hours: float = Query(72, ge=1, le=24 * 90), kind: str = Query("")):
    """VIINA news-based war events (one per place per day), as GeoJSON. ODbL."""
    # VIINA has dates only (no times): include every day the time window touches
    first = (datetime.now(timezone.utc) - timedelta(hours=hours)).date().isoformat()
    with db.connect() as c:
        rows = c.execute("SELECT * FROM war_events WHERE date >= ? ORDER BY date DESC", (first,)).fetchall()
    feats = []
    for r in rows:
        p = dict(r)
        if kind and kind not in p["kinds"].split(","):
            continue
        p["reports"] = json.loads(p["reports"] or "[]")
        p["labels"] = [war.LABELS.get(t, t) for t in (p["tags"] or "").split(",") if t]
        feats.append({"type": "Feature",
                      "geometry": {"type": "Point", "coordinates": [r["longitude"], r["latitude"]]},
                      "properties": p})
    return {"type": "FeatureCollection", "features": feats, "attribution": war.ATTRIBUTION,
            "license": "ODbL 1.0 (https://opendatacommons.org/licenses/odbl/1-0/)"}


@app.get("/api/frontline")
def frontline():
    """Occupied / contested territory (VIINA control status, merged). ODbL."""
    with db.connect() as c:
        layers = {r["name"]: json.loads(r["data"]) for r in c.execute("SELECT name, data FROM war_layers")}
    return {"layers": layers, "attribution": war.ATTRIBUTION,
            "license": "ODbL 1.0 (https://opendatacommons.org/licenses/odbl/1-0/)"}


@app.get("/api/excess")
def excess(region: str = Query("area"), days: int = Query(60, ge=14, le=90)):
    return history.excess(region, days)


@app.get("/api/status")
def status():
    with db.connect() as c:
        total = c.execute("SELECT COUNT(*) FROM detections").fetchone()[0]
        newest = c.execute("SELECT MAX(acq_dt) FROM detections").fetchone()[0]
        baseline = c.execute("SELECT COUNT(*) FROM baseline").fetchone()[0]
        n_events = c.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        n_static = c.execute("SELECT COUNT(DISTINCT cell) FROM static_sources").fetchone()[0]
        n_ctx = c.execute("SELECT COUNT(*) FROM context_cache").fetchone()[0]
    meta = db.get_meta()
    return {
        "read_only": config.READ_ONLY,
        "scheduler": config.SCHEDULER,
        "database": "postgres" if db.IS_PG else "sqlite",
        "key_configured": bool(config.FIRMS_MAP_KEY),
        "bbox": config.BBOX,
        "sources": config.FIRMS_SOURCES,
        "poll_minutes": config.POLL_MINUTES,
        "publish_delay_hours": config.PUBLISH_DELAY_HOURS,
        "total_detections": total,
        "newest_detection": newest,
        "baseline_cell_months": baseline,
        "total_events": n_events,
        "static_source_cells": n_static,
        "osm_context_cached": n_ctx,
        "regions": config.REGIONS,
        "region_labels": config.REGION_LABELS,
        "alerts_rows": meta.get("alerts_rows"),
        "alerts_latest": meta.get("alerts_latest"),
        **meta,
    }


@app.post("/api/poll")
def poll_now(days: int = Query(1, ge=1, le=5)):
    if config.READ_ONLY:
        raise HTTPException(403, "read-only deployment: data is fetched by the scheduled worker")
    return poll(days)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
