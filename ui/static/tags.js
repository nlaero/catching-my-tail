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

function paintTags(tags) {
  const box = $("tag-list");
  const count = $("tag-count");
  if (!box) return;
  box.replaceChildren();
  const rows = tags || [];
  if (count) {
    count.textContent = rows.length ? `${rows.length} tag(s)` : "No tags yet.";
  }
  if (!rows.length) {
    box.innerHTML = `<p class="empty">No tags yet. Add a MAC or probe SSID above.</p>`;
    return;
  }
  for (const tag of rows) {
    const item = document.createElement("div");
    item.className = "ignore-item";
    const kind = esc(tag.kind || "mac");
    const key = esc(tag.key || "");
    const label = tag.label && tag.label !== tag.key ? ` · ${esc(tag.label)}` : "";
    const note = tag.note ? ` · ${esc(tag.note)}` : "";
    const vendor = tag.vendor ? ` · ${esc(tag.vendor)}` : "";
    const band = esc((window.cytBand && window.cytBand.label(tag)) || tag.band_label || "band unknown");
    item.innerHTML =
      `<span class="ignore-item-main"><code>${kind}</code> <code>${key}</code>${label}${note}${vendor} · ${band}</span>`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "Remove";
    btn.addEventListener("click", async () => {
      try {
        await api("/api/tags", {
          method: "POST",
          body: JSON.stringify({action: "remove", id: tag.id}),
        });
        toast(`Removed tag ${tag.key}`);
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
  try {
    const data = await api("/api/tags");
    paintTags(data.tags || []);
  } catch (err) {
    toast(err.message, true);
  }
}

const form = $("tag-form");
if (form) {
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const fd = new FormData(form);
    try {
      await api("/api/tags", {
        method: "POST",
        body: JSON.stringify({
          action: "add",
          kind: fd.get("kind"),
          key: fd.get("key"),
          label: fd.get("label") || "",
          note: fd.get("note") || "",
        }),
      });
      form.reset();
      toast("Tag saved.");
      await load();
    } catch (err) {
      toast(err.message, true);
    }
  });
}

load();
