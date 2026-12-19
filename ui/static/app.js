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

/** Display-only list clear watermarks (unix seconds). Hide rows with last_seen <= watermark.
 *  Does not wipe logs, observation DB, or alert/HOME digest stores. */
const DISPLAY_CLEAR_KEYS = {
  alerts: "cyt-display-clear-alerts",
  recent: "cyt-display-clear-recent",
  probes: "cyt-display-clear-probes",
  lingerers: "cyt-display-clear-lingerers",
};

/** Sticky tagged alerts (browser-local). Survive Live Activity hold-window drops;
 *  dismissed only by Clear Alerts watermark (same as other alert rows). */
const STICKY_TAGGED_ALERTS_KEY = "cyt-sticky-tagged-alerts";

/** Detection-period observation count that parks a row in Lingerers (HOME/TRAVEL display only).
 *  Uses window/period obs — not lifetime store totals. Hard floor: ≥100. */
const LINGERER_MIN_OBS = 100;

/** Live Activity lookback seconds from last overview (default 60). */
let liveActivityPeriodSeconds = 60;
/** Active Live Capture tab: live | alerts | lingerers */
let activeLiveTab = "live";
/** Tagged alert keys from previous refresh — used to auto-switch on new tagged hits. */
let prevTaggedAlertKeys = new Set();
let liveTabsBound = false;

function displayClearAt(list) {
  const key = DISPLAY_CLEAR_KEYS[list];
  if (!key) return 0;
  const raw = Number(localStorage.getItem(key) || 0);
  return Number.isFinite(raw) && raw > 0 ? raw : 0;
}

function setDisplayClearAt(list, atSeconds) {
  const key = DISPLAY_CLEAR_KEYS[list];
  if (!key) return;
  localStorage.setItem(key, String(atSeconds));
}

function rowLastSeen(row) {
  const v = row.last_seen ?? row.last_observed_at ?? row.window_last_seen;
  const n = Number(v);
  return Number.isFinite(n) ? n : 0;
}

function filterDisplayCleared(rows, list) {
  const cut = displayClearAt(list);
  if (!cut) return rows || [];
  return (rows || []).filter((row) => rowLastSeen(row) > cut);
}

function loadStickyTaggedAlerts() {
  try {
    const raw = localStorage.getItem(STICKY_TAGGED_ALERTS_KEY);
    if (!raw) return {};
    const data = JSON.parse(raw);
    return data && typeof data === "object" && !Array.isArray(data) ? data : {};
  } catch (_) {
    return {};
  }
}

function saveStickyTaggedAlerts(map) {
  try {
    localStorage.setItem(STICKY_TAGGED_ALERTS_KEY, JSON.stringify(map || {}));
  } catch (_) { /* quota / private mode */ }
}

/** Merge live tagged alerts into sticky store; drop sticky rows dismissed by Clear watermark. */
function mergeStickyTaggedAlerts(serverAlerts) {
  const sticky = loadStickyTaggedAlerts();
  const cut = displayClearAt("alerts");
  for (const row of serverAlerts || []) {
    if (!isTaggedAlertRow(row)) continue;
    const key = rowIdentKey(row);
    if (!key || key.endsWith(":")) continue;
    const prev = sticky[key];
    const ls = rowLastSeen(row);
    if (!prev || ls >= rowLastSeen(prev)) {
      sticky[key] = {
        ...row,
        alert_source: "tag",
        state: "tagged",
        sticky_tagged: true,
      };
    }
  }
  // Prune entries already dismissed by Clear Alerts (won't show until seen again).
  if (cut > 0) {
    for (const key of Object.keys(sticky)) {
      if (rowLastSeen(sticky[key]) <= cut) delete sticky[key];
    }
  }
  saveStickyTaggedAlerts(sticky);
  return Object.values(sticky);
}

