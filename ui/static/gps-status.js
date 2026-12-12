"use strict";

/** Menu GPS status: phone/browser location + USB/gpsd hardware, labeled separately. */
(function () {
  const $ = (id) => document.getElementById(id);
  const box = $("gps-status");
  if (!box) return;

  let serverGps = null;
  let browser = {
    state: "checking",
    detail: "Checking permission…",
    accuracy_m: null,
  };

  function pill(label, tone) {
    const span = document.createElement("span");
    span.className = `pill ${tone || ""}`.trim();
    span.textContent = label;
    return span;
  }

  function browserSummary() {
    if (browser.state === "fix") {
      let text = "Phone/browser location: fix";
      if (browser.accuracy_m != null) text += ` (±${Math.round(browser.accuracy_m)} m)`;
      return { text, tone: "ok" };
    }
    if (browser.state === "denied") {
      return { text: "Phone/browser location: permission denied", tone: "bad" };
    }
    if (browser.state === "unsupported") {
      return { text: "Phone/browser location: not supported", tone: "bad" };
    }
    if (browser.state === "checking") {
      return { text: "Phone/browser location: checking…", tone: "warn" };
    }
    return {
      text: `Phone/browser location: ${browser.detail || "no fix"}`,
      tone: "warn",
    };
  }

  function usbSummary() {
    const hw = (serverGps && serverGps.hardware) || {};
    const state = hw.state || "unavailable";
    if (state === "fix") {
      return { text: "USB GPS: fix", tone: "ok", detail: hw.detail || "Hardware track active" };
    }
    if (state === "no_fix") {
      return { text: "USB GPS: no fix yet", tone: "warn", detail: hw.detail || "Dongle present; waiting for fix" };
    }
    if (state === "device_present") {
      return { text: "USB GPS: dongle present", tone: "warn", detail: hw.detail || "Not wired to a live fix yet" };
    }
    if (state === "configured_no_device" || state === "gpsd_idle") {
      return { text: "USB GPS: no dongle", tone: "bad", detail: hw.detail || "No USB serial GPS detected" };
    }
    return {
      text: "USB GPS: unavailable",
      tone: "bad",
      detail: hw.detail || "No USB GPS dongle detected",
    };
  }

  function paint() {
    box.replaceChildren();
    const phone = browserSummary();
    const usb = usbSummary();
    box.append(pill(phone.text, phone.tone));
    box.append(pill(usb.text, usb.tone));

    const details = document.createElement("div");
    details.className = "gps-details";

    if (usb.detail) {
      const hwLine = document.createElement("p");
      hwLine.className = "hint";
      hwLine.textContent = `USB GPS detail: ${usb.detail}`;
      details.append(hwLine);
    }

    const alertLine = document.createElement("p");
    alertLine.className = "hint gps-alert-note";
    const geo = (serverGps && serverGps.mobile_geo) || {};
    if (geo.active) {
      alertLine.textContent = `MOBILE geo boost active (≥ ${geo.separation_miles} mi, USB GPS track)`;
    } else if (geo.armed_in_mobile) {
      alertLine.textContent = `MOBILE geo armed (≥ ${geo.separation_miles} mi) — needs USB GPS track (phone/browser location does not count)`;
    } else {
      alertLine.textContent = "Alerts: time-bucket always; multi-location boost only in MOBILE with USB GPS";
    }
    details.append(alertLine);

    if (serverGps && serverGps.browser && serverGps.browser.mode_prefers_browser) {
      const mapLine = document.createElement("p");
      mapLine.className = "hint";
      mapLine.textContent = "MOBILE map defaults can use phone/browser location when permitted. There is no in-app GPS permission toggle — grant/deny in the browser or OS.";
      details.append(mapLine);
    }

    box.append(details);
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
      browser = { state: "unsupported", detail: "not supported", accuracy_m: null };
      paint();
      return;
    }
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        browser = {
          state: "fix",
          detail: "fix",
          accuracy_m: pos.coords && pos.coords.accuracy != null ? pos.coords.accuracy : null,
        };
        paint();
      },
      (err) => {
        const denied = err && (err.code === 1 || /denied/i.test(err.message || ""));
        browser = {
          state: denied ? "denied" : "no_fix",
          detail: denied ? "permission denied" : (err && err.message) || "no fix",
          accuracy_m: null,
        };
        paint();
      },
      { enableHighAccuracy: true, timeout: 12000, maximumAge: 30000 }
    );
  }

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
