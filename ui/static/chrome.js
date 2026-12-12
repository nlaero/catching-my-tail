"use strict";

/** Shared sticky header / hamburger drawer (natelaero.com-style). */
(function () {
  const body = document.body;
  const toggle = document.getElementById("nav-toggle");
  const closeBtn = document.getElementById("nav-close");
  const backdrop = document.getElementById("nav-backdrop");
  const nav = document.getElementById("site-nav");
  if (!toggle || !nav) return;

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

  toggle.addEventListener("click", () => setOpen(!body.classList.contains("nav-open")));
  if (closeBtn) closeBtn.addEventListener("click", () => setOpen(false));
  if (backdrop) backdrop.addEventListener("click", () => setOpen(false));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && body.classList.contains("nav-open")) setOpen(false);
  });
  nav.querySelectorAll("a[href]").forEach((link) => {
    link.addEventListener("click", () => setOpen(false));
  });
})();
