"use strict";

/** Menu GPS status: server hardware/gpsd readiness + browser geolocation probe. */
(function () {
  const $ = (id) => document.getElementById(id);
  const box = $("gps-status");
  if (!box) return;

  let serverGps = null;
  let browser = {
    state: "checking",
    detail: "Probing browser geolocation…",
    accuracy_m: null,
  };

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function pill(label, tone) {
    const span = document.createElement("span");
    span.className = `pill ${tone || ""}`.trim();
    span.textContent = label;
    return span;
  }

  function toneFor(state) {
    if (state === "fix" || state === "browser") return "ok";
    if (state === "no_fix" || state === "device_present" || state === "checking") return "warn";
    return "bad";
  }

  function summaryLabel() {
    const hw = (serverGps && serverGps.hardware && serverGps.hardware.state) || "unavailable";
    if (browser.state === "fix") return { text: "GPS: browser · fix", tone: "ok", kind: "browser" };
    if (hw === "no_fix") return { text: "GPS: hardware · no fix", tone: "warn", kind: "hardware" };
    if (browser.state === "no_fix") return { text: "GPS: browser · no fix", tone: "warn", kind: "browser" };
    if (browser.state === "denied" || browser.state === "unsupported") {
      return { text: "GPS: unavailable", tone: "bad", kind: "unavailable" };
    }
    if (hw === "device_present") return { text: "GPS: hardware · not wired", tone: "warn", kind: "hardware" };
    if (browser.state === "checking") return { text: "GPS: checking…", tone: "warn", kind: "checking" };
    return { text: "GPS: unavailable", tone: "bad", kind: "unavailable" };
  }

  function paint() {
    box.replaceChildren();
    const summary = summaryLabel();
    box.append(pill(summary.text, summary.tone));

    const details = document.createElement("div");
    details.className = "gps-details";

    const browserLine = document.createElement("p");
    browserLine.className = "hint";
    let browserText = `Browser: ${browser.detail}`;
    if (browser.accuracy_m != null) browserText += ` (±${Math.round(browser.accuracy_m)} m)`;
    browserLine.textContent = browserText;
    details.append(browserLine);

    if (serverGps) {
      const hw = serverGps.hardware || {};
      const hwLine = document.createElement("p");
      hwLine.className = "hint";
      hwLine.textContent = `Hardware: ${hw.detail || hw.state || "unknown"}`;
      details.append(hwLine);

      const alertLine = document.createElement("p");
      alertLine.className = "hint gps-alert-note";
      const geo = serverGps.mobile_geo || {};
      if (geo.active) {
        alertLine.textContent = `MOBILE geo boost active (≥ ${geo.separation_miles} mi, hardware track)`;
      } else if (geo.armed_in_mobile) {
        alertLine.textContent = `MOBILE geo armed (≥ ${geo.separation_miles} mi) — waiting for hardware GPS track (browser does not count)`;
      } else {
        alertLine.textContent = "Alerts: time-bucket always; multi-location boost only in MOBILE with hardware GPS";
      }
      details.append(alertLine);

      if (serverGps.browser && serverGps.browser.mode_prefers_browser) {
        const mapLine = document.createElement("p");
        mapLine.className = "hint";
        mapLine.textContent = "MOBILE map defaults use browser GPS when permitted.";
        details.append(mapLine);
      }
    }

    box.append(details);
    box.dataset.gpsKind = summary.kind;
    box.dataset.gpsBrowser = browser.state;
    box.dataset.gpsHardware = (serverGps && serverGps.hardware && serverGps.hardware.state) || "";
  }

  async function loadServer(gpsPayload) {
    if (gpsPayload) {
      serverGps = gpsPayload;
      paint();
      return;
    }
    try {
      const res = await fetch("/api/gps", {cache: "no-store"});
      serverGps = res.ok ? await res.json() : null;
    } catch (_) {
      serverGps = null;
    }
    paint();
  }

  function probeBrowser() {
    if (!navigator.geolocation) {
      browser = { state: "unsupported", detail: "Geolocation API not available", accuracy_m: null };
      paint();
      return;
    }
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        browser = {
          state: "fix",
          detail: "Browser fix",
          accuracy_m: pos.coords && pos.coords.accuracy != null ? pos.coords.accuracy : null,
        };
        paint();
      },
      (err) => {
        const denied = err && (err.code === 1 || /denied/i.test(err.message || ""));
        browser = {
          state: denied ? "denied" : "no_fix",
          detail: denied ? "Permission denied" : (err && err.message) || "No browser fix",
          accuracy_m: null,
        };
        paint();
      },
      { enableHighAccuracy: true, timeout: 12000, maximumAge: 30000 }
    );
  }

  // Expose for live overview refresh.
  window.cytGpsStatus = {
    applyServer(gps) {
      loadServer(gps);
    },
    refresh() {
      loadServer();
      probeBrowser();
    },
  };

  paint();
  loadServer();
  probeBrowser();
})();
