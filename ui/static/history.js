"use strict";

/** Focused single MAC / probe-SSID history: calendar + day chart only (no full regularly-seen list).
 *  SSID kind is always directed probe / requested names — never AP beacons. */
const $ = (id) => document.getElementById(id);
const TZ = "America/New_York";

let selectedKind = null;
let selectedKey = null;
let selectedDay = null;
let calendarCtl = null;

function esc(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function when(ts) {
  if (ts == null) return "—";
  try {
    return new Date(Number(ts) * 1000).toLocaleString("en-US", {timeZone: TZ});
  } catch (_) {
    return String(ts);
  }
}

async function api(path) {
  const response = await fetch(path, {cache: "no-store"});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function paintCalendar(calendar) {
  if (calendarCtl) calendarCtl.destroy();
  calendarCtl = window.cytCalendarUi.mountCalendar($("calendar"), calendar, {
    selectedDay,
    emptyText: "No sighting days for this identifier.",
    onSelectDay: (day) => selectDay(day),
  });
}

function paintDayChart(data) {
  const chart = $("day-chart");
  const times = $("day-times");
  const hint = $("day-chart-hint");
  const title = $("day-chart-title");
  chart.hidden = false;
  times.hidden = false;
  hint.hidden = true;
  title.textContent = `Times on ${data.day} (${data.weekday}, ${data.timezone})`;

  chart.replaceChildren();
  const buckets = data.buckets || [];
  const max = Math.max(...buckets.map((b) => b.count), 1);
  for (const bucket of buckets) {
    const col = document.createElement("div");
    col.className = "day-bar-col" + (bucket.count ? " has-hits" : "");
    const bar = document.createElement("div");
    bar.className = "day-bar";
    bar.style.height = `${bucket.count ? Math.max(4, Math.round(100 * bucket.count / max)) : 0}%`;
    bar.title = `${bucket.label}: ${bucket.count}`;
    col.append(bar);
    if (bucket.minute === 0 && bucket.hour % 3 === 0) {
      const label = document.createElement("span");
      label.className = "day-bar-label";
      label.textContent = String(bucket.hour);
      col.append(label);
    }
    chart.append(col);
  }

  times.replaceChildren();
  const sample = data.times || [];
  const note = document.createElement("li");
  note.className = "hint";
  note.textContent = `${data.observations} observation(s) in ${data.slot_minutes}-minute buckets` +
    (data.truncated ? " (timeline sample truncated)" : "");
  times.append(note);
  for (const point of sample.slice(0, 40)) {
    const li = document.createElement("li");
    li.innerHTML = `<code>${esc(point.local_time)}</code>`;
    times.append(li);
  }
}

async function selectDay(day) {
  if (!selectedKind || !selectedKey) return;
  selectedDay = day;
  if (calendarCtl) calendarCtl.setSelectedDay(day);
  try {
    const data = await api(
      `/api/regular/day?kind=${encodeURIComponent(selectedKind)}` +
      `&key=${encodeURIComponent(selectedKey)}&day=${encodeURIComponent(day)}`
    );
    paintDayChart(data);
  } catch (err) {
    $("error").hidden = false;
    $("error").textContent = err.message;
  }
}

async function loadFocused() {
  const params = new URLSearchParams(window.location.search);
  const kind = (params.get("kind") || "").toLowerCase() === "ssid" ? "ssid" : "mac";
  const key = params.get("key") || params.get("address") || params.get("ssid");

  $("error").hidden = true;
  if (!key) {
    $("missing").hidden = false;
    $("detail-panel").hidden = true;
    $("detail-title").textContent = "History";
    $("detail-typically").textContent = "";
    $("detail-meta").textContent = "";
    return;
  }

  $("missing").hidden = true;
  selectedKind = kind;
  selectedKey = key;
  selectedDay = null;
  $("detail-panel").hidden = false;
  $("day-chart").hidden = true;
  $("day-times").hidden = true;
  $("day-chart-hint").hidden = false;
  $("detail-title").textContent = `History · ${key}`;
  $("detail-typically").textContent = "Loading…";
  document.title = `History · ${key} · Catching Your Tail -Nate's Mod`;

  try {
    const detail = await api(
      `/api/regular/device?kind=${encodeURIComponent(kind)}&key=${encodeURIComponent(key)}`
    );
    const name = detail.label ? `${detail.label} · ${detail.key}` : detail.key;
    $("detail-title").textContent = `${detail.kind === "ssid" ? "Probe SSID" : "MAC"} history · ${name}`;
    $("detail-typically").textContent = detail.typically_seen
      ? `Typically seen: ${detail.typically_seen}`
      : "No stable weekday/time pattern yet (needs more days).";
    $("detail-meta").textContent =
      `${detail.observations || 0} obs · ${detail.days_seen || 0} days · ` +
      `first ${when(detail.first_seen)} · last ${when(detail.last_seen)}` +
      (detail.ignored ? " · ignored" : "") +
      ` · ${(window.cytBand && window.cytBand.label(detail)) || detail.band_label || "band unknown"}` +
      ` · ${detail.timezone || TZ}`;
    if (!detail.found) {
      $("detail-typically").textContent = "No observations found for this identifier in the store.";
    }
    paintCalendar(detail.calendar || {days: [], months: []});
    const days = (detail.calendar && detail.calendar.days) || [];
    if (days.length) await selectDay(days[days.length - 1].date);
    $("updated").textContent = `Updated ${new Date().toLocaleString("en-US", {timeZone: TZ})}`;
  } catch (err) {
    $("error").hidden = false;
    $("error").textContent = err.message;
  }
}

loadFocused();
