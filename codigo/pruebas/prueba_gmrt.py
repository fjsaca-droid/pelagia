"""Prueba: cuanto del fondo frente a El Salvador tiene multihaz en GMRT (100 m) y cuanto cambia frente a ETOPO 2022."""
import json, os, sys, urllib.request, math
import numpy as np
import netCDF4
import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt

N, S, W, E = 14.4, 12.0, -90.4, -87.4
OUT = sys.argv[1] if len(sys.argv) > 1 else "prueba_gmrt"
os.makedirs(OUT, exist_ok=True)

def bajar(layer):
    url = (f"https://www.gmrt.org/services/GridServer?north={N}&south={S}&west={W}&east={E}"
           f"&layer={layer}&format=netcdf&mresolution=100")
    ruta = os.path.join(OUT, layer + ".nc")
    with urllib.request.urlopen(url, timeout=600) as r, open(ruta, "wb") as f:
        f.write(r.read())
    ds = netCDF4.Dataset(ruta)
    print(layer, {k: v.shape for k, v in ds.variables.items()})
    if "dimension" in ds.variables:   # formato GMT antiguo: z plano, fila 0 = norte
        nx, ny = [int(x) for x in ds.variables["dimension"][:]]
        x0, x1 = [float(x) for x in ds.variables["x_range"][:]]; y0, y1 = [float(x) for x in ds.variables["y_range"][:]]
        zz = ds.variables["z"][:]
        z = np.where(np.ma.getmaskarray(zz), np.nan, np.ma.getdata(zz)).astype("float32").reshape(ny, nx)[::-1]
        lo = np.linspace(x0, x1, nx); la = np.linspace(y0, y1, ny)
    else:
        v = [k for k in ds.variables if ds.variables[k].ndim == 2][0]
        z = np.array(ds.variables[v][:], dtype="float32"); z = np.where(np.ma.getmaskarray(ds.variables[v][:]), np.nan, z)
        xs = [k for k in ds.variables if k.lower() in ("lon", "x", "longitude")]; ys = [k for k in ds.variables if k.lower() in ("lat", "y", "latitude")]
        lo = np.array(ds.variables[xs[0]][:]); la = np.array(ds.variables[ys[0]][:])
        if la[0] > la[-1]: la = la[::-1]; z = z[::-1]
    print(layer, z.shape, "lat", la[0], la[-1], "lon", lo[0], lo[-1], "rango", np.nanmin(z), np.nanmax(z), "NaN %", round(100 * float(np.isnan(z).mean()), 1))
    return la, lo, z

la, lo, topo = bajar("topo")
la2, lo2, mask = bajar("topo-mask")
assert mask.shape == topo.shape, (mask.shape, topo.shape)
med = ~np.isnan(mask)

# distancia aproximada a la costa (mn) con una transformada sencilla sobre la grilla
tierra = topo >= 0
from scipy import ndimage
paso_mn = (la[1] - la[0]) * 60
dist = ndimage.distance_transform_edt(~tierra) * paso_mn

res = {"grilla": list(topo.shape), "resolucion_m": round(paso_mn * 1852, 1)}
for nombre, sel in {
    "plataforma 0-200 m": (topo < 0) & (topo > -200),
    "plataforma a menos de 30 mn": (topo < 0) & (topo > -200) & (dist < 30),
    "talud 200-2000 m": (topo <= -200) & (topo > -2000),
    "todo el mar a menos de 70 mn": (topo < 0) & (dist < 70),
    "talud a menos de 70 mn": (topo <= -200) & (topo > -2000) & (dist < 70),
    "profundo a menos de 70 mn": (topo <= -2000) & (dist < 70),
    "profundo >2000 m": topo <= -2000,
    "todo el mar": topo < 0}.items():
    n = int(sel.sum()); res[nombre] = {"celdas": n, "con_multihaz_%": round(100 * float(med[sel].mean()), 1) if n else None}

# comparacion con ETOPO 2022 (la batimetria fina que usa la app)
try:
    z = np.load(os.path.join(os.path.dirname(__file__), "..", "batimetria_fina.npz"))
    from scipy.interpolate import RegularGridInterpolator
    f = RegularGridInterpolator((z["lats"], z["lons"]), z["prof"], bounds_error=False)
    LA, LO = np.meshgrid(la[::4], lo[::4], indexing="ij")
    et = f(np.stack([LA, LO], -1))
    g = topo[::4, ::4]; m = med[::4, ::4]
    d = np.abs((-et if np.nanmedian(et) > 0 else et) - g)   # la app guarda profundidad positiva
    for nombre, sel in {"plataforma con multihaz": m & (g < 0) & (g > -200), "talud con multihaz": m & (g <= -200) & (g > -2000)}.items():
        if sel.sum(): res["dif_vs_etopo_" + nombre] = {"mediana_m": round(float(np.nanmedian(d[sel])), 1), "p90_m": round(float(np.nanpercentile(d[sel], 90)), 1)}
except Exception as e:
    res["etopo_error"] = str(e)

json.dump(res, open(os.path.join(OUT, "resultado.json"), "w"), indent=1, ensure_ascii=False)
print(json.dumps(res, indent=1, ensure_ascii=False))

# imagenes: donde hay multihaz, y relieve de muestra
fig, ax = plt.subplots(figsize=(10, 8), dpi=110)
ax.imshow(np.where(tierra, np.nan, topo), origin="lower", extent=[lo[0], lo[-1], la[0], la[-1]], cmap="Blues_r", vmin=-5000, vmax=0)
ax.imshow(np.where(med & ~tierra, 1, np.nan), origin="lower", extent=[lo[0], lo[-1], la[0], la[-1]], cmap="autumn", alpha=0.55)
ax.contour(lo, la, topo, levels=[-2000, -1000, -200], colors="k", linewidths=0.5)
ax.contour(lo, la, topo, levels=[0], colors="g", linewidths=1)
ax.contour(lo, la, np.where(tierra, np.nan, dist), levels=[30, 70], colors="m", linewidths=1, linestyles="--")
ax.set_title("GMRT: naranja = multihaz (~100 m); curvas 200/1000/2000 m"); fig.savefig(os.path.join(OUT, "cobertura.png"), bbox_inches="tight")
np.savez_compressed(os.path.join(OUT, "gmrt_sv.npz"), lats=la, lons=lo, topo=topo.astype("float32"), mask=med)
