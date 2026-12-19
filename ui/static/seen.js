"use strict";

const $ = (id) => document.getElementById(id);

function esc(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function toLocalInputValue(date) {
  const pad = (n) => String(n).padStart(2, "0");
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

function setLast24() {
  const end = new Date();
  const start = new Date(end.getTime() - 24 * 3600 * 1000);
  $("range-from").value = toLocalInputValue(start);
  $("range-to").value = toLocalInputValue(end);
}

function historyHref(kind, key) {
  const params = new URLSearchParams({kind, key});
  return `/history?${params.toString()}`;
}

function paint(data) {
  const box = $("results");
  const empty = $("empty");
  const meta = $("page-meta");
  box.replaceChildren();
  const rows = data.results || [];
  meta.textContent =
    `${data.start_local || "?"} → ${data.end_local || "?"} · ` +
    `${data.count || 0} shown (${data.mac_count || 0} MAC, ${data.ssid_count || 0} probe SSID` +
    (data.passerby_count ? `, ${data.passerby_count} passerby` : "") +
    `) · scanned ${data.scanned_observations || 0} obs` +
    (data.skipped_ignored ? ` · hid ${data.skipped_ignored} ignored` : "") +
    (data.truncated ? " · truncated" : "");

  if (!rows.length) {
    empty.hidden = false;
    return;
  }
  empty.hidden = true;

  for (const row of rows) {
    const el = document.createElement("article");
    el.className = `row list-row${row.kind === "ssid" ? " ssid" : ""}${row.ignored ? " ignored" : ""}`;
    const main = document.createElement("div");
    main.className = "list-row-main";

    const title = document.createElement("div");
    title.className = "ident";
    const primary = document.createElement("strong");
    primary.textContent = row.key || "—";
    title.append(primary);
    if (row.manuf) {
      const manuf = document.createElement("small");
      manuf.textContent = ` · ${row.manuf}`;
      title.append(manuf);
    }
    if (row.ignored) {
      const ign = document.createElement("small");
      ign.textContent = " · ignored";
      title.append(ign);
    }
    main.append(title);
    if (window.cytBand) window.cytBand.append(main, row);

    const detail = document.createElement("p");
    detail.className = "detail";
    detail.textContent =
      `${row.observations} obs · first ${row.first_seen_local || "—"} · last ${row.last_seen_local || "—"}`;
    main.append(detail);

    if (row.passerby) {
      const note = document.createElement("p");
      note.className = "detail";
      note.textContent = "Passerby in this range (2 obs, ≥15 min apart) — range label only";
      main.append(note);
    }

    if (row.kind === "mac" && (row.ssids || []).length) {
      const probes = document.createElement("p");
      probes.className = "detail probe-line";
      probes.textContent = `probe SSIDs: ${(row.ssids || []).join(", ")}`;
      main.append(probes);
    }
    if (row.kind === "ssid" && (row.addresses || []).length) {
      const macs = document.createElement("p");
      macs.className = "detail";
      macs.textContent = `MACs: ${(row.addresses || []).slice(0, 8).join(", ")}${row.address_count > 8 ? "…" : ""}`;
      main.append(macs);
    }

    const side = document.createElement("div");
    side.className = "list-row-side";
    const badge = document.createElement("span");
    badge.className = "badge";
    badge.textContent = row.kind === "ssid" ? "probe SSID" : "MAC";
    side.append(badge);
    if (row.passerby) {
      const passer = document.createElement("span");
      passer.className = "badge badge-passerby";
      passer.textContent = "passerby";
      passer.title = "Seen-in-period label for this range only (not permanent)";
      side.append(passer);
    }

    const actions = document.createElement("div");
    actions.className = "list-row-actions";
    const hist = document.createElement("a");
    hist.className = "primary btn";
    hist.href = historyHref(row.kind, row.key);
    hist.textContent = "History";
    actions.append(hist);
    if (row.kind === "ssid") {
      const map = document.createElement("a");
      map.className = "primary btn";
      map.href = `/map?ssid=${encodeURIComponent(row.key)}&auto=1`;
      map.textContent = "Map";
      map.title = "Look up this probe SSID name on WiGLE";
      actions.append(map);
    }
    side.append(actions);

    el.append(main, side);
    box.append(el);
  }

  $("updated").textContent = `Updated ${data.generated_at_local || ""}`;
}

async function load() {
  const err = $("error");
  err.hidden = true;
  const params = new URLSearchParams({
    start: $("range-from").value,
    end: $("range-to").value,
    kind: $("range-kind").value,
    include_ignored: $("include-ignored").checked ? "1" : "0",
  });
  try {
    const response = await fetch(`/api/seen?${params}`, {cache: "no-store"});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || data.message || `HTTP ${response.status}`);
    paint(data);
  } catch (ex) {
    err.hidden = false;
    err.textContent = ex.message || String(ex);
  }
}

$("range-form").addEventListener("submit", (event) => {
  event.preventDefault();
  load();
});
$("range-last24").addEventListener("click", () => {
  setLast24();
  load();
});
$("include-ignored").addEventListener("change", () => load());

setLast24();
load();
