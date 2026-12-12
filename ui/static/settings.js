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

function paintClientWifi(lan) {
  const statusBox = $("client-wifi-status");
  const netBox = $("client-wifi-networks");
  const autoLine = $("client-wifi-auto-line");
  if (!statusBox || !netBox) return;
  const st = (lan && lan.wifi) || {};
  const saved = ((lan && lan.saved && lan.saved.connections) || []);
  const cfg = (lan && lan.settings) || (window.__clientWifiCfg) || {};
  const mapped = new Map(((cfg.networks) || []).map((n) => [n.ssid, n]));
  if ($("wifi-auto-switch")) $("wifi-auto-switch").checked = cfg.auto_switch_mode !== false;
  if ($("wifi-auto-connect")) $("wifi-auto-connect").checked = cfg.auto_connect !== false;

  const ip = (st.ip4 || []).join(", ") || "—";
  statusBox.innerHTML =
    `<strong>Client iface:</strong> <code>${esc(st.iface || "—")}</code> · ${esc(st.driver || "?")}<br>` +
    `Connected: ${st.connected ? "yes" : "no"}` +
    (st.ssid ? ` · network <code>${esc(st.ssid)}</code>` : "") +
    ` · IP ${esc(ip)} · state ${esc(st.state || "—")}` +
    (st.error ? `<p class="error">${esc(st.error)}</p>` : "");

  const rows = [];
  const seen = new Set();
  for (const n of cfg.networks || []) {
    seen.add(n.ssid);
    rows.push(n);
  }
  for (const conn of saved) {
    const ssid = conn.ssid || conn.name;
    if (!ssid || seen.has(ssid)) continue;
    seen.add(ssid);
    rows.push({ssid, mode: (mapped.get(ssid) || {}).mode || "", label: "", saved: true, uuid: conn.uuid});
  }

  const currentSsid = st.connected ? (st.ssid || "") : "";
  if (!rows.length) {
    netBox.innerHTML = `<p class="hint">No saved/mapped networks yet. Scan or connect above.</p>`;
  } else {
    netBox.innerHTML = `<div class="wifi-saved-list">${rows.map((n) => {
      const mode = n.mode || "—";
      const active = currentSsid && n.ssid === currentSsid;
      const mapBtns = n.mode ? "" : `
          <button type="button" class="primary wifi-map-home" data-ssid="${esc(n.ssid)}">Map HOME</button>
          <button type="button" class="primary wifi-map-mobile" data-ssid="${esc(n.ssid)}">Map MOBILE</button>`;
      const connectBtn = active
        ? `<button type="button" class="primary" disabled>Connected</button>`
        : `<button type="button" class="primary wifi-connect" data-ssid="${esc(n.ssid)}">Connect</button>`;
      return `
        <div class="ignore-item wifi-saved-item">
          <span class="ignore-item-main"><code>${esc(n.ssid)}</code> → <strong>${esc(mode)}</strong>${active ? " · in use" : ""}</span>
          <span class="wifi-item-actions">
            ${connectBtn}
            ${mapBtns}
            <button type="button" class="danger wifi-forget" data-ssid="${esc(n.ssid)}">Forget</button>
          </span>
        </div>`;
    }).join("")}</div>`;
  }

  const auto = (lan && lan.auto_switch) || {};
  const join = (lan && lan.auto_join) || {};
  if (autoLine) {
    const parts = [];
    if (join.action) {
      parts.push(
        `Auto-join: ${join.action}` +
          (join.ssid ? ` · ${join.ssid}` : "") +
          (join.signal != null ? ` (${join.signal}%)` : "")
      );
    } else {
      parts.push("Auto-join: waiting for poller");
    }
    if (auto.action) {
      parts.push(
        `Auto-switch: ${auto.action}` +
          (auto.ssid ? ` · ${auto.ssid}` : "") +
          (auto.mapped_mode ? ` → ${auto.mapped_mode}` : "")
      );
    }
    autoLine.textContent = parts.join(" · ");
  }
}

function paintHostname(lan) {
  const line = $("hostname-status-line");
  const st = (lan && lan.hostname) || {};
  const cfg = (lan && lan.settings_hostname) || window.__hostnameCfg || {};
  if ($("hostname-enabled")) $("hostname-enabled").checked = cfg.enabled !== false;
  if ($("hostname-value") && cfg.hostname) $("hostname-value").value = cfg.hostname;
  if (line) {
    const reach = st.reach || {};
    const preferred = (reach.preferred || []).join(" · ") || "—";
    const ips = (st.ip4 || reach.ip4 || []).join(", ") || "—";
    line.innerHTML =
      `System: <code>${esc(st.hostname || "—")}</code> · mDNS <code>${esc(st.mdns || "—")}</code> · avahi ${esc(st.avahi || "—")}` +
      (cfg.enabled === false ? " · advertising disabled in Settings" : "") +
      `<br>Client IP: <code>${esc(ips)}</code>` +
      `<br>Open from phone: ${preferred.split(" · ").map((u) => `<code>${esc(u)}</code>`).join(" · ")}` +
      `<br><span class="hint tiny">${esc(reach.note || "Use CYT.local or the IP — not bare http://cyt")}</span>`;
  }
}

