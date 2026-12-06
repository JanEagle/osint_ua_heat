"""War events and territorial control from VIINA (news-based, Ukraine only).

Source: Zhukov, Yuri and Natalie Ayers (2023). "VIINA 2.0: Violent Incident Information
from News Articles on the 2022 Russian Invasion of Ukraine." Georgetown University.
https://github.com/zhukovyuri/VIINA  — Open Database License (ODbL) v1.0.
"Contains information from VIINA, which is made available here under the ODbL."

* events: VIINA reads Ukrainian and Russian news every 6 hours, finds place names and
  classifies each report (shelling, drone strike, damage, fighting ...). Locations are
  the populated place named in the report (town centre), not the exact impact point.
  We keep military reports located at least to a town, last EVENT_DAYS days, grouped
  into one row per place per day.
* occupied territory: VIINA's daily control status of 33,000 populated places, a
  majority vote of DeepStateMap, ISW, UAControlMap, Wikipedia and VIINA reports. The
  Voronoi cells of places held by Russia are merged into one shape.

The data files are stored with Git LFS on the author's GitHub account, so downloads use
their bandwidth: events are fetched daily (~8 MB), control every CONTROL_EVERY_DAYS (35 MB).
"""
import csv
import io
import json
import logging
import math
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

import requests

from . import db

log = logging.getLogger(__name__)

MEDIA = "https://media.githubusercontent.com/media/zhukovyuri/VIINA/main/Data/{name}.zip"
CELLS = "https://raw.githubusercontent.com/zhukovyuri/VIINA/main/Data/gn_UA_tess.geojson"
UA = {"User-Agent": "thermal-anomaly-study-app/0.4"}
EVENT_DAYS = 90
CONTROL_EVERY_DAYS = 3
ATTRIBUTION = ("VIINA 2.0 (Zhukov & Ayers 2023, Georgetown University), "
               "https://github.com/zhukovyuri/VIINA, ODbL 1.0")

# VIINA labels -> map categories (first match wins for the marker colour)
KINDS = [
    ("strike", ("airstrike", "uav", "artillery")),          # missiles, drones, shelling
    ("damage", ("property", "civcas", "hospital")),         # destruction, casualties
    ("ground", ("firefight", "armor", "raid", "occupy", "control", "retreat", "ied")),
    ("airdef", ("aad",)),                                    # air defence activity
]
LABELS = {
    "airstrike": "air/missile strike", "uav": "drone", "artillery": "shelling/rockets",
    "property": "damage to property/infrastructure", "civcas": "civilian casualties",
    "hospital": "attack on hospital", "firefight": "firefight", "armor": "armour",
    "raid": "raid/sabotage", "occupy": "occupation", "control": "territorial control",
    "retreat": "retreat", "ied": "explosive device", "aad": "air defence",
    "milcas": "military casualties", "arrest": "arrest/POW", "airalert": "air alert",
    "cyber": "cyber",
}
# reports of these kinds count as "attack reported here" for the fire cross-check
ATTACK_KINDS = {"strike", "damage"}
MATCH_KM = 10       # VIINA locations are town centres: allow some distance
LAT0 = 48.5         # for a simple equirectangular km scale


def _get_zip(name: str) -> zipfile.ZipFile | None:
    r = requests.get(MEDIA.format(name=name), headers=UA, timeout=300)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    if not r.content.startswith(b"PK"):
        raise RuntimeError(f"{name}: not a zip file ({r.content[:80]!r})")
    return zipfile.ZipFile(io.BytesIO(r.content))


def _rows(z: zipfile.ZipFile):
    return csv.DictReader(io.TextIOWrapper(z.open(z.namelist()[0]), encoding="utf-8"))


def _years(since: date) -> list[int]:
    return list(range(since.year, datetime.now(timezone.utc).year + 1))


