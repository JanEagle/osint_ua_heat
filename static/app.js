const map = L.map("map").setView([48.45, 23.2], 8);

const osm = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 18, attribution: "&copy; OpenStreetMap contributors",
}).addTo(map);
const sat = L.tileLayer(
  "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
  { maxZoom: 18, attribution: "Imagery &copy; Esri" });

// ---- NASA GIBS daily imagery (https://nasa-gibs.github.io/gibs-api-docs/) ----
const GIBS = {
  tc20:    { id: "VIIRS_NOAA20_CorrectedReflectance_TrueColor", z: 9, ext: "jpg" },
  tc21:    { id: "VIIRS_NOAA21_CorrectedReflectance_TrueColor", z: 9, ext: "jpg" },
  aqua:    { id: "MODIS_Aqua_CorrectedReflectance_TrueColor", z: 9, ext: "jpg" },
  nightir: { id: "VIIRS_NOAA20_DayNightBand_AtSensor_M15", z: 8, ext: "jpg" },
  dnb:     { id: "VIIRS_NOAA20_DayNightBand", z: 7, ext: "png" },
  ntl:     { id: "VIIRS_NOAA20_GapFilled_BRDF_Corrected_DayNightBand_Radiance", z: 8, ext: "png" },
  // fires and burn scars: shortwave-infrared false colour
  fc20:    { id: "VIIRS_NOAA20_CorrectedReflectance_BandsM11-I2-I1", z: 9, ext: "jpg",
             note: "Active fires bright orange/red, fresh burn scars dark brown, vegetation green, " +
                   "smoke mostly transparent, snow and ice clouds cyan, water clouds white. ~375–750 m, early afternoon." },
  fc21:    { id: "VIIRS_NOAA21_CorrectedReflectance_BandsM11-I2-I1", z: 9, ext: "jpg",
             note: "Same as NOAA-20, ~50 min apart: compare both to see changes." },
  fcaqua:  { id: "MODIS_Aqua_CorrectedReflectance_Bands721", z: 9, ext: "jpg",
             note: "Bands 7-2-1: fires orange/red, burn scars dark red-brown. 500 m, early afternoon." },
  fcterra: { id: "MODIS_Terra_CorrectedReflectance_Bands721", z: 9, ext: "jpg",
             note: "Bands 7-2-1, morning pass (~10:30 local). Often a few days behind." },
  lstd:    { id: "VIIRS_NOAA20_Land_Surface_Temp_Day", z: 7, ext: "png", legend: "https://gibs.earthdata.nasa.gov/legends/MODIS_Land_Surface_Temp_H.png",
             note: "Ground temperature, ~1 km, clear sky only (blank under cloud). Big fires and " +
                   "industrial sites show as warm spots; small fires are averaged away." },
  lstn:    { id: "VIIRS_NOAA20_Land_Surface_Temp_Night", z: 7, ext: "png", legend: "https://gibs.earthdata.nasa.gov/legends/MODIS_Land_Surface_Temp_H.png",
             note: "Night ground temperature, ~1 km, clear sky only. Night makes heat sources stand out." },
  // smoke, gases, moisture: coarse (km to tens of km per pixel)
  ai20:    { id: "OMPS_NOAA20_NadirMapper_AerosolIndex_380", z: 6, ext: "png", legend: "https://gibs.earthdata.nasa.gov/legends/OMPS_Aerosol_Index_H.png",
             note: "Smoke and dust (UV-absorbing aerosols), ~17 km. Only large fires make a visible plume. " +
                   "Works through thin cloud." },
  ai21:    { id: "OMPS_NOAA21_NadirMapper_AerosolIndex_380", z: 6, ext: "png", legend: "https://gibs.earthdata.nasa.gov/legends/OMPS_Aerosol_Index_H.png",
             note: "Smoke and dust, NOAA-21 (~50 min after NOAA-20), ~17 km." },
  aod:     { id: "VIIRS_NOAA20_AOD_Deep_Blue_Land_Ocean", z: 6, ext: "png", legend: "https://gibs.earthdata.nasa.gov/legends/MODIS_VIIRS_AOD_H.png",
             note: "Amount of haze/smoke in the air, ~6 km, clear sky only. High values downwind of fires." },
  so2:     { id: "OMPS_NOAA20_SO2_Planetary_Boundary_Layer", z: 6, ext: "png", legend: "https://gibs.earthdata.nasa.gov/legends/OMPS_SO2_Planetary_Boundary_Layer_H.png",
             note: "Sulphur dioxide near the ground, ~50 km, noisy. Only very large refinery or industrial " +
                   "fires (or power plants) stand out; single pixels mean little. Usually empty = nothing detectable." },
  soil:    { id: "SMAP_L4_Analyzed_Surface_Soil_Moisture", z: 6, ext: "png", legend: "https://gibs.earthdata.nasa.gov/legends/SMAP_Analyzed_Soil_Moisture_H.png",
             note: "Surface soil moisture, ~9 km, model-assisted, ~3 days delay. Context only: dry ground " +
                   "makes field and grass fires more likely." },
  day:     { id: "VIIRS_NOAA20_Cloud_Top_Height_Day", z: 7, ext: "png" },
  night:   { id: "VIIRS_NOAA20_Cloud_Top_Height_Night", z: 7, ext: "png" },
};
const gibsUrl = (L_, date, z, x, y) =>
  `https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/${L_.id}/default/${date}/` +
  `GoogleMapsCompatible_Level${L_.z}/${z}/${y}/${x}.${L_.ext}`;

