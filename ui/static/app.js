"use strict";

const $ = (id) => document.getElementById(id);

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

function appendIdentWithHistory(container, {kind, key, primary}) {
  if (primary) container.append(primary);
  else container.append(document.createTextNode(key || "—"));
  if (key) {
    container.append(document.createTextNode(" "));
    container.append(historyLink(kind, key));
  }
}

function ssidLink(ssid, {className} = {}) {
  const a = document.createElement("a");
  a.className = className || "ssid-link";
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

async function api(path, options) {
  const response = await fetch(path, {
    cache: "no-store",
    headers: options && options.body ? {"Content-Type": "application/json"} : undefined,
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

const SORT_OPTIONS = ["last_seen", "most_seen", "first_seen", "buckets"];
let preferredSort = null; // user-chosen sort; survives poll races
let refreshSeq = 0;
let refreshQueued = false;

function currentSort() {
  if (preferredSort && SORT_OPTIONS.includes(preferredSort)) return preferredSort;
  const sel = $("sort");
  const value = sel ? sel.value : "last_seen";
  return SORT_OPTIONS.includes(value) ? value : "last_seen";
}

function setSortSelect(value) {
  if (!SORT_OPTIONS.includes(value)) return;
  preferredSort = value;
  if ($("sort")) $("sort").value = value;
}

function servicePills(services) {
  const box = $("services");
  if (!box) return;
  box.replaceChildren();
  for (const [name, state] of Object.entries(services || {})) {
    if (name === "cyt-ui") continue;
    const span = document.createElement("span");
    span.className = `pill ${state === "active" ? "ok" : "bad"}`;
    span.textContent = `${name}: ${state}`;
    box.append(span);
  }
}

function ignoreMacButton(mac, label) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.textContent = label || `Ignore ${mac}`;
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    try {
      await api("/api/known", {
        method: "POST",
        body: JSON.stringify({action: "add", protocol: "wifi", address: mac, label: label || ""}),
      });
      await refresh();
    } catch (err) {
      alert(err.message);
      btn.disabled = false;
    }
  });
  return btn;
}

function ignoreSsidButton(ssid) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.textContent = `Ignore probe SSID`;
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    try {
      await api("/api/ignored-ssids", {
        method: "POST",
        body: JSON.stringify({action: "add", ssid}),
      });
      await refresh();
    } catch (err) {
      alert(err.message);
      btn.disabled = false;
    }
  });
  return btn;
}

function vendorLine(row) {
  const el = document.createElement("div");
  el.className = "vendor";
  if (row.vendor) {
    el.textContent = row.vendor;
  } else if (row.locally_administered) {
    el.textContent = "Randomized / locally administered";
  } else {
    el.textContent = "Vendor unknown";
    el.classList.add("unknown");
  }
  return el;
}

function seenLine(row) {
  const el = document.createElement("div");
  el.className = "detail seen";
  const first = row.first_seen ?? row.first_observed_at;
  const last = row.last_seen ?? row.last_observed_at;
  el.textContent = `First seen ${when(first)} · Last seen ${when(last)} · ${row.observations || 0} hits`;
  return el;
}

function historyLine(row) {
  if (!row.history || !row.history.label) return null;
  const el = document.createElement("div");
  el.className = "history";
  el.textContent = row.history.label;
  return el;
}

