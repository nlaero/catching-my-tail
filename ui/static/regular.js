"use strict";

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

function includeIgnored() {
  return !!($("include-ignored") && $("include-ignored").checked);
}

function queryParams() {
  return new URLSearchParams(window.location.search);
}

async function api(path) {
  const response = await fetch(path, {cache: "no-store"});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function entityTitle(row) {
  if (row.kind === "ssid") return row.ssid || row.key;
  if (row.label) return `${row.label} · ${row.address || row.key}`;
  return row.address || row.key;
}

function deviceButton(row, {regular}) {
  const btn = document.createElement("button");
  btn.type = "button";
  const active = row.kind === selectedKind && (row.key || row.address || row.ssid) === selectedKey;
  btn.className = "regular-device" + (active ? " active" : "");
  btn.dataset.kind = row.kind || "mac";
  btn.dataset.key = row.key || row.address || row.ssid || "";
  const kindLabel = row.kind === "ssid" ? "probe SSID" : "MAC";
  btn.innerHTML = `
    <span class="regular-device-mac">${esc(entityTitle(row))}</span>
    <span class="regular-device-pattern">${esc(row.typically_seen || (regular ? "" : `${row.days_seen} day(s) · ${row.observations} hits`))}</span>
    <span class="regular-device-meta">${esc(kindLabel)} · ${esc(row.protocol || "wifi")}${row.ignored ? " · ignored" : ""} · last ${esc(when(row.last_seen))}</span>
    <span class="regular-device-band">${esc((window.cytBand && window.cytBand.label(row)) || row.band_label || "band unknown")}</span>
  `;
  btn.addEventListener("click", () => selectEntity(row.kind || "mac", row.key || row.address || row.ssid));
  return btn;
}

function paintLists(data) {
  const regularBox = $("regular-list");
  const emergingBox = $("emerging-list");
  regularBox.replaceChildren();
  emergingBox.replaceChildren();

  const regular = data.regular || [];
  const emerging = data.emerging || [];
  $("regular-empty").hidden = regular.length > 0;
  $("emerging-empty").hidden = emerging.length > 0;

  for (const row of regular) regularBox.append(deviceButton(row, {regular: true}));
  for (const row of emerging) emergingBox.append(deviceButton(row, {regular: false}));

  const hiddenMacs = data.hidden_ignored_macs || 0;
  const hiddenSsids = data.hidden_ignored_ssids || 0;
  const hiddenNote = (!data.include_ignored && (hiddenMacs || hiddenSsids))
    ? ` · hiding ${hiddenMacs} ignored MAC(s), ${hiddenSsids} ignored SSID(s)`
    : "";
  $("page-meta").textContent =
    `Scanned ${data.scanned_devices || 0} MACs + ${data.scanned_ssids || 0} probe SSIDs · ` +
    `${regular.length} with patterns · timezone ${data.timezone || TZ}` +
    hiddenNote;
}

function paintCalendar(calendar) {
  if (calendarCtl) calendarCtl.destroy();
  calendarCtl = window.cytCalendarUi.mountCalendar($("calendar"), calendar, {
    selectedDay,
    emptyText: "No sighting days.",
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
    const height = bucket.count ? Math.max(4, Math.round(100 * bucket.count / max)) : 0;
    bar.style.height = `${height}%`;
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
  if (sample.length > 40) {
    const more = document.createElement("li");
    more.className = "hint";
    more.textContent = `…and ${sample.length - 40} more in sample`;
    times.append(more);
  }
}

async function selectEntity(kind, key) {
  selectedKind = kind;
  selectedKey = key;
  selectedDay = null;
  $("detail-panel").hidden = false;
  $("day-chart").hidden = true;
  $("day-times").hidden = true;
  $("day-chart-hint").hidden = false;
  $("day-chart-title").textContent = "Times on selected day";

  document.querySelectorAll(".regular-device").forEach((el) => {
    el.classList.toggle("active", el.dataset.kind === kind && el.dataset.key === key);
  });

  const url = new URL(window.location.href);
  url.searchParams.set("kind", kind);
  url.searchParams.set("key", key);
  if (includeIgnored()) url.searchParams.set("include_ignored", "1");
  else url.searchParams.delete("include_ignored");
  window.history.replaceState({}, "", url);

  $("detail-title").textContent = key;
  $("detail-typically").textContent = "Loading…";
  $("detail-meta").textContent = "";
  $("calendar").textContent = "Loading calendar…";

  try {
    const detail = await api(
      `/api/regular/device?kind=${encodeURIComponent(kind)}&key=${encodeURIComponent(key)}`
    );
    const name = detail.label ? `${detail.label} · ${detail.key}` : detail.key;
    $("detail-title").textContent = `${detail.kind === "ssid" ? "Probe SSID" : "MAC"} · ${name}`;
    $("detail-typically").textContent = detail.typically_seen
      ? `Typically seen: ${detail.typically_seen}`
      : "No stable weekday/time pattern yet (needs more days).";
    $("detail-meta").textContent =
      `${detail.observations || 0} obs · ${detail.days_seen || 0} days · ` +
      `first ${when(detail.first_seen)} · last ${when(detail.last_seen)}` +
      (detail.ignored ? " · ignored" : "") +
      ` · ${(window.cytBand && window.cytBand.label(detail)) || detail.band_label || "band unknown"}`;
    paintCalendar(detail.calendar || {days: [], months: []});
    const days = (detail.calendar && detail.calendar.days) || [];
    if (days.length) await selectDay(days[days.length - 1].date);
  } catch (err) {
    $("error").hidden = false;
    $("error").textContent = err.message;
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

async function load() {
  $("error").hidden = true;
  try {
    const q = includeIgnored() ? "?include_ignored=1" : "";
    const data = await api(`/api/regular${q}`);
    paintLists(data);
    $("updated").textContent = `Updated ${new Date().toLocaleString("en-US", {timeZone: TZ})}`;

    const params = queryParams();
    const kind = (params.get("kind") || "").toLowerCase() === "ssid" ? "ssid" : "mac";
    const key = params.get("key") || params.get("address") || params.get("ssid");
    if (key) {
      await selectEntity(kind, key);
      return;
    }
    const first = (data.regular && data.regular[0]) || (data.emerging && data.emerging[0]);
    if (first && !selectedKey) {
      await selectEntity(first.kind || "mac", first.key || first.address || first.ssid);
    }
  } catch (err) {
    $("error").hidden = false;
    $("error").textContent = err.message;
  }
}

const includeBox = $("include-ignored");
if (includeBox) {
  const params = queryParams();
  includeBox.checked = ["1", "true", "yes", "on"].includes((params.get("include_ignored") || "").toLowerCase());
  includeBox.addEventListener("change", () => {
    selectedKind = null;
    selectedKey = null;
    load();
  });
}

load();
