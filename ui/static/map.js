"use strict";

const $ = (id) => document.getElementById(id);

function esc(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => (
    {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]
  ));
}

function paramsFromUrl() {
  const q = new URLSearchParams(location.search);
  return {
    ssid: (q.get("ssid") || "").trim(),
    from: q.get("from") || q.get("date_from") || "",
    to: q.get("to") || q.get("date_to") || "",
    radius: q.get("radius") || q.get("radius_miles") || "",
    auto: ["1", "true", "yes"].includes(String(q.get("auto") || "").toLowerCase()),
    force: ["1", "true", "yes"].includes(String(q.get("force") || "").toLowerCase()),
  };
}

function writeUrl({ssid, from, to, radius}) {
  const q = new URLSearchParams();
  if (ssid) q.set("ssid", ssid);
  if (from) q.set("from", from);
  if (to) q.set("to", to);
  if (radius) q.set("radius", String(radius));
  const next = `${location.pathname}?${q.toString()}`;
  history.replaceState(null, "", next);
}

let map;
let layer;
let progressTimer = null;
let elapsedTimer = null;
let searchStartedAt = 0;
let mapDefaults = null;
let searchCenter = null; // {lat, lon, label, source}

function ensureMap() {
  if (map) return map;
  map = L.map("map", {worldCopyJump: true}).setView([20, 0], 2);
  L.tileLayer(
    "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}",
    {
      maxZoom: 19,
      attribution:
        'Tiles &copy; <a href="https://www.esri.com/">Esri</a> — Source: Esri, ' +
        "DeLorme, NAVTEQ, USGS, Intermap, iPC, NRCAN, Esri Japan, METI, " +
        "Esri China (Hong Kong), Esri (Thailand), TomTom",
    }
  ).addTo(map);
  layer = L.layerGroup().addTo(map);
  return map;
}

function fitPins(pins) {
  ensureMap();
  layer.clearLayers();
  if (!pins.length) {
    if (searchCenter && searchCenter.lat != null) {
      map.setView([searchCenter.lat, searchCenter.lon], 9);
    } else {
      map.setView([20, 0], 2);
    }
    return;
  }
  const bounds = [];
  for (const pin of pins) {
    const marker = L.marker([pin.lat, pin.lon]);
    const where = [pin.road, pin.city, pin.region, pin.country].filter(Boolean).join(", ");
    marker.bindPopup(
      `<strong>${esc(pin.ssid || "")}</strong><br>` +
      `<code>${esc(pin.netid || "")}</code><br>` +
      `${esc(where || "Unknown place")}<br>` +
      `First ${esc(pin.firsttime || "—")}<br>` +
      `Last ${esc(pin.lasttime || "—")}<br>` +
      `${esc(pin.encryption || "")} · ch ${esc(pin.channel ?? "—")}`
    );
    marker.addTo(layer);
    bounds.push([pin.lat, pin.lon]);
  }
  map.fitBounds(bounds, {padding: [36, 36], maxZoom: 14});
}

function renderPins(pins) {
  const list = $("pin-list");
  list.replaceChildren();
  for (const pin of pins.slice(0, 200)) {
    const li = document.createElement("li");
    const where = [pin.city, pin.region, pin.country].filter(Boolean).join(", ") || "Unknown place";
    li.innerHTML =
      `<span class="ident">${esc(pin.netid || "—")}</span> ` +
      `<small>${esc(where)} · ${esc(pin.lat)}, ${esc(pin.lon)} · last ${esc(pin.lasttime || "—")}</small>`;
    list.append(li);
  }
  if (pins.length > 200) {
    const more = document.createElement("li");
    more.textContent = `…and ${pins.length - 200} more (all plotted on the map)`;
    list.append(more);
  }
}

function clearOutcome() {
  $("error").hidden = true;
  $("error").textContent = "";
  $("empty").hidden = true;
  $("empty").textContent = "";
  $("status").textContent = "";
}