async function saveWifiMap(networks, autoSwitch, autoConnect) {
  await api("/api/settings", {
    method: "POST",
    body: JSON.stringify({
      client_wifi: {
        auto_switch_mode: autoSwitch,
        auto_connect: autoConnect !== false,
        networks,
      },
    }),
  });
}

function wifiToggles() {
  return {
    autoSwitch: $("wifi-auto-switch") ? $("wifi-auto-switch").checked : true,
    autoConnect: $("wifi-auto-connect") ? $("wifi-auto-connect").checked : true,
  };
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
  const retention = data.retention || {};
  const days = retention.retention_days != null ? retention.retention_days : 183;
  $("retention-note").textContent =
    `Store: ${storage.observations || 0} observations · state ${storage.state || "—"} · max_events_on_write ${storage.max_events_on_write ?? "—"}`;
  const detail = $("retention-detail");
  if (detail) {
    detail.innerHTML =
      `Automatic purge: devices <strong>last seen more than ${esc(days)} days (~6 months)</strong> are removed from the CYT store and probe history. ` +
      `Aged GPS track points and Kismet <code>.kismet</code> logs (by file age; newest kept) are cleaned the same way. ` +
      `<strong>Ignore lists are never auto-cleared</strong>. ` +
      `Explicit Clear trip / Full wipe in Settings still deletes on demand.`;
  }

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

  const recentForm = $("recent-form");
  if (recentForm) {
    recentForm.recent_hours.value = cfg.recent_hours != null ? cfg.recent_hours : 4;
    recentForm.recent_minutes.value = cfg.recent_minutes != null ? cfg.recent_minutes : 0;
  }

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
  paintClear(data.clear_preview, mode && mode.id);

  const lan = data.client_lan || {};
  window.__clientWifiCfg = (data.settings && data.settings.client_wifi) || {};
  window.__hostnameCfg = (data.settings && data.settings.lan_hostname) || {};
    paintClientWifi({
    wifi: lan.wifi,
    saved: lan.saved,
    settings: window.__clientWifiCfg,
    auto_switch: lan.auto_switch,
    auto_join: lan.auto_join,
  });
  paintHostname({
    hostname: lan.hostname,
    settings_hostname: window.__hostnameCfg,
  });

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

  if (window.cytWifiStatus && data.hardware && data.hardware.wifi) {
    window.cytWifiStatus.applyServer(data.hardware.wifi);
  }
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

$("recent-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  try {
    await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({
        recent_hours: Number(form.recent_hours.value),
        recent_minutes: Number(form.recent_minutes.value),
      }),
    });
    toast("Recent display lookback saved (alerts unchanged).");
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

$("client-wifi-refresh")?.addEventListener("click", () => load().catch((err) => toast(err.message, true)));

$("client-wifi-scan")?.addEventListener("click", async () => {
  const box = $("client-wifi-scan-list");
  box.hidden = false;
  box.textContent = "Scanning (keeps current connection)…";
  try {
    const before = await api("/api/client-wifi");
    const beforeSsid = before.status && before.status.ssid;
    const data = await api("/api/client-wifi/scan");
    const after = await api("/api/client-wifi");
    const afterSsid = after.status && after.status.ssid;
    const nets = data.networks || [];
    const still = beforeSsid && beforeSsid === afterSsid
      ? `Still associated with <code>${esc(afterSsid)}</code>.`
      : (afterSsid ? `Now on <code>${esc(afterSsid)}</code>.` : "Not associated.");
    if (!nets.length) {
      box.innerHTML = `<p class="hint">No networks found on ${esc(data.iface || "client iface")}. ${still}</p>`;
      return;
    }
    const known = new Set();
    const cfg = window.__clientWifiCfg || {};
    for (const n of cfg.networks || []) if (n.ssid) known.add(n.ssid);
    for (const c of ((before.saved && before.saved.connections) || [])) {
      if (c.ssid) known.add(c.ssid);
    }
    box.innerHTML =
      `<p class="hint">Scan on <code>${esc(data.iface || "")}</code> · ${still}</p>` +
      `<div class="wifi-scan-list">${nets.map((n) => {
        const saved = known.has(n.ssid);
        const connectBtn = n.in_use
          ? `<button type="button" class="primary" disabled>Connected</button>`
          : `<button type="button" class="primary wifi-connect" data-ssid="${esc(n.ssid)}"${saved ? "" : ` title="Open network: leave password blank; otherwise fill Password below first"`}>Connect</button>`;
        return `
        <div class="ignore-item wifi-scan-item">
          <span class="ignore-item-main">
            <code>${esc(n.ssid)}</code> · ${esc(n.signal)}% · ${esc(n.security || "open")}${n.in_use ? " · in use" : ""}${saved ? " · saved" : ""}
          </span>
          <span class="wifi-item-actions">
            ${connectBtn}
            <button type="button" class="primary wifi-pick" data-ssid="${esc(n.ssid)}">Use</button>
          </span>
        </div>`;
      }).join("")}</div>`;
  } catch (err) {
    box.innerHTML = `<p class="error">${esc(err.message)}</p>`;
  }
});

