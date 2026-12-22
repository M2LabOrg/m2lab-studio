// M2Lab Studio theme: light by default; people can choose dark (kept in this browser).
// Loaded in <head> before the stylesheet paints, so there is no flash. No inline script (CSP).
(function () {
  const KEY = "m2lab.theme";
  const META = { light: "#fbfbfd", dark: "#000000" };
  const root = document.documentElement;
  function get() { try { return localStorage.getItem(KEY) === "dark" ? "dark" : "light"; } catch (e) { return "light"; } }
  function apply(t) {
    root.dataset.theme = t;
    document.querySelectorAll('meta[name="theme-color"]').forEach((m) => m.setAttribute("content", META[t]));
    document.querySelectorAll("[data-theme-set]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.themeSet === t)));
    document.querySelectorAll("[data-theme-toggle]").forEach((b) => {
      b.setAttribute("aria-label", t === "dark" ? "Switch to light mode" : "Switch to dark mode");
      b.textContent = t === "dark" ? "Light mode" : "Dark mode";
    });
    document.querySelectorAll("[data-theme-flip]").forEach((b) => {
      b.setAttribute("aria-label", t === "dark" ? "Switch to light mode" : "Switch to dark mode");
      b.title = t === "dark" ? "Light mode" : "Dark mode";
    });
    document.dispatchEvent(new CustomEvent("m2lab-theme", { detail: t }));
  }
  function set(t) { try { localStorage.setItem(KEY, t); } catch (e) { /* private mode: this visit only */ } apply(t); }
  root.dataset.theme = get();
  document.addEventListener("DOMContentLoaded", () => apply(get()));
  document.addEventListener("click", (e) => {
    const s = e.target.closest("[data-theme-set]");
    if (s) return set(s.dataset.themeSet);
    if (e.target.closest("[data-theme-toggle], [data-theme-flip]")) set(get() === "dark" ? "light" : "dark");
  });
  window.m2labTheme = { get, set, apply };
})();

// The left menu: full, or folded to its icons to give the page more room (kept in this browser).
// Set here, before the page paints, so a folded menu never flashes open.
(function () {
  const KEY = "m2lab.menu";
  const root = document.documentElement;
  const mac = /Mac|iPhone|iPad/.test(navigator.platform || "");
  function folded() { return root.dataset.menu === "folded"; }
  function show() {
    const words = folded() ? "Open the menu" : "Fold the menu";
    document.querySelectorAll("[data-rail-flip]").forEach((b) => {
      b.setAttribute("aria-label", words);
      b.setAttribute("aria-expanded", String(!folded()));
      b.setAttribute("aria-keyshortcuts", mac ? "Meta+B" : "Control+B");
      b.querySelector("b").textContent = words;
      b.querySelector("kbd").textContent = mac ? "\u2318B" : "Ctrl B";
    });
  }
  function flip() {
    if (folded()) delete root.dataset.menu; else root.dataset.menu = "folded";
    try { localStorage.setItem(KEY, folded() ? "folded" : "open"); } catch (e) { /* private mode: this visit only */ }
    show();
    window.dispatchEvent(new Event("resize"));  // charts and the map measure their space again
  }
  try { if (localStorage.getItem(KEY) === "folded") root.dataset.menu = "folded"; } catch (e) { /* private mode */ }
  document.addEventListener("DOMContentLoaded", show);
  document.addEventListener("click", (e) => { if (e.target.closest("[data-rail-flip]")) flip(); });
  document.addEventListener("keydown", (e) => {
    if (e.key.toLowerCase() !== "b" || !(mac ? e.metaKey : e.ctrlKey) || e.shiftKey || e.altKey || (mac && e.ctrlKey) || e.repeat) return;
    const b = document.querySelector("[data-rail-flip]");
    if (!b || !b.offsetParent || document.querySelector("dialog[open]")) return;  // no menu on a phone
    e.preventDefault();
    flip();
  });
})();
