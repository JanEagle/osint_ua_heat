# Thermal Anomaly Monitor: Ukraine and western Russia

A study tool that collects NASA FIRMS satellite heat spots (VIIRS 375 m and MODIS 1 km) for
a bounding box (default: Ukraine plus western Russia up to Moscow and Sarov,
`22.1,44.3,45.0,57.0`). Named regions (Ukraine, HU–UA border, Moscow, Sarov) are in
`REGIONS` in `app/config.py`: they fill the map's *Zoom to* list and the chart's region list.
Air-raid alert scoring only exists inside Ukraine; events elsewhere are scored without it. It ranks each spot by how unusual it is and shows them on a map, with
links to satellite imagery for checking.

> A high score marks a **thermal anomaly** that deserves a closer look. It is **not** evidence
> of a missile strike. Satellites pass over only a few times a day, so short explosions are
> usually missed; what gets detected is fires that keep burning afterwards. Always check
> imagery and independent reports before drawing a conclusion.

## Setup (Windows / PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env      # then put your FIRMS MAP_KEY in .env
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000. On first start the app loads the last 5 days, then fetches
new data every `POLL_MINUTES`.

The data jobs can also be run by hand: `python -m app.worker poll|history|alerts|all`.

## Online deployment (Vercel + Neon + GitHub Actions)

Vercel only runs short request handlers: no background jobs, no writable disk. So the
online version is split in three:

| Part | Does | Where |
|---|---|---|
| Web app (read-only) | map + API | Vercel (`api/index.py`, `vercel.json`) |
| Database | all data | Neon Postgres (free tier) |
| Worker | fetches FIRMS, alerts, history | GitHub Actions (`.github/workflows/update.yml`) |

1. **Database.** In the Vercel project: *Storage → Create Database → Neon*, connect it to
   the project. Vercel then sets `DATABASE_URL` for the app by itself. Copy that
   connection string (Neon dashboard → *Connect*), you need it in step 3.
2. **Vercel env vars** (*Settings → Environment Variables*): `PUBLISH_DELAY_HOURS=24`
   (recommended for a public page), plus any of `BBOX`, `BASELINE_YEARS`, `HISTORY_DAYS`
   if you changed them. The FIRMS key is not needed on Vercel. Redeploy.
3. **GitHub secrets** (repo *Settings → Secrets and variables → Actions*):
   `FIRMS_MAP_KEY` and `DATABASE_URL` (the Neon string). Settings like `BBOX` must match
   on both sides.
4. **First fill.** *Actions → Update data → Run workflow* with job `all`. The first run
   downloads the pre-war baseline and takes 10–30 min; after that the schedule runs a
   poll every 30 min, alerts every 6 h and history daily.

Notes:
- GitHub may start scheduled runs a few minutes late, and pauses them after 60 days
  without commits to the repo (re-enable under *Actions*).
- The worker can also run from your PC against Neon: put `DATABASE_URL` in `.env` and
  run `python -m app.worker all`.
- Without `DATABASE_URL` everything uses the local SQLite file as before.
- Size: a 30-min poll rebuilds only events of the last 3 days and refreshes only today's
  chart counts; the daily history run rebuilds everything and prunes data the app no
  longer needs (raw detections > 130 days, baseline days the chart window has passed,
  alerts > 120 days). This keeps Neon well inside its free tier.

### Backups

```powershell
python -m app.backup export                       # whole database -> backups\<db>-<time>.db
python -m app.backup restore backups\neon-....db  # replaces ALL data in the current database
```

A backup is a normal SQLite file with the app's schema (`backups/` is not committed).
With `DATABASE_URL` in `.env` it backs up / restores Neon, otherwise the local file.
The code of each working version is kept as a git tag (e.g. `v1-ukraine`):
`git checkout v1-ukraine` to look at it, or redeploy that tag on Vercel.

## Scoring (`app/scoring.py`)

| Signal | Points |
|---|---|
| Night detection (crop burning is mostly by day) | +2 |
| FRP ≥ 20 / 50 / 100 MW | +1 / +2 / +3 |
| Detected again within ~1 km and 48 h | +1 (1–2 passes), +2 (3+) |
| Historically no fires in this cell for this month | +2 (rare: +1, common: −1) |
| Low sensor confidence | −1 |

The historical rules only apply after you load a baseline.

## Events (`app/events.py`)

The map shows **events**, not single pixels. Detections within 1.5 km and 24 h of each other
(chained) form one event, with a start/end time, number of satellite passes, sensors, peak and
total fire power. An event's score starts from its strongest detection, then:

| Signal | Points |
|---|---|
| Heat within ~1 km on ≥ 5 different days in the last 30 (likely gas flare / plant) | −2 |
| NASA archive marks the spot as a static heat source (archive `type` 2 or 3) | −3 |
| OSM: near power plant / substation, industrial site, oil/gas facility, fuel depot | +1 |
| OSM: oil/gas facility *and* recurring heat (routine flaring) | −1 |
| OSM: on farmland | −2 |
| OSM: in forest / grassland | −1 |

