"""What is on the ground at an event: OpenStreetMap land use and nearby facilities.

Uses the public Overpass API. Results are cached per ~100 m location, only
events at or above CONTEXT_MIN_SCORE are looked up, and at most
CONTEXT_MAX_PER_POLL lookups run per poll, one per second, to stay polite.
"""
import json
import logging
import time

import requests

from . import config, db

log = logging.getLogger(__name__)

QUERY = """[out:json][timeout:25];
is_in({lat},{lon})->.a;
(area.a["landuse"]; area.a["natural"];)->.inside;
.inside out tags;
(
  way(around:250,{lat},{lon})["landuse"];
  way(around:250,{lat},{lon})["natural"~"^(wood|scrub|grassland|heath|wetland)$"];
  nwr(around:1500,{lat},{lon})["power"~"^(plant|substation)$"];
  nwr(around:1500,{lat},{lon})["man_made"~"^(petroleum_well|offshore_platform|flare|storage_tank|works)$"];
  nwr(around:1500,{lat},{lon})["industrial"~"^(oil|gas|refinery|fuel|depot)$"];
);
out tags 80;"""

FARMLAND = {"farmland", "meadow", "orchard", "vineyard", "allotments", "greenhouse_horticulture"}
VEGETATION_LANDUSE = {"forest", "grass"}
VEGETATION_NATURAL = {"wood", "scrub", "grassland", "heath", "wetland"}


def key(lat: float, lon: float) -> str:
    return f"{lat:.3f},{lon:.3f}"


def classify(elements: list[dict]) -> dict:
    flags, labels = set(), set()
    for el in elements:
        t = el.get("tags", {})
        name = t.get("name:en") or t.get("name")
        lu, nat, mm, pw, ind = (t.get(k) for k in ("landuse", "natural", "man_made", "power", "industrial"))
        if lu in FARMLAND:
            flags.add("farmland"); labels.add(f"landuse: {lu}")
        elif lu in VEGETATION_LANDUSE or nat in VEGETATION_NATURAL:
            flags.add("vegetation"); labels.add(f"vegetation: {lu or nat}")
        elif lu == "residential":
            flags.add("residential"); labels.add("residential area")
        elif lu == "industrial":
            flags.add("industrial"); labels.add("industrial area" + (f" ({name})" if name else ""))
        if pw in ("plant", "substation"):
            flags.add("power"); labels.add(f"power {pw}" + (f" ({name})" if name else ""))
        if mm in ("petroleum_well", "offshore_platform", "flare") or ind in ("oil", "gas", "refinery"):
            flags.add("oil_gas"); labels.add((mm or ind).replace("_", " ") + (f" ({name})" if name else ""))
        if mm == "storage_tank" or ind in ("fuel", "depot"):
            flags.add("storage"); labels.add("storage tanks / depot")
        if mm == "works":
            flags.add("industrial"); labels.add("factory" + (f" ({name})" if name else ""))
    return {"flags": sorted(flags), "labels": sorted(labels)[:12], "elements": len(elements)}


def adjust(ctx: dict, persistent: bool) -> tuple[int, list[str]]:
    flags = set(ctx.get("flags", []))
    infra = flags & {"industrial", "power", "oil_gas", "storage"}
    if "oil_gas" in flags and persistent:
        return -1, ["oil/gas facility with recurring heat: routine gas flaring likely (-1, OSM)"]
    if infra:
        return 1, [f"near {', '.join(sorted(infra)).replace('_', '/')} facility (+1, OSM)"]
    if "farmland" in flags:
        return -2, ["on farmland: agricultural burning common (-2, OSM)"]
    if "vegetation" in flags:
        return -1, ["in forest / grassland: wildfire possible (-1, OSM)"]
    if not ctx.get("elements"):
        return 0, ["no mapped land use here (offshore or unmapped area)"]
    return 0, []


def fetch(lat: float, lon: float) -> dict:
    last = None
    for url in config.OVERPASS_URLS:
        try:
            r = requests.post(
                url,
                data={"data": QUERY.format(lat=lat, lon=lon)},
                headers={"User-Agent": "thermal-anomaly-study-app/0.2"},
                timeout=40,
            )
            r.raise_for_status()
            data = r.json()
            if "remark" in data and "error" in data["remark"].lower():
                raise RuntimeError(data["remark"][:200])
            return classify(data.get("elements", []))
        except Exception as e:
            last = e
            log.info("Overpass %s failed: %s", url, e)
    raise RuntimeError(f"all Overpass servers failed: {last}")


def enrich(events: list[dict]) -> int:
    todo = sorted((e for e in events if e["score"] >= config.CONTEXT_MIN_SCORE),
                  key=lambda e: -e["score"])[: config.CONTEXT_MAX_PER_POLL]
    done = 0
    for ev in todo:
        k = key(ev["latitude"], ev["longitude"])
        try:
            ctx = fetch(ev["latitude"], ev["longitude"])
        except Exception as e:
            log.warning("Overpass lookup failed for %s: %s", k, e)
            break  # likely rate-limited; try the rest next poll
        with db.connect() as c:
            c.execute("INSERT INTO context_cache(key, data) VALUES (?, ?) "
                      "ON CONFLICT(key) DO UPDATE SET data = excluded.data", (k, json.dumps(ctx)))
        done += 1
        time.sleep(1)
    return done
