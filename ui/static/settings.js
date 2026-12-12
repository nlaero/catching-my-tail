"use strict";

const $ = (id) => document.getElementById(id);

function esc(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function toast(msg, isError) {
  const el = isError ? $("settings-error") : $("settings-toast");
  const other = isError ? $("settings-toast") : $("settings-error");
  if (other) other.hidden = true;
  if (!el) return;
  el.hidden = false;
  el.textContent = msg;
}

async function api(path, opts = {}) {
  const response = await fetch(path, {
    cache: "no-store",
    headers: {"Content-Type": "application/json", ...(opts.headers || {})},
    ...opts,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || data.message || `HTTP ${response.status}`);
  return data;
}

function locLine(label, loc) {
  if (!loc) return `${label}: not set`;
  const addr = loc.address || loc.label || "(geocoded)";
  const lat = loc.lat != null ? Number(loc.lat).toFixed(5) : "?";
  const lon = loc.lon != null ? Number(loc.lon).toFixed(5) : "?";
  return `${label}: ${addr} (${lat}, ${lon})`;
}

function paintWifi(wifi) {
  const box = $("wifi-status");
  if (!box) return;
  const pref = wifi && wifi.preferred;
  const lines = [];
  lines.push(`<strong>Capture adapter:</strong> ${pref ? esc(pref.iface) : "not detected"}`);
  if (pref) {
    lines.push(`Driver: <code>${esc(pref.driver)}</code> · state: ${esc(pref.operstate)} · MAC: <code>${esc(pref.mac || "—")}</code>`);
    if (pref.iw && pref.iw.type) lines.push(`Type: ${esc(pref.iw.type)}${pref.iw.channel ? " · " + esc(pref.iw.channel) : ""}`);
  }
  if (wifi && wifi.expected) {
    lines.push(`Expected: <code>${esc(wifi.expected.iface)}</code> (${esc(wifi.expected.driver_hint)}), monitor <code>${esc(wifi.expected.monitor)}</code>`);
  }
  const adapters = (wifi && wifi.adapters) || [];
  if (adapters.length) {
    lines.push("<ul class='plain-list'>" + adapters.map((a) =>
      `<li><code>${esc(a.iface)}</code> · ${esc(a.driver)} · ${esc(a.operstate)}${a.capture_candidate ? " · capture candidate" : ""}</li>`
    ).join("") + "</ul>");
  }
  for (const hint of (wifi && wifi.hints) || []) {
    lines.push(`<p class="hint">${esc(hint)}</p>`);
  }
  box.innerHTML = lines.join("");
}

function paintGps(gps) {
  const box = $("gps-hw-status");
  if (!box) return;
  const hw = (gps && gps.hardware) || {};
  const track = (gps && gps.track) || {};
  const geo = (gps && gps.mobile_geo) || {};
  box.innerHTML = `
    <strong>GPS:</strong> ${esc(hw.detail || hw.state || "unknown")}<br>
    Devices: <code>${esc(((hw.devices || []).join(", ")) || "none")}</code><br>
    gpsd: ${esc(hw.gpsd || "?")} (installed: ${hw.gpsd_installed ? "yes" : "no"})<br>
    Track: ${track.active ? `active (${esc(track.fixes)} fixes)` : "no hardware fixes yet"} · <code>${esc(track.path || "")}</code><br>
    <span class="hint">MOBILE geo: ${geo.active ? "active" : (geo.armed_in_mobile ? "armed (waiting for hardware)" : "not in MOBILE")} · ${esc(geo.separation_miles)} mi · browser does not arm</span>
  `;
}

function paintServices(services) {
  const box = $("services-panel");
  if (!box) return;
  const pills = Object.entries(services || {})
    .filter(([name]) => name !== "cyt-ui")
    .map(([name, state]) =>
      `<span class="pill ${state === "active" ? "ok" : "bad"}">${esc(name)}: ${esc(state)}</span>`
    )
    .join(" ");
  box.innerHTML = `<strong>Capture services</strong><div class="services" style="margin:0.4rem 0 0">${pills || "—"}</div>`;
}

function paintKnown(known, ignoredSsids) {
  const box = $("known-list");
  if (!box) return;
  box.replaceChildren();
  if (!(known || []).length && !(ignoredSsids || []).length) {
    box.innerHTML = `<p class="empty">Nothing ignored yet.</p>`;
    return;
  }
  for (const entry of known || []) {
    const item = document.createElement("div");
    item.className = "ignore-item";
    item.innerHTML = `<code>${esc(entry.protocol)}</code> <code>${esc(entry.address)}</code> ${esc(entry.label || "")}`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "Remove";
    btn.addEventListener("click", async () => {
      await api("/api/known", {method: "POST", body: JSON.stringify({action: "remove", protocol: entry.protocol, address: entry.address})});
      await load();
    });
    item.append(btn);
    box.append(item);
  }
  for (const ssid of ignoredSsids || []) {
    const item = document.createElement("div");
    item.className = "ignore-item";
    item.innerHTML = `SSID <strong>${esc(ssid)}</strong>`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "Remove";
    btn.addEventListener("click", async () => {
      await api("/api/ignored-ssids", {method: "POST", body: JSON.stringify({action: "remove", ssid})});
      await load();
    });
    item.append(btn);
    box.append(item);
  }
}

function paintClear(preview, modeId) {
  const warning = $("clear-warning");
  const scope = $("clear-scope-info");
  if (!preview) {
    if (warning) warning.textContent = modeId === "TRAVEL"
      ? "TRAVEL clear controls ready once preview loads."
      : "Switch to TRAVEL for session wipe, or use Full wipe carefully from any mode.";
    if (scope) scope.textContent = "";
    return;
  }
  if (warning) warning.textContent = preview.warning || "";
  const sessionScope = (preview.scopes && preview.scopes.session) || {};
  const allScope = (preview.scopes && preview.scopes.all) || {};
  if (scope) {
    scope.textContent =
      `Travel session: ${preview.travel_session || "(none)"}. ` +
      `Session wipe: ${sessionScope.available ? "available" : "not available"} (${preview.travel_observations || 0} obs). ` +
      (preview.shared_risk ? "Shared legacy session risk — prefer Full wipe only if needed." : "Session isolated from home/mobile.");
  }
  const sessionBtn = $("clear-session-btn");
  if (sessionBtn) {
    sessionBtn.disabled = !sessionScope.available;
    sessionBtn.title = sessionScope.description || "";
  }
  const allBtn = $("clear-all-btn");
  if (allBtn) allBtn.title = allScope.description || "";
}

async function load() {
  const data = await api("/api/settings/bundle");
  const cfg = data.settings || {};
  const mode = data.mode;

  $("active-mode").textContent = (mode && mode.id) || "not selected";
  $("display-tz").textContent = data.display_timezone || "America/New_York";
  $("oui-note").textContent = `OUI/vendor: ${data.manuf_source || "unavailable"} (${data.manuf_prefixes || 0} prefixes)`;
  const storage = data.storage || {};
  $("retention-note").textContent =
    `Store: ${storage.observations || 0} observations · max_events_on_write ${storage.max_events_on_write || "—"} · state ${storage.state || "—"}`;

  $("home-current").textContent = locLine("Home", data.home);
  if (data.home && data.home.address) $("home-address").value = data.home.address;
  $("travel-current").textContent = locLine("Travel", data.travel);
  if (data.travel && data.travel.address) $("travel-address").value = data.travel.address;
  $("geo-miles").value = cfg.mobile_geo_separation_miles != null ? cfg.mobile_geo_separation_miles : 10;

  const form = $("thresholds-form");
  form.window_seconds.value = cfg.window_seconds;
  form.bucket_seconds.value = cfg.bucket_seconds;
  form.min_buckets.value = cfg.min_buckets;
  form.min_span_seconds.value = cfg.min_span_seconds;
  form.ssid_recurrence.checked = !!cfg.ssid_recurrence;
  form.sort.value = cfg.sort || "last_seen";

  const ref = $("mode-preset-ref");
  ref.replaceChildren();
  for (const m of data.modes || []) {
    const p = m.preset || {};
    const el = document.createElement("p");
    el.className = "hint mode-ref";
    el.innerHTML = `<strong>${esc(m.id)}:</strong> window ${esc(p.window_seconds)}s · bucket ${esc(p.bucket_seconds)}s · min buckets ${esc(p.min_buckets)} · min span ${esc(p.min_span_seconds)}s · sort ${esc(p.sort)}`;
    ref.append(el);
  }

  paintWifi((data.hardware && data.hardware.wifi) || {});
  paintGps(data.gps || {});
  paintServices(data.services || {});
  paintKnown(data.known, data.ignored_ssids);
  paintClear(data.clear_preview, mode && mode.id);

  const wigle = data.wigle || {};
  $("wigle-env-path").textContent = wigle.env_file || "wigle.env";
  $("wigle-status-line").textContent = wigle.configured
    ? `Configured (${wigle.source || "ok"}) · name ${wigle.api_name_masked || wigle.api_name || "?"} · token ${wigle.api_token_masked || "set"}`
    : (wigle.message || "Not configured");
  if (wigle.api_name) $("wigle-name").value = wigle.api_name;
  $("wigle-token").value = "";
  $("wigle-token").placeholder = wigle.api_token_set ? "•••••••• (saved — enter new to replace)" : "API token";

  const paths = data.paths || {};
  $("paths-block").textContent = Object.entries(paths).map(([k, v]) => `${k}: ${v}`).join("\n");

  if (window.cytGpsStatus && data.gps) window.cytGpsStatus.applyServer(data.gps);
}

$("home-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/map/home", {method: "POST", body: JSON.stringify({address: $("home-address").value})});
    toast("Home address saved.");
    await load();
  } catch (err) {
    toast(err.message, true);
  }
});