/** Alerts list: non-tagged from server + sticky tagged (until Clear Alerts). */
function mergeAlertsWithStickyTagged(serverAlerts) {
  const stickyTagged = mergeStickyTaggedAlerts(serverAlerts);
  const taggedKeys = new Set(
    stickyTagged.map(rowIdentKey).filter((k) => k && !k.endsWith(":")),
  );
  const out = [...stickyTagged];
  for (const row of serverAlerts || []) {
    if (isTaggedAlertRow(row)) continue; // already in sticky
    const key = rowIdentKey(row);
    if (taggedKeys.has(key)) continue; // tagged sticky wins over digest for same id
    out.push(row);
  }
  return out;
}

function clearDisplayList(list) {
  const now = Date.now() / 1000;
  if (list === "alerts") {
    // Clear Alerts: dismiss current alert rows until those devices are seen again.
    setDisplayClearAt(list, now);
    // Drop sticky tagged alerts that this clear dismisses.
    const sticky = loadStickyTaggedAlerts();
    let changed = false;
    for (const key of Object.keys(sticky)) {
      if (rowLastSeen(sticky[key]) <= now) {
        delete sticky[key];
        changed = true;
      }
    }
    if (changed) saveStickyTaggedAlerts(sticky);
  } else {
    // Live Activity / Lingerers: only drop rows with no obs longer than the
    // Live Activity period. Still-detected devices (last_seen within the period) stay.
    const period = Math.max(60, Number(liveActivityPeriodSeconds) || 60);
    const cut = now - period;
    setDisplayClearAt(list, cut);
    // Merged Live Activity list shares one clear across former recent+probes keys.
    if (list === "recent") setDisplayClearAt("probes", cut);
  }
  refresh();
}

function mergeLiveActivityRows(recentRows, probeRows) {
  /** One Live Activity list: MACs + probe SSIDs, deduped by ident, newest last_seen wins. */
  const byKey = new Map();
  for (const row of [...(recentRows || []), ...(probeRows || [])]) {
    if (!row) continue;
    const key = rowIdentKey(row);
    if (!key || key.endsWith(":")) continue;
    const prev = byKey.get(key);
    if (!prev || rowLastSeen(row) >= rowLastSeen(prev)) byKey.set(key, row);
  }
  const rows = [...byKey.values()];
  const sort = currentSort();
  if (sort === "most_seen") {
    rows.sort((a, b) => (rowPeriodObs(b) - rowPeriodObs(a)) || (rowLastSeen(b) - rowLastSeen(a)));
  } else if (sort === "first_seen") {
    rows.sort((a, b) => (Number(a.first_seen || a.first_observed_at || 0) - Number(b.first_seen || b.first_observed_at || 0)));
  } else if (sort === "buckets") {
    rows.sort((a, b) => ((b.time_buckets || 0) - (a.time_buckets || 0)) || (rowPeriodObs(b) - rowPeriodObs(a)));
  } else {
    rows.sort((a, b) => rowLastSeen(b) - rowLastSeen(a));
  }
  return rows;
}

function rowIdentKey(row) {
  const isSsid = row.kind === "ssid" || row.match_kind === "directed_ssid" || row.protocol === "wifi_ssid";
  if (isSsid) return `ssid:${row.ssid || row.label || row.address || ""}`;
  return `mac:${(row.address || "").toUpperCase()}`;
}

function rowPeriodObs(row) {
  const period = Number(row.window_observations);
  if (Number.isFinite(period) && period >= 0) return period;
  return Number(row.observations || 0);
}

function isLingererRow(row) {
  return rowPeriodObs(row) >= LINGERER_MIN_OBS;
}

function lingerersEnabled(mode) {
  const id = mode && mode.id;
  return id === "HOME" || id === "TRAVEL";
}

function collectLingerers(recentRows, probeRows) {
  const byKey = new Map();
  for (const row of [...(probeRows || []), ...(recentRows || [])]) {
    if (!isLingererRow(row)) continue;
    const key = rowIdentKey(row);
    if (!key.endsWith(":") && !byKey.has(key)) byKey.set(key, row);
  }
  return [...byKey.values()];
}

function withoutParkedKeys(rows, parkedKeys) {
  if (!parkedKeys || !parkedKeys.size) return rows || [];
  return (rows || []).filter((row) => !parkedKeys.has(rowIdentKey(row)));
}

