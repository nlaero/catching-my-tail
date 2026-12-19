"use strict";

/** Shared sticky header / hamburger drawer + canonical menu chrome. */
(function () {
  const body = document.body;
  const toggle = document.getElementById("nav-toggle");
  const closeBtn = document.getElementById("nav-close");
  const backdrop = document.getElementById("nav-backdrop");
  const nav = document.getElementById("site-nav");
  if (!toggle || !nav) return;

  // One nav link list for every page (aria-current follows location).
  const NAV_LINKS = [
    {href: "/", label: "Live Capture"},
    {href: "/survey", label: "Site Survey"},
    {href: "/map", label: "SSID Location Map"},
    {href: "/probe-history", label: "Probe History Log"},
    {href: "/regular", label: "Devices Regularly Seen"},
    {href: "/seen", label: "Seen in period"},
    {href: "/ignore", label: "Ignore list"},
    {href: "/tags", label: "Tags"},
    {href: "/settings", label: "Settings"},
    {href: "/help", label: "Operating Instructions"},
  ];

  function currentPath() {
    let path = window.location.pathname || "/";
    if (path.length > 1 && path.endsWith("/")) path = path.slice(0, -1);
    return path || "/";
  }

  function ensureCanonicalNav() {
    let list = nav.querySelector("ul.site-nav-list");
    if (!list) {
      const block = document.createElement("section");
      block.className = "nav-block nav-block-links";
      list = document.createElement("ul");
      list.className = "site-nav-list";
      block.append(list);
      const head = nav.querySelector(".site-nav-head");
      if (head && head.nextSibling) nav.insertBefore(block, head.nextSibling);
      else nav.prepend(block);
    }
    const path = currentPath();
    list.replaceChildren();
    for (const item of NAV_LINKS) {
      const li = document.createElement("li");
      const a = document.createElement("a");
      a.href = item.href;
      a.textContent = item.label;
      const hrefPath = item.href === "/" ? "/" : item.href;
      if (path === hrefPath) a.setAttribute("aria-current", "page");
      li.append(a);
      list.append(li);
    }

    // Connection status block (same on every page).
    let connection = nav.querySelector(".nav-block-connection");
    if (!connection) {
      connection = document.createElement("section");
      connection.className = "nav-block nav-block-connection";
      connection.innerHTML =
        `<h2 class="nav-heading">Connection status</h2>` +
        `<div class="services" id="services" aria-label="Service status"></div>` +
        `<div class="wifi-status" id="wifi-status" aria-label="Capture adapter status"></div>` +
        `<div class="gps-status" id="gps-status" aria-label="GPS status"></div>` +
        `<div class="meta" id="meta"></div>`;
      nav.append(connection);
    } else {
      if (!connection.querySelector("#services")) {
        const el = document.createElement("div");
        el.className = "services";
        el.id = "services";
        el.setAttribute("aria-label", "Service status");
        connection.append(el);
      }
      if (!connection.querySelector("#wifi-status")) {
        const el = document.createElement("div");
        el.className = "wifi-status";
        el.id = "wifi-status";
        el.setAttribute("aria-label", "Capture adapter status");
        const gps = connection.querySelector("#gps-status");
        if (gps) connection.insertBefore(el, gps);
        else connection.append(el);
      }
      if (!connection.querySelector("#gps-status")) {
        const el = document.createElement("div");
        el.className = "gps-status";
        el.id = "gps-status";
        el.setAttribute("aria-label", "GPS status");
        connection.append(el);
      }
      if (!connection.querySelector("#meta")) {
        const el = document.createElement("div");
        el.className = "meta";
        el.id = "meta";
        connection.append(el);
      }
    }

    // Mode controls must exist in the menu on every page.
    let modeBlock = nav.querySelector(".nav-block-mode");
    if (!modeBlock) {
      modeBlock = document.createElement("section");
      modeBlock.className = "nav-block nav-block-mode";
      modeBlock.innerHTML =
        `<h2 class="nav-heading">Mode</h2>` +
        `<div class="mode-tabs" id="mode-tabs" role="tablist" aria-label="Analysis mode"></div>`;
      nav.append(modeBlock);
    } else if (!modeBlock.querySelector("#mode-tabs")) {
      const tabs = document.createElement("div");
      tabs.className = "mode-tabs";
      tabs.id = "mode-tabs";
      tabs.setAttribute("role", "tablist");
      tabs.setAttribute("aria-label", "Analysis mode");
      modeBlock.append(tabs);
    }
  }

  ensureCanonicalNav();

  // Sticky running-mode label next to the hamburger (smaller than the brand title).
  let headerMode = document.getElementById("header-mode");
  if (!headerMode) {
    headerMode = document.createElement("span");
    headerMode.id = "header-mode";
    headerMode.className = "header-mode";
    headerMode.setAttribute("aria-live", "polite");
    toggle.insertAdjacentElement("afterend", headerMode);
  }

  function setHeaderMode(modeId) {
    const label = (modeId || "").toString().trim();
    if (!label || label === "none" || label === "null") {
      headerMode.textContent = "No mode";
      headerMode.dataset.mode = "";
      headerMode.hidden = false;
      return;
    }
    const short =
      label === "SITE_SURVEY" ? "SURVEY" :
      label === "HOME" ? "HOME" :
      label === "TRAVEL" ? "TRAVEL" :
      label === "MOBILE" ? "MOBILE" :
      label;
    headerMode.textContent = short;
    headerMode.dataset.mode = label;
    headerMode.hidden = false;
  }

  function setOpen(open) {
    body.classList.toggle("nav-open", open);
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    toggle.setAttribute("aria-label", open ? "Close menu" : "Open menu");
    nav.classList.toggle("is-closed", !open);
    nav.setAttribute("aria-hidden", open ? "false" : "true");
    if (backdrop) {
      backdrop.classList.toggle("is-closed", !open);
      backdrop.setAttribute("aria-hidden", open ? "false" : "true");
    }
    if (open) {
      const focusable = nav.querySelector("button, a, [tabindex]:not([tabindex='-1'])");
      if (focusable) focusable.focus();
    } else {
      toggle.focus();
    }
  }

  function closeNav() {
    setOpen(false);
  }

  window.cytSetHeaderMode = setHeaderMode;
  window.cytCloseNav = closeNav;
  window.cytOpenNav = () => setOpen(true);
  if (!headerMode.textContent) setHeaderMode("");

  toggle.addEventListener("click", () => setOpen(!body.classList.contains("nav-open")));
  if (closeBtn) closeBtn.addEventListener("click", () => setOpen(false));
  if (backdrop) backdrop.addEventListener("click", () => setOpen(false));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && body.classList.contains("nav-open")) setOpen(false);
  });
  // Re-bind after canonical rewrite so every link closes the drawer.
  nav.querySelectorAll("a[href]").forEach((link) => {
    link.addEventListener("click", () => setOpen(false));
  });
})();
