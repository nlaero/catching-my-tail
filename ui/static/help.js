"use strict";

const $ = (id) => document.getElementById(id);

async function load() {
  const response = await fetch("/api/modes?include_sessions=1", {cache: "no-store"});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);

  const selected = data.selected;
  const needsMode = !!data.needs_mode || !selected;
  $("mode-blurb").textContent = (selected && selected.blurb) || (needsMode ? "No mode selected — collection is stopped." : "");

  const blurbs = $("mode-blurbs");
  blurbs.replaceChildren();
  for (const mode of data.modes || []) {
    const block = document.createElement("p");
    block.className = "hint mode-ref";
    const title = document.createElement("strong");
    title.textContent = `${mode.id}: `;
    block.append(title);
    block.append(document.createTextNode(mode.blurb || ""));
    blurbs.append(block);
  }

  const help = $("data-help");
  help.textContent = data.data_help || "";
  const names = (data.sessions || []).map((s) => s.session).filter(Boolean);
  if (names.length) help.textContent += ` Sessions in store: ${names.join(", ")}.`;
  $("session-help").textContent = data.session_help || "";
}

load().catch((err) => {
  $("mode-blurb").textContent = `Could not load help: ${err.message}`;
});
