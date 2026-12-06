"""Data jobs, run by the local scheduler or as a command (e.g. from GitHub Actions).

    python -m app.worker poll      # latest FIRMS detections (+ events, OSM context)
    python -m app.worker history   # pre-war baseline + NOAA-20 history for the chart
    python -m app.worker alerts    # official air-raid alerts
    python -m app.worker war       # VIINA war events + occupied territory (daily)
    python -m app.worker all       # alerts, war, history, then poll

Exits non-zero if a job failed, so a scheduled run shows up red.
"""
import logging
import sys
from datetime import datetime, timezone

from . import alerts, config, context, db, events, firms, history, scoring, war

log = logging.getLogger("osint.worker")
WAIT_S = 20 * 60  # the command waits this long if another update is running


def poll(days: int = 1, wait_s: float = 0) -> dict:
    """Fetch the latest detections. Skips (ok=False, busy=True) if another update runs."""
    try:
        with db.job_lock("poll", wait_s):
            return _poll(days)
    except db.Busy as e:
        log.info("Poll skipped: %s", e)
        return {"ok": False, "busy": True, "error": str(e)}


def _poll(days: int) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    try:
        result = firms.ingest(days)
        n = scoring.rescore()
        # a normal poll only touches recent events; a backfill rebuilds them all
        recent = 3 if days <= 2 else None
        need = events.build(recent)
        looked_up = context.enrich(need)
        if looked_up:
            events.build(recent)
        history.compute_daily_counts(baseline=False)
        log.info("Poll done: %s; rescored %d; OSM lookups %d", result, n, looked_up)
        db.set_meta("last_poll", now)
        db.set_meta("last_result", str(result))
        return {"ok": True, "result": result, "rescored": n, "osm_lookups": looked_up}
    except Exception as e:
        log.exception("Poll failed")
        db.set_meta("last_poll", now)
        db.set_meta("last_result", f"error: {e}")
        return {"ok": False, "error": str(e)}


def run_history(wait_s: float = 0) -> dict:
    try:
        with db.job_lock("history", wait_s):
            return history.run()
    except db.Busy as e:
        log.info("History skipped: %s", e)
        return {"ok": False, "busy": True, "error": str(e)}


def update_war(wait_s: float = 0) -> dict:
    """VIINA war events (daily) and occupied territory (every few days), then re-score fires."""
    try:
        with db.job_lock("war", wait_s):
            r = war.update()
            events.build()
        log.info("War data update: %s", r)
        return r
    except db.Busy as e:
        log.info("War data skipped: %s", e)
        return {"ok": False, "busy": True, "error": str(e)}
    except Exception as e:
        log.exception("War data update failed")
        return {"ok": False, "error": str(e)}


def update_alerts(wait_s: float = 0) -> dict:
    try:
        with db.job_lock("alerts", wait_s):
            r = alerts.update()
            if r.get("changed"):
                events.build()
        log.info("Alerts update: %s", r)
        return r
    except db.Busy as e:
        log.info("Alerts skipped: %s", e)
        return {"ok": False, "busy": True, "error": str(e)}
    except Exception as e:
        log.exception("Alerts update failed")
        return {"ok": False, "error": str(e)}


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    job = argv[0] if argv else "all"
    if job not in ("poll", "history", "alerts", "war", "all"):
        print(__doc__)
        return 2
    if job not in ("alerts", "war") and not config.FIRMS_MAP_KEY:
        log.error("FIRMS_MAP_KEY is not set")
        return 1
    db.init()
    results = []
    if job in ("alerts", "all"):
        results.append(update_alerts(WAIT_S))
    if job in ("war", "all"):
        results.append(update_war(WAIT_S))
    if job in ("history", "all"):
        results.append(run_history(WAIT_S))
    if job in ("poll", "all"):
        # first ever poll backfills 5 days
        results.append(poll(5 if not db.get_meta().get("last_poll") else 2, WAIT_S))  # 2 days: scheduled runs can be late
    print(results)
    return 0 if all(r.get("ok", True) or r.get("busy") for r in results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
