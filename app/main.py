"""FastAPI server: scheduled FIRMS polling + GeoJSON API + static map."""
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

import json

from . import alerts, config, context, db, events, firms, history, scoring

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("osint")

STATIC = config.ROOT / "static"
scheduler = BackgroundScheduler(timezone="UTC")


def poll(days: int = 1) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    try:
        result = firms.ingest(days)
        n = scoring.rescore()
        need = events.build()
        looked_up = context.enrich(need)
        if looked_up:
            events.build()
        log.info("Poll done: %s; rescored %d; OSM lookups %d", result, n, looked_up)
        db.set_meta("last_poll", now)
        db.set_meta("last_result", str(result))
        return {"ok": True, "result": result, "rescored": n, "osm_lookups": looked_up}
    except Exception as e:
        log.exception("Poll failed")
        db.set_meta("last_poll", now)
        db.set_meta("last_result", f"error: {e}")
        return {"ok": False, "error": str(e)}


def update_alerts():
    try:
        r = alerts.update()
        if r.get("changed"):
            events.build()
        log.info("Alerts update: %s", r)
    except Exception:
        log.exception("Alerts update failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    if config.FIRMS_MAP_KEY:
        # first run backfills 5 days, then polls the last day on a schedule
        scheduler.add_job(poll, "date", kwargs={"days": 5}, id="backfill")
        scheduler.add_job(poll, "interval", minutes=config.POLL_MINUTES, id="poll")
        # baseline + history for the excess chart: shortly after start, then daily
        scheduler.add_job(history.run, "date", id="history_start",
                          run_date=datetime.now(timezone.utc) + timedelta(seconds=20))
        scheduler.add_job(history.run, "cron", hour=3, minute=15, id="history_daily")
    else:
        log.warning("FIRMS_MAP_KEY not set - polling disabled. Copy .env.example to .env.")
    # air-raid alerts (no FIRMS key needed): at start, then every 6 hours
    scheduler.add_job(update_alerts, "date", id="alerts_start",
                      run_date=datetime.now(timezone.utc) + timedelta(seconds=5))
    scheduler.add_job(update_alerts, "interval", hours=6, id="alerts")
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
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [r["longitude"], r["latitude"]]},
            "properties": p,
        })
    return {"type": "FeatureCollection", "features": features}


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
    return {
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
        "alerts_rows": db.get_meta().get("alerts_rows"),
        "alerts_latest": db.get_meta().get("alerts_latest"),
        **db.get_meta(),
    }


@app.post("/api/poll")
def poll_now(days: int = Query(1, ge=1, le=5)):
    return poll(days)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
