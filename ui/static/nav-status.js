"use strict";

/** Compact mode switcher + connection status for non–Live Capture pages (menu). */
(function () {
  const $ = (id) => document.getElementById(id);

  // Fallback mode list so tabs never disappear if /api/modes is slow/unavailable.
  const FALLBACK_MODES = [
    {id: "HOME", tab: "HOME", label: "Home"},
    {id: "MOBILE", tab: "MOBILE", label: "Mobile"},
    {id: "TRAVEL", tab: "TRAVEL", label: "Travel"},
    {id: "SITE_SURVEY", tab: "SURVEY", label: "Site Survey"},
  ];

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

  function closeMenu() {
    if (window.cytCloseNav) window.cytCloseNav();
    else document.body.classList.remove("nav-open");
  }

  function paintModeTabs(modes, selectedId) {
    const tabs = $("mode-tabs");
    if (!tabs) return;
    const list = modes && modes.length ? modes : FALLBACK_MODES;
    tabs.replaceChildren();
    for (const mode of list) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.dataset.modeId = mode.id;
      btn.textContent = mode.tab || mode.id;
      btn.title = mode.label || mode.id;
      btn.className = mode.id === selectedId ? "active" : "";
      btn.setAttribute("aria-pressed", mode.id === selectedId ? "true" : "false");
      btn.addEventListener("click", async () => {
        // Always close the side menu on a mode click (even if already selected).
        closeMenu();
        if (mode.id === selectedId) return;
        if (window.cytSetHeaderMode) window.cytSetHeaderMode(mode.id);
        for (const b of tabs.querySelectorAll("button")) {
          const on = (b.dataset.modeId || b.textContent) === mode.id;
          b.classList.toggle("active", on);
          b.setAttribute("aria-pressed", on ? "true" : "false");
        }
        btn.disabled = true;
        try {
          await setMode(mode.id);
          window.location.reload();
        } catch (err) {
          alert(err.message);
          if (window.cytSetHeaderMode) window.cytSetHeaderMode(selectedId);
          for (const b of tabs.querySelectorAll("button")) {
            const on = (b.dataset.modeId || b.textContent) === selectedId;
            b.classList.toggle("active", on);
            b.setAttribute("aria-pressed", on ? "true" : "false");
          }
          btn.disabled = false;
        }
      });
      tabs.append(btn);
    }
  }

  async function paint() {
    const tabs = $("mode-tabs");
    const services = $("services");
    const meta = $("meta");
    if (!tabs && !services && !meta) return;

    // Paint fallback modes immediately so the menu never shows an empty Mode section.
    let selectedId = null;
    paintModeTabs(FALLBACK_MODES, selectedId);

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
      // Keep fallback mode buttons visible.
      if (window.cytSetHeaderMode) window.cytSetHeaderMode("");
      return;
    }

    selectedId = (modes.selected && modes.selected.id) || health.mode || null;
    const needsMode = !!modes.needs_mode || !selectedId;
    paintModeTabs(modes.modes || FALLBACK_MODES, selectedId);

    // Clear prior notes we may have inserted after mode-tabs.
    if (tabs) {
      let sib = tabs.nextElementSibling;
      while (sib && sib.classList && sib.classList.contains("hint") && sib.dataset && sib.dataset.modeNote) {
        const next = sib.nextElementSibling;
        sib.remove();
        sib = next;
      }
      if (needsMode) {
        const note = document.createElement("p");
        note.className = "hint";
        note.dataset.modeNote = "1";
        note.textContent = "Select a mode to start collection.";
        tabs.after(note);
      } else if (selectedId === "SITE_SURVEY") {
        const survey = (modes.selected && modes.selected.survey) || {};
        const note = document.createElement("p");
        note.className = "hint";
        note.dataset.modeNote = "1";
        note.textContent = survey.scanning
          ? "SITE SURVEY scanning — Stop scanning on the Site Survey page ends the run."
          : (survey.gate_message || "SITE SURVEY: create/select Case + Site, then Start scanning.");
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
      const modeLabel = selectedId || "not selected";
      meta.innerHTML = `
        <span>Mode: <strong>${esc(modeLabel)}</strong></span>
        <span>Port: <strong>${esc(health.port || 3424)}</strong></span>`;
    }

    if (window.cytSetHeaderMode) window.cytSetHeaderMode(selectedId || "");
  }

  paint();
})();