function renderModeTabs(modes, selected, clearPreview, needsMode) {
  const box = $("mode-tabs");
  if (!box) return;
  box.replaceChildren();
  const gate = $("mode-gate");
  if (gate) gate.hidden = !needsMode;
  for (const mode of modes || []) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = mode.id;
    btn.className = mode.id === (selected && selected.id) ? "active" : "";
    btn.setAttribute("aria-pressed", mode.id === (selected && selected.id) ? "true" : "false");
    btn.addEventListener("click", async () => {
      if (mode.id === (selected && selected.id)) return;
      btn.disabled = true;
      try {
        const result = await api("/api/mode", {method: "POST", body: JSON.stringify({mode: mode.id})});
        // Mode presets include a default sort — adopt it explicitly.
        if (result && result.sort) setSortSelect(result.sort);
        else if (result && result.mode_info && result.mode_info.preset) {
          setSortSelect(result.mode_info.preset.sort);
        }
        document.body.classList.remove("nav-open");
        await refresh({syncSort: true});
      } catch (err) {
        alert(err.message);
        btn.disabled = false;
      }
    });
    box.append(btn);
  }
  const blurb = $("mode-blurb");
  if (blurb) {
    blurb.textContent = (selected && selected.blurb) || (needsMode ? "No mode selected — collection is stopped." : "");
  }
  const blurbs = $("mode-blurbs");
  if (blurbs) {
    blurbs.replaceChildren();
    for (const mode of modes || []) {
      const block = document.createElement("p");
      block.className = "hint mode-ref";
      const title = document.createElement("strong");
      title.textContent = `${mode.id}: `;
      block.append(title);
      block.append(document.createTextNode(mode.blurb || ""));
      blurbs.append(block);
    }
  }
  const showBaseline = !!(selected && selected.show_baseline) && !needsMode;
  const baseline = $("baseline-box");
  if (baseline) baseline.hidden = !showBaseline;
  const geoBox = $("geo-miles-box");
  if (geoBox) {
    const showGeo = !!(selected && selected.id === "MOBILE") && !needsMode;
    geoBox.hidden = !showGeo;
    if (showGeo && selected.mobile_geo_separation_miles != null && $("geo-miles")) {
      $("geo-miles").value = selected.mobile_geo_separation_miles;
    }
  }
  const showClear = !!(selected && selected.show_clear_trip) && !needsMode;
  const clearBox = $("clear-box");
  if (clearBox) clearBox.hidden = !showClear; // may live on Settings only
  if (showClear) {
    const phrase = (selected && selected.clear_confirm_phrase) || "CLEAR TRAVEL";
    $("clear-phrase").textContent = phrase;
    $("clear-confirm").placeholder = phrase;
    const preview = clearPreview || {};
    $("clear-warning").textContent = preview.warning || "Permanently deletes travel capture data.";
    const session = selected.travel_session || preview.travel_session || "(none yet)";
    const sessionScope = (preview.scopes && preview.scopes.session) || {};
    const allScope = (preview.scopes && preview.scopes.all) || {};
    $("clear-scope-info").textContent =
      `Active travel session: ${session}. ` +
      `Session wipe: ${sessionScope.available ? "available" : "not available yet"} ` +
      `(${preview.travel_observations || 0} obs). ` +
      (preview.shared_risk
        ? "Data may still be under a shared legacy session — use Full wipe only if needed."
        : "Session is isolated from home/mobile history.");
    $("clear-session-btn").disabled = !sessionScope.available;
    $("clear-session-btn").title = sessionScope.description || "";
    $("clear-all-btn").title = allScope.description || "";
  }
}

function renderSessions(sessions, sessionHelp) {
  const help = $("data-help");
  if (!help) return;
  const base = help.dataset.base || help.textContent || "";
  if (!help.dataset.base) help.dataset.base = base;
  const names = (sessions || []).map((s) => s.session).filter(Boolean);
  const sessionLine = names.length
    ? ` Sessions in store: ${names.join(", ")}.`
    : "";
  help.textContent = `${help.dataset.base}${sessionLine}`;
  const sessionEl = $("session-help");
  if (sessionEl) sessionEl.textContent = sessionHelp || "";
}

function renderAlert(row) {
  const isSsid = row.match_kind === "directed_ssid" || row.protocol === "wifi_ssid";
  const el = document.createElement("article");
  el.className = `row list-row alert${isSsid ? " ssid" : ""}`;

  const main = document.createElement("div");
  main.className = "list-row-main";
  const ident = document.createElement("div");
  ident.className = "ident";
  if (isSsid) {
    const name = row.ssid || row.address;
    appendIdentWithHistory(ident, {
      kind: "ssid",
      key: name,
      primary: name ? ssidLink(name, {className: "ssid-link ident-link"}) : null,
    });
  } else {
    appendIdentWithHistory(ident, {kind: "mac", key: row.address});
  }
  main.append(ident);
  if (!isSsid) main.append(vendorLine(row));
  main.append(seenLine(row));
  const hist = historyLine(row);
  if (hist) main.append(hist);

  const detail = document.createElement("div");
  detail.className = "detail";
  if (isSsid) {
    const contrib = (row.contributor_vendors || []).map((c) => {
      const v = c.vendor ? ` (${c.vendor})` : "";
      return `${c.address}${v}`;
    }).join(", ") || (row.contributor_addresses || []).join(", ") || "no contributor MACs";
    detail.textContent = `directed SSID · ${row.observations} obs / ${row.time_buckets} buckets · ${Math.round(row.span_seconds || 0)}s · contributors: ${contrib}`;
  } else {
    const windowProbes = (row.directed_ssids || []).filter(Boolean);
    const prefix = `${row.protocol} · ${row.observations} obs / ${row.time_buckets} buckets · ${Math.round(row.span_seconds || 0)}s · probes: `;
    if (windowProbes.length) appendProbeNames(detail, windowProbes, prefix);
    else detail.textContent = `${prefix}no named probes`;
  }
  main.append(detail);
  main.append(probeDetailLine(row, isSsid));
  const plist = allProbesList(row);
  if (plist) main.append(plist);

  const side = document.createElement("div");
  side.className = "list-row-side";
  const badge = document.createElement("span");
  badge.className = "badge" + (row.geo_multi_location ? " geo" : "");
  badge.textContent = row.geo_label
    || (row.state || "alert").replaceAll("_", " ");
  side.append(badge);

  const actions = document.createElement("div");
  actions.className = "list-row-actions";
  if (isSsid) {
    actions.append(ignoreSsidButton(row.ssid || row.address));
    for (const mac of row.contributor_addresses || []) {
      actions.append(ignoreMacButton(mac, `Ignore ${mac}`));
    }
  } else {
    actions.append(ignoreMacButton(row.address));
  }
  side.append(actions);
  el.append(main, side);
  return el;
}

