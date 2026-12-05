"""Ajusta las preferencias de temperatura y clorofila de cada especie con capturas reales de la CIAT (IATTC).

Fuente: IATTC, datos de dominio publico de la flota cerquera del Pacifico Oriental, por ano, mes y cuadro de 1°x1°
(atunes en toneladas, picudos en numero de peces). Se cruza cada cuadro-mes con la temperatura del mar (HadISST, 1°)
y la clorofila (VIIRS mensual) de ese mismo mes, y se calcula en que rangos se pesca mas por lance (captura / lances).

Uso:  python codigo/iattc.py codigo/preferencias.json
"""
import csv, io, json, math, re, sys, time, urllib.request, zipfile, datetime
import numpy as np

PAGINA = "https://iattc.org/en-US/Data/Public-domain"
ZONA = (5.0, 17.0, -100.0, -80.0)          # Pacifico de Centroamerica y sur de Mexico
ANIOS = (2012, 2024)                         # VIIRS mensual empieza en 2012
UA = {"User-Agent": "Mozilla/5.0 (Pelagia; datos publicos)"}
ESP = {   # clave en Pelagia -> columnas de la CIAT
    "atun": ["YFT"],                 # aleta amarilla
    "marlin": ["BLM", "BUM", "MLS"], # marlin negro, azul, rayado
    "vela": ["SFA"],                 # pez vela del Indo-Pacifico
}


def bajar(url, intentos=4, timeout=180):
    ult = None
    for i in range(intentos):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()
        except Exception as e:
            ult = e; time.sleep(10 * (i + 1))
    raise RuntimeError(f"no se pudo bajar {url}: {ult}")


def enlaces_iattc():
    html = bajar(PAGINA).decode("utf-8", "replace")
    hrefs = re.findall(r'href=["\']([^"\']+)["\']', html)
    out = {}
    for nombre in ("PublicPSTuna", "PublicPSBillfish"):
        cand = [h for h in hrefs if nombre.lower() in h.lower()]
        if not cand:   # a veces el enlace no lleva el nombre: buscar el texto cercano
            m = re.search(r'href=["\']([^"\']+)["\'][^>]*>[^<]*' + nombre, html, re.I) or re.search(nombre + r'[\s\S]{0,400}?href=["\']([^"\']+)["\']', html, re.I)
            cand = [m.group(1)] if m else []
        if not cand:
            print("Enlaces encontrados en la pagina:"); [print("  ", h) for h in hrefs if "zip" in h.lower() or "attach" in h.lower() or "download" in h.lower()]
            raise RuntimeError(f"no encontre el enlace de {nombre}")
        u = cand[0]
        out[nombre] = u if u.startswith("http") else urllib.request.urljoin(PAGINA, u)
    return out


def leer_zip(url):
    z = zipfile.ZipFile(io.BytesIO(bajar(url)))
    nombre = [n for n in z.namelist() if n.lower().endswith(".csv")][0]
    filas = list(csv.DictReader(io.StringIO(z.read(nombre).decode("utf-8", "replace"))))
    print(f"  {nombre}: {len(filas)} filas · columnas: {list(filas[0].keys())}")
    return filas


def num(x):
    try:
        return float(x)
    except Exception:
        return 0.0


def col(f, *nombres):
    for n in nombres:
        for k in f:
            if k.strip().lower() == n.lower():
                return f[k]
    return None


def erddap_mensual(server, ds, var, extra, stride):
    """Devuelve dict (anio, mes) -> (lats, lons, grid) para la zona y los anios."""
    a0, a1, o0, o1 = ZONA
    t0, t1 = f"{ANIOS[0]}-01-01T00:00:00Z", f"{ANIOS[1]}-12-31T23:59:59Z"
    texto = None
    for lat_q in (f"({a1}):{stride}:({a0})", f"({a0}):{stride}:({a1})"):
        url = f"{server}/griddap/{ds}.csv?{var}[({t0}):1:({t1})]{extra}[{lat_q}][({o0}):{stride}:({o1})]".replace("[", "%5B").replace("]", "%5D")
        try:
            texto = bajar(url, intentos=3, timeout=400).decode(); break
        except Exception as e:
            print("  aviso:", e)
    if texto is None:
        raise RuntimeError(f"sin {ds}")
    filas = list(csv.reader(io.StringIO(texto)))
    cab = filas[0]; filas = filas[2:]
    it, ila, ilo, iv = cab.index("time"), cab.index("latitude"), cab.index("longitude"), cab.index(var)
    por = {}
    for f in filas:
        ym = (int(f[it][:4]), int(f[it][5:7]))
        if f[iv] in ("NaN", ""):
            continue
        por.setdefault(ym, []).append((float(f[ila]), float(f[ilo]), float(f[iv])))
    print(f"  {ds}: {len(por)} meses")
    return por


