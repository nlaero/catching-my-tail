"use strict";

const $ = (id) => document.getElementById(id);
const ACTIVE_WITHIN_SEC = 600; // 10 minutes

let allDevices = [];
let lastSync = {};

function when(seconds) {
  if (seconds == null) return "—";
  return new Date(seconds * 1000).toLocaleString();
}

function esc(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => (
    {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]
  ));
}

function ssidMapHref(ssid) {
  return `/map?ssid=${encodeURIComponent(ssid)}&auto=1`;
}

function historyHref(kind, key) {
  const params = new URLSearchParams({kind, key});
  return `/history?${params.toString()}`;
}

function historyLink(kind, key) {
  const a = document.createElement("a");
  a.className = "history-link";
  a.href = historyHref(kind, key);
  a.textContent = "History";
  a.title = kind === "ssid"
    ? `Calendar & patterns for probe SSID ${key}`
    : `Calendar & patterns for ${key}`;
  return a;
}

function ssidLink(ssid) {
  const a = document.createElement("a");
  a.className = "ssid-link";
  a.href = ssidMapHref(ssid);
  a.textContent = ssid;
  a.title = `Map WiGLE locations for probe SSID ${ssid}`;
  return a;
}

function appendProbeNames(container, names, prefix) {
  container.replaceChildren();
  if (prefix) container.append(document.createTextNode(prefix));
  const list = (names || []).filter(Boolean);
  if (!list.length) {
    container.append(document.createTextNode("(none)"));
    return;
  }
  list.forEach((name, idx) => {
    if (idx) container.append(document.createTextNode(", "));
    container.append(ssidLink(name));
    container.append(document.createTextNode(" "));
    container.append(historyLink("ssid", name));
  });
}

function deviceStatus(device, nowSec) {
  if (device.ignored) return "ignored";
  const last = Number(device.last_seen) || 0;
  if (nowSec - last <= ACTIVE_WITHIN_SEC) return "active";
  return "inactive";
}

function localInputToEpoch(value) {
  if (!value) return null;
  const ms = Date.parse(value);
  if (Number.isNaN(ms)) return null;
  return ms / 1000;
}

function readFilters() {
  return {
    ssid: ($("filter-ssid").value || "").trim().toLowerCase(),
    from: localInputToEpoch($("filter-from").value),
    to: localInputToEpoch($("filter-to").value),
    status: $("filter-status").value || "all",
    sort: $("filter-sort").value || "last_seen",
  };
}

function deviceOverlapsRange(device, from, to) {
  if (from == null && to == null) return true;
  // Match if any SSID activity overlaps [from, to], or device first/last overlaps.
  const pairs = (device.ssids || []).length
    ? device.ssids
    : [{first_seen: device.first_seen, last_seen: device.last_seen}];
  for (const item of pairs) {
    const first = Number(item.first_seen) || 0;
    const last = Number(item.last_seen) || 0;
    if (to != null && first > to) continue;
    if (from != null && last < from) continue;
    return true;
  }
  return false;
}

function sortDevices(devices, sort) {
  const rows = devices.slice();
  const byHits = (a, b) =>
    (b.probe_events || 0) - (a.probe_events || 0) ||
    (b.last_seen || 0) - (a.last_seen || 0);
  const byFirst = (a, b) => (a.first_seen || 0) - (b.first_seen || 0);
  const byBuckets = (a, b) =>
    (b.ssid_count || 0) - (a.ssid_count || 0) ||
    (b.probe_events || 0) - (a.probe_events || 0) ||
    (b.last_seen || 0) - (a.last_seen || 0);
  const byLast = (a, b) => (b.last_seen || 0) - (a.last_seen || 0);
  const primary =
    sort === "most_seen" ? byHits :
    sort === "first_seen" ? byFirst :
    sort === "buckets" ? byBuckets :
    byLast;
  // Ignored always after non-ignored; within each group use the chosen sort.
  return rows.sort((a, b) => {
    const ai = a.ignored ? 1 : 0;
    const bi = b.ignored ? 1 : 0;
    if (ai !== bi) return ai - bi;
    return primary(a, b);
  });
}