function probeDetailLine(row, isSsid) {
  const detail = document.createElement("div");
  detail.className = "detail probe-line";
  if (isSsid) {
    const contrib = (row.contributor_vendors || []).map((c) => {
      const v = c.vendor ? ` (${c.vendor})` : "";
      return `${c.address}${v}`;
    }).join(", ") || (row.contributor_addresses || []).join(", ") || "no contributor MACs";
    const all = (row.all_probe_names || []).filter(Boolean);
    if (all.length) {
      appendProbeNames(detail, all, `directed SSID · contributors: ${contrib} · contributor probe history: `);
    } else {
      detail.textContent = `directed SSID · contributors: ${contrib}`;
    }
  } else {
    const all = (row.all_probe_names || []).filter(Boolean);
    const windowProbes = (row.directed_ssids || []).filter(Boolean);
    if (all.length) {
      appendProbeNames(detail, all, "all probes: ");
    } else if (windowProbes.length) {
      appendProbeNames(detail, windowProbes, "probes (window): ");
    } else {
      detail.textContent = "all probes: (none recorded)";
    }
  }
  return detail;
}

function allProbesList(row) {
  const probes = row.all_probes || [];
  if (!probes.length) return null;
  const list = document.createElement("ul");
  list.className = "ssid-list";
  for (const item of probes) {
    const li = document.createElement("li");
    const name = item.ssid || "(unknown)";
    const who = item.address && item.address !== row.address ? `${item.address} · ` : "";
    if (item.ssid) {
      li.append(ssidLink(name, {className: "ssid-link ident"}));
      li.append(document.createTextNode(" "));
      li.append(historyLink("ssid", item.ssid));
      li.append(document.createTextNode(" "));
    } else {
      const span = document.createElement("span");
      span.className = "ident";
      span.textContent = name;
      li.append(span);
      li.append(document.createTextNode(" "));
    }
    const small = document.createElement("small");
    small.textContent = `${who}first ${when(item.first_seen)} · last ${when(item.last_seen)} · ${item.observations} hits`;
    li.append(small);
    list.append(li);
  }
  return list;
}

function renderRecent(row) {
  const isSsid = row.kind === "ssid" || row.match_kind === "directed_ssid";
  const el = document.createElement("article");
  el.className = `row list-row${isSsid ? " ssid" : ""}`;
  const main = document.createElement("div");
  main.className = "list-row-main";
  const ident = document.createElement("div");
  ident.className = "ident";
  if (isSsid) {
    const name = row.label || row.ssid || row.address;
    appendIdentWithHistory(ident, {
      kind: "ssid",
      key: name,
      primary: name ? ssidLink(name, {className: "ssid-link ident-link"}) : null,
    });
  } else {
    const macText = row.label && row.label !== row.address
      ? `${row.address} (${row.label})`
      : (row.label || row.address);
    appendIdentWithHistory(ident, {
      kind: "mac",
      key: row.address,
      primary: macText ? document.createTextNode(macText) : null,
    });
  }
  main.append(ident);
  if (!isSsid) main.append(vendorLine(row));
  main.append(seenLine(row));
  const hist = historyLine(row);
  if (hist) main.append(hist);
  const detail = document.createElement("div");
  detail.className = "detail";
  detail.textContent = `${row.state} · ${row.observations} obs / ${row.time_buckets} buckets`;
  main.append(detail);
  main.append(probeDetailLine(row, isSsid));
  const plist = allProbesList(row);
  if (plist) main.append(plist);

  const side = document.createElement("div");
  side.className = "list-row-side";
  const badge = document.createElement("span");
  badge.className = `badge${row.state === "observed" ? " obs" : ""}`;
  badge.textContent = isSsid ? "probe SSID" : "MAC";
  side.append(badge);

  const actions = document.createElement("div");
  actions.className = "list-row-actions";
  if (isSsid) {
    actions.append(ignoreSsidButton(row.ssid || row.label || row.address));
    for (const mac of row.contributor_addresses || []) {
      actions.append(ignoreMacButton(mac, `Ignore ${mac}`));
    }
  } else if (row.address) {
    actions.append(ignoreMacButton(row.address));
  }
  if (actions.childNodes.length) side.append(actions);
  el.append(main, side);
  return el;
}