function setLoading(on, {title, detail} = {}) {
  const box = $("loading");
  const btn = $("search-btn");
  const form = $("map-form");
  box.hidden = !on;
  btn.disabled = !!on;
  form.classList.toggle("is-searching", !!on);
  if (title) $("loading-title").textContent = title;
  if (detail != null) $("loading-detail").textContent = detail;
  if (!on) {
    if (progressTimer) {
      clearInterval(progressTimer);
      progressTimer = null;
    }
    if (elapsedTimer) {
      clearInterval(elapsedTimer);
      elapsedTimer = null;
    }
  }
}

function formatElapsed(ms) {
  const sec = Math.max(0, Math.floor(ms / 1000));
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}m ${s}s`;
}

async function pollProgress() {
  try {
    const response = await fetch("/api/wigle/progress", {cache: "no-store"});
    const data = await response.json();
    if (!data || !data.active) return;
    const page = data.page || 0;
    const est = data.pages_est;
    const rows = data.rows_so_far != null ? ` · ${data.rows_so_far} row(s)` : "";
    const elapsed = searchStartedAt ? ` · ${formatElapsed(Date.now() - searchStartedAt)}` : "";
    $("loading-title").textContent = "Searching WiGLE…";
    $("loading-detail").textContent = (data.message || `Page ${page}${est ? ` of ~${est}` : ""}`) + rows + elapsed;
  } catch (_) {
    /* ignore */
  }
}

function startProgressPolling() {
  searchStartedAt = Date.now();
  pollProgress();
  progressTimer = setInterval(pollProgress, 700);
  elapsedTimer = setInterval(() => {
    const detail = $("loading-detail").textContent || "";
    if (!detail.includes(" · ") && searchStartedAt) {
      $("loading-detail").textContent =
        `${detail.replace(/\s·\s\d+m?\s?\d*s?$/, "").trim()} · ${formatElapsed(Date.now() - searchStartedAt)}`;
    }
  }, 1000);
}

function showSearchError(kind, message) {
  const error = $("error");
  error.hidden = false;
  const prefix =
    kind === "timeout" ? "Search timed out — "
      : kind === "rate_limit" ? "WiGLE rate limit — "
      : kind === "auth" || kind === "missing_credentials" ? "WiGLE auth error — "
      : "Search failed — ";
  error.textContent = prefix + (message || "Unknown error. This is not “no results.”");
  $("empty").hidden = true;
  $("summary").textContent = "Search did not complete. Fix the error above and try again.";
  $("status").textContent = "";
  fitPins([]);
  renderPins([]);
}

function showNoResults(ssid, data) {
  const empty = $("empty");
  empty.hidden = false;
  empty.textContent =
    `No results found for “${ssid}”` +
    (data.date_from || data.date_to
      ? ` in ${data.date_from || "…"} → ${data.date_to || "…"} (America/New_York)`
      : "") +
    ".";
  $("summary").textContent =
    `0 pins · WiGLE totalResults=${data.total_results ?? 0}` +
    (data.cached ? " · from cache" : ` · ${data.pages_fetched || 0} page(s)`);
  $("status").textContent = data.disclaimer || "";
  fitPins([]);
  renderPins([]);
}

function updateCenterLine() {
  const el = $("center-line");
  if (!searchCenter || searchCenter.lat == null) {
    el.textContent = "Search center: not set (global SSID search — heavier on WiGLE quota)";
    return;
  }
  const r = $("radius").value || "50";
  el.textContent =
    `Search center: ${searchCenter.label || `${searchCenter.lat.toFixed(5)}, ${searchCenter.lon.toFixed(5)}`}` +
    ` · source ${searchCenter.source || "?"} · default radius ${r} mi (editable)`;
}

function showLocPrompt({title, hint, kind}) {
  $("loc-prompt").hidden = false;
  $("loc-prompt").dataset.kind = kind;
  $("loc-prompt-title").textContent = title;
  $("loc-prompt-hint").textContent = hint;
  $("loc-prompt-error").hidden = true;
  $("loc-address").value = "";
  $("loc-address").focus();
}

function hideLocPrompt() {
  $("loc-prompt").hidden = true;
  $("loc-prompt-error").hidden = true;
}

function browserGps() {
  return new Promise((resolve, reject) => {
    if (!navigator.geolocation) {
      reject(new Error("Geolocation not available in this browser"));
      return;
    }
    navigator.geolocation.getCurrentPosition(
      (pos) => resolve({
        lat: pos.coords.latitude,
        lon: pos.coords.longitude,
        label: "Browser GPS",
        source: "gps",
      }),
      (err) => reject(new Error(err.message || "GPS permission denied")),
      {enableHighAccuracy: true, timeout: 15000, maximumAge: 60000}
    );
  });
}

async function applyDefaults(data) {
  mapDefaults = data;
  $("mode-loc").textContent =
    `Mode: ${data.mode || "none"} · ${data.hint || ""} · Dates/radius are defaults — change freely before search.`;

  const url = paramsFromUrl();
  if (!url.from && data.default_dates && data.default_dates.from) {
    $("date-from").value = data.default_dates.from;
  }
  if (!url.to && data.default_dates && data.default_dates.to) {
    $("date-to").value = data.default_dates.to;
  }
  if (!url.radius && data.default_radius_miles) {
    $("radius").value = String(data.default_radius_miles);
  }

  hideLocPrompt();
  searchCenter = null;

  if (data.needs_home) {
    showLocPrompt({
      kind: "home",
      title: "Save home address",
      hint: "HOME mode uses this once for the default ~50 mi WiGLE box. You can still change radius/dates on each search.",
    });
  } else if (data.needs_travel) {
    showLocPrompt({
      kind: "travel",
      title: "Save stay / trip address",
      hint: "TRAVEL mode uses this stay for the default ~50 mi box. Cleared when you run Clear trip data.",
    });
  } else if (data.center_source === "gps" || data.mode === "MOBILE") {
    try {
      searchCenter = await browserGps();
      ensureMap().setView([searchCenter.lat, searchCenter.lon], 9);
    } catch (err) {
      $("error").hidden = false;
      $("error").textContent =
        `GPS unavailable (${err.message}). You can still search globally, or switch to HOME and save an address.`;
      if (data.home) {
        searchCenter = {
          lat: data.home.lat,
          lon: data.home.lon,
          label: data.home.display_name || data.home.address,
          source: "home-fallback",
        };
      }
    }
  } else if (data.center) {
    searchCenter = {
      lat: data.center.lat,
      lon: data.center.lon,
      label: data.center.label,
      source: data.center_source,
    };
    ensureMap().setView([searchCenter.lat, searchCenter.lon], 9);
  }

  updateCenterLine();
}

async function loadDefaults() {
  const response = await fetch("/api/map/defaults", {cache: "no-store"});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  await applyDefaults(data);
}

async function loadStatus() {
  const pill = $("cred-pill");
  try {
    const response = await fetch("/api/wigle/status", {cache: "no-store"});
    const data = await response.json();
    if (data.configured) {
      pill.className = "pill ok";
      pill.textContent = `WiGLE API ready (${data.source || "configured"})`;
    } else {
      pill.className = "pill bad";
      pill.textContent = "WiGLE credentials missing";
      $("error").hidden = false;
      $("error").textContent =
        "WiGLE auth error — " + (data.message || "Set WIGLE_API_NAME and WIGLE_API_TOKEN, then restart cyt-ui.");
    }
  } catch (err) {
    pill.className = "pill bad";
    pill.textContent = "Status check failed";
    $("error").hidden = false;
    $("error").textContent = "Search failed — " + err.message;
  }
}

async function runSearch({ssid, from, to, radius, force}) {
  const btn = $("search-btn");
  clearOutcome();
  setLoading(true, {
    title: "Searching WiGLE…",
    detail: force ? "Bypassing cache · contacting WiGLE…" : "Checking cache / contacting WiGLE…",
  });
  btn.textContent = "Searching…";
  writeUrl({ssid, from, to, radius});
  startProgressPolling();

  const controller = new AbortController();
  const abortTimer = setTimeout(() => controller.abort(), 180000);

  try {
    const q = new URLSearchParams({ssid});
    if (from) q.set("from", from);
    if (to) q.set("to", to);
    if (force) q.set("force", "1");
    if (radius) q.set("radius_miles", String(radius));
    if (searchCenter && searchCenter.lat != null && searchCenter.lon != null) {
      q.set("lat", String(searchCenter.lat));
      q.set("lon", String(searchCenter.lon));
    }

    let response;
    try {
      response = await fetch(`/api/wigle/search?${q}`, {
        cache: "no-store",
        signal: controller.signal,
      });
    } catch (err) {
      if (err && err.name === "AbortError") {
        showSearchError("timeout", "The request took too long (client timeout). Try again or narrow radius/dates.");
        return;
      }
      showSearchError("error", err.message || "Network error talking to cyt-ui.");
      return;
    }

    let data = {};
    try {
      data = await response.json();
    } catch (_) {
      showSearchError(
        response.status === 504 || response.status === 408 ? "timeout" : "error",
        `Bad response from cyt-ui (HTTP ${response.status}).`
      );
      return;
    }

    if (data.error === "missing_credentials" || data.error_kind === "missing_credentials" ||
        (data.ok === false && data.credentials && !data.credentials.configured)) {
      showSearchError("missing_credentials", data.message || "WiGLE credentials missing.");
      return;
    }

    if (!response.ok || data.ok === false || data.error) {
      showSearchError(
        data.error_kind || (response.status === 504 ? "timeout" : "error"),
        data.message || data.error || `HTTP ${response.status}`
      );
      return;
    }

    const pins = data.pins || [];
    if (!pins.length) {
      showNoResults(data.ssid || ssid, data);
      return;
    }

    fitPins(pins);
    renderPins(pins);
    $("empty").hidden = true;
    const cacheNote = data.cached ? "from cache" : `fresh · ${data.pages_fetched || 0} page(s)`;
    const boxNote = data.bbox
      ? ` · ~${data.bbox.radius_miles || radius || "?"} mi box`
      : "";
    $("summary").textContent =
      `${pins.length} pin(s) for “${data.ssid}”` +
      (data.date_from || data.date_to
        ? ` · ${data.date_from || "…"} → ${data.date_to || "…"} (${data.timezone || "America/New_York"})`
        : "") +
      boxNote +
      ` · WiGLE totalResults=${data.total_results ?? "?"} · ${cacheNote}` +
      (data.truncated ? " · truncated at page cap" : "");
    $("status").textContent = data.disclaimer || "";
    if (data.rate_limit_note) {
      $("status").textContent += ` ${data.rate_limit_note}`;
    }
  } finally {
    clearTimeout(abortTimer);
    setLoading(false);
    btn.textContent = "Search & map";
    setTimeout(() => ensureMap().invalidateSize(), 50);
  }
}

$("map-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  await runSearch({
    ssid: $("ssid").value.trim(),
    from: $("date-from").value,
    to: $("date-to").value,
    radius: $("radius").value,
    force: $("force").checked,
  });
});

$("radius").addEventListener("change", updateCenterLine);

$("loc-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const kind = $("loc-prompt").dataset.kind || "home";
  const address = $("loc-address").value.trim();
  const btn = $("loc-save-btn");
  btn.disabled = true;
  $("loc-prompt-error").hidden = true;
  try {
    const path = kind === "travel" ? "/api/map/travel" : "/api/map/home";
    const response = await fetch(path, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({address}),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || data.message || `HTTP ${response.status}`);
    hideLocPrompt();
    await applyDefaults(data.defaults || await (await fetch("/api/map/defaults")).json());
  } catch (err) {
    $("loc-prompt-error").hidden = false;
    $("loc-prompt-error").textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

ensureMap();
loadStatus();

const initial = paramsFromUrl();
if (initial.ssid) $("ssid").value = initial.ssid;
if (initial.from) $("date-from").value = initial.from;
if (initial.to) $("date-to").value = initial.to;
if (initial.radius) $("radius").value = initial.radius;
if (initial.force) $("force").checked = true;

(async () => {
  try {
    await loadDefaults();
  } catch (err) {
    $("error").hidden = false;
    $("error").textContent = "Could not load map defaults — " + err.message;
  }
  if (initial.ssid && initial.auto) {
    // Wait briefly for GPS/prompt; only auto-search when center is ready or user skipped
    if (!$("loc-prompt").hidden) return;
    await runSearch({
      ssid: initial.ssid,
      from: $("date-from").value,
      to: $("date-to").value,
      radius: $("radius").value,
      force: initial.force,
    });
  }
})();

window.addEventListener("resize", () => {
  if (map) map.invalidateSize();
});