def promedio_celda(puntos, lat, lon, log=False):
    v = [p[2] for p in puntos if abs(p[0] - lat) <= 0.5 and abs(p[1] - lon) <= 0.5]
    if not v:
        return None
    if log:
        v = [math.log10(max(x, 0.005)) for x in v]
        return 10 ** (sum(v) / len(v))
    return sum(v) / len(v)


def percentiles_pesados(x, w, ps):
    o = np.argsort(x); x = np.asarray(x)[o]; w = np.asarray(w)[o]
    c = np.cumsum(w); c = c / c[-1]
    return [float(np.interp(p, c, x)) for p in ps]


def main():
    salida = sys.argv[1] if len(sys.argv) > 1 else "preferencias.json"
    print("CIAT: buscando enlaces ...")
    enl = enlaces_iattc(); print("  ", enl)
    atun = leer_zip(enl["PublicPSTuna"]); pic = leer_zip(enl["PublicPSBillfish"])
    a0, a1, o0, o1 = ZONA
    celdas = {}   # (anio, mes, lat, lon) -> {lances, especie: captura}
    for filas in (atun, pic):
        for f in filas:
            y, m = int(num(col(f, "Year", "Ano"))), int(num(col(f, "Month", "Mes")))
            la, lo = num(col(f, "LatC1", "Lat", "Latitude")), num(col(f, "LonC1", "Lon", "Longitude"))
            if not (ANIOS[0] <= y <= ANIOS[1] and a0 <= la <= a1 and o0 <= lo <= o1):
                continue
            k = (y, m, la, lo)
            d = celdas.setdefault(k, {"lances_t": 0.0, "lances_b": 0.0})
            sets = num(col(f, "NumSets", "Sets"))
            if filas is atun:
                d["lances_t"] += sets
            else:
                d["lances_b"] += sets
            for e, cols in ESP.items():
                for c in cols:
                    v = col(f, c)
                    if v is not None:
                        d[e] = d.get(e, 0.0) + num(v)
    print(f"  {len(celdas)} cuadros-mes en la zona ({ANIOS[0]}-{ANIOS[1]})")
    print("Temperatura mensual (HadISST) ...")
    sst = erddap_mensual("https://coastwatch.pfeg.noaa.gov/erddap", "erdHadISST", "sst", "", 1)
    print("Clorofila mensual (VIIRS) ...")
    chl = erddap_mensual("https://coastwatch.pfeg.noaa.gov/erddap", "nesdisVHNSQchlaMonthly", "chlor_a", "[0]", 8)
    regs = []
    for (y, m, la, lo), d in celdas.items():
        t = promedio_celda(sst.get((y, m), []), la, lo)
        c = promedio_celda(chl.get((y, m), []), la, lo, log=True)
        if t is None or c is None:
            continue
        regs.append((t, c, d))
    print(f"  {len(regs)} cuadros-mes con temperatura y clorofila")
    pref = {"fuente": "CIAT (IATTC) cerqueros, dominio publico · HadISST · VIIRS", "zona": ZONA, "anios": ANIOS,
            "creado": datetime.date.today().isoformat(), "especies": {}}
    for e in ESP:
        lances = "lances_t" if e == "atun" else "lances_b"
        xs = [(t, c, d[e] / d[lances]) for t, c, d in regs if d.get(lances, 0) > 0 and d.get(e, 0) > 0]
        n = len(xs)
        if n < 40:
            print(f"  {e}: pocos datos ({n})"); continue
        T = [x[0] for x in xs]; Cl = [math.log10(x[1]) for x in xs]; W = [x[2] for x in xs]
        tp = percentiles_pesados(T, W, [0.05, 0.2, 0.8, 0.95])
        cp = [10 ** v for v in percentiles_pesados(Cl, W, [0.05, 0.2, 0.8, 0.95])]
        tf = [round(v * 1.8 + 32, 1) for v in tp]
        pref["especies"][e] = {"t_F": tf, "c": [round(v, 3) for v in cp], "n": n, "captura": round(sum(d.get(e, 0) for _, _, d in regs), 1)}
        print(f"  {e}: n={n} · temperatura {tf} °F · clorofila {[round(v, 3) for v in cp]} mg/m³")
    json.dump(pref, open(salida, "w"), indent=1, ensure_ascii=False)
    print("Listo:", salida)


if __name__ == "__main__":
    main()
