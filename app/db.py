"""SQLite storage for detections and the historical baseline."""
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
    ingested_at  TEXT DEFAULT (datetime('now')),
    UNIQUE(source, latitude, longitude, acq_date, acq_time)
);
CREATE INDEX IF NOT EXISTS idx_det_dt ON detections(acq_dt);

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
    alert         TEXT               -- JSON: matching air-raid alerts
);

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
CREATE INDEX IF NOT EXISTS idx_ev_end ON events(end_dt);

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
    fetched_at TEXT DEFAULT (datetime('now'))
);

-- Cached OpenStreetMap context per rounded location
CREATE TABLE IF NOT EXISTS context_cache (
    key        TEXT PRIMARY KEY,
    data       TEXT,
    fetched_at TEXT DEFAULT (datetime('now'))
);
"""

FINE_DEG = 0.01  # ~1 km grid for static sources and persistence


def open_conn() -> sqlite3.Connection:
    """Plain connection; the caller closes it."""
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, timeout=60)  # poll and history jobs may overlap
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
        cols = [r["name"] for r in c.execute("PRAGMA table_info(static_sources)")]
        if cols and "origin" not in cols:  # older layout without origin column
            c.execute("DROP TABLE static_sources")
        ev_cols = [r["name"] for r in c.execute("PRAGMA table_info(events)")]
        if ev_cols and "alert" not in ev_cols:  # events are rebuilt every poll, safe to recreate
            c.execute("DROP TABLE events")
        c.executescript(SCHEMA)
        try:
            c.execute("ALTER TABLE detections ADD COLUMN event_id INTEGER")
        except sqlite3.OperationalError:
            pass  # column already exists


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
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))


def get_meta() -> dict:
    with connect() as c:
        return {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM meta")}


def cell_id(lat: float, lon: float) -> str:
    d = config.BASELINE_CELL_DEG
    return f"{int(lat // d)}:{int(lon // d)}"
