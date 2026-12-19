"use strict";

/** Menu USB Wi‑Fi capture adapter status (wlan1 / mt7921u / monitor). */
(function () {
  const $ = (id) => document.getElementById(id);
  const box = $("wifi-status");
  if (!box) return;

  let wifi = null;

  function pill(label, tone) {
    const span = document.createElement("span");
    span.className = `pill ${tone || ""}`.trim();
    span.textContent = label;
    return span;
  }

  function summarize(data) {
    const pref = data && data.preferred;
    if (!pref) {
      return {
        text: "USB Wi‑Fi: not detected",
        tone: "bad",
        detail: "Expected wlan1 (MT7921 / mt7921u) for Kismet monitor capture.",
      };
    }
    const driver = pref.driver || "unknown";
    const iface = pref.iface || "?";
    const iwType = (pref.iw && pref.iw.type) || pref.role || "unknown";
    const monitor = /monitor/i.test(iwType) || iface.endsWith("mon");
    const capture = /mt7921|ath9k/i.test(driver);
    let tone = "warn";
    if (monitor && (capture || iface === "wlan1mon" || iface === "wlan1")) tone = "ok";
    else if (!data.ok) tone = "bad";
    const text = `USB Wi‑Fi: ${iface} · ${driver} · ${monitor ? "monitor" : iwType}`;
    let detail = "";
    if (pref.iw && pref.iw.channel) detail = `Channel: ${pref.iw.channel}`;
    else if ((data.hints || []).length) detail = data.hints[0];
    else if (!monitor) detail = "Adapter present but not in monitor mode yet.";
    return { text, tone, detail };
  }

  function paint() {
    box.replaceChildren();
    const summary = summarize(wifi);
    box.append(pill(summary.text, summary.tone));
    if (summary.detail) {
      const details = document.createElement("div");
      details.className = "wifi-details";
      const line = document.createElement("p");
      line.className = "hint";
      line.textContent = summary.detail;
      details.append(line);
      box.append(details);
    }
    box.dataset.wifiTone = summary.tone;
  }

  async function load(payload) {
    if (payload) {
      wifi = payload;
      paint();
      return;
    }
    try {
      const res = await fetch("/api/hardware", {cache: "no-store"});
      const data = res.ok ? await res.json() : null;
      wifi = (data && data.wifi) || null;
    } catch (_) {
      wifi = null;
    }
    paint();
  }

  window.cytWifiStatus = {
    applyServer(wifiPayload) {
      load(wifiPayload);
    },
    refresh() {
      load();
    },
  };

  paint();
  load();
})();
