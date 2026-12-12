// M2Lab Studio service worker: makes the Studio installable on phones and
// keeps the app shell available offline. API calls always go to the network.
const SHELL = "m2lab-shell-v8";
const ASSETS = ["/studio", "/static/studio/studio.css", "/static/studio/fcchart.js", "/static/studio/studio.js", "/static/studio/theme.js", "/static/studio/icon.svg?v=20261212",
  "/static/studio/fonts/inter.woff2", "/static/studio/fonts/fraunces.woff2"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== SHELL).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.pathname.startsWith("/api/")) return; // never cache data
  e.respondWith(
    fetch(e.request)
      .then((res) => {
        if (res.ok && ASSETS.includes(url.pathname)) {
          const copy = res.clone();
          caches.open(SHELL).then((c) => c.put(e.request, copy));
        }
        return res;
      })
      .catch(() => caches.match(e.request))
  );
});
