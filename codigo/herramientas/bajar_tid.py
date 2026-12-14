"""Baja una vez el mapa de origen de GEBCO (TID: que profundidades son medidas y cuales estimadas) para la region de Pelagia
desde el servicio de NOAA (GEBCO_2024 TID) y lo guarda en codigo/tid.npz.
clase: 0 tierra, 1 medida (sonda, multihaz, ENC...), 2 estimada (gravedad satelital, interpolada, curvas de cartas...), 255 sin dato."""
import base64, io, json, os, sys, urllib.request
import numpy as np
import matplotlib.image as mpimg

SRV = "https://gis.ngdc.noaa.gov/arcgis/rest/services/IHO/GEBCO_TID/MapServer"
LAT_MIN, LAT_MAX, LON_MIN, LON_MAX = 7.5, 16.6, -97.0, -83.0
PASO = 1 / 240   # 15 segundos de arco, la grilla de GEBCO
ESTIMADA = ("gravity", "interpolat", "predicted", "contour", "pre-generated", "unknown", "steering", "grid")

def get(url):
    with urllib.request.urlopen(url, timeout=300) as r:
        return r.read()

ley = json.loads(get(SRV + "/legend?f=json"))
colores = []
for capa in ley["layers"]:
    for it in capa["legend"]:
        im = mpimg.imread(io.BytesIO(base64.b64decode(it["imageData"])), format="png")
        c = (im[im.shape[0] // 2, im.shape[1] // 2, :3] * 255).round().astype(int)
        et = (it.get("label") or "").strip(); v = it.get("values")
        low = et.lower()
        clase = 0 if ("land" in low or low.startswith("0")) else (2 if any(k in low for k in ESTIMADA) else 1)
        colores.append((c, clase, et, v))
        print("leyenda:", et, v, tuple(c), "-> clase", clase)

nx = round((LON_MAX - LON_MIN) / PASO); ny = round((LAT_MAX - LAT_MIN) / PASO)
url = (f"{SRV}/export?bbox={LON_MIN},{LAT_MIN},{LON_MAX},{LAT_MAX}&bboxSR=4326&imageSR=4326&size={nx},{ny}"
       f"&format=png32&transparent=true&dpi=96&f=image")
img = mpimg.imread(io.BytesIO(get(url)), format="png")
print("imagen", img.shape)
rgb = (img[..., :3] * 255).round().astype(int); alfa = img[..., 3]
pal = np.array([c for c, *_ in colores]); cls = np.array([k for _, k, *_ in colores], dtype=np.uint8)
d = ((rgb[:, :, None, :] - pal[None, None, :, :]) ** 2).sum(-1)
idx = d.argmin(-1); dist = np.sqrt(d.min(-1))
clase = np.where((alfa > 0.5) & (dist < 30), cls[idx], 255).astype(np.uint8)[::-1]   # fila 0 = sur
tipo = np.where((alfa > 0.5) & (dist < 30), idx, 255).astype(np.uint8)[::-1]          # indice en la leyenda (tipo exacto)
print("pixeles sin color de leyenda:", round(100 * float(((alfa > 0.5) & (dist >= 30)).mean()), 2), "%")
for k, n in ((0, "tierra"), (1, "medida"), (2, "estimada"), (255, "sin dato")):
    print(n, round(100 * float((clase == k).mean()), 1), "%")
lats = LAT_MIN + (np.arange(ny) + 0.5) * (LAT_MAX - LAT_MIN) / ny
lons = LON_MIN + (np.arange(nx) + 0.5) * (LON_MAX - LON_MIN) / nx
ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tid.npz")
np.savez_compressed(ruta, lats=lats, lons=lons, clase=clase, tipo=tipo, leyenda=np.array([e for _, _, e, _ in colores]))
print("guardado", ruta, os.path.getsize(ruta), "bytes")
