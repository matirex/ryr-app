// Service worker dashboardu cen.
// - Szkielet aplikacji (HTML, manifest, ikony): z sieci, a bez sieci z cache.
// - Dane (data/*.json, data/*.csv): zawsze najpierw siec, cache tylko jako zapas offline.
// Zmien VERSION przy zmianach w szkielecie, zeby wymusic odswiezenie cache.
const VERSION = "v1";
const CACHE = `ceny-lotow-${VERSION}`;
const SHELL = [
  "./",
  "index.html",
  "manifest.webmanifest",
  "icons/icon-180.png",
  "icons/icon-192.png",
  "icons/icon-512.png",
];

self.addEventListener("install", event => {
  event.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k.startsWith("ceny-lotow-") && k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", event => {
  const req = event.request;
  if (req.method !== "GET" || new URL(req.url).origin !== self.location.origin) return;

  // Network-first dla wszystkiego: dashboard ma pokazywac swieze ceny,
  // a cache sluzy tylko do pracy offline.
  event.respondWith(
    // Bez dodatkowych opcji: fetch(req, init) rzuca wyjatek dla zadan nawigacji;
    // strona i tak pobiera dane z cache: "no-cache".
    fetch(req)
      .then(res => {
        if (res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then(c => c.put(req, copy));
        }
        return res;
      })
      .catch(() => caches.match(req, { ignoreSearch: true }).then(hit => hit || Promise.reject(new Error("offline"))))
  );
});
