/* Offline support for the home screen, the field app and the inventory app.
   Pages: network first, so a new version shows at once; the saved copy is used when offline.
   Other files (icons, fonts, scripts): served from the saved copy and refreshed in the background.
   Google and Firebase calls are never cached. */
const CACHE = "elec-shell-v1";
const CORE = ["home.html", "electric-checklist-app.html", "index.html", "pricelist.html", "manifest.webmanifest",
  "icons/icon-180.png", "icons/icon-192.png", "icons/icon-512.png"];
const NEVER = /(googleapis\.com|firestore|identitytoolkit|securetoken|accounts\.google\.com|gstatic\.com\/firebasejs|google-analytics)/;

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => Promise.all(CORE.map((u) => c.add(u).catch(() => null)))).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (NEVER.test(url.hostname + url.pathname)) return;
  const sameOrigin = url.origin === self.location.origin;
  const isPage = req.mode === "navigate" || (sameOrigin && /\.html?$/.test(url.pathname));
  if (isPage) {
    e.respondWith(fetch(req).then((res) => {
      if (res.ok) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); }
      return res;
    }).catch(() => caches.match(req, { ignoreSearch: true }).then((r) => r || caches.match("home.html"))));
    return;
  }
  const cacheable = sameOrigin || /fonts\.(googleapis|gstatic)\.com|cdnjs\.cloudflare\.com/.test(url.hostname);
  if (!cacheable) return;
  // one supplier's file of the split catalog (catalog/s-....json?v=...): the price list keeps these
  // in its own cache by version, so saving every version here too would only fill the phone
  if (sameOrigin && /\/catalog(-test)?\/s-[^/]+\.json$/.test(url.pathname)) return;
  if (sameOrigin && /\.json$/.test(url.pathname)) {
    // catalog data: fresh when online, saved copy when offline
    e.respondWith(fetch(req).then((res) => { if (res.ok) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); } return res; })
      .catch(() => caches.match(req)));
    return;
  }
  e.respondWith(caches.match(req).then((hit) => {
    const net = fetch(req).then((res) => {
      if (res.ok || res.type === "opaque") { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); }
      return res;
    }).catch(() => hit);
    return hit || net;
  }));
});
