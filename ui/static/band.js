"use strict";

/** Capture-band label from the API. Unknown stays unknown. */
(function () {
  function bandLabel(row) {
    const label = row && row.band_label;
    if (label) return String(label);
    return "band unknown";
  }

  function bandLine(row) {
    const el = document.createElement("div");
    el.className = "detail band-line";
    el.textContent = bandLabel(row);
    return el;
  }

  function appendBand(container, row) {
    if (!container) return;
    container.append(bandLine(row));
  }

  window.cytBand = {label: bandLabel, line: bandLine, append: appendBand};
})();
