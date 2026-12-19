"use strict";

const $ = (id) => document.getElementById(id);

function esc(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => (
    {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]
  ));
}

function when(seconds) {
  if (seconds == null) return "—";
  return new Date(Number(seconds) * 1000).toLocaleString();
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

function toast(msg) {
  const el = $("toast");
  if (!el) return;
  el.hidden = !msg;
  el.textContent = msg || "";
}

function showError(err) {
  const el = $("error");
  if (!el) return;
  if (!err) {
    el.hidden = true;
    el.textContent = "";
    return;
  }
  el.hidden = false;
  el.textContent = err.message || String(err);
}

function renderStatus(state) {
  const box = $("survey-status");
  if (!box) return;
  const caseName = (state.active_case && state.active_case.name) || "—";
  const siteName = (state.active_site && state.active_site.name) || "—";
  const site = state.active_site || {};
  const locParts = [];
  if (site.lat != null && site.lon != null) {
    locParts.push(`GPS ${Number(site.lat).toFixed(5)}, ${Number(site.lon).toFixed(5)}`);
  }
  if (site.address) locParts.push(site.address);
  const loc = locParts.join(" · ") || "no location yet";
  const run = state.active_run;
  box.innerHTML = `
    <p><strong>${esc(state.scanning ? "Scanning" : "Idle")}</strong> · ${esc(state.gate_message || "")}</p>
    <p>Case: <strong>${esc(caseName)}</strong> · Site: <strong>${esc(siteName)}</strong></p>
    <p class="hint">Location: ${esc(loc)} (${esc(site.gps_source || "none")})</p>
    ${run ? `<p class="hint">Run session: <code>${esc(run.session)}</code> · started ${esc(when(run.started_at))}</p>` : ""}
  `;
  const startBtn = $("survey-start-btn");
  const stopBtn = $("survey-stop-btn");
  if (startBtn) startBtn.disabled = !state.can_scan;
  if (stopBtn) stopBtn.disabled = !state.scanning;

  const gpsLine = $("site-gps-line");
  if (gpsLine && state.gps) {
    gpsLine.textContent = state.gps.available
      ? `Hardware GPS available (${Number(state.gps.lat).toFixed(5)}, ${Number(state.gps.lon).toFixed(5)})`
      : (state.gps.note || "No recent hardware GPS — address optional");
  }
}

function renderCases(state) {
  const box = $("case-list");
  if (!box) return;
  box.replaceChildren();
  const cases = state.cases || [];
  if (!cases.length) {
    box.innerHTML = `<p class="empty">No cases yet — create one above.</p>`;
    return;
  }
  for (const c of cases) {
    const row = document.createElement("div");
    row.className = `list-item${c.id === state.active_case_id ? " active-pick" : ""}`;
    row.innerHTML = `<span class="ignore-item-main"><strong>${esc(c.name)}</strong> <small>${c.site_count || 0} site(s)</small></span>`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = c.id === state.active_case_id ? "Selected" : "Select";
    btn.disabled = c.id === state.active_case_id || !!state.scanning;
    btn.addEventListener("click", async () => {
      try {
        showError(null);
        await api("/api/survey/case", {
          method: "POST",
          body: JSON.stringify({action: "select", case_id: c.id}),
        });
        await refresh();
      } catch (err) {
        showError(err);
      }
    });
    row.append(btn);
    box.append(row);
  }
}

function renderSites(state) {
  const box = $("site-list");
  const label = $("site-case-label");
  if (label) {
    label.textContent = state.active_case ? `· ${state.active_case.name}` : "· select a case first";
  }
  if (!box) return;
  box.replaceChildren();
  const sites = (state.active_case && state.active_case.sites) || [];
  if (!state.active_case) {
    box.innerHTML = `<p class="empty">Select or create a case first.</p>`;
    return;
  }
  if (!sites.length) {
    box.innerHTML = `<p class="empty">No sites in this case yet.</p>`;
    return;
  }
  for (const s of sites) {
    const row = document.createElement("div");
    row.className = `list-item${s.id === state.active_site_id ? " active-pick" : ""}`;
    const loc = s.address
      || (s.lat != null ? `${Number(s.lat).toFixed(5)}, ${Number(s.lon).toFixed(5)}` : "no location");
    row.innerHTML =
      `<span class="ignore-item-main"><strong>${esc(s.name)}</strong> ` +
      `<small>${esc(loc)} · ${s.run_count || 0} run(s)</small></span>`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = s.id === state.active_site_id ? "Selected" : "Select";
    btn.disabled = s.id === state.active_site_id || !!state.scanning;
    btn.addEventListener("click", async () => {
      try {
        showError(null);
        await api("/api/survey/site", {
          method: "POST",
          body: JSON.stringify({
            action: "select",
            case_id: state.active_case_id,
            site_id: s.id,
          }),
        });
        await refresh();
      } catch (err) {
        showError(err);
      }
    });
    row.append(btn);
    box.append(row);
  }
}

function factorRow(item) {
  const el = document.createElement("article");
  el.className = "row list-row";
  const sites = (item.sites || []).map((s) => s.site_name || s.site_id).join(", ");
  el.innerHTML =
    `<div class="list-row-main">` +
    `<div class="ident">${esc(item.key)}</div>` +
    `<div class="detail">${esc(item.kind)} · ${item.site_count} site(s) · ${item.observations} obs · ${esc(sites)}</div>` +
    `<div class="detail band-line">${esc((window.cytBand && window.cytBand.label(item)) || item.band_label || "band unknown")}</div>` +
    `</div>` +
    `<div class="list-row-side"><span class="badge">${esc(item.kind === "ssid" ? "probe SSID" : "MAC")}</span></div>`;
  return el;
}

function renderCompare(data) {
  const summary = $("compare-summary");
  const note = $("compare-note");
  if (note && data.note) note.textContent = data.note;
  if (summary) {
    if (!data.case) {
      summary.innerHTML = `<p class="empty">Select a case to compare.</p>`;
    } else {
      summary.innerHTML =
        `<p><strong>${esc(data.case.name)}</strong> · ${data.site_count} site(s) · ` +
        `${data.shared_count} shared · ${data.unique_count} unique</p>`;
    }
  }
  const sharedBox = $("compare-shared");
  const uniqueBox = $("compare-unique");
  sharedBox.replaceChildren();
  uniqueBox.replaceChildren();
  for (const item of data.shared || []) sharedBox.append(factorRow(item));
  for (const item of data.unique || []) uniqueBox.append(factorRow(item));
  $("compare-shared-empty").hidden = (data.shared || []).length > 0;
  $("compare-unique-empty").hidden = (data.unique || []).length > 0;
}

async function refresh() {
  try {
    showError(null);
    const state = await api("/api/survey");
    renderStatus(state);
    renderCases(state);
    renderSites(state);
    if (state.active_case_id) {
      try {
        const compare = await api(`/api/survey/compare?case_id=${encodeURIComponent(state.active_case_id)}`);
        renderCompare(compare);
      } catch (err) {
        renderCompare({case: state.active_case, site_count: 0, shared: [], unique: [], shared_count: 0, unique_count: 0, note: err.message});
      }
    } else {
      renderCompare({case: null, site_count: 0, shared: [], unique: [], shared_count: 0, unique_count: 0});
    }
  } catch (err) {
    showError(err);
  }
}

$("case-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    showError(null);
    const name = $("case-name").value.trim();
    await api("/api/survey/case", {method: "POST", body: JSON.stringify({action: "create", name})});
    $("case-name").value = "";
    toast("Case created");
    await refresh();
  } catch (err) {
    showError(err);
  }
});

