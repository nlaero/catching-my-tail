"use strict";

/** Compact mode switcher + connection status for non–Live Capture pages (menu). */
(function () {
  const $ = (id) => document.getElementById(id);

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function setMode(modeId) {
    const response = await fetch("/api/mode", {
      method: "POST",
      cache: "no-store",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({mode: modeId}),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    return data;
  }

  async function paint() {
    const tabs = $("mode-tabs");
    const services = $("services");
    const meta = $("meta");
    if (!tabs && !services && !meta) return;

    let health = {};
    let modes = {};
    try {
      const [hRes, mRes] = await Promise.all([
        fetch("/api/health", {cache: "no-store"}),
        fetch("/api/modes", {cache: "no-store"}),
      ]);
      health = hRes.ok ? await hRes.json() : {};
      modes = mRes.ok ? await mRes.json() : {};
    } catch (_) {
      if (meta) meta.innerHTML = `<span>Status unavailable</span>`;
      return;
    }

    if (tabs) {
      tabs.replaceChildren();
      const selectedId = (modes.selected && modes.selected.id) || health.mode || null;
      const needsMode = !!modes.needs_mode || !selectedId;
      for (const mode of modes.modes || []) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.textContent = mode.id;
        btn.className = mode.id === selectedId ? "active" : "";
        btn.addEventListener("click", async () => {
          if (mode.id === selectedId) return;
          btn.disabled = true;
          try {
            await setMode(mode.id);
            document.body.classList.remove("nav-open");
            // Reload so page-specific settings reflect the new mode.
            window.location.reload();
          } catch (err) {
            alert(err.message);
            btn.disabled = false;
          }
        });
        tabs.append(btn);
      }
      if (needsMode) {
        const note = document.createElement("p");
        note.className = "hint";
        note.textContent = "Select a mode to start collection.";
        tabs.after(note);
      }
    }

    if (services) {
      services.replaceChildren();
      for (const [name, state] of Object.entries(health.services || {})) {
        if (name === "cyt-ui") continue;
        const span = document.createElement("span");
        span.className = `pill ${state === "active" ? "ok" : "bad"}`;
        span.textContent = `${name}: ${state}`;
        services.append(span);
      }
    }

    if (window.cytWifiStatus && health.wifi) {
      window.cytWifiStatus.applyServer(health.wifi);
    }
    if (window.cytGpsStatus && health.gps) {
      window.cytGpsStatus.applyServer(health.gps);
    }

    if (meta) {
      const modeLabel = (modes.selected && modes.selected.id) || health.mode || "not selected";
      meta.innerHTML = `
        <span>Mode: <strong>${esc(modeLabel)}</strong></span>
        <span>Port: <strong>${esc(health.port || 3424)}</strong></span>`;
    }
  }

  paint();
})();
