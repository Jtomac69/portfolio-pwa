/* Service worker: guscio dell'app in cache (offline), dati sempre dalla rete con copia di riserva. */
const VERSION = "pf-v4";
const SHELL = ["./", "index.html", "app.js?v=4", "manifest.webmanifest", "icons/icon-192.png", "icons/icon-512.png",
  "icons/apple-touch-icon.png"];

self.addEventListener("install", (e) => {
  // cache: "reload" salta la cache HTTP del browser (GitHub Pages: max-age 10 min), così una nuova versione
  // installa davvero i file nuovi e non quelli vecchi rimasti in memoria
  e.waitUntil(caches.open(VERSION).then((c) => c.addAll(SHELL.map((u) => new Request(u, { cache: "reload" }))))
    .then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== VERSION).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname.endsWith("/data.enc")) {           // network-first, copia offline senza query string
    e.respondWith(fetch(e.request).then((r) => {
      if (r.ok) { const cp = r.clone(); caches.open(VERSION).then((c) => c.put("data.enc", cp)); }
      return r;
    }).catch(() => caches.match("data.enc")));
    return;
  }
  // guscio: stale-while-revalidate
  e.respondWith(caches.match(e.request).then((hit) => {
    const net = fetch(e.request, { cache: "no-cache" }).then((r) => {   // riconvalida sempre col server
      if (r.ok) { const cp = r.clone(); caches.open(VERSION).then((c) => c.put(e.request, cp)); }
      return r;
    }).catch(() => hit);
    return hit || net;
  }));
});