def update_events() -> dict:
    """Download VIINA event reports of the last EVENT_DAYS into war_events."""
    since = datetime.now(timezone.utc).date() - timedelta(days=EVENT_DAYS)
    lo = since.strftime("%Y%m%d")
    groups = {}
    for year in _years(since):
        z1 = _get_zip(f"event_1pd_latest_{year}")
        if z1 is None:
            log.info("VIINA %s: no event file yet", year)
            continue
        keep = []
        for r in _rows(z1):
            if r["date"] < lo or r["t_mil_b"] != "1" or r["GEO_PRECISION"] in ("ADM1", ""):
                continue
            if not r["latitude"] or not r["longitude"]:
                continue
            keep.append(r)
        wanted = {i for r in keep for i in r["event_ids"].replace(";", " ").replace(",", " ").split()}
        reports = {}
        zi = _get_zip(f"event_info_latest_{year}")
        if zi is not None:
            for e in _rows(zi):
                if e["event_id"] in wanted:
                    reports[e["event_id"]] = {"source": e["source"], "text": (e["text"] or "")[:300],
                                              "url": e["url"], "time": e["time"]}
        for r in keep:
            d = f"{r['date'][:4]}-{r['date'][4:6]}-{r['date'][6:]}"
            key = f"{d}|{r['geonameid'] or r['asciiname']}"
            g = groups.setdefault(key, {
                "id": key, "date": d, "latitude": round(float(r["latitude"]), 5),
                "longitude": round(float(r["longitude"]), 5), "place": r["asciiname"],
                "raion": r["ADM2_NAME"], "oblast": r["ADM1_NAME"], "precision": r["GEO_PRECISION"],
                "tags": set(), "rus": False, "ukr": False, "n_reports": 0, "reports": {}})
            g["tags"] |= {k[2:-2] for k in r if k.startswith("t_") and k.endswith("_b") and r[k] == "1"} - {"mil", "loc", "san"}
            g["rus"] |= r["a_rus_init_b"] == "1"
            g["ukr"] |= r["a_ukr_init_b"] == "1"
            g["n_reports"] += int(r["n_reports"] or 1)
            for i in r["event_ids"].replace(";", " ").replace(",", " ").split():
                if i in reports:
                    g["reports"][reports[i]["url"]] = reports[i]

    rows = []
    for g in groups.values():
        kinds = [k for k, tags in KINDS if g["tags"] & set(tags)] or ["other"]
        reps = sorted(g["reports"].values(), key=lambda x: x["time"] or "")[:3]
        actor = "both" if g["rus"] and g["ukr"] else "rus" if g["rus"] else "ukr" if g["ukr"] else ""
        rows.append((g["id"], g["date"], g["latitude"], g["longitude"], g["place"], g["raion"], g["oblast"],
                     g["precision"], ",".join(kinds), ",".join(sorted(g["tags"])), actor, g["n_reports"],
                     json.dumps([{k: x[k] for k in ("source", "text", "url")} for x in reps], ensure_ascii=False)))
    with db.connect() as c:
        c.execute("DELETE FROM war_events")
        c.executemany("INSERT INTO war_events (id, date, latitude, longitude, place, raion, oblast, precision, "
                      "kinds, tags, actor, n_reports, reports) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    latest = max((r[1] for r in rows), default="")
    db.set_meta("war_events_latest", latest)
    db.set_meta("war_events_rows", str(len(rows)))
    log.info("VIINA events: %d place-days, latest %s", len(rows), latest)
    return {"ok": True, "place_days": len(rows), "latest": latest}


def update_control(force: bool = False) -> dict:
    """Occupied / contested territory from VIINA control status (every CONTROL_EVERY_DAYS)."""
    from shapely.geometry import mapping, shape
    from shapely.ops import unary_union

    meta = db.get_meta()
    last = meta.get("frontline_fetched", "")
    now = datetime.now(timezone.utc)
    if not force and last and now - datetime.fromisoformat(last) < timedelta(days=CONTROL_EVERY_DAYS, hours=-2):
        return {"ok": True, "skipped": f"updated {last[:10]}"}
    z = _get_zip(f"control_latest_{now.year}") or _get_zip(f"control_latest_{now.year - 1}")
    if z is None:
        raise RuntimeError("no VIINA control file found")
    r = csv.reader(io.TextIOWrapper(z.open(z.namelist()[0]), encoding="utf-8"))
    hdr = next(r)
    gi, di, si = hdr.index("geonameid"), hdr.index("date"), hdr.index("status")
    latest = {}
    for row in r:
        if row[di] >= latest.get(row[gi], ("",))[0]:
            latest[row[gi]] = (row[di], row[si])
    as_of = max(v[0] for v in latest.values())
    status = {g: s for g, (d, s) in latest.items() if d == as_of}

    cells = requests.get(CELLS, headers=UA, timeout=300)
    cells.raise_for_status()
    shapes = defaultdict(list)
    for f in cells.json()["features"]:
        s = status.get(str(int(f["properties"]["geonameid"])))
        if s in ("RU", "CONTESTED"):
            shapes[s].append(shape(f["geometry"]).buffer(0))

    def rnd(o):
        if isinstance(o, (list, tuple)) and o and isinstance(o[0], (int, float)):
            return [round(o[0], 4), round(o[1], 4)]
        return [rnd(x) for x in o]

    d = f"{as_of[:4]}-{as_of[4:6]}-{as_of[6:]}"
    out = {}
    with db.connect() as c:
        for name, st in (("occupied", "RU"), ("contested", "CONTESTED")):
            geom = None
            if shapes[st]:
                g = mapping(unary_union(shapes[st]).simplify(0.002, preserve_topology=True))
                geom = {"type": g["type"], "coordinates": rnd(g["coordinates"])}
            data = json.dumps({"date": d, "places": len(shapes[st]), "geometry": geom})
            c.execute("INSERT INTO war_layers(name, data, updated) VALUES (?, ?, ?) ON CONFLICT(name) "
                      "DO UPDATE SET data = excluded.data, updated = excluded.updated", (name, data, now.isoformat()))
            out[name] = len(shapes[st])
    db.set_meta("frontline_fetched", now.isoformat())
    db.set_meta("frontline_date", d)
    log.info("VIINA control %s: %s", d, out)
    return {"ok": True, "date": d, **out}


def update() -> dict:
    ev = update_events()
    ctl = update_control()
    return {"ok": True, "events": ev, "control": ctl}


# ---------------------------------------------------------------- fire cross-check
def _km(lat1, lon1, lat2, lon2):
    kx = 111.32 * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot((lon2 - lon1) * kx, (lat2 - lat1) * 110.57)


def load_index(c, since_day: str) -> dict:
    """War events from since_day, plus the occupied-area shape, for events.build()."""
    by_day = defaultdict(list)
    for r in c.execute("SELECT date, latitude, longitude, place, kinds, tags, n_reports, reports FROM war_events "
                       "WHERE date >= ?", (since_day,)):
        by_day[r["date"]].append(dict(r))
    occ = None
    row = c.execute("SELECT data FROM war_layers WHERE name = 'occupied'").fetchone()
    if row:
        g = json.loads(row["data"]).get("geometry")
        if g:
            from shapely.affinity import scale
            from shapely.geometry import shape
            from shapely.prepared import prep
            geom = shape(g)
            # scale longitudes so distances in "degrees" are roughly equal in both axes
            occ = (prep(geom), scale(geom.boundary, xfact=math.cos(math.radians(LAT0)), origin=(0, 0)))
    return {"by_day": by_day, "occupied": occ}


def match(index: dict, lat: float, lon: float, start: datetime, end: datetime) -> dict | None:
    """News reports of attacks near a fire event (same day or the day before), and front info."""
    if not index["by_day"] and not index["occupied"]:
        return None
    days = [(start.date() - timedelta(days=1) + timedelta(days=k)).isoformat()
            for k in range((end.date() - start.date()).days + 2)]
    near = []
    for d in days:
        for w in index["by_day"].get(d, ()):
            if not set(w["kinds"].split(",")) & ATTACK_KINDS:
                continue
            km = _km(lat, lon, w["latitude"], w["longitude"])
            if km <= MATCH_KM:
                near.append((km, d, w))
    near.sort(key=lambda x: x[0])
    out = {"reports": [{"date": d, "place": w["place"], "km": round(km, 1),
                        "tags": w["tags"], "n_reports": w["n_reports"],
                        "first": (json.loads(w["reports"] or "[]") or [None])[0]} for km, d, w in near[:3]]}
    if index["occupied"]:
        from shapely.geometry import Point
        inside, boundary = index["occupied"]
        out["occupied"] = bool(inside.contains(Point(lon, lat)))
        p = Point(lon * math.cos(math.radians(LAT0)), lat)
        out["front_km"] = round(boundary.distance(p) * 111.2, 1)
    return out


def adjust(m: dict | None) -> tuple[int, list[str]]:
    if not m:
        return 0, []
    why, score = [], 0
    if m.get("reports"):
        r = m["reports"][0]
        tags = ", ".join(LABELS.get(t, t) for t in r["tags"].split(",") if t)
        why.append(f"news reports {tags or 'an attack'} in {r['place']} on {r['date']} "
                   f"({r['km']} km away, VIINA) (+1)")
        score += 1
    if m.get("occupied"):
        why.append("in Russian-occupied territory (VIINA)")
    elif m.get("front_km") is not None and m["front_km"] <= 30:
        why.append(f"{m['front_km']} km from the front line: shelling is frequent here")
    return score, why


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    db.init()
    print(update_events())
    print(update_control(force=True))
