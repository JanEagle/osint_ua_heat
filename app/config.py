"""Settings loaded from environment variables / .env file."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# Free key: https://firms.modaps.eosdis.nasa.gov/api/map_key/
FIRMS_MAP_KEY = os.getenv("FIRMS_MAP_KEY", "").strip()

# west,south,east,north  — default: Ukraine + western Russia up to Moscow and Sarov
# (smaller named regions are defined below)
BBOX = tuple(float(x) for x in os.getenv("BBOX", "22.1,44.3,45.0,57.0").split(","))

# Postgres connection (Neon / Vercel Postgres). Empty = local SQLite file.
DATABASE_URL = (os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or "").strip()

# On Vercel the web app is read-only: data is fetched by the worker (GitHub Actions).
READ_ONLY = bool(os.getenv("VERCEL")) or os.getenv("READ_ONLY", "").lower() in ("1", "true", "yes")

# Run the data jobs on a timer inside the local web app. Default: only with the local
# SQLite file; with a shared Postgres the GitHub Actions schedule does it (the
# "Fetch now" button still works, a lock keeps updates from overlapping).
SCHEDULER = os.getenv("SCHEDULER", "0" if DATABASE_URL else "1").lower() in ("1", "true", "yes")

FIRMS_SOURCES = [
    s.strip()
    for s in os.getenv(
        "FIRMS_SOURCES",
        # Suomi-NPP (VIIRS_SNPP_NRT) stopped delivering data in Nov 2026
        "VIIRS_NOAA20_NRT,VIIRS_NOAA21_NRT,MODIS_NRT",
    ).split(",")
    if s.strip()
]

POLL_MINUTES = int(os.getenv("POLL_MINUTES", "30"))
DB_PATH = Path(os.getenv("DB_PATH", str(ROOT / "data" / "osint.db")))

# Hide detections younger than this many hours from the API/map.
# Keep 0 for private study; use 24-48 if you ever publish the map.
PUBLISH_DELAY_HOURS = float(os.getenv("PUBLISH_DELAY_HOURS", "0"))

# OpenStreetMap context lookups for events (land use, nearby facilities)
# Comma-separated; tried in order when one is busy
OVERPASS_URLS = [u.strip() for u in os.getenv(
    "OVERPASS_URLS",
    "https://overpass-api.de/api/interpreter,https://overpass.private.coffee/api/interpreter",
).split(",") if u.strip()]
CONTEXT_MIN_SCORE = int(os.getenv("CONTEXT_MIN_SCORE", "2"))
CONTEXT_MAX_PER_POLL = int(os.getenv("CONTEXT_MAX_PER_POLL", "25"))

# Excess-fires chart: pre-war years used as "normal", and days of history to show
BASELINE_YEARS = [int(y) for y in os.getenv("BASELINE_YEARS", "2015,2016,2017,2018,2019,2020,2021").split(",")]
HISTORY_DAYS = int(os.getenv("HISTORY_DAYS", "90"))  # also the chart's longest range

# Named regions for the map's zoom list and the chart (west,south,east,north).
# "area" is always the full BBOX. Boxes, not borders: edges of neighbours are included.
REGIONS = {
    "area": BBOX,
    "ukraine": (22.1, 44.3, 40.3, 52.4),
    "border": (22.1, 47.8, 24.7, 49.1),    # Zakarpattia / Hungarian border
    "moscow": (35.1, 54.2, 40.2, 56.97),   # Moscow city + Moscow oblast
    "sarov": (42.8, 54.7, 43.8, 55.2),     # ~30 km around Sarov
}
REGION_LABELS = {
    "area": "Whole monitored area",
    "ukraine": "Ukraine (box)",
    "border": "HU–UA border (Zakarpattia)",
    "moscow": "Moscow + Moscow oblast",
    "sarov": "Sarov (~30 km)",
}

# Grid size (degrees) used for the historical baseline
BASELINE_CELL_DEG = float(os.getenv("BASELINE_CELL_DEG", "0.05"))
