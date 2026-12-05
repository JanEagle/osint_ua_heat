"""Build the historical fire baseline from a FIRMS archive CSV.

1. Go to https://firms.modaps.eosdis.nasa.gov/download/
2. Draw/enter the same bbox, pick VIIRS S-NPP (375 m), choose e.g. 2015-01-01 .. 2021-12-31
   (pre-2022 = peacetime baseline), format CSV. You get an email with the file.
3. Run:  python -m app.baseline path\\to\\fire_archive_*.csv [more.csv ...]

Counts are stored per grid cell (BASELINE_CELL_DEG) and calendar month.
Archive rows whose `type` column is 2 (static land source: industry, gas flares)
or 3 (offshore) are also stored as static sources on a ~1 km grid; events there
get a lower score. Those rows are left out of the fire baseline.
"""
import csv
import sys
from collections import Counter

from . import config, db


def build(paths: list[str]):
    w, s, e, n = config.BBOX
    counts: Counter = Counter()
    static: Counter = Counter()
    has_type = False
    for p in paths:
        with open(p, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                lat, lon = float(row["latitude"]), float(row["longitude"])
                if not (s <= lat <= n and w <= lon <= e):
                    continue
                t = (row.get("type") or "").strip()
                has_type = has_type or bool(t)
                if t in ("2", "3"):
                    static[db.fine_key(db.fine_cell(lat, lon))] += 1
                    continue
                month = int(row["acq_date"][5:7])
                counts[(db.cell_id(lat, lon), month)] += 1
    db.init()
    with db.connect() as c:
        c.execute("DELETE FROM baseline")
        c.executemany(
            "INSERT INTO baseline(cell, month, count) VALUES (?, ?, ?)",
            [(cell, m, k) for (cell, m), k in counts.items()],
        )
        c.execute("DELETE FROM static_sources WHERE origin = 'archive_csv'")
        c.executemany("INSERT INTO static_sources(cell, origin, count) VALUES (?, 'archive_csv', ?)",
                      static.items())
    print(f"Baseline: {sum(counts.values())} archive detections in {len(counts)} cell-months")
    if has_type:
        print(f"Static sources: {len(static)} ~1 km cells ({sum(static.values())} detections)")
    else:
        print("Archive has no 'type' column, so no static sources were marked")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    build(sys.argv[1:])
    from . import events
    from .scoring import rescore
    print(f"Rescored {rescore()} recent detections")
    events.build()
    print("Events rebuilt")
