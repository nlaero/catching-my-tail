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
  const el = isError ? $("error") : $("toast");
  const other = isError ? $("toast") : $("error");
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

function paintList(known, ignoredSsids, ignoredSsidRows) {
  const box = $("known-list");
  const count = $("ignore-count");
  const removeAll = $("remove-all-btn");
  if (!box) return;
  box.replaceChildren();
  const macs = known || [];
  const ssids = ignoredSsids || [];
  const total = macs.length + ssids.length;
  if (count) {
    count.textContent = total
      ? `${macs.length} MAC(s) · ${ssids.length} SSID(s)`
      : "Nothing ignored yet.";
  }
  if (removeAll) removeAll.disabled = total === 0;

  if (!total) {
    box.innerHTML = `<p class="empty">Nothing ignored yet.</p>`;
    return;
  }

  for (const entry of macs) {
    const item = document.createElement("div");
    item.className = "ignore-item";
    const label = entry.label ? ` ${esc(entry.label)}` : "";
    const vendor = entry.vendor ? ` · ${esc(entry.vendor)}` : "";
    const band = esc((window.cytBand && window.cytBand.label(entry)) || entry.band_label || "band unknown");
    item.innerHTML =
      `<span class="ignore-item-main"><code>${esc(entry.protocol)}</code> <code>${esc(entry.address)}</code>${label}${vendor} · ${band}</span>`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "Remove";
    btn.addEventListener("click", async () => {
      try {
        await api("/api/known", {
          method: "POST",
          body: JSON.stringify({action: "remove", protocol: entry.protocol, address: entry.address}),
        });
        await load();
      } catch (err) {
        toast(err.message, true);
      }
    });
    item.append(btn);
    box.append(item);
  }

  const ssidBand = {};
  for (const row of ignoredSsidRows || []) {
    if (row && row.key) ssidBand[row.key] = row;
  }
  for (const ssid of ssids) {
    const item = document.createElement("div");
    item.className = "ignore-item";
    const band = esc((window.cytBand && window.cytBand.label(ssidBand[ssid])) || (ssidBand[ssid] && ssidBand[ssid].band_label) || "band unknown");
    item.innerHTML = `<span class="ignore-item-main">SSID <strong>${esc(ssid)}</strong> · ${band}</span>`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "Remove";
    btn.addEventListener("click", async () => {
      try {
        await api("/api/ignored-ssids", {
          method: "POST",
          body: JSON.stringify({action: "remove", ssid}),
        });
        await load();
      } catch (err) {
        toast(err.message, true);
      }
    });
    item.append(btn);
    box.append(item);
  }
}

async function load() {
  $("error").hidden = true;
  $("toast").hidden = true;
  const data = await api("/api/known");
  paintList(data.known, data.ignored_ssids, data.ignored_ssid_rows);
}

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
    toast("MAC ignored.");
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
    toast("SSID ignored.");
    await load();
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

$("ignore-alerts-btn").addEventListener("click", async () => {
  if (!confirm("Ignore only devices currently in Alerts (not the full Recent window)?")) return;
  const status = $("baseline-status");
  status.hidden = false;
  status.textContent = "Ignoring alerts…";
  try {
    const result = await api("/api/ignore-alerts", {method: "POST", body: JSON.stringify({include_ssids: true})});
    status.textContent = `Ignored ${result.added_macs} alert MAC(s) and ${result.added_ssids} SSID(s).`;
    await load();
  } catch (err) {
    status.textContent = err.message;
  }
});

$("ignore-export").addEventListener("click", async () => {
  try {
    const data = await api("/api/known");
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

$("remove-all-btn").addEventListener("click", async () => {
  if (!confirm("Remove ALL ignored MACs and SSIDs? This cannot be undone.")) return;
  try {
    const result = await api("/api/ignore/clear", {method: "POST", body: JSON.stringify({})});
    toast(`Cleared ${result.removed_macs || 0} MAC(s) and ${result.removed_ssids || 0} SSID(s).`);
    await load();
  } catch (err) {
    toast(err.message, true);
  }
});

load().catch((err) => toast(err.message, true));
