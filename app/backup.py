"""Back up the database to one SQLite file, or restore from it.

    python -m app.backup export                 # -> backups/<db>-<UTC time>.db
    python -m app.backup restore backups/x.db   # replaces ALL data in the current database

Works for both Postgres (DATABASE_URL set) and the local SQLite file. A backup file is
a normal SQLite database with the app's schema: it can also be used directly with
DB_PATH=backups/x.db (and no DATABASE_URL).
"""
import sqlite3
import sys
from datetime import datetime, timezone

import psycopg

from . import config, db

TABLES = ["meta", "detections", "baseline", "events", "alerts", "static_sources",
          "baseline_detections", "fetch_log", "context_cache", "daily_counts",
          "war_events", "war_layers"]
BATCH = 5000
BACKUP_DIR = config.ROOT / "backups"


def _open_live():
    """(raw connection, placeholder) for the database the app is configured to use."""
    if db.IS_PG:
        return psycopg.connect(config.DATABASE_URL, connect_timeout=20), "%s"
    return sqlite3.connect(config.DB_PATH, timeout=60), "?"


def _copy(src, dst, ph: str, log=print):
    for t in TABLES:
        cur = src.cursor()
        try:
            cur.execute(f"SELECT * FROM {t}")
        except Exception:  # table did not exist when an older backup was made
            log(f"  {t}: not in source, skipped")
            if hasattr(src, "rollback"):
                src.rollback()
            continue
        cols = [d[0] for d in cur.description]
        sql = f"INSERT INTO {t} ({', '.join(cols)}) VALUES ({', '.join([ph] * len(cols))})"
        dcur = dst.cursor()
        dcur.execute(f"DELETE FROM {t}")
        n = 0
        while rows := cur.fetchmany(BATCH):
            dcur.executemany(sql, rows)
            n += len(rows)
        log(f"  {t}: {n} rows")


def export() -> str:
    db.init()
    BACKUP_DIR.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
    path = BACKUP_DIR / f"{'neon' if db.IS_PG else 'sqlite'}-{stamp}.db"
    out = sqlite3.connect(path)
    out.executescript(db.SCHEMA)
    src, _ = _open_live()
    print(f"Exporting to {path}")
    try:
        _copy(src, out, "?")
        out.commit()
    finally:
        src.close()
        out.close()
    print(f"Done: {path.stat().st_size / 1e6:.1f} MB")
    return str(path)


def restore(path: str):
    db.init()
    src = sqlite3.connect(path)
    dst, ph = _open_live()
    print(f"Restoring {path} into {'Postgres' if db.IS_PG else config.DB_PATH}")
    try:
        _copy(src, dst, ph)
        if db.IS_PG:  # move the id counter past the restored rows
            dst.execute("SELECT setval(pg_get_serial_sequence('detections', 'id'), "
                        "COALESCE((SELECT MAX(id) FROM detections), 0) + 1, false)")
        dst.commit()
    finally:
        src.close()
        dst.close()
    print("Done")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "export":
        export()
    elif len(sys.argv) == 3 and sys.argv[1] == "restore":
        restore(sys.argv[2])
    else:
        print(__doc__)