$("site-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    showError(null);
    const state = await api("/api/survey");
    if (!state.active_case_id) throw new Error("select or create a case first");
    await api("/api/survey/site", {
      method: "POST",
      body: JSON.stringify({
        action: "create",
        case_id: state.active_case_id,
        name: $("site-name").value.trim(),
        address: $("site-address").value.trim(),
      }),
    });
    $("site-name").value = "";
    $("site-address").value = "";
    toast("Site created");
    await refresh();
  } catch (err) {
    showError(err);
  }
});

$("survey-start-btn").addEventListener("click", async () => {
  try {
    showError(null);
    const address = ($("site-address") && $("site-address").value.trim()) || undefined;
    const result = await api("/api/survey/scan/start", {
      method: "POST",
      body: JSON.stringify(address ? {address} : {}),
    });
    toast(`Scanning · session ${result.started && result.started.session}`);
    await refresh();
  } catch (err) {
    showError(err);
  }
});

$("survey-stop-btn").addEventListener("click", async () => {
  try {
    showError(null);
    await api("/api/survey/scan/stop", {method: "POST", body: "{}"});
    toast("Site run ended — capture stopped");
    await refresh();
  } catch (err) {
    showError(err);
  }
});

$("compare-refresh").addEventListener("click", () => refresh());

refresh();
setInterval(refresh, 8000);