function appendClassifiedRows(container, rows) {
  if (!container) return;
  container.replaceChildren();
  for (const row of rows) {
    const isSsid = row.kind === "ssid" || row.match_kind === "directed_ssid" || row.protocol === "wifi_ssid";
    container.append(isSsid ? renderProbe(row) : renderRecent(row));
  }
}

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

function tagMacButton(mac, label) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.textContent = "Tag MAC";
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    try {
      await api("/api/tags", {
        method: "POST",
        body: JSON.stringify({
          action: "add",
          kind: "mac",
          key: mac,
          label: label && label !== mac ? label : "",
        }),
      });
      await refresh();
    } catch (err) {
      alert(err.message);
      btn.disabled = false;
    }
  });
  return btn;
}

function tagSsidButton(ssid) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.textContent = "Tag SSID";
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    try {
      await api("/api/tags", {
        method: "POST",
        body: JSON.stringify({action: "add", kind: "ssid", key: ssid}),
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

function renderSurveyChrome(selected, survey, surveyGate) {
  const isSurvey = !!(selected && selected.id === "SITE_SURVEY");
  const navBox = $("survey-nav-box");
  if (navBox) navBox.hidden = !isSurvey;
  const sGate = $("survey-gate");
  if (sGate) sGate.hidden = !surveyGate;
  const msg = $("survey-gate-msg");
  if (msg && survey) msg.textContent = survey.gate_message || msg.textContent;
  const navStatus = $("survey-nav-status");
  if (navStatus && survey) {
    const caseName = (survey.active_case && survey.active_case.name) || "no case";
    const siteName = (survey.active_site && survey.active_site.name) || "no site";
    navStatus.textContent = survey.scanning
      ? `Scanning · ${caseName} / ${siteName}`
      : `${caseName} / ${siteName} · ${survey.gate_message || ""}`;
  }
  const canStart = !!(survey && survey.can_scan);
  const scanning = !!(survey && survey.scanning);
  for (const id of ["survey-nav-start", "survey-live-start"]) {
    const btn = $(id);
    if (!btn) continue;
    btn.hidden = !isSurvey || scanning;
    btn.disabled = !canStart;
  }
  for (const id of ["survey-nav-stop", "survey-live-stop"]) {
    const btn = $(id);
    if (!btn) continue;
    btn.hidden = !isSurvey || !scanning;
    btn.disabled = !scanning;
  }
}

async function surveyStartFromLive() {
  try {
    await api("/api/survey/scan/start", {method: "POST", body: "{}"});
    await refresh({syncSort: true});
  } catch (err) {
    alert(err.message);
  }
}

async function surveyStopFromLive() {
  try {
    await api("/api/survey/scan/stop", {method: "POST", body: "{}"});
    await refresh({syncSort: true});
  } catch (err) {
    alert(err.message);
  }
}

function paintModeChrome(selectedId) {
  if (window.cytSetHeaderMode) window.cytSetHeaderMode(selectedId || "");
  const box = $("mode-tabs");
  if (!box) return;
  for (const btn of box.querySelectorAll("button")) {
    const id = btn.dataset.modeId || btn.textContent;
    const on = id === selectedId;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    btn.disabled = false;
  }
}

function renderModeTabs(modes, selected, clearPreview, needsMode, surveyGate, survey) {
  const box = $("mode-tabs");
  if (!box) return;
  box.replaceChildren();
  const gate = $("mode-gate");
  if (gate) gate.hidden = !needsMode;
  renderSurveyChrome(selected, survey || (selected && selected.survey), surveyGate);
  paintModeChrome(selected && selected.id);
  for (const mode of modes || []) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.dataset.modeId = mode.id;
    btn.textContent = mode.tab || mode.id;
    btn.title = mode.label || mode.id;
    btn.className = mode.id === (selected && selected.id) ? "active" : "";
    btn.setAttribute("aria-pressed", mode.id === (selected && selected.id) ? "true" : "false");
    btn.addEventListener("click", async () => {
      // Always close the side menu on a mode click (even if already selected).
      if (window.cytCloseNav) window.cytCloseNav();
      else document.body.classList.remove("nav-open");
      if (mode.id === (selected && selected.id)) return;
      // Optimistic UI: show the new mode immediately; do not wait on overview rebuild.
      paintModeChrome(mode.id);
      btn.disabled = true;
      try {
        const result = await api("/api/mode", {method: "POST", body: JSON.stringify({mode: mode.id})});
        // Mode presets include a default sort — adopt it explicitly.
        if (result && result.sort) setSortSelect(result.sort);
        else if (result && result.mode_info && result.mode_info.preset) {
          setSortSelect(result.mode_info.preset.sort);
        }
        paintModeChrome((result && result.mode) || mode.id);
        // Background refresh — mode already applied; lists catch up without blocking the click.
        refresh({syncSort: true});
      } catch (err) {
        alert(err.message);
        paintModeChrome(selected && selected.id);
      } finally {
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
      title.textContent = `${mode.label || mode.id}: `;
      block.append(title);
      block.append(document.createTextNode(mode.blurb || ""));
      blurbs.append(block);
    }
  }
  const showBaseline = !!(selected && selected.show_baseline) && !needsMode && !(selected && selected.id === "SITE_SURVEY");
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
  const isTagged = row.alert_source === "tag" || row.state === "tagged";
  const el = document.createElement("article");
  el.className = `row list-row alert${isSsid ? " ssid" : ""}${isTagged ? " tagged-alert" : ""}`;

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
  if (window.cytBand) window.cytBand.append(main, row);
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
  badge.className = "badge"
    + (row.geo_multi_location ? " geo" : "")
    + (isTagged ? " tag" : "");
  badge.textContent = isTagged
    ? "tagged"
    : (row.geo_label || (row.state || "alert").replaceAll("_", " "));
  side.append(badge);

  const actions = document.createElement("div");
  actions.className = "list-row-actions";
  if (isSsid) {
    actions.append(ignoreSsidButton(row.ssid || row.address));
    actions.append(tagSsidButton(row.ssid || row.address));
    for (const mac of row.contributor_addresses || []) {
      actions.append(ignoreMacButton(mac, `Ignore ${mac}`));
      actions.append(tagMacButton(mac));
    }
  } else {
    actions.append(ignoreMacButton(row.address));
    actions.append(tagMacButton(row.address, row.label));
  }
  side.append(actions);
  el.append(main, side);
  return el;
}

function isTaggedAlertRow(row) {
  return !!(row && (row.alert_source === "tag" || row.state === "tagged"));
}

function sortAlertsTaggedFirst(rows) {
  const tagged = [];
  const rest = [];
  for (const row of rows || []) {
    if (isTaggedAlertRow(row)) tagged.push(row);
    else rest.push(row);
  }
  tagged.sort((a, b) => rowLastSeen(b) - rowLastSeen(a));
  return [...tagged, ...rest];
}

function setLiveTab(tabId, {user = false} = {}) {
  const id = tabId === "alerts" || tabId === "lingerers" ? tabId : "live";
  activeLiveTab = id;
  if (user) {
    try { sessionStorage.setItem("cyt-live-tab", id); } catch (_) { /* ignore */ }
  }
  for (const btn of document.querySelectorAll(".live-tab")) {
    const on = btn.dataset.tab === id;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  }
  for (const panel of document.querySelectorAll(".live-panel")) {
    const match = panel.id === `panel-${id}`;
    panel.hidden = !match;
  }
}

function bindLiveTabs() {
  if (liveTabsBound) return;
  const tabs = $("live-tabs");
  if (!tabs) return;
  liveTabsBound = true;
  try {
    const saved = sessionStorage.getItem("cyt-live-tab");
    if (saved === "alerts" || saved === "lingerers" || saved === "live") activeLiveTab = saved;
  } catch (_) { /* ignore */ }
  tabs.addEventListener("click", (ev) => {
    const btn = ev.target.closest(".live-tab");
    if (!btn || !tabs.contains(btn)) return;
    setLiveTab(btn.dataset.tab || "live", {user: true});
  });
  setLiveTab(activeLiveTab);
}

function setTabCount(tabId, count) {
  const el = $(`tab-count-${tabId}`);
  if (el) el.textContent = String(count);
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
  const isKnown = !!(row.known || row.ignored);
  const el = document.createElement("article");
  el.className = `row list-row${isSsid ? " ssid" : ""}${isKnown ? " ignored" : ""}`;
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
  if (window.cytBand) window.cytBand.append(main, row);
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
  if (isKnown) {
    badge.className = "badge status-badge-ignored";
    badge.textContent = "known";
  } else {
    badge.className = `badge${row.state === "observed" ? " obs" : ""}`;
    badge.textContent = isSsid ? "probe SSID" : "MAC";
  }
  side.append(badge);

  const actions = document.createElement("div");
  actions.className = "list-row-actions";
  // Always show Ignore (and Tag) — known/baselined rows stay visible after the
  // presence fix, but Ignore must remain available on Live Activity + Lingerers.
  if (isSsid) {
    actions.append(ignoreSsidButton(row.ssid || row.label || row.address));
    actions.append(tagSsidButton(row.ssid || row.label || row.address));
    for (const mac of row.contributor_addresses || []) {
      actions.append(ignoreMacButton(mac, `Ignore ${mac}`));
      actions.append(tagMacButton(mac));
    }
  } else if (row.address) {
    actions.append(ignoreMacButton(row.address));
    actions.append(tagMacButton(row.address, row.label));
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
    const band = esc((window.cytBand && window.cytBand.label(row)) || row.band_label || "band unknown");
    item.innerHTML = `<span class="ignore-item-main">${esc(row.protocol)} ${esc(row.address)} <small>${esc(row.label || "")}${vendor}</small> · ${band}</span>`;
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
    const surveyGate = !!data.survey_gate;
    renderModeTabs(data.modes, data.mode, data.clear_preview, needsMode, surveyGate, data.survey);
    paintModeChrome(data.mode && data.mode.id);
    if (data.data_help && $("data-help")) {
      $("data-help").dataset.base = data.data_help;
      $("data-help").textContent = data.data_help;
    }
    renderSessions(data.sessions, data.session_help);
    bindLiveTabs();

    const rawAlerts = data.alerts || [];
    // Tagged alerts stick in this browser until Clear Alerts — not tied to Live hold window.
    const mergedAlerts = mergeAlertsWithStickyTagged(rawAlerts);
    const alertRows = sortAlertsTaggedFirst(filterDisplayCleared(mergedAlerts, "alerts"));
    const taggedNow = new Set(
      alertRows.filter(isTaggedAlertRow).map(rowIdentKey).filter((k) => k && !k.endsWith(":")),
    );
    let autoSwitchTagged = false;
    for (const key of taggedNow) {
      if (!prevTaggedAlertKeys.has(key)) {
        autoSwitchTagged = true;
        break;
      }
    }
    prevTaggedAlertKeys = taggedNow;
    if (autoSwitchTagged) setLiveTab("alerts");

    const alerts = $("alerts");
    if (alerts) {
      alerts.replaceChildren();
      for (const row of alertRows) alerts.append(renderAlert(row));
    }
    const alertsEmpty = $("alerts-empty");
    if (alertsEmpty) {
      alertsEmpty.hidden = alertRows.length > 0;
      alertsEmpty.textContent = "No recurring alerts right now.";
    }
    const homeRefreshBtn = $("home-alerts-refresh-btn");
    const modeId = data.mode && data.mode.id;
    if (homeRefreshBtn) homeRefreshBtn.hidden = modeId !== "HOME";

    const rh = data.recent_hours != null ? data.recent_hours : (data.settings && data.settings.recent_hours);
    const rm = data.recent_minutes != null ? data.recent_minutes : (data.settings && data.settings.recent_minutes);
    const recentSecs = Number(data.recent_window_seconds);
    if (Number.isFinite(recentSecs) && recentSecs >= 60) {
      liveActivityPeriodSeconds = recentSecs;
    } else {
      const h = Number(rh) || 0;
      const m = Number(rm);
      liveActivityPeriodSeconds = Math.max(60, h * 3600 + (Number.isFinite(m) ? m : 1) * 60);
    }
    const useHomeTravel = lingerersEnabled(data.mode) && !needsMode && !data.survey_gate;
    let parkedKeys = new Set();
    let lingerRows = [];
    let rawLingerers = [];
    if (useHomeTravel) {
      rawLingerers = collectLingerers(data.recent || [], data.probes || []);
      lingerRows = filterDisplayCleared(rawLingerers, "lingerers");
      parkedKeys = new Set(rawLingerers.map(rowIdentKey));
    }
    appendClassifiedRows($("lingerers"), lingerRows);
    const lingerEmpty = $("lingerers-empty");
    if (lingerEmpty) {
      lingerEmpty.hidden = lingerRows.length > 0;
      lingerEmpty.textContent = "None Detected";
    }

    const mergedRaw = mergeLiveActivityRows(data.recent || [], data.probes || []);
    const recentRows = withoutParkedKeys(
      filterDisplayCleared(mergedRaw, "recent"),
      useHomeTravel ? parkedKeys : null,
    );
    const recent = $("recent");
    if (recent) {
      recent.replaceChildren();
      for (const row of recentRows) recent.append(renderRecent(row));
    }
    const recentEmpty = $("recent-empty");
    if (recentEmpty) {
      recentEmpty.hidden = recentRows.length > 0;
      if (!recentRows.length && mergedRaw.length > 0) {
        recentEmpty.textContent = useHomeTravel
          ? "No live activity here (lingerers parked, or stale rows cleared)."
          : "Stale rows cleared — still-detected MACs/SSIDs stay; new sightings appear here.";
      } else {
        recentEmpty.textContent = "No live activity in the lookback window.";
      }
    }

    setTabCount("live", recentRows.length);
    setTabCount("alerts", alertRows.length);
    setTabCount("lingerers", lingerRows.length);
    setLiveTab(activeLiveTab);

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

const alertsClearBtn = $("alerts-clear-btn");
const homeAlertsRefreshBtn = $("home-alerts-refresh-btn");
const recentClearBtn = $("recent-clear-btn");
const lingerersClearBtn = $("lingerers-clear-btn");
if (alertsClearBtn) {
  alertsClearBtn.addEventListener("click", () => clearDisplayList("alerts"));
}
if (homeAlertsRefreshBtn) {
  homeAlertsRefreshBtn.addEventListener("click", async () => {
    const btn = homeAlertsRefreshBtn;
    const prev = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Checking…";
    try {
      const before = await api("/api/home-alerts");
      const beforeAt = before.evaluated_at || before.generated_at || 0;
      const started = await api("/api/home-alerts/refresh", {
        method: "POST",
        body: JSON.stringify({}),
      });
      if (started.status === "busy") {
        btn.textContent = "Already running…";
      }
      // Poll store until evaluate finishes — does not hold the overview lock.
      const deadline = Date.now() + 120000;
      while (Date.now() < deadline) {
        await new Promise((r) => setTimeout(r, 1500));
        const st = await api("/api/home-alerts");
        const running = st.refresh && st.refresh.running;
        const at = st.evaluated_at || st.generated_at || 0;
        if (!running && Number(at) > Number(beforeAt)) break;
        if (!running && started.status === "busy" && st.refresh && st.refresh.finished_at) break;
      }
      await refresh();
    } catch (err) {
      alert(err.message || String(err));
    } finally {
      btn.disabled = false;
      btn.textContent = prev || "Check alerts now";
    }
  });
}
if (recentClearBtn) {
  recentClearBtn.addEventListener("click", () => clearDisplayList("recent"));
}
if (lingerersClearBtn) {
  lingerersClearBtn.addEventListener("click", () => clearDisplayList("lingerers"));
}

for (const id of ["survey-nav-start", "survey-live-start"]) {
  const btn = $(id);
  if (btn) btn.addEventListener("click", () => surveyStartFromLive());
}
for (const id of ["survey-nav-stop", "survey-live-stop"]) {
  const btn = $(id);
  if (btn) btn.addEventListener("click", () => surveyStopFromLive());
}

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