function renderProbe(row) {
  // Reuse alert-style layout so probe names are unmistakable.
  return renderAlert(row);
}

function renderKnown(known, ssids) {
  const box = $("known-list");
  if (!box) return;
  box.replaceChildren();
  if ((!known || !known.length) && (!ssids || !ssids.length)) {
    box.innerHTML = `<p class="empty">Nothing ignored yet.</p>`;
    return;
  }
  for (const row of known || []) {
    const item = document.createElement("div");
    item.className = "ignore-item list-item";
    const vendor = row.vendor ? ` · ${esc(row.vendor)}` : "";
    item.innerHTML = `<span class="ignore-item-main">${esc(row.protocol)} ${esc(row.address)} <small>${esc(row.label || "")}${vendor}</small></span>`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "danger";
    btn.textContent = "Remove";
    btn.addEventListener("click", async () => {
      await api("/api/known", {
        method: "POST",
        body: JSON.stringify({action: "remove", protocol: row.protocol, address: row.address}),
      });
      await refresh();
    });
    item.append(btn);
    box.append(item);
  }
  for (const ssid of ssids || []) {
    const item = document.createElement("div");
    item.className = "ignore-item list-item";
    item.innerHTML = `<span class="ignore-item-main">ssid ${esc(ssid)} <small>UI filter only</small></span>`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "danger";
    btn.textContent = "Remove";
    btn.addEventListener("click", async () => {
      await api("/api/ignored-ssids", {
        method: "POST",
        body: JSON.stringify({action: "remove", ssid}),
      });
      await refresh();
    });
    item.append(btn);
    box.append(item);
  }
}

function fillSettings(cfg, {syncSort = false} = {}) {
  const form = $("settings-form");
  if (form) {
    form.window_seconds.value = cfg.window_seconds;
    form.bucket_seconds.value = cfg.bucket_seconds;
    form.min_buckets.value = cfg.min_buckets;
    form.min_span_seconds.value = cfg.min_span_seconds;
    form.ssid_recurrence.checked = !!cfg.ssid_recurrence;
  }
  // Never clobber the live sort dropdown from a poll unless explicitly syncing
  // (first load / after mode switch). Poll overwrite was snapping the select back.
  if (syncSort && cfg.sort) setSortSelect(cfg.sort);
}

