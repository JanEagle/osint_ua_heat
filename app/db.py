"""Storage: SQLite locally, Postgres (e.g. Neon) when DATABASE_URL / POSTGRES_URL is set.

All SQL in the app is written in the subset both understand: `?` placeholders
(translated to `%s` for Postgres), INSERT ... ON CONFLICT upserts, no
SQLite-only functions.
"""
import re
import sqlite3
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS detections (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    source       TEXT NOT NULL,
    satellite    TEXT,
    instrument   TEXT,
    latitude     REAL NOT NULL,
    longitude    REAL NOT NULL,
    acq_date     TEXT NOT NULL,      -- YYYY-MM-DD (UTC)
    acq_time     TEXT NOT NULL,      -- HHMM (UTC)
    acq_dt       TEXT NOT NULL,      -- ISO datetime UTC
    brightness   REAL,               -- bright_ti4 (VIIRS) / brightness (MODIS), Kelvin
    frp          REAL,               -- fire radiative power, MW
    confidence   TEXT,
    daynight     TEXT,
    score        INTEGER DEFAULT 0,
    reasons      TEXT DEFAULT '',
    ingested_at  TEXT DEFAULT CURRENT_TIMESTAMP,
    event_id     INTEGER,
    UNIQUE(source, latitude, longitude, acq_date, acq_time)
);
CREATE INDEX IF NOT EXISTS idx_det_dt ON detections(acq_dt);
CREATE INDEX IF NOT EXISTS idx_det_date ON detections(acq_date);

CREATE TABLE IF NOT EXISTS baseline (
    cell   TEXT NOT NULL,            -- "lat_idx:lon_idx"
    month  INTEGER NOT NULL,
    count  INTEGER NOT NULL,
    PRIMARY KEY (cell, month)
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Detections grouped into fire events (rebuilt after every poll)
CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY,
    latitude      REAL,              -- FRP-weighted centre
    longitude     REAL,
    start_dt      TEXT,
    end_dt        TEXT,
    n_detections  INTEGER,
    n_passes      INTEGER,           -- distinct satellite overpass times
    sensors       TEXT,
    peak_frp      REAL,
    total_frp     REAL,
    night         INTEGER,
    persist_days  INTEGER,           -- distinct days with heat here in the last 30 days
    score         INTEGER,
    reasons       TEXT,              -- JSON list
    context       TEXT,              -- JSON from OpenStreetMap lookup, or NULL
    oblast        TEXT,
    alert         TEXT,              -- JSON: matching air-raid alerts
    war           TEXT               -- JSON: VIINA news reports nearby + front-line distance
);
CREATE INDEX IF NOT EXISTS idx_ev_end ON events(end_dt);

-- Official air-raid alerts (app/alerts.py)
CREATE TABLE IF NOT EXISTS alerts (
    oblast      TEXT,
    raion       TEXT,
    hromada     TEXT,
    level       TEXT,                -- oblast / raion / hromada
    started_at  TEXT,                -- ISO UTC
    finished_at TEXT,
    alert_level TEXT
);
CREATE INDEX IF NOT EXISTS idx_alerts ON alerts(oblast, started_at);

-- Fine grid cells the NASA archive marks as static heat sources (industry, gas flares)
CREATE TABLE IF NOT EXISTS static_sources (
    cell   TEXT NOT NULL,
    origin TEXT NOT NULL,            -- 'archive_csv' (manual import) or 'api' (history.py)
    count  INTEGER,
    PRIMARY KEY (cell, origin)
);

-- Pre-war archive detections (VIIRS S-NPP standard processing) for the excess chart
CREATE TABLE IF NOT EXISTS baseline_detections (
    latitude   REAL NOT NULL,
    longitude  REAL NOT NULL,
    acq_date   TEXT NOT NULL,
    acq_time   TEXT NOT NULL,
    daynight   TEXT,
    frp        REAL,
    type       TEXT,                 -- 0 vegetation fire, 1 volcano, 2 static land source, 3 offshore
    UNIQUE(latitude, longitude, acq_date, acq_time)
);
CREATE INDEX IF NOT EXISTS idx_bd_date ON baseline_detections(acq_date);

