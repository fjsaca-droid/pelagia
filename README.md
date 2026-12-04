# Pelagia

Cartas satelitales de pesca del Pacífico de Centroamérica: temperatura del mar, clorofila, olas, viento,
corrientes, profundidades, cortes de temperatura y navegación con GPS. Funciona sin señal una vez instalada.

- **App:** https://fjsaca-droid.github.io/pelagia/ (en el teléfono: Compartir → Agregar a inicio)
- **Reporte diario:** se genera solo cada día a las 4:37 am (hora de El Salvador) con GitHub Actions
  (`.github/workflows/reporte.yml`). Para correrlo a mano: pestaña **Actions** → *Reporte diario Pelagia* → *Run workflow*.
- **Código:** `codigo/pelagia.py`. Puntos propios en `codigo/puntos.csv`, zonas en `codigo/zonas.csv`.

Datos: NOAA CoastWatch (ACSPO, MUR, Sentinel-3/Copernicus), NOAA GFS y WaveWatch III (vía PacIOOS), NOAA AOML,
NOAA ETOPO 2022. Costa, esteros y marcas náuticas © colaboradores de OpenStreetMap / OpenSeaMap (ODbL).
Ayuda para pescar: no usar como equipo de navegación.