function gibsLayer(key, date, opacity) {
  const g = GIBS[key];
  return L.tileLayer(gibsUrl(g, date, "{z}", "{x}", "{y}"), {
    maxNativeZoom: g.z, maxZoom: 18, opacity, crossOrigin: true,
    attribution: "Imagery: NASA GIBS / EOSDIS",
  });
}

let imgLayer = null, cloudLayer = null;
function refreshImagery() {
  const date = $("imgDate").value, op = +$("imgOpacity").value;
  if (imgLayer) map.removeLayer(imgLayer);
  if (cloudLayer) map.removeLayer(cloudLayer);
  imgLayer = cloudLayer = null;
  if (!date) return;
  if ($("imgLayer").value) imgLayer = gibsLayer($("imgLayer").value, date, op).addTo(map);
  const g = GIBS[$("imgLayer").value];
  $("imgNote").textContent = g?.note ?? "";
  $("imgLegend").hidden = !g?.legend;
  if (g?.legend) $("imgLegend").src = g.legend;
  if ($("cloudLayer").value) cloudLayer = gibsLayer($("cloudLayer").value, date, Math.min(1, op + 0.1)).addTo(map);
}

// Is there cloud at a point? Reads the cloud-top-height tile pixels around it
// (transparent = no cloud found, or no satellite data there).
async function cloudAt(lat, lon, date, key) {
  const g = GIBS[key], z = g.z, n = 2 ** z;
  const xf = (lon + 180) / 360 * n;
  const r = lat * Math.PI / 180;
  const yf = (1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2 * n;
  const tx = Math.floor(xf), ty = Math.floor(yf);
  const px = Math.floor((xf - tx) * 256), py = Math.floor((yf - ty) * 256);
  const img = new Image();
  img.crossOrigin = "anonymous";
  img.src = gibsUrl(g, date, z, tx, ty);
  await img.decode();
  const cv = document.createElement("canvas");
  cv.width = cv.height = 256;
  const ctx = cv.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(img, 0, 0);
  const x0 = Math.max(0, px - 2), y0 = Math.max(0, py - 2);
  const d = ctx.getImageData(x0, y0, Math.min(5, 256 - x0), Math.min(5, 256 - y0)).data;
  let cloudy = 0, total = 0;
  for (let i = 3; i < d.length; i += 4) { total++; if (d[i] > 0) cloudy++; }
  return cloudy / total;   // share of ~0.8 km pixels in a ~4 km box that are cloudy
}

async function cloudReport(lat, lon, date) {
  const fmtShare = (s) => s >= 0.5
    ? `<span class="cloud-yes">cloudy (${Math.round(s * 100)}%)</span>`
    : s > 0 ? `<span class="cloud-yes">partly cloudy (${Math.round(s * 100)}%)</span>`
    : `<span class="cloud-no">clear, or no data</span>`;
  const [day, night] = await Promise.allSettled([cloudAt(lat, lon, date, "day"), cloudAt(lat, lon, date, "night")]);
  const show = (r) => r.status === "fulfilled" ? fmtShare(r.value) : "unavailable";
  return `<table><tr><td>Day pass (~11–12 UTC)</td><td>${show(day)}</td></tr>
    <tr><td>Night pass (~23–01 UTC)</td><td>${show(night)}</td></tr></table>`;
}

// ---- Night lights before/after (blackout check) ----
// Gap-filled, moonlight-corrected NOAA-20 night lights. Grey pixels -> radiance via DNB_LUT
// (dnb_lut.js); transparent = no data. Mean radiance in a ~3 km box around the point.
const tileCache = new Map();
async function tilePixels(g, date, z, tx, ty) {
  const url = gibsUrl(g, date, z, tx, ty);
  if (!tileCache.has(url)) {
    tileCache.set(url, (async () => {
      const img = new Image();
      img.crossOrigin = "anonymous";
      img.src = url;
      await img.decode();
      const cv = document.createElement("canvas");
      cv.width = cv.height = 256;
      const ctx = cv.getContext("2d", { willReadFrequently: true });
      ctx.drawImage(img, 0, 0);
      return ctx.getImageData(0, 0, 256, 256).data;
    })());
  }
  return tileCache.get(url);
}

function radiance(grey) {
  let lo = 0;
  for (const [gv, r] of DNB_LUT) { if (gv <= grey) lo = r; else break; }
  return lo;
}

async function lightAt(lat, lon, date) {
  const g = GIBS.ntl, z = g.z, n = 2 ** z;
  const xf = (lon + 180) / 360 * n;
  const r = lat * Math.PI / 180;
  const yf = (1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2 * n;
  const tx = Math.floor(xf), ty = Math.floor(yf);
  const px = Math.floor((xf - tx) * 256), py = Math.floor((yf - ty) * 256);
  const d = await tilePixels(g, date, z, tx, ty);
  let sum = 0, cnt = 0;
  for (let y = Math.max(0, py - 3); y <= Math.min(255, py + 3); y++) {
    for (let x = Math.max(0, px - 3); x <= Math.min(255, px + 3); x++) {
      const i = (y * 256 + x) * 4;
      if (d[i + 3] === 0) continue;          // no data
      sum += radiance(d[i]); cnt++;
    }
  }
  return cnt >= 10 ? sum / cnt : null;     // need most of the 7x7 box
}

async function lightReport(lat, lon, date) {
  const before = [-13, -11, -9, -7, -5, -3].map((k) => addDays(date, k));
  const after = [2, 3, 4].map((k) => addDays(date, k));   // skip the event night itself
  const get = (ds) => Promise.all(ds.map((d) => lightAt(lat, lon, d).catch(() => null)));
  const [b, a] = await Promise.all([get(before), get(after)]);
  const bv = b.filter((x) => x != null).sort((x, y) => x - y);
  const av = a.filter((x) => x != null);
  const median = bv.length ? bv[Math.floor(bv.length / 2)] : null;
  const mean = av.length ? av.reduce((s, x) => s + x, 0) / av.length : null;
  const f = (x) => (x == null ? "no data" : `${x.toFixed(1)} nW/cm²/sr`);
  let verdict = "";
  if (median == null || mean == null) verdict = "Not enough clear nights to compare (or too recent: data lags ~2 days).";
  else if (median < 1) verdict = "Dark area before the event (no settlement lights to compare).";
  else {
    const pct = Math.round((mean / median - 1) * 100);
    verdict = pct <= -50 ? `<span class="cloud-yes">${pct}%: strong drop, possible blackout</span>`
      : pct <= -25 ? `<span class="cloud-yes">${pct}%: noticeable drop</span>`
      : `<span class="cloud-no">${pct > 0 ? "+" : ""}${pct}%: no clear change</span>`;
  }
  return `<table><tr><td>Before (median of ${bv.length} nights)</td><td>${f(median)}</td></tr>
    <tr><td>After (mean of ${av.length} nights)</td><td>${f(mean)}</td></tr></table>
    <div>${verdict}</div>`;
}

window.checkLightsHere = async (btn, lat, lon, date) => {
  btn.disabled = true;
  btn.textContent = "Comparing nights…";
  btn.outerHTML = `<div class="cloudres">${await lightReport(lat, lon, date)}</div>`;
};

window.showImagery = (date, night, lat, lon) => {
  $("imgDate").value = date;
  $("imgLayer").value = night ? "nightir" : "tc20";
  $("cloudLayer").value = "";
  refreshImagery();
  map.setView([lat, lon], Math.max(map.getZoom(), 9));
};

window.checkCloudsHere = async (btn, lat, lon, date) => {
  btn.disabled = true;
  btn.outerHTML = `<div class="cloudres">${await cloudReport(lat, lon, date)}</div>`;
};

const eventLayer = L.layerGroup().addTo(map);
const detLayer = L.layerGroup();
const markers = {};
const $ = (id) => document.getElementById(id);
if ($("showDets").checked) detLayer.addTo(map);   // on by default
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

function color(s) {
  if (s >= 6) return "#a21caf";
  if (s >= 4) return "#ef4444";
  if (s >= 2) return "#f59e0b";
  return "#9ca3af";
}

function addDays(dateStr, n) {
  const d = new Date(dateStr + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

function fmt(iso) {
  return iso.slice(0, 16).replace("T", " ");
}

function links(lat, lon, d) {
  const pad = 0.15;
  const worldview = `https://worldview.earthdata.nasa.gov/?v=${lon - pad},${lat - pad},${lon + pad},${lat + pad}` +
    `&t=${d}&l=VIIRS_NOAA21_Thermal_Anomalies_375m_All,VIIRS_NOAA20_Thermal_Anomalies_375m_All,` +
    `VIIRS_NOAA20_CorrectedReflectance_TrueColor,Reference_Labels_15m`;
  const copernicus = `https://browser.dataspace.copernicus.eu/?zoom=13&lat=${lat}&lng=${lon}` +
    `&fromTime=${addDays(d, -10)}T00:00:00.000Z&toTime=${addDays(d, 10)}T23:59:59.999Z`;
  const osmLink = `https://www.openstreetmap.org/?mlat=${lat}&mlon=${lon}#map=15/${lat}/${lon}`;
  return `<a href="${worldview}" target="_blank" rel="noopener">NASA Worldview</a> · ` +
    `<a href="${copernicus}" target="_blank" rel="noopener">Sentinel (Copernicus)</a> · ` +
    `<a href="${osmLink}" target="_blank" rel="noopener">OSM</a>`;
}

function alertText(a) {
  if (!a) return "<i>not checked</i>";
  if (a.oblast == null) return "no data (outside Ukraine)";
  if (["Crimea", "Sevastopol", "Luhanska oblast"].includes(a.oblast)) return "no data (occupied)";
  const t = a.first_start ? ` ${a.first_start.slice(5, 16).replace("T", " ")}–${(a.first_end || "").slice(11, 16)} UTC` : "";
  if (a.here) return `<span class="cloud-yes">yes, in this raion</span>${t}`;
  if (a.hromada) return `<span class="cloud-yes">in part of this raion</span>${t}`;
  if (a.elsewhere?.length) return `no (alerts elsewhere in oblast)`;
  return "no";
}

function eventPopup(p) {
  const hours = (new Date(p.end_dt) - new Date(p.start_dt)) / 36e5;
  const ctx = p.context
    ? (p.context.labels.length ? p.context.labels.map(esc).join(", ") : "nothing mapped nearby")
    : "<i>not looked up yet</i>";
  return `<div class="popup"><b>Event · score ${p.score}</b><table>
    <tr><td>Time (UTC)</td><td>${fmt(p.start_dt)}${hours > 0 ? ` → ${fmt(p.end_dt)} (${hours.toFixed(1)} h)` : ""}</td></tr>
    <tr><td>Detections</td><td>${p.n_detections} pixels over ${p.n_passes} pass(es)${p.night ? " · night" : ""}</td></tr>
    <tr><td>Sensors</td><td>${esc(p.sensors)}</td></tr>
    <tr><td>FRP</td><td>peak ${p.peak_frp} MW · total ${p.total_frp} MW</td></tr>
    <tr><td>Heat here</td><td>${p.persist_days} day(s) in last 30</td></tr>
    <tr><td>Area</td><td>${p.alert?.raion ? esc(p.alert.raion) + ", " : ""}${esc(p.oblast ?? "outside Ukraine")}</td></tr>
    <tr><td>Air-raid alert</td><td>${alertText(p.alert)}</td></tr>
    ${p.oblast ? `<tr><td>News (VIINA)</td><td>${warText(p.war)}</td></tr>` : ""}
    <tr><td>On the ground</td><td>${ctx}</td></tr>
    <tr><td>Location</td><td>${p.latitude.toFixed(4)}, ${p.longitude.toFixed(4)}</td></tr>
  </table><ul class="reasons">${p.reasons.map((r) => `<li>${esc(r)}</li>`).join("") || "<li>no flags</li>"}</ul>
  <button onclick="showImagery('${p.end_dt.slice(0, 10)}', ${p.night ? "true" : "false"}, ${p.latitude}, ${p.longitude})">
    Show this day's imagery</button>
  <button onclick="checkCloudsHere(this, ${p.latitude}, ${p.longitude}, '${p.end_dt.slice(0, 10)}')">Check clouds that day</button>
  <button onclick="checkLightsHere(this, ${p.latitude}, ${p.longitude}, '${p.end_dt.slice(0, 10)}')">Night lights before/after</button>
  <p>${links(p.latitude, p.longitude, p.end_dt.slice(0, 10))}</p></div>`;
}

function detPopup(p) {
  const t = `${p.acq_date} ${p.acq_time.slice(0, 2)}:${p.acq_time.slice(2)} UTC`;
  return `<div class="popup"><b>Detection · score ${p.score}</b> (event #${p.event_id ?? "?"})<table>
    <tr><td>Time</td><td>${t} (${p.daynight === "N" ? "night" : "day"})</td></tr>
    <tr><td>Sensor</td><td>${esc(p.source)}</td></tr>
    <tr><td>FRP</td><td>${p.frp ?? "?"} MW</td></tr>
    <tr><td>Brightness</td><td>${p.brightness ?? "?"} K</td></tr>
    <tr><td>Confidence</td><td>${esc(p.confidence)}</td></tr>
  </table><div class="reasons">${esc(p.reasons) || "no flags"}</div>
  <p>${links(p.latitude, p.longitude, p.acq_date)}</p></div>`;
}

// ---- War events and occupied territory (VIINA, news-based, ODbL) ----
const WAR_COLOR = { strike: "#1d4ed8", damage: "#0e7490", ground: "#15803d", airdef: "#a16207", other: "#64748b" };
const WAR_ATTR = 'War data: <a href="https://github.com/zhukovyuri/VIINA">VIINA 2.0</a> (ODbL)';
const SOURCES = {
  "24tvua": "24 Kanal (UA)", espreso: "Espreso (UA)", forbesua: "Forbes Ukraine", interfaxua: "Interfax-Ukraine",
  kp: "Komsomolskaya Pravda (RU)", liga: "LIGA.net (UA)", liveuamap: "Liveuamap", militarnyy: "Militarnyi (UA)",
  mz: "Mediazona (RU, independent)", meduza: "Meduza (RU, independent)", nv: "NV (UA)",
  ng: "Nezavisimaya Gazeta (RU)", ntv: "NTV (RU, state-aligned)", pravdaua: "Ukrainska Pravda",
  ria: "RIA Novosti (RU, state)", unian: "UNIAN (UA)",
};
const PRECISION = { STREET: "street", ADM3: "town / village centre", ADM2: "district (raion) centre" };
const ACTOR = { rus: "Russian forces", ukr: "Ukrainian forces", both: "both sides", "": "not stated" };
map.createPane("front").style.zIndex = 350;   // under the markers
const warLayer = L.layerGroup();
let frontLayer = null;

function warPopup(p) {
  const reps = (p.reports || []).map((r) =>
    `<li><b>${esc(SOURCES[r.source] ?? r.source)}</b>: ${esc(r.text.slice(0, 160))}${r.text.length > 160 ? "…" : ""}
     ${r.url ? `<a href="${esc(r.url)}" target="_blank" rel="noopener">open</a>` : ""}</li>`).join("");
  return `<div class="popup"><b>${esc(p.place)} · ${esc(p.date)}</b><table>
    <tr><td>Reported</td><td>${p.labels.map(esc).join(", ") || "military activity"}</td></tr>
    <tr><td>Initiated by</td><td>${ACTOR[p.actor] ?? "not stated"}</td></tr>
    <tr><td>Area</td><td>${esc(p.raion)}, ${esc(p.oblast)}</td></tr>
    <tr><td>Located at</td><td>${PRECISION[p.precision] ?? esc(p.precision)} (not the exact spot)</td></tr>
    <tr><td>News reports</td><td>${p.n_reports}</td></tr>
  </table><ul class="reasons">${reps || "<li>no report text</li>"}</ul>
  <p class="muted">Machine-classified from news; check the reports. Source: VIINA 2.0, ODbL.</p></div>`;
}

async function loadWar() {
  warLayer.clearLayers();
  if (!$("showWar").checked) return;
  const d = await (await fetch(`/api/war_events?hours=${$("hours").value}&kind=${$("warKind").value}`)).json();
  for (const f of d.features) {
    const p = f.properties, [lon, lat] = f.geometry.coordinates;
    const kind = p.kinds.split(",")[0], size = Math.round(8 + Math.min(8, Math.sqrt(p.n_reports) * 2));
    L.marker([lat, lon], {
      icon: L.divIcon({ className: "", iconSize: [size, size],
        html: `<span class="war-sq" style="width:${size}px;height:${size}px;background:${WAR_COLOR[kind]}"></span>` }),
      keyboard: false, bubblingMouseEvents: false,
    }).bindPopup(warPopup(p), { maxWidth: 340 }).addTo(warLayer);
  }
  $("warInfo").textContent = `${d.features.length} place-days with reports in this time window` +
    (d.features.length ? `, latest ${d.features[0].properties.date}` : " (VIINA updates once a day)");
}

async function loadFront() {
  if (frontLayer) { map.removeLayer(frontLayer); frontLayer = null; }
  if (!$("showFront").checked) return;
  const d = await (await fetch("/api/frontline")).json();
  const occ = d.layers.occupied, con = d.layers.contested;
  frontLayer = L.layerGroup();
  if (occ?.geometry) L.geoJSON(occ.geometry, { pane: "front", interactive: false,
    style: { color: "#7f1d1d", weight: 1.5, fillColor: "#b91c1c", fillOpacity: 0.18 } }).addTo(frontLayer);
  if (con?.geometry) L.geoJSON(con.geometry, { pane: "front", interactive: false,
    style: { color: "#c2410c", weight: 1.5, dashArray: "4", fillColor: "#f97316", fillOpacity: 0.3 } }).addTo(frontLayer);
  frontLayer.addTo(map);
  $("warInfo").textContent = occ ? `Occupied territory as of ${occ.date} (${occ.places} populated places` +
    `${con?.places ? `, ${con.places} contested` : ""})` : "No territory data yet (the worker adds it daily).";
}

function syncWarAttribution() {
  const on = $("showWar").checked || $("showFront").checked;
  map.attributionControl[on ? "addAttribution" : "removeAttribution"](WAR_ATTR);
}
$("showWar").onchange = () => {
  if ($("showWar").checked) warLayer.addTo(map); else map.removeLayer(warLayer);
  syncWarAttribution(); loadWar();
};
$("warKind").onchange = loadWar;
$("showFront").onchange = () => { syncWarAttribution(); loadFront(); };

function warText(w) {
  if (!w) return "<i>not checked</i>";
  const parts = (w.reports || []).map((r) =>
    `${esc(r.place)} ${esc(r.date.slice(5))} (${r.km} km)` +
    (r.first?.url ? ` <a href="${esc(r.first.url)}" target="_blank" rel="noopener">report</a>` : ""));
  let s = parts.length ? `<span class="cloud-yes">attack reported</span>: ${parts.join("; ")}` : "no attack reported nearby";
  if (w.occupied) s += "<br>in occupied territory";
  else if (w.front_km != null && w.front_km <= 30) s += `<br>${w.front_km} km from front line`;
  return s;
}

async function load() {
  const hours = $("hours").value, minScore = $("minScore").value;
  const [ev, det] = await Promise.all([
    fetch(`/api/events?hours=${hours}&min_score=${minScore}`).then((r) => r.json()),
    fetch(`/api/detections?hours=${hours}&min_score=-10`).then((r) => r.json()),
  ]);

  eventLayer.clearLayers();
  detLayer.clearLayers();
  for (const k in markers) delete markers[k];

  for (const f of det.features) {
    const p = f.properties;
    const [lon, lat] = f.geometry.coordinates;
    L.circleMarker([lat, lon], { radius: 3, color: "#111827", weight: 1, fillColor: color(p.score), fillOpacity: 0.9, bubblingMouseEvents: false })
      .bindPopup(detPopup(p)).addTo(detLayer);
  }

  const sorted = [...ev.features].sort((a, b) => a.properties.score - b.properties.score);
  for (const f of sorted) {
    const p = f.properties;
    const [lon, lat] = f.geometry.coordinates;
    const m = L.circleMarker([lat, lon], {
      radius: 6 + Math.min(14, Math.sqrt(p.peak_frp || 1) * 1.5),
      color: color(p.score), fillColor: color(p.score), fillOpacity: 0.55, weight: p.n_passes > 1 ? 3 : 1,
      bubblingMouseEvents: false,
    }).bindPopup(eventPopup(p));
    m.addTo(eventLayer);
    markers[p.id] = m;
  }

  $("list").innerHTML = ev.features.slice(0, 15).map((f) => {
    const p = f.properties;
    return `<li data-id="${p.id}">[${p.score}] ${fmt(p.end_dt)} · ${p.n_passes} pass(es) · ` +
      `${Math.round(p.peak_frp)} MW${p.context?.labels?.length ? " · " + esc(p.context.labels[0]) : ""}</li>`;
  }).join("") || "<li class='muted'>No events in this window.</li>";
  document.querySelectorAll("#list li[data-id]").forEach((li) => li.onclick = () => {
    const m = markers[li.dataset.id];
    map.setView(m.getLatLng(), 12);
    m.openPopup();
  });

  $("status").dataset.count = `${ev.features.length} events · ${det.features.length} detections`;
  loadWar();
  await loadStatus();
}

async function loadStatus() {
  const s = await (await fetch("/api/status")).json();
  if (!window._regions) {
    window._regions = s.regions;
    for (const id of ["zoomRegion", "exRegion"]) {
      $(id).innerHTML = Object.keys(s.regions).map((k) =>
        `<option value="${k}">${s.region_labels?.[k] ?? k}</option>`).join("");
    }
    $("exRegion").value = "ukraine" in s.regions ? "ukraine" : "area";
  }
  if (!window._bbox) {
    const [w, so, e, n] = s.bbox;
    window._bbox = L.rectangle([[so, w], [n, e]], { color: "#3b82f6", weight: 1, fill: false, dashArray: "4" }).addTo(map);
    map.fitBounds(window._bbox.getBounds());
  }
  $("pollBtn").hidden = !!s.read_only;
  const lines = [
    s.read_only || !s.scheduler ? "Updated by scheduled worker (~every 30 min)"
      : s.key_configured ? `Polling every ${s.poll_minutes} min` : "⚠ FIRMS_MAP_KEY not set (.env)",
    `Shown: ${$("status").dataset.count ?? "–"}`,
    `Stored: ${s.total_events} events · ${s.total_detections} detections`,
    `Newest: ${s.newest_detection ?? "–"}`,
    `Last poll: ${s.last_poll ?? "never"}`,
    `Baseline: ${s.baseline_cell_months ? s.baseline_cell_months + " cell-months" : "not loaded"}` +
      ` · static sources: ${s.static_source_cells}`,
    `OSM context cached: ${s.osm_context_cached}`,
  ];
  if (s.publish_delay_hours > 0) lines.push(`Publication delay: ${s.publish_delay_hours} h`);
  if (s.last_result && s.last_result.includes("error")) lines.push(`Last result: ${s.last_result}`);
  $("status").textContent = lines.join("\n");
}

$("hours").oninput = (e) => { $("hoursLabel").textContent = `${e.target.value} h`; };
$("minScore").oninput = (e) => { $("scoreLabel").textContent = e.target.value; };
$("hours").onchange = load;
$("minScore").onchange = load;
$("basemap").onchange = (e) => {
  if (e.target.checked) { map.removeLayer(osm); sat.addTo(map); }
  else { map.removeLayer(sat); osm.addTo(map); }
};
$("imgDate").value = new Date(Date.now() - 864e5).toISOString().slice(0, 10);
$("imgDate").max = new Date().toISOString().slice(0, 10);
for (const id of ["imgDate", "imgLayer", "cloudLayer"]) $(id).onchange = refreshImagery;
$("imgOpacity").oninput = () => {
  const op = +$("imgOpacity").value;
  imgLayer?.setOpacity(op);
  cloudLayer?.setOpacity(Math.min(1, op + 0.1));
};
map.on("click", (e) => {
  if (!$("cloudClick").checked) return;
  const { lat, lng } = e.latlng, date = $("imgDate").value;
  L.popup().setLatLng(e.latlng).setContent(
    `<div class="popup"><b>Clouds on ${date}</b> at ${lat.toFixed(3)}, ${lng.toFixed(3)}<br>
     <button onclick="checkCloudsHere(this, ${lat}, ${lng}, '${date}')">Check NOAA-20 passes</button></div>`,
  ).openOn(map);
});
$("showDets").onchange = (e) => {
  if (e.target.checked) detLayer.addTo(map); else map.removeLayer(detLayer);
};
$("zoomRegion").onchange = () => {
  const b = window._regions?.[$("zoomRegion").value];
  if (b) map.fitBounds([[b[1], b[0]], [b[3], b[2]]]);
};
$("pollBtn").onclick = async () => {
  $("pollBtn").disabled = true;
  try {
    const r = await (await fetch("/api/poll?days=2", { method: "POST" })).json();
    if (!r.ok) alert(r.busy ? "Another update is running right now. Try again in a few minutes." : r.error);
  } finally {
    $("pollBtn").disabled = false;
    load();
  }
};

// ---- Daily fires vs pre-war normal ----
let exChart = null;
async function loadExcess() {
  const region = $("exRegion").value, days = $("exDays").value;
  const d = await (await fetch(`/api/excess?region=${region}&days=${days}`)).json();
  const css = getComputedStyle(document.querySelector(".viz-root"));
  const v = (n) => css.getPropertyValue(n).trim();
  const labels = d.series.map((p) => p.date.slice(5));
  const hasBase = d.baseline_years.length > 0;

  const datasets = [
    { label: "Normal range (min–max of years)", data: d.series.map((p) => p.normal_max),
      borderWidth: 0, pointRadius: 0, backgroundColor: v("--normal-band"), fill: "+1", order: 3 },
    { label: "_min", data: d.series.map((p) => p.normal_min),
      borderWidth: 0, pointRadius: 0, fill: false, order: 3 },
    { label: `Pre-war normal (${hasBase ? d.baseline_years[0] + "–" + d.baseline_years.at(-1) : "not loaded"})`,
      data: d.series.map((p) => p.normal_7d), borderColor: v("--normal-line"), borderDash: [5, 4],
      borderWidth: 2, pointRadius: 0, fill: false, order: 2 },
    { label: "Now (NOAA-20)", data: d.series.map((p) => p.now_7d), borderColor: v("--series-now"),
      backgroundColor: v("--series-now"), borderWidth: 2, pointRadius: 0, pointHoverRadius: 4, fill: false, order: 1 },
  ];

  if (exChart) exChart.destroy();
  exChart = new Chart($("exChart"), {
    type: "line",
    data: { labels, datasets },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      interaction: { mode: "index", intersect: false },
      scales: {
        x: { ticks: { color: v("--text-secondary"), maxTicksLimit: 6, maxRotation: 0 }, grid: { display: false } },
        y: { beginAtZero: true, ticks: { color: v("--text-secondary"), maxTicksLimit: 5 }, grid: { color: v("--grid") },
             title: { display: true, text: "detections / day (7-day avg)", color: v("--text-secondary"), font: { size: 10 } } },
      },
      plugins: {
        legend: { labels: { color: v("--text-secondary"), boxWidth: 12, font: { size: 10 },
                            filter: (item) => !item.text.startsWith("_") } },
        tooltip: {
          filter: (item) => !item.dataset.label.startsWith("_"),
          callbacks: {
            title: (items) => d.series[items[0].dataIndex].date,
            label: (item) => {
              const p = d.series[item.dataIndex];
              if (item.datasetIndex === 3) return ` Now: ${p.now_7d} (that day: ${p.count})`;
              if (item.datasetIndex === 2) return p.normal_7d == null ? " Normal: –" : ` Normal: ${p.normal_7d}`;
              return p.normal_min == null ? null : ` Range: ${p.normal_min}–${p.normal_max}`;
            },
            afterBody: (items) => {
              const e = d.series[items[0].dataIndex].excess_7d;
              return e == null ? "" : `Excess: ${e > 0 ? "+" : ""}${e}`;
            },
          },
        },
      },
    },
  });

  if (d.total_expected != null && d.total_expected > 0) {
    const pct = Math.round((d.total_now / d.total_expected - 1) * 100);
    $("exSummary").innerHTML = `<b>${d.total_now}</b> detections in ${d.series.length} days vs ` +
      `<b>${Math.round(d.total_expected)}</b> normally · <b>${pct > 0 ? "+" : ""}${pct}%</b>`;
  } else {
    $("exSummary").innerHTML = `<b>${d.total_now}</b> detections in ${d.series.length} days · pre-war normal not loaded yet`;
  }
  $("exNote").textContent = `Baseline: ${d.status}. Counts exclude known static heat sources (gas flares, industry). ` +
    `"Now" counts one satellite (NOAA-20) to match the one-satellite baseline (S-NPP).`;
  $("exTable").innerHTML = `<table><tr><th>Date</th><th>Now</th><th>7-day</th><th>Normal</th><th>Excess</th></tr>` +
    [...d.series].reverse().map((p) => `<tr><td>${p.date}</td><td>${p.count}</td><td>${p.now_7d}</td>` +
      `<td>${p.normal_7d ?? "–"}</td><td>${p.excess_7d ?? "–"}</td></tr>`).join("") + `</table>`;
}
$("exRegion").onchange = loadExcess;
$("exDays").onchange = loadExcess;

load().then(loadExcess);   // region list comes from /api/status (called by load)
setInterval(() => { load(); loadExcess(); }, 5 * 60 * 1000);