-- Which FIRMS archive windows were already downloaded
CREATE TABLE IF NOT EXISTS fetch_log (
    key        TEXT PRIMARY KEY,
    rows       INTEGER,
    fetched_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- Cached OpenStreetMap context per rounded location
CREATE TABLE IF NOT EXISTS context_cache (
    key        TEXT PRIMARY KEY,
    data       TEXT,
    fetched_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- Daily counts for the excess chart, precomputed by the worker
-- series = 'now' or a baseline year ('2015' ...); date = the date shown on the chart
CREATE TABLE IF NOT EXISTS daily_counts (
    region TEXT NOT NULL,
    series TEXT NOT NULL,
    date   TEXT NOT NULL,
    count  INTEGER NOT NULL,
    PRIMARY KEY (region, series, date)
);

-- War events from news reports (VIINA, ODbL), one row per populated place per day
CREATE TABLE IF NOT EXISTS war_events (
    id         TEXT PRIMARY KEY,     -- date|geonameid
    date       TEXT,                 -- YYYY-MM-DD
    latitude   REAL,
    longitude  REAL,
    place      TEXT,
    raion      TEXT,
    oblast     TEXT,
    precision  TEXT,                 -- STREET / ADM3 (town) / ADM2 (district)
    kinds      TEXT,                 -- comma list: strike, damage, ground, airdef, other
    tags       TEXT,                 -- comma list of VIINA t_* labels
    actor      TEXT,                 -- rus / ukr / both / ''
    n_reports  INTEGER,
    reports    TEXT                  -- JSON list of {source, text, url}, up to 3
);
CREATE INDEX IF NOT EXISTS idx_war_date ON war_events(date);

-- Map layers built by the worker (e.g. occupied territory), stored as GeoJSON
CREATE TABLE IF NOT EXISTS war_layers (
    name    TEXT PRIMARY KEY,
    data    TEXT,
    updated TEXT
);
"""

FINE_DEG = 0.01  # ~1 km grid for static sources and persistence

IS_PG = bool(config.DATABASE_URL)


# ---------------------------------------------------------------- Postgres adapter
class Row:
    """Row that works like sqlite3.Row: r[0], r["name"], keys(), dict(r)."""
    __slots__ = ("_names", "_values", "_index")

    def __init__(self, names, index, values):
        self._names, self._index, self._values = names, index, values

    def __getitem__(self, k):
        return self._values[k] if isinstance(k, int) else self._values[self._index[k]]

    def keys(self):
        return list(self._names)

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)


def _row_factory(cursor):
    names = [c.name for c in cursor.description] if cursor.description else []
    index = {n: i for i, n in enumerate(names)}
    return lambda values: Row(names, index, values)


def _pg_sql(sql: str) -> str:
    return sql.replace("%", "%%").replace("?", "%s")


class PgConn:
    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, params=()):
        cur = self.raw.cursor(row_factory=_row_factory)
        cur.execute(_pg_sql(sql), params)
        return cur

    def executemany(self, sql, seq):
        seq = list(seq)
        cur = self.raw.cursor()
        if seq:
            cur.executemany(_pg_sql(sql), seq)
        return cur

    def executescript(self, script):
        script = re.sub(r"--[^\n]*", "", script)   # comments may contain ';'
        for stmt in script.split(";"):
            if stmt.strip():
                self.raw.execute(stmt)

    def commit(self):
        self.raw.commit()

    def close(self):
        self.raw.close()


def _pg_schema(sql: str) -> str:
    sql = sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
    return re.sub(r"\bREAL\b", "DOUBLE PRECISION", sql)


# ---------------------------------------------------------------- common API
def open_conn():
    """Plain connection; the caller closes it."""
    if IS_PG:
        import psycopg
        return PgConn(psycopg.connect(config.DATABASE_URL, connect_timeout=20))
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, timeout=60)  # worker jobs may overlap
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def connect():
    conn = open_conn()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init():
    with connect() as c:
        if IS_PG:
            c.executescript(_pg_schema(SCHEMA))
            c.execute("ALTER TABLE events ADD COLUMN IF NOT EXISTS war TEXT")
            return
        cols = [r["name"] for r in c.execute("PRAGMA table_info(static_sources)")]
        if cols and "origin" not in cols:  # older layout without origin column
            c.execute("DROP TABLE static_sources")
        ev_cols = [r["name"] for r in c.execute("PRAGMA table_info(events)")]
        if ev_cols and "alert" not in ev_cols:  # events are rebuilt every poll, safe to recreate
            c.execute("DROP TABLE events")
        det_cols = [r["name"] for r in c.execute("PRAGMA table_info(detections)")]
        c.executescript(SCHEMA)
        if det_cols and "event_id" not in det_cols:
            c.execute("ALTER TABLE detections ADD COLUMN event_id INTEGER")
        if ev_cols and "war" not in ev_cols:
            c.execute("ALTER TABLE events ADD COLUMN war TEXT")


def count(c, table: str) -> int:
    return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def fine_cell(lat: float, lon: float) -> tuple[int, int]:
    return (int(lat // FINE_DEG), int(lon // FINE_DEG))


def fine_key(cell: tuple[int, int]) -> str:
    return f"{cell[0]}:{cell[1]}"


def around(cell: tuple[int, int]):
    """The cell and its 8 neighbours."""
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            yield (cell[0] + dy, cell[1] + dx)


def set_meta(key: str, value: str):
    with connect() as c:
        c.execute("INSERT INTO meta(key, value) VALUES (?, ?) "
                  "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


def get_meta() -> dict:
    with connect() as c:
        return {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM meta")}


def cell_id(lat: float, lon: float) -> str:
    d = config.BASELINE_CELL_DEG
    return f"{int(lat // d)}:{int(lon // d)}"


class Busy(RuntimeError):
    """Another update (scheduled worker or a manual fetch) holds the lock."""


@contextmanager
def job_lock(name: str, wait_s: float = 0, hold_h: float = 2):
    """One data update at a time across all machines sharing this database.

    The lock is a row in meta ('expiry|owner'); an expired lock (crashed job) is taken
    over. Works the same on SQLite and Postgres, including Neon's connection pooler.
    """
    import os
    import socket
    import time
    from datetime import datetime, timedelta, timezone

    deadline = time.time() + wait_s
    while True:
        now = datetime.now(timezone.utc)
        mine = f"{(now + timedelta(hours=hold_h)).isoformat()}|{name}@{socket.gethostname()}:{os.getpid()}"
        with connect() as c:
            c.execute("INSERT INTO meta(key, value) VALUES ('job_lock', ?) ON CONFLICT(key) "
                      "DO UPDATE SET value = excluded.value WHERE meta.value < ?", (mine, now.isoformat()))
        with connect() as c:
            held = c.execute("SELECT value FROM meta WHERE key = 'job_lock'").fetchone()[0]
        if held == mine:
            break
        if time.time() >= deadline:
            raise Busy(f"another update is running ({held.split('|', 1)[-1]})")
        time.sleep(10)
    try:
        yield
    finally:
        with connect() as c:
            c.execute("UPDATE meta SET value = '' WHERE key = 'job_lock' AND value = ?", (mine,))