function applyFilters() {
  const nowSec = Date.now() / 1000;
  const f = readFilters();
  let rows = allDevices.slice();

  if (f.ssid) {
    rows = rows.filter((d) =>
      (d.ssid_names || []).some((name) => String(name).toLowerCase().includes(f.ssid))
      || (d.ssids || []).some((s) => String(s.ssid || "").toLowerCase().includes(f.ssid))
    );
  }
  if (f.from != null || f.to != null) {
    rows = rows.filter((d) => deviceOverlapsRange(d, f.from, f.to));
  }
  if (f.status !== "all") {
    rows = rows.filter((d) => deviceStatus(d, nowSec) === f.status);
  }
  rows = sortDevices(rows, f.sort);
  renderDevices(rows, nowSec);

  const summary = $("filter-summary");
  if (summary) {
    const parts = [`Showing ${rows.length} of ${allDevices.length}`];
    if (f.ssid) parts.push(`SSID “${f.ssid}”`);
    if (f.from != null || f.to != null) parts.push("date range");
    if (f.status !== "all") parts.push(f.status);
    parts.push(`sort ${f.sort === "most_seen" ? "hits" : f.sort === "buckets" ? "most SSIDs" : f.sort}`);
    parts.push("active = seen ≤10 min");
    summary.textContent = parts.join(" · ");
  }
}

function renderDevices(devices, nowSec) {
  const box = $("devices");
  box.replaceChildren();
  $("empty").hidden = devices.length > 0;
  $("empty").textContent = allDevices.length
    ? "No devices match these filters."
    : "No probe SSIDs recorded yet.";

  for (const device of devices) {
    const status = deviceStatus(device, nowSec);
    const el = document.createElement("article");
    el.className = `row list-row probe-row status-${status}${device.ignored ? " ignored" : ""}`;

    const main = document.createElement("div");
    main.className = "list-row-main";

    const ident = document.createElement("div");
    ident.className = `ident status-text-${status}`;
    ident.append(document.createTextNode(device.address || "—"));
    main.append(ident);
    if (window.cytBand) window.cytBand.append(main, device);

    if (device.vendor) {
      const vendor = document.createElement("div");
      vendor.className = "vendor";
      vendor.textContent = device.vendor;
      main.append(vendor);
    }

    const seen = document.createElement("div");
    seen.className = "detail seen";
    seen.textContent =
      `First seen ${when(device.first_seen)} · Last seen ${when(device.last_seen)} · ` +
      `${device.ssid_count} SSID(s) · ${device.probe_events} probe events (hits)`;
    main.append(seen);

    const probes = document.createElement("div");
    probes.className = "detail probe-line";
    appendProbeNames(probes, device.ssid_names, "All probes: ");
    main.append(probes);

    const list = document.createElement("ul");
    list.className = "ssid-list";
    for (const item of device.ssids || []) {
      const li = document.createElement("li");
      if (item.ssid) {
        li.append(ssidLink(item.ssid));
        li.append(document.createTextNode(" "));
        li.append(historyLink("ssid", item.ssid));
        li.append(document.createTextNode(" "));
      } else {
        const span = document.createElement("span");
        span.className = "ident";
        span.textContent = "(unknown)";
        li.append(span);
        li.append(document.createTextNode(" "));
      }
      const small = document.createElement("small");
      small.textContent =
        `first ${when(item.first_seen)} · last ${when(item.last_seen)} · ${item.observations} hits`;
      li.append(small);
      list.append(li);
    }
    main.append(list);

    const side = document.createElement("div");
    side.className = "list-row-side";
    const badge = document.createElement("span");
    badge.className = `badge status-badge-${status}`;
    badge.textContent = status;
    side.append(badge);
    if (device.address) {
      const actions = document.createElement("div");
      actions.className = "list-row-actions";
      const hist = document.createElement("a");
      hist.className = "primary btn";
      hist.href = historyHref("mac", device.address);
      hist.textContent = "History";
      actions.append(hist);
      side.append(actions);
    }

    el.append(main, side);
    box.append(el);
  }
}

async function load() {
  try {
    const response = await fetch("/api/probe-history", {cache: "no-store"});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    $("error").hidden = true;
    lastSync = data.sync || {};
    allDevices = data.devices || [];
    $("page-meta").innerHTML = `
      <span>Devices: <strong>${esc(allDevices.length)}</strong></span>
      <span>Active window: <strong>10 min</strong></span>
      <span>Sync pairs: <strong>${esc(lastSync.pairs)}</strong></span>
      <span>New events: <strong>${esc(lastSync.upserted_events)}</strong></span>`;
    applyFilters();
    $("updated").textContent = `Updated ${new Date().toLocaleTimeString()}`;
  } catch (err) {
    $("error").hidden = false;
    $("error").textContent = err.message;
  }
}

function bindFilters() {
  $("filter-apply").addEventListener("click", (event) => {
    event.preventDefault();
    applyFilters();
  });
  $("filter-reset").addEventListener("click", () => {
    $("filter-from").value = "";
    $("filter-to").value = "";
    $("filter-ssid").value = "";
    $("filter-status").value = "all";
    $("filter-sort").value = "last_seen";
    applyFilters();
  });
  $("filter-bar").addEventListener("submit", (event) => {
    event.preventDefault();
    applyFilters();
  });
}

bindFilters();
load();
setInterval(load, 15000);