$("travel-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/map/travel", {method: "POST", body: JSON.stringify({address: $("travel-address").value})});
    toast("Travel stay saved.");
    await load();
  } catch (err) {
    toast(err.message, true);
  }
});

$("travel-clear-loc").addEventListener("click", async () => {
  try {
    await api("/api/map/travel", {method: "POST", body: JSON.stringify({clear: true})});
    toast("Travel location cleared.");
    await load();
  } catch (err) {
    toast(err.message, true);
  }
});

$("geo-miles-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({mobile_geo_separation_miles: Number($("geo-miles").value)}),
    });
    toast("Multi-location miles saved.");
    await load();
  } catch (err) {
    toast(err.message, true);
  }
});

$("thresholds-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  try {
    await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({
        window_seconds: Number(form.window_seconds.value),
        bucket_seconds: Number(form.bucket_seconds.value),
        min_buckets: Number(form.min_buckets.value),
        min_span_seconds: Number(form.min_span_seconds.value),
        ssid_recurrence: form.ssid_recurrence.checked,
        sort: form.sort.value,
      }),
    });
    toast("Thresholds saved.");
    await load();
  } catch (err) {
    toast(err.message, true);
  }
});

$("wigle-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const token = $("wigle-token").value;
    const body = {api_name: $("wigle-name").value};
    if (token.trim()) body.api_token = token.trim();
    const result = await api("/api/wigle/credentials", {method: "POST", body: JSON.stringify(body)});
    toast(result.configured ? "WiGLE credentials saved." : "Saved, but not configured yet.");
    await load();
  } catch (err) {
    toast(err.message, true);
  }
});