$("client-wifi-disconnect")?.addEventListener("click", async () => {
  try {
    await api("/api/client-wifi/disconnect", {method: "POST", body: "{}"});
    toast("Client Wi‑Fi disconnected.");
    await load();
  } catch (err) {
    toast(err.message, true);
  }
});

$("client-wifi-add-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const ssid = $("wifi-add-ssid").value.trim();
  const password = $("wifi-add-password").value;
  const mode = $("wifi-add-mode").value;
  try {
    await api("/api/client-wifi/connect", {
      method: "POST",
      body: JSON.stringify({ssid, password: password || undefined}),
    });
    const cfg = window.__clientWifiCfg || {networks: []};
    const networks = (cfg.networks || []).filter((n) => n.ssid !== ssid);
    networks.push({ssid, mode});
    const toggles = wifiToggles();
    await saveWifiMap(networks, toggles.autoSwitch, toggles.autoConnect);
    $("wifi-add-password").value = "";
    toast(`Connected to ${ssid} and mapped → ${mode}.`);
    await load();
  } catch (err) {
    toast(err.message, true);
  }
});

async function saveWifiToggles(msg) {
  try {
    const cfg = window.__clientWifiCfg || {networks: []};
    const toggles = wifiToggles();
    await saveWifiMap(cfg.networks || [], toggles.autoSwitch, toggles.autoConnect);
    toast(msg);
  } catch (err) {
    toast(err.message, true);
  }
}

$("wifi-auto-switch")?.addEventListener("change", () => saveWifiToggles("Auto-switch setting saved."));
$("wifi-auto-connect")?.addEventListener("change", () => saveWifiToggles("Auto-connect setting saved."));

async function connectClientWifi(ssid, {password} = {}) {
  const body = {ssid};
  if (password) body.password = password;
  await api("/api/client-wifi/connect", {method: "POST", body: JSON.stringify(body)});
}

document.addEventListener("click", async (event) => {
  const pick = event.target.closest(".wifi-pick");
  if (pick) {
    $("wifi-add-ssid").value = pick.dataset.ssid || "";
    $("wifi-add-ssid").focus();
    return;
  }
  const connectBtn = event.target.closest(".wifi-connect");
  if (connectBtn) {
    const ssid = connectBtn.dataset.ssid;
    if (!ssid) return;
    connectBtn.disabled = true;
    try {
      // Prefer password field if it matches this SSID (new/open networks); else NM saved secret.
      const formSsid = ($("wifi-add-ssid") && $("wifi-add-ssid").value.trim()) || "";
      const formPass = ($("wifi-add-password") && $("wifi-add-password").value) || "";
      const password = (formSsid === ssid && formPass) ? formPass : undefined;
      await connectClientWifi(ssid, {password});
      if (formPass && formSsid === ssid) $("wifi-add-password").value = "";
      toast(`Connected to ${ssid}.`);
      await load();
    } catch (err) {
      toast(err.message, true);
      connectBtn.disabled = false;
    }
    return;
  }
  const forget = event.target.closest(".wifi-forget");
  if (forget) {
    const ssid = forget.dataset.ssid;
    if (!confirm(`Forget network “${ssid}” on the client radio?`)) return;
    try {
      await api("/api/client-wifi/forget", {method: "POST", body: JSON.stringify({ssid})});
      toast(`Forgot ${ssid}.`);
      await load();
    } catch (err) {
      toast(err.message, true);
    }
    return;
  }
  const mapHome = event.target.closest(".wifi-map-home");
  const mapMobile = event.target.closest(".wifi-map-mobile");
  const mapBtn = mapHome || mapMobile;
  if (mapBtn) {
    const ssid = mapBtn.dataset.ssid;
    const mode = mapHome ? "HOME" : "MOBILE";
    try {
      const cfg = window.__clientWifiCfg || {networks: []};
      const networks = (cfg.networks || []).filter((n) => n.ssid !== ssid);
      networks.push({ssid, mode});
      const toggles = wifiToggles();
      await saveWifiMap(networks, toggles.autoSwitch, toggles.autoConnect);
      toast(`Mapped ${ssid} → ${mode}.`);
      await load();
    } catch (err) {
      toast(err.message, true);
    }
  }
});

$("hostname-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/hostname", {
      method: "POST",
      body: JSON.stringify({
        enabled: $("hostname-enabled").checked,
        hostname: $("hostname-value").value.trim() || "CYT",
      }),
    });
    toast("Hostname settings applied.");
    await load();
  } catch (err) {
    toast(err.message, true);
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