let pending = false;
async function refresh({syncSort = false} = {}) {
  if (pending) {
    refreshQueued = true;
    return;
  }
  pending = true;
  const seq = ++refreshSeq;
  try {
    const sort = currentSort();
    const data = await api(`/api/overview?sort=${encodeURIComponent(sort)}`);
    if (seq !== refreshSeq) return; // newer request superseded this one
    $("error").hidden = true;
    servicePills(data.services);
    if (window.cytWifiStatus && data.wifi) window.cytWifiStatus.applyServer(data.wifi);
    if (window.cytGpsStatus && data.gps) window.cytGpsStatus.applyServer(data.gps);
    const storage = data.storage || {};
    const needsMode = !!data.needs_mode || !(data.mode && data.mode.id);
    const meta = $("meta");
    if (meta) {
      meta.innerHTML = `
      <span>Mode: <strong>${esc((data.mode && data.mode.id) || "not selected")}</strong></span>
      <span>Capture: <strong>${esc(needsMode ? "waiting for mode" : ({empty: "empty", stale: "stale", clock_ahead: "clock ahead", recent_observations: "live"}[storage.state] || storage.state))}</strong></span>
      <span>Alerts: <strong>${esc(data.alert_count)}</strong></span>
      <span>History flags: <strong>${esc(data.history_hits || 0)}</strong></span>
      <span>In window: <strong>${esc(data.observed_identifiers)}</strong></span>
      <span>Stored: <strong>${esc(storage.observations)}</strong></span>
      <span>Newest: ${esc(when(storage.newest_observed_at))}</span>`;
      if (data.mode && data.mode.ingest_session) {
        meta.innerHTML += `<span>Ingest session: <strong>${esc(data.mode.ingest_session)}</strong></span>`;
      }
    }

    // Keep the select on the sort this request used (or preferredSort), not a stale settings value.
    setSortSelect(preferredSort || data.sort || sort);
    renderModeTabs(data.modes, data.mode, data.clear_preview, needsMode);
    if (data.data_help && $("data-help")) {
      $("data-help").dataset.base = data.data_help;
      $("data-help").textContent = data.data_help;
    }
    renderSessions(data.sessions, data.session_help);

    const alerts = $("alerts");
    alerts.replaceChildren();
    for (const row of data.alerts || []) alerts.append(renderAlert(row));
    $("alerts-empty").hidden = (data.alerts || []).length > 0;

    const probes = $("probes");
    probes.replaceChildren();
    for (const row of data.probes || []) probes.append(renderProbe(row));
    $("probes-empty").hidden = (data.probes || []).length > 0;

    const recentHint = $("recent-hint");
    if (recentHint) {
      const rh = data.recent_hours != null ? data.recent_hours : (data.settings && data.settings.recent_hours);
      const rm = data.recent_minutes != null ? data.recent_minutes : (data.settings && data.settings.recent_minutes);
      const parts = [];
      if (rh != null) parts.push(`${rh}h`);
      if (rm != null && Number(rm) > 0) parts.push(`${rm}m`);
      const look = parts.length ? parts.join(" ") : "default";
      recentHint.innerHTML =
        `Display lookback <strong>${esc(look)}</strong> only (edit in <a href="/settings#sec-modes">Settings</a>) — does not change alerts. Same sort. Manage ignores on <a href="/ignore">Ignore list</a>.`;
    }
    const recent = $("recent");
    recent.replaceChildren();
    for (const row of data.recent || []) recent.append(renderRecent(row));

    fillSettings(data.settings || {}, {syncSort: syncSort && !preferredSort});
    if ($("known-list")) {
      const known = await api("/api/known");
      if (seq !== refreshSeq) return;
      renderKnown(known.known, known.ignored_ssids);
    }
    const manuf = data.manuf_source ? `OUI: ${data.manuf_source}` : "OUI: unavailable";
    const updated = $("updated");
    if (updated) updated.textContent = `Updated ${new Date().toLocaleTimeString()} · ${manuf} · sort ${currentSort()}`;
  } catch (err) {
    if (seq !== refreshSeq) return;
    $("error").hidden = false;
    $("error").textContent = `UI unavailable: ${err.message}`;
  } finally {
    pending = false;
    if (refreshQueued) {
      refreshQueued = false;
      refresh();
    }
  }
}

const knownForm = $("known-form");
if (knownForm) {
  knownForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const fd = new FormData(event.target);
    await api("/api/known", {
      method: "POST",
      body: JSON.stringify({
        action: "add",
        protocol: fd.get("protocol"),
        address: fd.get("address"),
        label: fd.get("label") || "",
      }),
    });
    event.target.reset();
    await refresh();
  });
}

const ssidForm = $("ssid-form");
if (ssidForm) {
  ssidForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const fd = new FormData(event.target);
    await api("/api/ignored-ssids", {
      method: "POST",
      body: JSON.stringify({action: "add", ssid: fd.get("ssid")}),
    });
    event.target.reset();
    await refresh();
  });
}

const settingsForm = $("settings-form");
if (settingsForm) {
  settingsForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const fd = new FormData(event.target);
    await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({
        window_seconds: Number(fd.get("window_seconds")),
        bucket_seconds: Number(fd.get("bucket_seconds")),
        min_buckets: Number(fd.get("min_buckets")),
        min_span_seconds: Number(fd.get("min_span_seconds")),
        ssid_recurrence: event.target.ssid_recurrence.checked,
        sort: currentSort(),
      }),
    });
    await refresh();
  });
}

$("sort").addEventListener("change", async () => {
  const next = $("sort").value;
  setSortSelect(next);
  try {
    await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({sort: next}),
    });
  } catch (_) { /* still refresh with preferred sort */ }
  await refresh();
});