$("wigle-test").addEventListener("click", async () => {
  const out = $("wigle-test-result");
  out.hidden = false;
  out.textContent = "Testing…";
  try {
    const result = await api("/api/wigle/test");
    out.textContent = result.ok
      ? `OK${result.user ? " · user " + result.user : ""} — ${result.message}`
      : `Failed — ${result.message || result.error}`;
  } catch (err) {
    out.textContent = err.message;
  }
});

$("hw-refresh").addEventListener("click", () => load().catch((err) => toast(err.message, true)));

$("known-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  try {
    await api("/api/known", {
      method: "POST",
      body: JSON.stringify({
        action: "add",
        protocol: form.protocol.value,
        address: form.address.value,
        label: form.label.value,
      }),
    });
    form.reset();
    await load();
  } catch (err) {
    toast(err.message, true);
  }
});

$("ssid-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  try {
    await api("/api/ignored-ssids", {
      method: "POST",
      body: JSON.stringify({action: "add", ssid: form.ssid.value}),
    });
    form.reset();
    await load();
  } catch (err) {
    toast(err.message, true);
  }
});

$("ignore-export").addEventListener("click", async () => {
  try {
    const data = await api("/api/settings/bundle");
    const blob = new Blob([JSON.stringify({
      exported_at: new Date().toISOString(),
      known: data.known,
      ignored_ssids: data.ignored_ssids,
    }, null, 2)], {type: "application/json"});
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "cyt-ignore-export.json";
    a.click();
    URL.revokeObjectURL(url);
  } catch (err) {
    toast(err.message, true);
  }
});

$("baseline-btn").addEventListener("click", async () => {
  if (!confirm("Ignore all MACs and directed SSIDs currently in the analysis window?")) return;
  const status = $("baseline-status");
  status.hidden = false;
  status.textContent = "Baselining…";
  try {
    const result = await api("/api/baseline", {method: "POST", body: JSON.stringify({include_ssids: true})});
    status.textContent = `Ignored ${result.added_macs} MAC(s) and ${result.added_ssids} SSID(s).`;
    await load();
  } catch (err) {
    status.textContent = err.message;
  }
});

async function runClear(scope) {
  const phrase = $("clear-phrase").textContent.trim();
  const typed = $("clear-confirm").value.trim();
  if (typed !== phrase) {
    alert(`Type ${phrase} exactly to confirm.`);
    return;
  }
  const deadly = scope === "all"
    ? "FULL WIPE: delete ALL CYT observations and ALL Kismet .kismet logs on this Pi. Known/ignore list is kept. Continue?"
    : "Delete this travel session’s CYT observations and related Kismet logs only. Continue?";
  if (!confirm(deadly)) return;
  if (scope === "all" && !confirm("Last chance: this cannot be undone. Full wipe now?")) return;
  const status = $("clear-status");
  status.hidden = false;
  status.textContent = "Clearing…";
  try {
    const result = await api("/api/travel/clear", {
      method: "POST",
      body: JSON.stringify({scope, confirm: typed}),
    });
    status.textContent =
      `Deleted ${result.deleted_observations} observations, ${result.deleted_sources} sources, ` +
      `${(result.deleted_files || []).length} files.`;
    $("clear-confirm").value = "";
    await load();
  } catch (err) {
    status.textContent = err.message;
  }
}

$("clear-session-btn").addEventListener("click", () => runClear("session"));
$("clear-all-btn").addEventListener("click", () => runClear("all"));

load().catch((err) => toast(err.message, true));
