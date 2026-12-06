// Pelagia: guarda la app y el ultimo reporte en el telefono para usarla sin senal en el mar.
const CACHE = "pelagia-v17";
const BASICOS = ["./", "index.html", "lib/leaflet.js", "lib/leaflet.css", "lib/images/layers.png", "lib/images/layers-2x.png",
  "manifest.webmanifest", "icono-192.png", "icono-512.png", "icono-48.png", "favicon-32.png", "logo-blanco.png", "logo-oscuro.png", "costa.json", "zee.json", "prof.json", "capa_fondo.png", "capa_fondo_fino.png",
  "capas.json", "datos.json", "capa_sst.png", "capa_chl.png", "capa_olas.png", "capa_nubes.png",
  "temperatura_sv.png", "cortes.png", "clorofila.png", "temperatura.png",
  "ia_marlin.png", "ia_vela.png", "ia_dorado.png", "ia_atun.png", "t/ia_marlin_m4.png", "t/ia_vela_m4.png", "t/ia_dorado_m4.png", "t/ia_atun_m4.png", "t/ia_marlin_m3.png", "t/ia_vela_m3.png", "t/ia_dorado_m3.png", "t/ia_atun_m3.png", "t/ia_marlin_m2.png", "t/ia_vela_m2.png", "t/ia_dorado_m2.png", "t/ia_atun_m2.png", "t/ia_marlin_m1.png", "t/ia_vela_m1.png", "t/ia_dorado_m1.png", "t/ia_atun_m1.png", "t/ia_marlin_p1.png", "t/ia_vela_p1.png", "t/ia_dorado_p1.png", "t/ia_atun_p1.png", "t/ia_marlin_p2.png", "t/ia_vela_p2.png", "t/ia_dorado_p2.png", "t/ia_atun_p2.png", "t/ia_marlin_p3.png", "t/ia_vela_p3.png", "t/ia_dorado_p3.png", "t/ia_atun_p3.png", "t/ia_marlin_p4.png", "t/ia_vela_p4.png", "t/ia_dorado_p4.png", "t/ia_atun_p4.png", "t/ia_marlin_p5.png", "t/ia_vela_p5.png", "t/ia_dorado_p5.png", "t/ia_atun_p5.png",
  "capa_alt.png", "capa_sst_fino.png", "capa_goes.png", "t/capa_alt_m4.png", "t/capa_alt_m3.png", "t/capa_alt_m2.png", "t/capa_alt_m1.png",
  "t/d_m4.json", "t/sst_m4.png", "t/olas_m4.png", "t/chl_m4.png", "t/d_m3.json", "t/sst_m3.png", "t/olas_m3.png", "t/chl_m3.png", "t/d_m2.json", "t/sst_m2.png", "t/olas_m2.png", "t/chl_m2.png", "t/d_m1.json", "t/sst_m1.png", "t/olas_m1.png", "t/chl_m1.png", "t/d_p1.json", "t/sst_p1.png", "t/olas_p1.png", "t/d_p2.json", "t/sst_p2.png", "t/olas_p2.png", "t/d_p3.json", "t/sst_p3.png", "t/olas_p3.png", "t/d_p4.json", "t/sst_p4.png", "t/olas_p4.png", "t/d_p5.json", "t/sst_p5.png", "t/olas_p5.png"];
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