The persistence rule needs a few days of collected data before it starts to fire.

## OpenStreetMap context (`app/context.py`)

For events scoring ≥ `CONTEXT_MIN_SCORE` the app asks the public Overpass API what land use
and facilities are at the spot (up to `CONTEXT_MAX_PER_POLL` lookups per poll, one per second,
cached). Public Overpass servers are often overloaded; failed lookups simply retry on the next
poll. You can set your own servers with `OVERPASS_URLS` in `.env`.

## Historical baseline (strongly recommended)

1. Go to https://firms.modaps.eosdis.nasa.gov/download/ and request VIIRS S-NPP CSV
   for the same area, **2015–2021** (data from before the 2022 invasion, so the baseline
   reflects peacetime).
2. Then run:
   ```powershell
   python -m app.baseline path\to\fire_archive_SV-C2_*.csv
   ```

## Daily fires vs pre-war normal (`app/history.py`)

The side panel chart compares how many fires the satellites see now with how many they saw
on the same calendar days before the war. This is the "excess fires" method, a simplified
version of The Economist's war-fire tracker.

- **Now:** daily VIIRS **NOAA-20** detections (live data back to 1 Sep 2026, older data
  from NASA's archive).
- **Normal:** daily VIIRS **S-NPP** detections on the same calendar days in
  `BASELINE_YEARS` (default 2015–2021). The line is the average of those years, and the
  grey band is the lowest-to-highest range.
- Both are 7-day averages. Excess = now − normal.
- Each side counts one satellite, both carrying the same VIIRS instrument, so the numbers
  are comparable. NOAA-21 and MODIS are left out of the count for that reason.
- **Static heat sources are removed** from both sides. NASA's archive gives each
  detection a `type`: 2 = static land source (steel works, gas flares) and 3 = offshore.
  Those spots are saved as static sources, which also lowers the scores of map events
  there.

Everything downloads automatically through the FIRMS API: about 20 seconds after the
server starts, then daily at 03:15 UTC. Data already downloaded is not fetched again, and
the app pauses when it nears the key's limit of 5,000 transactions per 10 minutes. To run
it by hand:

```powershell
python -m app.history
```

Switch the chart between the named regions (Ukraine, HU–UA border, Moscow, Sarov, whole area), and between
30, 60 or 90 days (`HISTORY_DAYS` sets how far the download reaches). *Show as table*
lists the daily numbers.

How to read it:
- The normal is an average over several years. A single day above it means little;
  weeks above the band are the signal.
- In a quiet region (Zakarpattia in winter) counts are tiny, so percentages swing wildly.
  Look at absolute numbers.
- Cloudy weeks lower the "now" line without fewer fires happening. Use the cloud check.
- Agriculture changed after 2022 (abandoned fields near the front, fewer harvests), so part
  of any difference may not be strikes.

## Air-raid alerts (`app/alerts.py`)

Each event in Ukraine is matched against **official air-raid alerts** for its raion:

| Data | Source |
|---|---|
| Alerts since March 2022, updated daily | [Ukrainian air raid sirens dataset](https://github.com/Vadimkin/ukrainian-air-raid-sirens-dataset) (official data) |
| Raion boundaries after the 2020 reform (simplified to ~200 m) | OCHA COD-AB Ukraine ADM2, HDX, CC BY-IGO → `app/data/ukraine_raions.geojson` |

The app downloads the alert file at startup and every 6 hours. It skips the download when
the file hasn't changed (ETag). Since 2023 almost all alerts are issued per raion, so:

| Situation | Points |
|---|---|
| Alert in the event's own raion (or the whole oblast) active at one of its satellite passes, or ended < 60 min before | +2 |
| Alert only in some hromadas of that raion | +1 |
| Alerts only in other raions of the oblast | 0 (shown as a note) |
| Outside Ukraine, or occupied area with no official alerts (Crimea, Luhansk) | 0 (shown as "no data") |

**Alerts longer than 12 hours are ignored.** The dataset has "stuck" alerts that were never
closed. One example: 11 days in Kalush raion while neighbouring raions ended after 49
minutes, and 267 hours in Uzhhorod raion. On the front line, near-permanent alerts don't
say anything about one fire either.

The time match is per satellite pass, not per event span, so long events aren't matched
to unrelated alerts. Raions renamed in 2024 (Samarivskyi/Novomoskovskyi, etc.) are mapped
to both names.

## War events and occupied territory (`app/war.py`, VIINA)

Two optional map layers (panel *War events*), both from
[VIINA 2.0](https://github.com/zhukovyuri/VIINA) (Georgetown University), updated daily
by the worker (`python -m app.worker war`, GitHub Actions 05:30 UTC):

- **News-reported war events**: VIINA reads Ukrainian and Russian news every 6 hours,
  geocodes the place named in each report and classifies it with a language model
  (shelling, drone strike, damage, casualties, fighting, air defence ...). The map shows
  military reports of the last 90 days located at least to a town, one square per place
  per day, with the headlines and links. A square is the **town centre**, not the impact
  point, and labels are machine-made: read the reports.
- **Occupied territory**: VIINA's daily control status of 33,000 populated places, a
  majority vote of DeepStateMap, ISW, UAControlMap, Wikipedia and VIINA reports, merged
  into one shape. Refreshed every 3 days (the 35 MB file is served from the author's
  Git LFS quota, so we keep downloads modest).
- **Fire cross-check**: a fire event in Ukraine gets **+1** when news reports a strike
  or damage within 10 km on the same or previous day, and its popup says whether it lies
  in occupied territory or within 30 km of the front line.

VIINA covers Ukraine only (not Russia). Licence: **ODbL 1.0**. "Contains information from
VIINA, which is made available here under the Open Database License (ODbL)." The data
served by `/api/war_events` and `/api/frontline` is a derived database and is likewise
available under the ODbL. Cite: Zhukov, Yuri and Natalie Ayers (2023), "VIINA 2.0:
Violent Incident Information from News Articles on the 2022 Russian Invasion of Ukraine."

ACLED was not used: its terms do not allow showing its data on other platforms.

## Night lights before/after (blackout check)

**Night lights before/after** in an event popup compares the NOAA-20 gap-filled,
moonlight-corrected night lights around the event (a ~3 km box):

- **Before** = median of 6 nights, 3–13 days earlier.
- **After** = mean of 3 nights, 2–4 days later (the event night is skipped, because the fire's
  own light would count).
- Drops of 25% or more are flagged, and drops of 50% or more are marked "possible blackout".
- The page reads the image pixels in your browser and converts grey levels to radiance
  (nW/cm²/sr) with NASA's colour table (`static/dnb_lut.js`).

Limits:
- The data arrives about 2 days late.
- Snow, clouds and wartime light-saving all change brightness.
- Dark rural areas (before < 1 nW) can't show a blackout.

As a test, central Kyiv reads ~15, Uzhhorod ~13 and rural Polissia 0 nW/cm²/sr. The night
lights layer is also in the imagery dropdown.

## NASA imagery and cloud check (in the map)

The **NASA satellite imagery** box loads daily images from NASA GIBS for any date:

| Layer | Use |
|---|---|
| True colour · NOAA-20 / NOAA-21 / MODIS Aqua | Smoke plumes and burn scars, around 11–12 UTC |
| Night: lights + infrared clouds · NOAA-20 | Night fires, city lights and clouds in one view |
| Night lights · NOAA-20 Day/Night Band | Blackouts after strikes on power infrastructure |
| Clouds, day / night pass · NOAA-20 | Where the satellite could not see the ground |

**Cloud check:** an event popup has *Check clouds that day*. With *Click the map to check clouds
at a point* ticked, you can also click anywhere on the map. The app reads the NOAA-20 cloud
layer pixels in a ~4 km box and reports the share that was cloudy on the day and night passes.
"Clear, or no data" can also mean the satellite's path missed the spot.

Use it to tell **"no fire"** apart from **"couldn't see"**. A missing detection under 100% cloud
is not evidence that nothing happened. Large fires can still show through thin cloud, so a
detection on a "cloudy" day is still valid.

## Checking a detection

Every popup links to:
- **Show this day's imagery**: loads that date's NASA image in the map (night view for night events)
- **NASA Worldview**: the day's true-colour image plus the thermal anomaly layers
- **Copernicus Browser**: Sentinel-2 images for ±10 days. Use the *SWIR* or
  *False colour (urban)* views to see active fires and burn scars, and compare dates before and after
- **OpenStreetMap**: what is at that location

Then compare against reported events, for example ACLED (free academic account) or
reliable news coverage.

## API

- `GET /api/excess?region=border&days=60`: daily now vs pre-war normal series
- `GET /api/events?hours=72&min_score=0`: grouped events, GeoJSON
- `GET /api/detections?hours=72&min_score=0`: single detections, GeoJSON
- `GET /api/status`: configuration and last poll
- `POST /api/poll?days=1`: fetch now (1–5 days)

## Ideas for extending it

- Compute automatic Sentinel-2 dNBR (burn-scar change) for flagged spots using `openeo` or `sentinelhub`
- Use Sentinel-1 radar coherence change to detect damage when it is cloudy
- Match detections against ACLED events automatically (within 24 h and 5 km)

## Ethics

Use only open data. Set `PUBLISH_DELAY_HOURS` to 24–48 before sharing the map. Do not
map military positions or air defences. Describe results as unconfirmed anomalies until
another source confirms them.
