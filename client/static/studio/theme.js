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
