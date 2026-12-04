// Pelagia: guarda la app y el ultimo reporte en el telefono para usarla sin senal en el mar.
const CACHE = "pelagia-v3";
const BASICOS = ["./", "index.html", "lib/leaflet.js", "lib/leaflet.css", "lib/images/layers.png", "lib/images/layers-2x.png",
  "manifest.webmanifest", "icono-192.png", "icono-512.png", "icono-48.png", "favicon-32.png", "logo-blanco.png", "logo-oscuro.png", "costa.json", "prof.json", "capa_fondo.png", "capa_fondo_fino.png",
  "capas.json", "datos.json", "capa_sst.png", "capa_chl.png", "capa_olas.png", "capa_nubes.png",
  "temperatura_sv.png", "cortes.png", "clorofila.png", "temperatura.png"];
self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => Promise.all(BASICOS.map(u => c.add(u).catch(() => null)))).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
// Siempre intenta bajar lo nuevo; si no hay senal, usa lo guardado.
self.addEventListener("fetch", e => {
  if (e.request.method !== "GET" || new URL(e.request.url).origin !== location.origin) return;
  const clave = e.request.url.split("?")[0];
  e.respondWith(fetch(e.request, {cache: "no-store"}).then(r => {
    if (r.ok) { const copia = r.clone(); caches.open(CACHE).then(c => c.put(clave, copia)); }
    return r;
  }).catch(() => caches.open(CACHE).then(c => c.match(clave, {ignoreSearch: true})).then(r => r ||
    (e.request.mode === "navigate" ? caches.match("index.html") : new Response("Sin señal", {status: 503})))));
});