const baselineBtn = $("baseline-btn");
if (baselineBtn) {
  baselineBtn.addEventListener("click", async () => {
    const btn = $("baseline-btn");
    const status = $("baseline-status");
    if (!confirm("Ignore all MACs and directed SSIDs currently in the analysis window? This writes the CYT known list.")) {
      return;
    }
    btn.disabled = true;
    if (status) {
      status.hidden = false;
      status.textContent = "Baselining…";
    }
    try {
      const result = await api("/api/baseline", {
        method: "POST",
        body: JSON.stringify({include_ssids: true}),
      });
      if (status) {
        status.textContent = `Ignored ${result.added_macs} MAC(s) and ${result.added_ssids} SSID(s).`;
      }
      await refresh();
    } catch (err) {
      if (status) status.textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  });
}

const ignoreAlertsBtn = $("ignore-alerts-btn");
if (ignoreAlertsBtn) {
  ignoreAlertsBtn.addEventListener("click", async () => {
    const btn = $("ignore-alerts-btn");
    const status = $("baseline-status");
    if (!confirm("Ignore only devices currently in Alerts (not the full Recent window)?")) {
      return;
    }
    btn.disabled = true;
    if (status) {
      status.hidden = false;
      status.textContent = "Ignoring alerts…";
    }
    try {
      const result = await api("/api/ignore-alerts", {
        method: "POST",
        body: JSON.stringify({include_ssids: true}),
      });
      if (status) {
        status.textContent = `Ignored ${result.added_macs} alert MAC(s) and ${result.added_ssids} SSID(s).`;
      }
      await refresh();
    } catch (err) {
      if (status) status.textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  });
}

async function runClear(scope) {
  const phraseEl = $("clear-phrase");
  const confirmEl = $("clear-confirm");
  if (!phraseEl || !confirmEl) return;
  const phrase = phraseEl.textContent.trim();
  const typed = confirmEl.value.trim();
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
  if (status) {
    status.hidden = false;
    status.textContent = "Clearing…";
  }
  const sessionBtn = $("clear-session-btn");
  const allBtn = $("clear-all-btn");
  if (sessionBtn) sessionBtn.disabled = true;
  if (allBtn) allBtn.disabled = true;
  try {
    const result = await api("/api/travel/clear", {
      method: "POST",
      body: JSON.stringify({scope, confirm: typed}),
    });
    if (status) {
      status.textContent =
        `Deleted ${result.deleted_observations} observations, ${result.deleted_sources} sources, ` +
        `${(result.deleted_files || []).length} files.` +
        (result.new_travel_session ? ` New travel session: ${result.new_travel_session}.` : "");
    }
    confirmEl.value = "";
    await refresh();
  } catch (err) {
    if (status) status.textContent = err.message;
  } finally {
    if (sessionBtn) sessionBtn.disabled = false;
    if (allBtn) allBtn.disabled = false;
  }
}

const clearSessionBtn = $("clear-session-btn");
const clearAllBtn = $("clear-all-btn");
if (clearSessionBtn) clearSessionBtn.addEventListener("click", () => runClear("session"));
if (clearAllBtn) clearAllBtn.addEventListener("click", () => runClear("all"));

const geoMilesSave = $("geo-miles-save");
if (geoMilesSave) {
  geoMilesSave.addEventListener("click", async () => {
    const input = $("geo-miles");
    const status = $("geo-miles-status");
    const miles = Number(input && input.value);
    if (!Number.isFinite(miles) || miles < 1 || miles > 500) {
      if (status) {
        status.hidden = false;
        status.textContent = "Enter 1–500 miles.";
      }
      return;
    }
    geoMilesSave.disabled = true;
    try {
      await api("/api/settings", {
        method: "POST",
        body: JSON.stringify({mobile_geo_separation_miles: miles}),
      });
      if (status) {
        status.hidden = false;
        status.textContent = `Saved: ${miles} mi (≥2 places this far apart).`;
      }
      await refresh({syncSort: true});
    } catch (err) {
      if (status) {
        status.hidden = false;
        status.textContent = err.message;
      }
    } finally {
      geoMilesSave.disabled = false;
    }
  });
}

// First paint: adopt saved sort from settings once, then poll without clobbering.
(async () => {
  try {
    const cfg = await api("/api/settings");
    if (cfg && cfg.sort) setSortSelect(cfg.sort);
  } catch (_) { /* use HTML default */ }
  await refresh({syncSort: true});
})();
setInterval(() => refresh(), 5000);
