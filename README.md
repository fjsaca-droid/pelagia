# Pelagia

Cartas satelitales de pesca del Pacífico de Centroamérica: temperatura del mar, clorofila, olas, viento,
corrientes, profundidades, cortes de temperatura y navegación con GPS. Funciona sin señal una vez instalada.

- **App:** https://fjsaca-droid.github.io/pelagia/ (en el teléfono: Compartir → Agregar a inicio)
- **Reporte diario:** se genera solo cada día a las 4:37 am (hora de El Salvador) con GitHub Actions
  (`.github/workflows/reporte.yml`). Para correrlo a mano: pestaña **Actions** → *Reporte diario Pelagia* → *Run workflow*.
- **Código:** `codigo/pelagia.py`. Puntos propios en `codigo/puntos.csv`, zonas en `codigo/zonas.csv`.

## Datos y licencias

- **NOAA** (CoastWatch ACSPO, MUR, Geo-polar Blended, altimetría; GFS y WaveWatch III vía PacIOOS; AOML; RTOFS; ETOPO 2022): dominio público. Pelagia no está afiliada ni respaldada por NOAA.
- **Copernicus Sentinel-3** (clorofila): *Contains modified Copernicus Sentinel data* del año de cada reporte.
- **OpenStreetMap / OpenSeaMap**: costa, esteros, marcas náuticas y fronteras marítimas contienen información de
  OpenStreetMap, disponible en https://www.openstreetmap.org/copyright bajo la
  [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/).
  Los datos derivados `costa.json`, `zee.json`, `codigo/tierra*.geojson`, `codigo/agua.geojson` y `codigo/marcas.json`
  se distribuyen bajo la misma licencia ODbL.
- **Límites de aguas** (`zee.json`): aproximados por equidistancia a partir de las fronteras marítimas de OSM (paquete geo-maps); no son oficiales.
- **Leaflet** 1.9.4: licencia BSD-2 (aviso incluido en `lib/leaflet.js`).

Ayuda para pescar: no usar como equipo de navegación. Ver términos de uso dentro de la app (Ajustes › Términos de uso).
