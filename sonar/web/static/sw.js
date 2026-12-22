/* HiringSonar service worker: makes the site installable and shows a friendly page when offline.
   Pages always come from the network (job lists change by the minute); only the shell assets
   and the offline page are cached. */
const CACHE = "hs-shell-v16";
// Keep these versions in step with base.html, or the offline page loads without its styles.
const SHELL = ["/offline", "/static/site.css?v=19", "/static/site-c.css?v=29", "/static/site.js?v=18",
  "/static/icons/icon-192.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET" || new URL(req.url).origin !== location.origin) return;
  if (req.mode === "navigate") {
    // A page load can fail for a moment (a deploy restarting the server, a flaky mobile network).
    // Retry once before showing the fallback page, so a brief blip never looks like "offline".
    e.respondWith(fetch(req).catch(() => new Promise((r) => setTimeout(r, 1500)).then(() => fetch(req)))
      .catch(() => caches.match("/offline")));
    return;
  }
  if (new URL(req.url).pathname.startsWith("/static/")) {
    e.respondWith(caches.match(req).then((hit) => hit || fetch(req)));
  }
});
