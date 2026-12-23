#!/usr/bin/env python3
"""
Pelagia - reporte diario de cartas satelitales

Baja de NOAA (gratis) la temperatura del mar (SST) y la clorofila del
Pacifico de El Salvador y Guatemala, genera los mapas, detecta los cortes
de temperatura y escribe un reporte del dia.

Uso:
    python3 pelagia.py           # datos reales de NOAA
    python3 pelagia.py --demo    # datos simulados, para probar sin internet

Requisitos: Python 3.9+, numpy y matplotlib
    pip3 install numpy matplotlib
Salida: carpeta salida/AAAA-MM-DD/ con PNGs, reporte.txt e index.html
"""
import csv, io, math, os, sys, datetime, urllib.request, urllib.parse, urllib.error, warnings

import socket
_gai = socket.getaddrinfo
def _solo_ipv4(host, port, family=0, *a, **k):
    r = _gai(host, port, socket.AF_INET, *a, **k)
    return r or _gai(host, port, family, *a, **k)
socket.getaddrinfo = _solo_ipv4   # algunos servidores no tienen salida por IPv6

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LogNorm

# ---- Region: Pacifico de Guatemala y El Salvador ----
LAT_MIN, LAT_MAX = 7.5, 16.6
LON_MIN, LON_MAX = -97.0, -83.0

PUERTOS = {
    "La Libertad": (13.49, -89.32),
    "Jaltepeque": (13.29, -88.89),
    "Barra de Santiago": (13.70, -90.02),
    "Jiquilisco (Puerto El Triunfo)": (13.27, -88.55),
    "El Tamarindo": (13.19, -87.91),
    "Acajutla": (13.57, -89.84),
    "Puerto San Jose (GT)": (13.92, -90.82),
    "Huatulco (MX)": (15.74, -96.13),
    "Puerto Chiapas (MX)": (14.70, -92.40),
    "Corinto (NI)": (12.48, -87.17),
    "Flamingo (CR)": (10.43, -85.79),
    "Quepos (CR)": (9.42, -84.17),
}

# Recuadro de El Salvador para la escala de colores: 11°50'-13°50'N, 88°20'-90°20'W
ZOOM_SV = (11 + 50 / 60, 13 + 50 / 60, -(90 + 20 / 60), -(88 + 20 / 60))

RADIO_NM = 80  # millas nauticas desde La Libertad donde se busca el corte

# ---- Fuentes NOAA ERDDAP ----
# Principal: pase de la tarde, 2 km. Respaldo: MUR sin nubes (mas suavizado).
SST = dict(server="https://coastwatch.noaa.gov/erddap", ds="noaacwLEOACSPOSSTL3SnrtPMDay",
           var="sea_surface_temperature", dims=3, stride=2, dias=1)
SST_SIN_NUBES = dict(server="https://coastwatch.pfeg.noaa.gov/erddap", ds="jplMURSST41",
           var="analysed_sst", dims=3, stride=5, dias=1)
SST_RESPALDO = dict(server="https://coastwatch.pfeg.noaa.gov/erddap", ds="jplMURSST41",
           var="analysed_sst", dims=3, stride=5, dias=1)
SST_RESPALDO_BLEND = dict(server="https://coastwatch.noaa.gov/erddap", ds="noaacwBLENDEDsstDNDaily",
           var="analysed_sst", dims=3, stride=1, dias=1)   # analisis sin nubes de NOAA, 5 km: si MUR tampoco responde
CHL_RESPALDO = dict(server="https://coastwatch.pfeg.noaa.gov/erddap", ds="nesdisVHNnoaa20chlaDaily",
           var="chlor_a", dims=4, stride=2, dias=5)
CHL_RESPALDO_360 = dict(CHL_RESPALDO, ds="nesdisVHNnoaa20chlaDaily_Lon0360", lon360=True)   # mismo producto, longitudes 0-360
CHL = [dict(server="https://coastwatch.noaa.gov/erddap", ds=d, var="chlor_a", dims=4, stride=1, dias=5)
       for d in ("noaacwS3AOLCIchlaDaily", "noaacwS3BOLCIchlaDaily")]  # Sentinel-3A y 3B, 4 km, 7 dias


def url_erddap(src, lat_desc):
    la = f"({LAT_MAX}):{src['stride']}:({LAT_MIN})" if lat_desc else f"({LAT_MIN}):{src['stride']}:({LAT_MAX})"
    lo = f"({LON_MIN + 360}):{src['stride']}:({LON_MAX + 360})" if src.get("lon360") else f"({LON_MIN}):{src['stride']}:({LON_MAX})"
    atras = src.get("atras", 0)
    t = (f"[last-{atras}]" if atras else "[(last)]") if src["dias"] == 1 else f"[last-{src['dias'] - 1}:1:last]"
    alt = "[0]" if src["dims"] == 4 else ""
    return f"{src['server']}/griddap/{src['ds']}.csv?{src['var']}{t}{alt}[{la}][{lo}]"


def bajar(src):
    """Devuelve (lats, lons, grid, fecha). Promedia los dias disponibles."""
    ultimo_error = None
    texto = None
    if src["server"] in SIN_CONEXION:
        raise RuntimeError(f"No se pudo bajar {src['ds']}: {src['server']} sin conexion en esta corrida")
    for intento in range(2):   # NOAA a veces tarda o falla: reintentar una vez y si no, pasar al respaldo
        for lat_desc in (False, True):
            url = url_erddap(src, lat_desc).replace("[", "%5B").replace("]", "%5D")
            try:
                print("  bajando", src["ds"], "..." if intento == 0 else f"(reintento {intento})")
                with urllib.request.urlopen(url, timeout=90) as r:
                    texto = r.read().decode("utf-8")
                break
            except urllib.error.HTTPError as e:  # ERDDAP rechaza el orden de latitud equivocado
                ultimo_error = e
            except Exception as e:
                ultimo_error = e
                break
        if texto is not None:
            break
        if intento == 1 and not isinstance(ultimo_error, urllib.error.HTTPError):
            SIN_CONEXION.add(src["server"])   # dos veces sin respuesta: el resto de la corrida no lo vuelve a esperar
            break
        import time; time.sleep(15)
    if texto is None:
        raise RuntimeError(f"No se pudo bajar {src['ds']}: {ultimo_error}")

    filas = list(csv.reader(io.StringIO(texto)))[2:]   # 2 filas de encabezado
    datos = {}
    fechas = set()
    for f in filas:
        t, lat, lon, val = f[0], float(f[-3]), float(f[-2]), f[-1]
        if lon > 180: lon -= 360
        fechas.add(t[:10])
        if val in ("NaN", ""):
            continue
        datos.setdefault((lat, lon), []).append(float(val))
    lats = sorted({k[0] for k in datos} | {float(f[-3]) for f in filas})
    lons = sorted({float(f[-2]) - (360 if float(f[-2]) > 180 else 0) for f in filas})
    li = {v: i for i, v in enumerate(lats)}
    lj = {v: j for j, v in enumerate(lons)}
    grid = np.full((len(lats), len(lons)), np.nan)
    for (lat, lon), vals in datos.items():
        grid[li[lat], lj[lon]] = np.mean(vals)
    return np.array(lats), np.array(lons), grid, max(fechas)


SIN_CONEXION = set()   # servidores que no aceptaron conexion en esta corrida: no se les vuelve a esperar


def _no_conecta(e):
    """True si el servidor no llego a aceptar la conexion (distinto de una respuesta lenta o un error HTTP)."""
    return isinstance(e, urllib.error.URLError) and isinstance(getattr(e, "reason", None), TimeoutError)


def bajar_vars(server, ds, vars_, tsel, extra="", stride=1, lat_desc=True, lon360=False, _intento_formato=0, promedio=False, caja=None):
    """Baja varias variables de ERDDAP para la region en un tiempo dado. Devuelve lats, lons, {var: grilla}, fecha.
    Prueba solo las 4 combinaciones de orden de latitud y longitud 0-360 que usan los distintos servidores."""
    a0, a1, o0, o1 = caja or (LAT_MIN, LAT_MAX, LON_MIN, LON_MAX)
    la = f"({a1}):{stride}:({a0})" if lat_desc else f"({a0}):{stride}:({a1})"
    lo = f"({o0 + 360}):{stride}:({o1 + 360})" if lon360 else f"({o0}):{stride}:({o1})"
    q = ",".join(f"{v}[{tsel}]{extra}[{la}][{lo}]" for v in vars_)
    url = f"{server}/griddap/{ds}.csv?{q}".replace("[", "%5B").replace("]", "%5D")
    if server in SIN_CONEXION:
        raise RuntimeError(f"No se pudo bajar {ds}: {server} sin conexion en esta corrida")
    ultimo = None
    for intento in range(3):
        try:
            texto = urllib.request.urlopen(url, timeout=180).read().decode()
            break
        except urllib.error.HTTPError as e:
            if _intento_formato < 3:
                n = _intento_formato + 1
                return bajar_vars(server, ds, vars_, tsel, extra, stride, lat_desc=(n % 2 == 0), lon360=(n >= 2), _intento_formato=n, promedio=promedio, caja=caja)
            raise
        except Exception as e:
            ultimo = e
            if intento >= 1 and _no_conecta(e):   # cada espera son ~2 min: con dos basta, para no pasarse del limite
                SIN_CONEXION.add(server)
                raise RuntimeError(f"No se pudo bajar {ds}: {ultimo}")
            import time; time.sleep(15 * (intento + 1))
    else:
        raise RuntimeError(f"No se pudo bajar {ds}: {ultimo}")
    filas = list(csv.reader(io.StringIO(texto)))
    cab = filas[0]; filas = filas[2:]
    ila, ilo = cab.index("latitude"), cab.index("longitude")
    aj = lambda x: x - 360 if x > 180 else x
    lats = np.array(sorted({float(f[ila]) for f in filas})); lons = np.array(sorted({aj(float(f[ilo])) for f in filas}))
    li = {v: i for i, v in enumerate(lats)}; lj = {v: j for j, v in enumerate(lons)}
    out = {v: np.full((len(lats), len(lons)), np.nan) for v in vars_}
    suma = {v: np.zeros((len(lats), len(lons))) for v in vars_}; cuenta = {v: np.zeros((len(lats), len(lons))) for v in vars_}
    for f in filas:
        i, j = li[float(f[ila])], lj[aj(float(f[ilo]))]
        for v in vars_:
            x = f[cab.index(v)]
            if x not in ("NaN", ""):
                out[v][i, j] = float(x); suma[v][i, j] += float(x); cuenta[v][i, j] += 1
    if promedio:
        for v in vars_:
            with np.errstate(invalid="ignore"):
                out[v] = np.where(cuenta[v] > 0, suma[v] / np.maximum(cuenta[v], 1), np.nan)
    return lats, lons, out, filas[-1][0] if filas else ""


# Viento (GFS) y olas (WaveWatch III). Primero NOMADS de NOAA (GRIB2, responde bien desde GitHub);
# si falla, NOAA CoastWatch y PacIOOS (ERDDAP), que a veces no aceptan conexion desde GitHub.
NOMADS = "https://nomads.ncep.noaa.gov/cgi-bin"
NOMADS_MAR = {"viento": ("filter_gfs_0p25.pl", "/gfs.{d}/{c}/atmos", "gfs.t{c}z.pgrb2.0p25.f{f:03d}",
                         "&var_UGRD=on&var_VGRD=on&lev_10_m_above_ground=on", {"10u": "ugrd10m", "10v": "vgrd10m"}),
              "olas": ("filter_gfswave.pl", "/gfs.{d}/{c}/wave/gridded", "gfswave.t{c}z.global.0p25.f{f:03d}.grib2",
                       "&var_HTSGW=on&var_DIRPW=on&var_PERPW=on&lev_surface=on", {"swh": "Thgt", "dirpw": "Tdir", "perpw": "Tper"})}
FUENTES_MAR = {"viento": [("https://coastwatch.pfeg.noaa.gov/erddap", "NCEP_Global_Best", ""), ("https://pae-paha.pacioos.hawaii.edu/erddap", "ncep_global", "")],
               "olas": [("https://coastwatch.pfeg.noaa.gov/erddap", "NWW3_Global_Best", "[0]"), ("https://pae-paha.pacioos.hawaii.edu/erddap", "ww3_global", "[0]")]}


def bajar_nomads(tipo, vars_, tsel):
    """GFS / GFS-Wave de NOMADS para la hora pedida (tsel = "(AAAA-MM-DDTHH:MM:SSZ)"): usa la corrida mas reciente
    publicada que no sea posterior a esa hora (pasado: analisis f000 de esa hora; hoy y pronostico: horas adelante)."""
    import eccodes, tempfile
    prog, dir_, arch, sel, nombres = NOMADS_MAR[tipo]
    T = datetime.datetime.strptime(tsel.strip("()"), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    ahora = datetime.datetime.now(datetime.timezone.utc)
    c = min(T, ahora - datetime.timedelta(hours=3))
    c = c.replace(hour=c.hour // 6 * 6, minute=0, second=0, microsecond=0)
    ultimo = None
    for _ in range(5):   # la corrida mas reciente puede no estar completa: prueba hasta 4 anteriores
        f = int((T - c).total_seconds() // 3600)
        if f > 120: f -= f % 3
        url = (f"{NOMADS}/{prog}?dir={urllib.parse.quote(dir_.format(d=c.strftime('%Y%m%d'), c=c.strftime('%H')))}"
               f"&file={arch.format(c=c.strftime('%H'), f=f)}{sel}&subregion=&toplat={LAT_MAX}&bottomlat={LAT_MIN}"
               f"&leftlon={LON_MIN + 360}&rightlon={LON_MAX + 360}")
        try:
            datos = urllib.request.urlopen(url, timeout=90).read()
            if datos[:4] != b"GRIB": raise RuntimeError("respuesta sin GRIB")
            break
        except Exception as e:
            ultimo = e; c -= datetime.timedelta(hours=6)
    else:
        raise RuntimeError(f"No se pudo bajar GFS ({tipo}) de NOMADS: {ultimo}")
    out = {}
    with tempfile.TemporaryFile() as fh:
        fh.write(datos); fh.seek(0)
        while (h := eccodes.codes_grib_new_from_file(fh)) is not None:
            try:
                k = nombres.get(eccodes.codes_get(h, "shortName"))
                if k:
                    ni, nj = eccodes.codes_get(h, "Ni"), eccodes.codes_get(h, "Nj")
                    v = eccodes.codes_get_values(h).reshape(nj, ni)
                    v = np.where(v == eccodes.codes_get(h, "missingValue"), np.nan, v)
                    la = np.array(eccodes.codes_get_array(h, "distinctLatitudes")); lo = np.array(eccodes.codes_get_array(h, "distinctLongitudes"))
                    if eccodes.codes_get(h, "jScansPositively") == 0: v = v[::-1]
                    lo = np.where(lo > 180, lo - 360, lo); orden = np.argsort(lo)
                    out[k] = (np.sort(la), lo[orden], v[:, orden])
            finally:
                eccodes.codes_release(h)
    if not all(k in out for k in vars_):
        raise RuntimeError(f"GFS ({tipo}) de NOMADS incompleto: {sorted(out)}")
    la, lo = out[vars_[0]][0], out[vars_[0]][1]
    return la, lo, {k: out[k][2] for k in vars_}, T.strftime("%Y-%m-%dT%H:%M:%SZ")


def bajar_mar(tipo, vars_, tsel):
    errores = []
    try:
        return bajar_nomads(tipo, vars_, tsel)
    except Exception as e:
        errores.append(f"NOMADS: {e}")
    for server, ds, extra in FUENTES_MAR[tipo]:
        try:
            return bajar_vars(server, ds, vars_, tsel, extra=extra)
        except Exception as e:
            errores.append(f"{ds}: {e}")
    raise RuntimeError(" / ".join(errores))


def bajar_mar_y_viento():
    """Viento (GFS), olas (WaveWatch III) para hoy al mediodia, y corrientes (ultimo dia)."""
    hoy = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT18:00:00Z")   # 12:00 en El Salvador
    res = {}
    try:
        print("  bajando viento (GFS) ...")
        la, lo, g, t = bajar_mar("viento", ["ugrd10m", "vgrd10m"], f"({hoy})")
        res["viento"] = (la, lo, g["ugrd10m"] * 1.94384, g["vgrd10m"] * 1.94384, t)   # m/s -> nudos
    except Exception as e:
        print("  aviso: sin viento:", e)
    try:
        print("  bajando olas (WaveWatch III) ...")
        la, lo, g, t = bajar_mar("olas", ["Thgt", "Tdir", "Tper"], f"({hoy})")
        res["olas"] = (la, lo, g["Thgt"] * 3.28084, g["Tdir"], g["Tper"], t)   # m -> pies
    except Exception as e:
        print("  aviso: sin olas:", e)
    try:
        print("  bajando corrientes ...")
        la, lo, g, t = bajar_vars("https://cwcgom.aoml.noaa.gov/erddap", "miamicurrents", ["u_current", "v_current"], "(last)")
        res["corr"] = (la, lo, g["u_current"] * 1.94384, g["v_current"] * 1.94384, t)   # m/s -> nudos
    except Exception as e:
        print("  aviso: sin corrientes:", e)
    return res


def demo():
    """Campos simulados con forma realista (costa al norte, agua calida al SO)."""
    lats = np.linspace(LAT_MIN, LAT_MAX, 104)
    lons = np.linspace(LON_MIN, LON_MAX, 174)
    LO, LA = np.meshgrid(lons, lats)
    costa = 13.95 - 0.12 * (LO + 92.5) + 0.05 * np.sin(LO * 3)
    tierra = LA > costa
    rng = np.random.default_rng(4)
    sst = 27.2 + 1.6 * np.tanh(((LA - 12.9) + 0.35 * (LO + 89.8)) * 3.2) * -1
    sst += 0.6 * np.exp(-(((LO + 90.6) / 0.5) ** 2 + ((LA - 12.4) / 0.4) ** 2))
    sst += rng.normal(0, 0.05, sst.shape)
    chl = np.exp(-(costa - LA) * 2.2) * 4 + 0.07 + 0.05 * rng.random(sst.shape)
    sst[tierra] = np.nan
    chl[tierra] = np.nan
    chl[rng.random(chl.shape) < 0.12] = np.nan  # nubes
    hoy = datetime.date.today().isoformat()
    return (lats, lons, sst, hoy), (lats, lons, chl, hoy)


def detectar_cortes(lats, lons, sst):
    """Gradiente de temperatura en grados C por km. Devuelve grad y el punto mas fuerte."""
    dlat_km = np.gradient(lats) * 111.0
    dlon_km = np.gradient(lons) * 111.0 * np.cos(np.radians(lats.mean()))
    s = sst.copy()
    # suavizado simple 3x3 ignorando NaN
    pad = np.pad(s, 1, constant_values=np.nan)
    pila = np.stack([pad[i:i + s.shape[0], j:j + s.shape[1]] for i in range(3) for j in range(3)])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        s = np.nanmean(pila, axis=0)
    gy, gx = np.gradient(s)
    grad = np.hypot(gy / dlat_km[:, None], gx / dlon_km[None, :])
    grad[np.isnan(sst)] = np.nan
    # ignorar los 10 km pegados a la costa (ruido de borde)
    cerca_costa = np.zeros_like(sst, dtype=bool)
    tierra = np.isnan(sst)
    for di in range(-3, 4):
        for dj in range(-3, 4):
            cerca_costa |= np.roll(np.roll(tierra, di, 0), dj, 1)
    g = np.where(cerca_costa, np.nan, grad)
    g[:4, :] = np.nan; g[-4:, :] = np.nan; g[:, :4] = np.nan; g[:, -4:] = np.nan  # bordes del mapa
    # solo dentro del radio de pesca (RADIO_NM desde La Libertad)
    LA, LO = np.meshgrid(lats, lons, indexing="ij")
    b0, l0 = PUERTOS["La Libertad"]
    dist_nm = 60 * np.hypot(LA - b0, (LO - l0) * math.cos(math.radians(b0)))
    g[dist_nm > RADIO_NM] = np.nan
    i, j = np.unravel_index(np.nanargmax(g), g.shape)
    return grad, (lats[i], lons[j], sst[i, j], g[i, j])


def distancia_rumbo(a, b):
    """Millas nauticas y rumbo de a hacia b."""
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    d = 2 * math.asin(math.sqrt(math.sin((la2 - la1) / 2) ** 2 +
                                math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2))
    nm = d * 3440.065
    br = math.degrees(math.atan2(math.sin(lo2 - lo1) * math.cos(la2),
                                 math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)))
    rumbos = ["N", "NE", "E", "SE", "S", "SO", "O", "NO"]
    return nm, rumbos[int(((br + 360) % 360 + 22.5) // 45) % 8]



def _etopo_franjas(la0, la1, lo0, lo1, paso):
    lats_l, lons, filas_prof = [], None, []
    la = la0
    while la < la1 - 1e-9:
        la2 = min(la + 0.5, la1)
        url = (f"https://coastwatch.pfeg.noaa.gov/erddap/griddap/ETOPO_2022_v1_15s.csv?z"
               f"[({la}):{paso}:({la2})][({lo0}):{paso}:({lo1})]").replace("[", "%5B").replace("]", "%5D")
        filas = list(csv.reader(io.StringIO(urllib.request.urlopen(url, timeout=300).read().decode())))[2:]
        fl = sorted({float(f[0]) for f in filas}); fo = sorted({float(f[1]) for f in filas})
        li = {v: i for i, v in enumerate(fl)}; lj = {v: j for j, v in enumerate(fo)}
        g = np.full((len(fl), len(fo)), np.nan, dtype=np.float32)
        for f in filas:
            g[li[float(f[0])], lj[float(f[1])]] = -float(f[2])
        if lats_l and abs(fl[0] - lats_l[-1]) < 1e-6:
            fl = fl[1:]; g = g[1:]
        lats_l += fl; filas_prof.append(g); lons = np.array(fo)
        la = la2
    return np.array(lats_l), lons, np.vstack(filas_prof)


# Zona con batimetria a resolucion completa (15" ~ 450 m)
ZONA_FINA = (11.5, 14.6, -92.5, -87.3)


def bajar_batimetria_fina():
    cache = os.path.join(os.path.dirname(os.path.abspath(__file__)), "batimetria_fina.npz")
    if os.path.exists(cache):
        z = np.load(cache)
        return z["lats"], z["lons"], z["prof"]
    print("  bajando batimetria a resolucion completa para El Salvador/Guatemala (solo la primera vez) ...")
    la, lo, pr = _etopo_franjas(*ZONA_FINA, 1)
    np.savez_compressed(cache, lats=la, lons=lo, prof=pr)
    return la, lo, pr


def bajar_batimetria():
    """Profundidades de NOAA ETOPO 2022 (incluye GEBCO), 15 segundos de arco, usadas cada 30" (~900 m).
    Se baja una vez y se guarda en batimetria.npz."""
    cache = os.path.join(os.path.dirname(os.path.abspath(__file__)), "batimetria.npz")
    if os.path.exists(cache):
        z = np.load(cache)
        if z.get("version") is not None and int(z["version"]) == 2:
            return z["lats"], z["lons"], z["prof"]
    lats_l, lons, filas_prof = [], None, []
    print("  bajando batimetria detallada ETOPO 2022 (solo la primera vez, tarda) ...")
    paso_lat = 1.0
    la = LAT_MIN
    while la < LAT_MAX - 1e-9:   # por franjas, para no pedir un archivo enorme
        la2 = min(la + paso_lat, LAT_MAX)
        url = (f"https://coastwatch.pfeg.noaa.gov/erddap/griddap/ETOPO_2022_v1_15s.csv?z"
               f"[({la}):2:({la2})][({LON_MIN}):2:({LON_MAX})]").replace("[", "%5B").replace("]", "%5D")
        texto = urllib.request.urlopen(url, timeout=300).read().decode()
        filas = list(csv.reader(io.StringIO(texto)))[2:]
        fl = sorted({float(f[0]) for f in filas}); fo = sorted({float(f[1]) for f in filas})
        li = {v: i for i, v in enumerate(fl)}; lj = {v: j for j, v in enumerate(fo)}
        g = np.full((len(fl), len(fo)), np.nan)
        for f in filas:
            g[li[float(f[0])], lj[float(f[1])]] = -float(f[2])
        if lats_l and abs(fl[0] - lats_l[-1]) < 1e-6:   # fila repetida en el borde de la franja
            fl = fl[1:]; g = g[1:]
        lats_l += fl; filas_prof.append(g); lons = np.array(fo)
        la = la2
    lats = np.array(lats_l); prof = np.vstack(filas_prof)
    np.savez_compressed(cache, lats=lats, lons=lons, prof=prof.astype(np.float32), version=2)
    return lats, lons, prof


def leer_coord(txt):
    """Acepta 13.58, -89.87, 13°35'N, 89°52'W o 13 35.0 N."""
    t = txt.strip().upper().replace("°", " ").replace("'", " ").replace('"', " ")
    signo = -1 if (t.endswith("W") or t.endswith("O") or t.endswith("S") or t.startswith("-")) else 1
    t = t.rstrip("NSEWO ").lstrip("-")
    partes = [float(x) for x in t.split()]
    v = partes[0] + (partes[1] / 60 if len(partes) > 1 else 0) + (partes[2] / 3600 if len(partes) > 2 else 0)
    return signo * v


def leer_puntos():
    """Lee puntos.csv (nombre,lat,lon,radio_nm). radio_nm > 0 dibuja un circulo de esa zona."""
    archivo = os.path.join(os.path.dirname(os.path.abspath(__file__)), "puntos.csv")
    puntos = []
    if os.path.exists(archivo):
        with open(archivo, encoding="utf-8") as fh:
            for f in csv.DictReader(l for l in fh if l.strip() and not l.startswith("#")):
                try:
                    puntos.append((f["nombre"].strip(), leer_coord(f["lat"]), leer_coord(f["lon"]),
                                   float(f.get("radio_nm") or 0)))
                except Exception as e:
                    print("  aviso: punto ignorado", f, e)
    return puntos


PUNTOS = leer_puntos()


def leer_zonas():
    """Lee zonas.csv (nombre,lat,lon): las filas con el mismo nombre son las esquinas de una zona."""
    archivo = os.path.join(os.path.dirname(os.path.abspath(__file__)), "zonas.csv")
    zonas = {}
    if os.path.exists(archivo):
        with open(archivo, encoding="utf-8") as fh:
            for f in csv.DictReader(l for l in fh if l.strip() and not l.startswith("#")):
                try:
                    zonas.setdefault(f["nombre"].strip(), []).append((leer_coord(f["lat"]), leer_coord(f["lon"])))
                except Exception as e:
                    print("  aviso: esquina ignorada", f, e)
    return zonas


ZONAS = leer_zonas()

# ---- Carta nautica libre: OpenSeaMap / OpenStreetMap (datos ODbL) via Overpass ----
OVERPASS = "https://overpass-api.de/api/interpreter"
ESTILO_MARCAS = {   # tipo OSM -> (marcador, color, nombre en espanol)
    "dumping_ground": ("s", "#FF8C00", "Zona de vertido"),
    "wreck": ("X", "#FF3B30", "Naufragio"),
    "rock": ("+", "#FF3B30", "Roca"),
    "obstruction": ("x", "#FF3B30", "Obstrucción"),
    "light_major": ("*", "#FFE600", "Faro"),
    "light_minor": ("*", "#FFE600", "Luz"),
    "landmark": ("^", "#FFFFFF", "Punto notable"),
    "anchorage": ("v", "#7FDBFF", "Fondeadero"),
    "harbour": ("h", "#7FDBFF", "Puerto"),
    "restricted_area": ("s", "#FF8C00", "Área restringida"),
    "mooring": ("o", "#7FDBFF", "Amarre"),
    "pile": ("|", "#FFFFFF", "Pilote"),
    "buoy_lateral": ("o", "#FF5E8A", "Boya"),
}


def bajar_marcas():
    """Marcas nauticas de OpenStreetMap (seamark:*) en la region. Cache de 7 dias en marcas.json."""
    import json, time
    cache = os.path.join(os.path.dirname(os.path.abspath(__file__)), "marcas.json")
    if os.path.exists(cache) and time.time() - os.path.getmtime(cache) < 7 * 86400:
        return json.load(open(cache, encoding="utf-8"))
    try:
        return _bajar_marcas(cache)
    except Exception as e:
        if os.path.exists(cache):   # sin conexion: usar la copia guardada aunque sea vieja
            print("  aviso: uso marcas guardadas,", e)
            return json.load(open(cache, encoding="utf-8"))
        raise


def _bajar_marcas(cache):
    import json
    q = (f'[out:json][timeout:90];(nwr["seamark:type"]({LAT_MIN},{LON_MIN},{LAT_MAX},{LON_MAX}););out center tags;')
    req = urllib.request.Request(OVERPASS, data=("data=" + urllib.parse.quote(q)).encode(),
                                 headers={"User-Agent": "Pelagia/0.1 (cartas de pesca)"})
    print("  bajando marcas nauticas de OpenSeaMap ...")
    datos = json.loads(urllib.request.urlopen(req, timeout=150).read().decode())
    marcas = []
    for e in datos.get("elements", []):
        t = e.get("tags", {})
        la = e.get("lat", e.get("center", {}).get("lat")); lo = e.get("lon", e.get("center", {}).get("lon"))
        if la is None:
            continue
        tipo = t.get("seamark:type", "")
        if tipo in ("gate", "bridge", "lock_basin"):   # obras de rio, no sirven en el mar
            continue
        nombre = t.get("seamark:name") or t.get("name") or ""
        marcas.append(dict(tipo=tipo, lat=la, lon=lo, nombre=nombre))
    json.dump(marcas, open(cache, "w", encoding="utf-8"), ensure_ascii=False)
    return marcas


def leer_tierra():
    """Costa vectorial desde tierra.geojson: tierra de OpenStreetMap con esteros y lagunas costeras recortados."""
    import json
    for nombre in ("tierra.geojson", "tierra_simple.geojson"):
        archivo = os.path.join(os.path.dirname(os.path.abspath(__file__)), nombre)
        if os.path.exists(archivo):
            return json.load(open(archivo, encoding="utf-8"))
    return None


TIERRA = leer_tierra()


def leer_agua():
    """Esteros, lagunas costeras y canales (OpenStreetMap) desde agua.geojson."""
    import json
    archivo = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agua.geojson")
    return json.load(open(archivo, encoding="utf-8")) if os.path.exists(archivo) else None


AGUA = leer_agua()
COLOR_ESTERO = "#3A8FD0"


def rellenar_costa(grid, no_tocar=None, pasos=5):
    """Solo para dibujar: extiende los datos unas celdas hacia tierra para que la costa vectorial
    tape el borde y no se vean cuadritos. No toca las nubes."""
    g = grid.copy()
    for _ in range(pasos):
        vacio = np.isnan(g)
        if no_tocar is not None and no_tocar.shape == g.shape:
            vacio &= ~no_tocar
        if not vacio.any():
            break
        pad = np.pad(g, 1, constant_values=np.nan)
        vec = np.stack([pad[1 + di:1 + di + g.shape[0], 1 + dj:1 + dj + g.shape[1]]
                        for di in (-1, 0, 1) for dj in (-1, 0, 1) if di or dj])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            media = np.nanmean(vec, axis=0)
        g[vacio & ~np.isnan(media)] = media[vacio & ~np.isnan(media)]
    return g


MARCAS = []
NUBES = [None]   # mascara de nubes del pase de la tarde (para pintarlas en gris)


def gms(v, eje):
    """Formato de grados y minutos: 13°20'N / 89°50'W."""
    a = abs(v); g = int(a + 1e-9); m = round((a - g) * 60)
    if m == 60: g, m = g + 1, 0
    letra = ("N" if v >= 0 else "S") if eje == "lat" else ("W" if v < 0 else "E")
    return f"{g}°{m:02d}'{letra}"


def a_f(c):
    return c * 9 / 5 + 32


def mapa(lats, lons, grid, titulo, archivo, cmap, etiqueta, norm=None, cortes=None,
         bati=None, zoom=None, vmin=None, vmax=None, cortes_fc=None, estimado=None):
    la0, la1, lo0, lo1 = zoom if zoom else (LAT_MIN, LAT_MAX, LON_MIN, LON_MAX)
    paso = 10 / 60 if zoom else 1.0
    fig, ax = plt.subplots(figsize=(9, 8) if zoom else (11, 8), dpi=130)
    ax.set_facecolor("#14261F")  # tierra / sin dato
    nub = NUBES[0] if (etiqueta == "°F" and NUBES[0] is not None and NUBES[0].shape == grid.shape) else None
    if TIERRA is not None:
        grid = rellenar_costa(grid, nub)
    im = ax.pcolormesh(lons, lats, grid, cmap=cmap, norm=norm, vmin=vmin, vmax=vmax, shading="auto")
    if TIERRA is not None:
        from matplotlib.path import Path as _Path
        from matplotlib.patches import PathPatch as _PP
        for f in TIERRA["features"]:
            verts, codes = [], []
            for anillo in f["geometry"]["coordinates"]:   # exterior + huecos (esteros, lagunas)
                verts += anillo; codes += [_Path.MOVETO] + [_Path.LINETO] * (len(anillo) - 2) + [_Path.CLOSEPOLY]
            ax.add_patch(_PP(_Path(verts, codes), facecolor="#14261F", edgecolor="#B8C9BF", lw=0.5, zorder=2.5))
        for f in (AGUA or {"features": []})["features"]:
            verts, codes = [], []
            for anillo in f["geometry"]["coordinates"]:
                verts += anillo; codes += [_Path.MOVETO] + [_Path.LINETO] * (len(anillo) - 2) + [_Path.CLOSEPOLY]
            ax.add_patch(_PP(_Path(verts, codes), facecolor=COLOR_ESTERO, edgecolor="none", zorder=2.6))
    if etiqueta == "°F" and NUBES[0] is not None and NUBES[0].shape == grid.shape:
        ax.pcolormesh(lons, lats, np.where(NUBES[0], 1.0, np.nan), cmap=matplotlib.colors.ListedColormap(["#C8CED3"]),
                      shading="auto")
    if estimado is not None and estimado.shape == grid.shape and estimado.any():   # dato estimado bajo nubes: rayado
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ax.contourf(lons, lats, estimado.astype(float), levels=[0.5, 1.5], colors="none", hatches=["////"])
    if bati is not None:
        bl, bo, bp = bati
        if zoom:   # mapas de El Salvador: isobatas negras y marcadas, con mas niveles en lo hondo (como las cartas de pesca)
            pies = NIVELES_PIES_SV
            cs = ax.contour(bo, bl, bp, levels=[p * 0.3048 for p in pies], colors="black",
                            linewidths=[1.1 if p >= 1000 else 0.8 for p in pies], alpha=0.9)
        else:
            pies = [120, 300, 600, 1000, 3000, 10000]
            cs = ax.contour(bo, bl, bp, levels=[p * 0.3048 for p in pies], colors="black", linewidths=0.5, alpha=0.7)
        ax.clabel(cs, fmt=lambda v: f"{round(v / 0.3048):,} ft".replace(",", " "), fontsize=6.5, inline=True)
    if cortes_fc is not None:
        for f in cortes_fc["features"]:
            c = np.array(f["geometry"]["coordinates"])
            ax.plot(c[:, 0], c[:, 1], color="white", lw=2, zorder=2.7)
    elif cortes is not None:
        ax.contour(lons, lats, cortes, levels=[np.nanpercentile(cortes, 95)], colors="white", linewidths=1.6)
    for nombre, (la, lo) in PUERTOS.items():
        if la0 <= la <= la1 and lo0 <= lo <= lo1:
            ax.plot(lo, la, "o", color="red", ms=5, mec="white")
            ax.annotate(nombre, (lo, la), xytext=(4, 6), textcoords="offset points", color="white", fontsize=8,
                        fontweight="bold")
    vistos = set()
    for m in MARCAS:
        if not (la0 <= m["lat"] <= la1 and lo0 <= m["lon"] <= lo1):
            continue
        mk, col, nom_tipo = ESTILO_MARCAS.get(m["tipo"], (".", "#DDDDDD", m["tipo"]))
        ax.plot(m["lon"], m["lat"], marker=mk, color=col, ms=6 if mk != "." else 4, mec="black", mew=0.6,
                label=nom_tipo if nom_tipo not in vistos else None, ls="none")
        vistos.add(nom_tipo)
        if m["nombre"] and zoom:
            ax.annotate(m["nombre"][:28], (m["lon"], m["lat"]), xytext=(4, 3), textcoords="offset points",
                        color=col, fontsize=6.5)
    if vistos:
        ax.legend(loc="lower left", fontsize=7, framealpha=0.85, title="OpenSeaMap", title_fontsize=7)
    for nombre, esquinas in ZONAS.items():
        ys = [p[0] for p in esquinas] + [esquinas[0][0]]
        xs = [p[1] for p in esquinas] + [esquinas[0][1]]
        ax.fill(xs, ys, facecolor="#FF8C00", alpha=0.12, edgecolor="none")
        ax.plot(xs, ys, color="#FF8C00", lw=1.8, ls="--")
        cy, cx = np.mean(ys[:-1]), np.mean(xs[:-1])
        if la0 <= cy <= la1 and lo0 <= cx <= lo1:
            ax.annotate(nombre, (cx, cy), ha="center", va="center", color="#FFB347", fontsize=7.5 if zoom else 6.5,
                        fontweight="bold", bbox=dict(boxstyle="round,pad=0.2", fc="#07131F", ec="none", alpha=0.6))
    for nombre, la, lo, r in PUNTOS:
        if not (la0 - 0.5 <= la <= la1 + 0.5 and lo0 - 0.5 <= lo <= lo1 + 0.5):
            continue
        if r > 0:
            th = np.linspace(0, 2 * np.pi, 120)
            ax.plot(lo + r / 60 / math.cos(math.radians(la)) * np.cos(th), la + r / 60 * np.sin(th),
                    color="#FFE600", lw=1.6, ls="--")
        ax.plot(lo, la, marker="D", color="#FFE600", ms=8, mec="black", mew=1.2)
        ax.annotate(nombre, (lo, la), xytext=(7, -13), textcoords="offset points", color="#FFE600",
                    fontsize=8, fontweight="bold",
                    bbox=dict(boxstyle="round,pad=0.25", fc="#07131F", ec="#FFE600", lw=0.8, alpha=0.85))
    ax.set_xlim(lo0, lo1); ax.set_ylim(la0, la1)
    ax.set_aspect(1 / math.cos(math.radians((la0 + la1) / 2)))
    ax.set_xticks(np.arange(math.ceil(lo0 / paso) * paso, lo1 + 1e-6, paso))
    ax.set_yticks(np.arange(math.ceil(la0 / paso) * paso, la1 + 1e-6, paso))
    ax.xaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: gms(v, "lon")))
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: gms(v, "lat")))
    ax.tick_params(labelsize=7.5); plt.setp(ax.get_xticklabels(), rotation=45, ha="right")
    ax.grid(color="#C0392B", linewidth=0.5, alpha=0.6)
    ax.set_title(titulo, fontsize=11.5)
    fig.colorbar(im, ax=ax, label=etiqueta, shrink=0.8)
    fig.tight_layout()
    fig.savefig(archivo)
    plt.close(fig)



# ======================= MAPA INTERACTIVO =======================

def _cmap_temp():
    """Escala de temperatura de las cartas de pesca: morado -> azul -> celeste -> verde claro -> amarillo -> naranja -> rojo oscuro."""
    from matplotlib import colors
    return colors.LinearSegmentedColormap.from_list("pelagia_t", ['#74167F', '#69198E', '#5A249B', '#4D30AA', '#433DBA', '#3B4AC2', '#3459D0', '#3369D9', '#3577E7', '#3C83ED', '#4691F6', '#509FF5', '#5BACF8', '#67BBF9', '#74C9F9', '#81D7F8', '#8EE7FB', '#9AF7F8', '#A0FCF0', '#A0FCD4', '#9FFBC2', '#A0FCA7', '#A3FC89', '#B4FC8E', '#CBFA8E', '#DCFE91', '#F6FD91', '#FCF989', '#FAEA7F', '#F6DC71', '#F6CA67', '#F4BC5A', '#F2B04E', '#F1A348', '#F0963E', '#EA8A35', '#E07D30', '#D36F2B', '#C76226', '#B95621', '#AB461C', '#9C3819', '#922C18', '#812015', '#6A1B18', '#6F1912'])


CMAP_T = _cmap_temp()


def pasos_temp(fmin, fmax):
    """Franjas de color de temperatura: cada 0.5 °F (o 1 °F si el rango es grande)."""
    paso = 0.5 if fmax - fmin <= 11 else 1.0
    return list(np.arange(fmin, fmax + paso / 2, paso))


def _mas_fino(grid, f, celdas=False):
    """Interpola la grilla f veces mas fina (bilineal) para que los bordes de las franjas salgan suaves.
    celdas=False: (n-1)*f+1 puntos de centro a centro (para graficar con sus coordenadas).
    celdas=True: n*f pixeles que llenan las celdas de borde a borde, para las capas PNG que el mapa
    estira entre _limites (asi cada pixel queda exactamente sobre su lugar)."""
    ny, nx = grid.shape
    if celdas:
        yi = np.clip((np.arange(ny * f) + 0.5) / f - 0.5, 0, ny - 1); xi = np.clip((np.arange(nx * f) + 0.5) / f - 0.5, 0, nx - 1)
    else:
        yi = np.linspace(0, ny - 1, (ny - 1) * f + 1); xi = np.linspace(0, nx - 1, (nx - 1) * f + 1)
    i0 = np.clip(np.floor(yi).astype(int), 0, ny - 2); j0 = np.clip(np.floor(xi).astype(int), 0, nx - 2)
    dy = (yi - i0)[:, None]; dx = (xi - j0)[None, :]
    a = grid[np.ix_(i0, j0)]; b = grid[np.ix_(i0 + 1, j0)]; c = grid[np.ix_(i0, j0 + 1)]; d = grid[np.ix_(i0 + 1, j0 + 1)]
    out = a * (1 - dy) * (1 - dx) + b * dy * (1 - dx) + c * (1 - dy) * dx + d * dy * dx
    # donde falta un vecino (costa), usar el vecino mas cercano para no comerse el borde
    cerca = grid[np.ix_(np.clip(np.round(yi).astype(int), 0, ny - 1), np.clip(np.round(xi).astype(int), 0, nx - 1))]
    return np.where(np.isnan(out), cerca, out)


def _png_capa(grid, archivo, cmap, vmin=None, vmax=None, norm=None, color_nan="#14261F", nubes=None, relleno=None, pasos=None, fino=1):
    """Guarda la grilla como imagen pura (sin ejes) para usar de capa en el mapa."""
    from matplotlib import cm, colors
    c = plt.get_cmap(cmap)
    nrm = norm or colors.Normalize(vmin=vmin, vmax=vmax)
    if fino > 1:
        grid = _mas_fino(grid, fino, celdas=True)   # n*fino pixeles: cada celda ocupa exactamente fino x fino
        if nubes is not None: nubes = np.repeat(np.repeat(nubes, fino, 0), fino, 1)
        if relleno is not None: relleno = np.repeat(np.repeat(relleno, fino, 0), fino, 1)
    if pasos is not None:   # franjas: un color fijo por cada escalon
        nb = len(pasos) - 1
        c = colors.ListedColormap([plt.get_cmap(cmap)((k + 0.5) / nb) for k in range(nb)])
        c.set_under(plt.get_cmap(cmap)(0.0)); c.set_over(plt.get_cmap(cmap)(1.0))
        nrm = colors.BoundaryNorm(pasos, nb)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        rgba = c(nrm(np.ma.masked_invalid(grid)))
    rgba[np.isnan(grid)] = colors.to_rgba(color_nan)
    if nubes is not None and nubes.shape == grid.shape:
        rgba[nubes] = colors.to_rgba("#C8CED3")
    if relleno is not None and relleno.shape == grid.shape:   # dato estimado (bajo nubes): rayas claras
        ii, jj = np.indices(grid.shape)
        raya = relleno & ~np.isnan(grid) & (((ii + jj) % (6 * fino)) < 2 * fino)
        rgba[raya, :3] = rgba[raya, :3] * 0.45 + 0.55
    plt.imsave(archivo, np.flipud(rgba))


CMAP_FONDO = None


def _png_relieve(lats, lons, prof, archivo):
    """Fondo marino sombreado (relieve) coloreado por profundidad."""
    from matplotlib.colors import LightSource, LinearSegmentedColormap, to_rgba
    global CMAP_FONDO
    if CMAP_FONDO is None:
        CMAP_FONDO = LinearSegmentedColormap.from_list("fondo", ["#04122B", "#0B3D7A", "#1F7BB8", "#58B9D8", "#BDEBF2"])
    z = np.nan_to_num(prof.astype(float), nan=0.0)
    dy = float(abs(lats[1] - lats[0])) * 111000; dx = float(abs(lons[1] - lons[0])) * 111000 * math.cos(math.radians(float(lats.mean())))
    ls = LightSource(azdeg=315, altdeg=40)
    # color en escala raiz: da mas tonos a la plataforma y al veril (0-500 m), donde se pesca
    elev = -np.clip(z, 0, 6000)
    hs = ls.hillshade(elev, vert_exag=4, dx=dx, dy=dy)
    color = CMAP_FONDO(np.sqrt(np.clip(z, 0, 6000) / 6000) * -1 + 1)
    rgb = ls.blend_soft_light(color[..., :3], hs[..., None])
    rgb = np.dstack([rgb, np.ones(rgb.shape[:2])])
    rgb[(z <= 0) | np.isnan(prof)] = to_rgba("#14261F")
    plt.imsave(archivo, np.flipud(rgb))


def _grilla_json(lats, lons, grid, dec):
    vals = [None if np.isnan(v) else round(float(v), dec) for v in grid.ravel()]
    return dict(lat0=float(lats[0]), dlat=float((lats[-1] - lats[0]) / (len(lats) - 1)), nlat=len(lats),
                lon0=float(lons[0]), dlon=float((lons[-1] - lons[0]) / (len(lons) - 1)), nlon=len(lons), v=vals)


def _limites(lats, lons):
    dla = (lats[-1] - lats[0]) / (len(lats) - 1) / 2; dlo = (lons[-1] - lons[0]) / (len(lons) - 1) / 2
    return [[float(lats[0] - dla), float(lons[0] - dlo)], [float(lats[-1] + dla), float(lons[-1] + dlo)]]


def _contornos_geojson(lats, lons, grid, niveles, prop):
    fig, ax = plt.subplots()
    cs = ax.contour(lons, lats, grid, levels=niveles)
    feats = []
    for nivel, path in zip(cs.levels, cs.get_paths()):
        for poly in path.to_polygons(closed_only=False):
            if len(poly) < 3:
                continue
            coords = []
            for x, y in poly:
                if np.isfinite(x):
                    c = [round(float(x), 3), round(float(y), 3)]
                    if not coords or c != coords[-1]:
                        coords.append(c)
            if len(coords) > 1:
                feats.append(dict(type="Feature", properties={prop: float(nivel)},
                                  geometry=dict(type="LineString", coordinates=coords)))
    plt.close(fig)
    return dict(type="FeatureCollection", features=feats)


NIVELES_PIES = [60, 120, 180, 300, 600, 1000, 2000, 3000, 5000, 10000, 15000]
NIVELES_PIES_SV = [60, 120, 180, 300, 600, 1000, 2000, 3000, 4000, 5000, 6000, 8000, 10000, 12000, 15000]   # imagenes de El Salvador


def escala_sv(lats, lons, grid_f):
    """Escala de color de las imagenes de El Salvador: solo el agua del recuadro (percentil 1 a 99), minimo 4 °F,
    en medios grados. Mas angosta que la regional para que los cortes se vean como en las cartas de pesca."""
    z = ZOOM_SV
    caja = (lats[:, None] >= z[0]) & (lats[:, None] <= z[1]) & (lons[None, :] >= z[2]) & (lons[None, :] <= z[3])
    vals = grid_f[caja & ~np.isnan(grid_f)]
    if vals.size < 50:
        return None
    a, b = math.floor(np.percentile(vals, 1) * 2) / 2, math.ceil(np.percentile(vals, 99) * 2) / 2
    if b - a < 4:
        c = (a + b) / 2; a, b = math.floor((c - 2) * 2) / 2, math.ceil((c + 2) * 2) / 2
    return a, b
NIVELES_PROF = [round(p * 0.3048, 3) for p in NIVELES_PIES]   # se dibujan en pies; el dato esta en metros


def _contornos_mixtos(bati, bati_fina):
    bl, bo, bp = bati
    if bati_fina is None:
        return _contornos_geojson(bl, bo, bp, NIVELES_PROF, "m")
    fl, fo, fp = bati_fina
    gruesa = bp.copy()
    dentro = (bl[:, None] > fl[0] + 0.02) & (bl[:, None] < fl[-1] - 0.02) & (bo[None, :] > fo[0] + 0.02) & (bo[None, :] < fo[-1] - 0.02)
    gruesa[dentro] = np.nan
    a = _contornos_geojson(bl, bo, gruesa, NIVELES_PROF, "m")
    b = _contornos_geojson(fl, fo, fp, NIVELES_PROF, "m")
    a["features"] += b["features"]
    return a


def _cortes_filtrados(la, lo, grad):
    """Solo cortes de verdad: cambio fuerte de temperatura y de al menos ~10 km de largo (max. 15 lineas)."""
    nivel = max(0.05, float(np.nanpercentile(grad, 97)))   # 0.05 C/km ~ 0.17 F por milla
    fc = _contornos_geojson(la, lo, grad, [nivel], "g")
    def largo(f):
        c = np.array(f["geometry"]["coordinates"])
        return float(np.hypot(*np.diff(c, axis=0).T).sum()) if len(c) > 1 else 0.0
    fs = [f for f in fc["features"] if largo(f) >= 0.1]
    fs.sort(key=largo, reverse=True)
    fs = fs[:15]
    _fuerza(fs, la, lo, grad, 1.8 * 1.852)   # C/km -> F por milla nautica
    fc["features"] = fs
    return fc


def _fuerza(feats, la, lo, grad, factor):
    """Fuerza media del corte a lo largo de la linea (en unidades*factor) y clase 1-3."""
    vals = []
    for f in feats:
        c = np.array(f["geometry"]["coordinates"])
        ii = np.abs(la[None, :] - c[:, 1:2]).argmin(1); jj = np.abs(lo[None, :] - c[:, 0:1]).argmin(1)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            v = float(np.nanmax(np.stack([grad[np.clip(ii + di, 0, len(la) - 1), np.clip(jj + dj, 0, len(lo) - 1)]
                                          for di in (-1, 0, 1) for dj in (-1, 0, 1)]), axis=0).mean())
        f["properties"]["f"] = round(v * factor, 2) if np.isfinite(v) else None
        vals.append(v)
    ok = [v for v in vals if np.isfinite(v)]
    if ok:
        a, b = np.percentile(ok, [40, 75]) if len(ok) > 2 else (min(ok), max(ok))
        for f, v in zip(feats, vals):
            f["properties"]["c"] = 1 if not np.isfinite(v) or v <= a else (2 if v <= b else 3)


def _gradiente(lats, lons, grid, borde_costa=3):
    """Gradiente por km de una grilla (suavizado 3x3), sin la franja pegada a la costa ni los bordes."""
    dlat_km = np.gradient(lats) * 111.0
    dlon_km = np.gradient(lons) * 111.0 * np.cos(np.radians(lats.mean()))
    pad = np.pad(grid, 1, constant_values=np.nan)
    pila = np.stack([pad[i:i + grid.shape[0], j:j + grid.shape[1]] for i in range(3) for j in range(3)])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        s = np.nanmean(pila, axis=0)
    gy, gx = np.gradient(s)
    g = np.hypot(gy / dlat_km[:, None], gx / dlon_km[None, :])
    tierra = np.isnan(grid); cerca = np.zeros_like(tierra)
    for di in range(-borde_costa, borde_costa + 1):
        for dj in range(-borde_costa, borde_costa + 1):
            cerca |= np.roll(np.roll(tierra, di, 0), dj, 1)
    g[cerca] = np.nan
    g[:3, :] = np.nan; g[-3:, :] = np.nan; g[:, :3] = np.nan; g[:, -3:] = np.nan
    return g


def cortes_color(la, lo, chl):
    """Cortes de color del agua: donde la clorofila cambia rapido (agua verde a azul)."""
    with np.errstate(invalid="ignore", divide="ignore"):
        lg = np.log10(np.where(chl > 0, chl, np.nan))
    g = _gradiente(la, lo, lg, 2)
    if np.isfinite(g).sum() < 200:
        return dict(type="FeatureCollection", features=[])
    nivel = float(np.nanpercentile(g, 95))
    fc = _contornos_geojson(la, lo, np.nan_to_num(g, nan=0.0), [nivel], "g")
    def largo(f):
        c = np.array(f["geometry"]["coordinates"])
        return float(np.hypot(*np.diff(c, axis=0).T).sum()) if len(c) > 1 else 0.0
    fs = [f for f in fc["features"] if largo(f) >= 0.15]
    fs.sort(key=largo, reverse=True)
    fs = fs[:15]
    _fuerza(fs, la, lo, g, 1.852)
    fc["features"] = fs
    return fc


# ---- altimetria: altura del mar (remolinos) ----
SSH = [("https://coastwatch.noaa.gov/erddap", "noaacwBLENDEDsshDaily"), ("https://coastwatch.pfeg.noaa.gov/erddap", "nesdisSSH1day")]


def _caribe(LA, LO):
    """Mascara aproximada del lado Caribe/Golfo de Honduras (fuera de nuestra zona de pesca)."""
    return ((LA > 14.3) & (LO > -91.5)) | ((LA > 10.3) & (LO > -84.6)) | ((LA > 9.3) & (LO > -83.6))


def bajar_altimetria(fecha):
    """Anomalia de altura del mar (cm) para la fecha (o la ultima disponible), sin la tendencia regional:
    lo positivo son 'lomas' (remolinos calientes) y lo negativo 'hoyos' (remolinos frios)."""
    for srv, ds in SSH:
        for tsel in (f"({fecha}T00:00:00Z)", "(last)"):
            try:
                la, lo, g, tt = bajar_vars(srv, ds, ["sla"], tsel)
                s = g["sla"] * 100
                LA, LO = np.meshgrid(la, lo, indexing="ij")
                s[_caribe(LA, LO)] = np.nan
                m = ~np.isnan(s)
                if m.sum() < 50:
                    continue
                A = np.c_[np.ones(m.sum()), LA[m], LO[m]]
                c, *_ = np.linalg.lstsq(A, s[m], rcond=None)
                s = s - (c[0] + c[1] * LA + c[2] * LO)
                # el radar no sirve pegado a la costa: quitar la primera celda (~25 km) junto a tierra
                tierra = np.isnan(g["sla"]); cerca = tierra.copy()
                for di in (-1, 0, 1):
                    for dj in (-1, 0, 1):
                        cerca |= np.roll(np.roll(tierra, di, 0), dj, 1)
                return la, lo, np.where(cerca, np.nan, s), tt[:10]
            except Exception as e:
                print("  aviso: sin altimetria", ds, tsel, e)
    return None


def remolinos(la, lo, s, umbral=6.0):
    """Centros de remolinos: maximos y minimos locales fuertes, separados al menos ~1 grado."""
    out = []
    for signo in (1, -1):
        g = np.nan_to_num(signo * s, nan=-99)
        cand = []
        for i in range(1, len(la) - 1):
            for j in range(1, len(lo) - 1):
                v = g[i, j]
                if v >= umbral and v == g[i - 1:i + 2, j - 1:j + 2].max():
                    cand.append((v, i, j))
        cand.sort(reverse=True)
        elegidos = []
        for v, i, j in cand:
            if all(math.hypot(la[i] - la[a], lo[j] - lo[b]) >= 1.0 for a, b in elegidos):
                elegidos.append((i, j)); out.append(dict(lat=round(float(la[i]), 3), lon=round(float(lo[j]), 3), cm=round(float(s[i, j]), 1)))
            if len(elegidos) >= 4:
                break
    return out


def alt_salida(carpeta, sufijo, alt, mascara_mar=None):
    """PNG de altimetria, lineas de remolinos y centros. Devuelve (imagen, datos)."""
    la, lo, s, tt = alt
    if mascara_mar is not None:
        s = np.where(_regrid(*mascara_mar, la, lo) | np.isnan(s), s, np.nan)

    from matplotlib import colors
    _png_capa(s, os.path.join(carpeta, f"capa_alt{sufijo}.png"), "RdBu_r", -15, 15, color_nan="#1c232b")
    lineas = _contornos_geojson(la, lo, np.nan_to_num(s, nan=0.0), [-10, -5, 5, 10], "cm")
    datos = {"alt": _grilla_json(la, lo, s, 1), "remolinos": remolinos(la, lo, s), "alt_lineas": lineas, "alt_fecha": tt}
    return dict(archivo=f"capa_alt{sufijo}.png", limites=_limites(la, lo)), datos


# ---- zonas probables (IA): modelo de habitat por especie ----
# Preferencias tipicas del Pacifico centroamericano (a ajustar con capturas reales).
# t: temperatura °F (trapecio a,b,c,d) · c: clorofila mg/m3 · p: profundidad en pies · pesos de estructura.
ESPECIES = {
    "marlin": dict(nombre="Marlín", t=(80, 83, 87.5, 90.5), c=(0.05, 0.10, 0.30, 0.6), p=(300, 1200, 25000, 40000), wt=1.0, wc=0.5, wv=1.0, we=0.8),
    "vela":   dict(nombre="Pez vela", t=(79, 82, 88, 91), c=(0.07, 0.14, 0.45, 1.2), p=(100, 250, 4000, 9000), wt=1.0, wc=0.7, wv=0.6, we=0.3),
    "dorado": dict(nombre="Dorado", t=(78, 81, 87.5, 90.5), c=(0.07, 0.15, 0.7, 1.8), p=(100, 300, 40000, 50000), wt=0.6, wc=1.0, wv=0.3, we=0.5),
    "atun":   dict(nombre="Atún", t=(76, 79, 86.5, 89.5), c=(0.05, 0.10, 0.35, 0.8), p=(600, 2000, 40000, 50000), wt=1.0, wc=0.6, wv=0.8, we=0.8),
}


def _cargar_preferencias():
    """Si existe codigo/preferencias.json (capturas reales de la CIAT, ver iattc.py), mezcla 50/50 esos rangos
    de temperatura y clorofila con los de la literatura. Asi el modelo queda afinado al Pacifico de Centroamerica
    sin depender solo de una fuente (el rango ideal se mezcla; las orillas quedan en lo mas amplio)."""
    import json
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "preferencias.json")
    try:
        P = json.load(open(p, encoding="utf-8"))
    except Exception:
        return None
    for k, v in P.get("especies", {}).items():
        e = ESPECIES.get(k)
        if not e or len(v.get("t_F", [])) != 4 or len(v.get("c", [])) != 4:
            continue
        # el centro (rango ideal) se mezcla 50/50; las orillas quedan en lo mas amplio de las dos fuentes,
        # porque los promedios mensuales de 1° de la CIAT achican los extremos
        lt, ct = e["t"], v["t_F"]
        e["t"] = (round(min(lt[0], ct[0]), 1), round((lt[1] + ct[1]) / 2, 1), round((lt[2] + ct[2]) / 2, 1), round(max(lt[3], ct[3]), 1))
        lc, cc = e["c"], v["c"]
        e["c"] = (round(min(lc[0], cc[0]), 3), round(math.sqrt(lc[1] * cc[1]), 3), round(math.sqrt(lc[2] * cc[2]), 3), round(max(lc[3], cc[3]), 3))
        e["ciat"] = v.get("n")
        print(f"  {e['nombre']}: ajustado con {v.get('n')} cuadros-mes de la CIAT -> {e['t']} °F, {e['c']} mg/m³")
    return P


PREF_CIAT = _cargar_preferencias()


def _trap(x, a, b, c, d):
    with np.errstate(invalid="ignore", divide="ignore"):
        y = np.minimum(np.clip((x - a) / max(b - a, 1e-9), 0, 1), np.clip((d - x) / max(d - c, 1e-9), 0, 1))
    return y


def _dilatar(g, r):
    """Maximo en una ventana (2r+1)^2 con caida suave: 'cerca de' algo."""
    out = np.nan_to_num(g.copy(), nan=0.0); base = out.copy()
    for di in range(-r, r + 1):
        for dj in range(-r, r + 1):
            f = math.exp(-math.hypot(di, dj) / max(r, 1))
            out = np.maximum(out, np.roll(np.roll(base, di, 0), dj, 1) * f)
    return out


def zonas_ia(la, lo, sst_c, chl, prof_m, paso=2, alt=None):
    """Indice 0-100 de habitat por especie: temperatura, color del agua y profundidad adecuados,
    y cercania a estructura (cortes de temperatura, cortes de color, veriles)."""
    la, lo = la[::paso], lo[::paso]
    t_f = a_f(sst_c[::paso, ::paso]); mar = ~np.isnan(t_f)
    c = chl[::paso, ::paso] if chl is not None else None
    p_ft = prof_m[::paso, ::paso] / 0.3048 if prof_m is not None else None
    km = 111.0 * float(np.mean(np.diff(la)))
    gt = _gradiente(la, lo, sst_c[::paso, ::paso], 1)
    ft = _dilatar(np.clip(gt / max(float(np.nanpercentile(gt, 95)), 1e-6), 0, 1), max(1, int(round(6 / km))))
    if c is not None and np.isfinite(c).sum() > 200:
        with np.errstate(invalid="ignore", divide="ignore"):
            gc = _gradiente(la, lo, np.log10(np.where(c > 0, c, np.nan)), 1)
        fc = _dilatar(np.clip(gc / max(float(np.nanpercentile(gc, 95)), 1e-6), 0, 1), max(1, int(round(6 / km))))
    else:
        fc = np.zeros_like(t_f)
    if p_ft is not None:
        gp = _gradiente(la, lo, prof_m[::paso, ::paso], 0)   # metros por km: veril
        fv = _dilatar(np.clip(gp / 60.0, 0, 1), max(1, int(round(4 / km))))
    else:
        fv = np.zeros_like(t_f)
    if alt is not None:   # orillas de remolinos: donde la altura del mar cambia rapido
        a = alt[::paso, ::paso]
        ga = _gradiente(la, lo, a, 0)
        fe = _dilatar(np.clip(ga / max(float(np.nanpercentile(ga, 90)), 1e-6), 0, 1), max(1, int(round(8 / km))))
    else:
        fe = np.zeros_like(t_f)
    out = {}
    for k, e in ESPECIES.items():
        st = _trap(t_f, *e["t"])
        if c is not None:
            sc = _trap(np.log10(np.where(c > 0, c, np.nan)), *[math.log10(x) for x in e["c"]])
            sc = np.where(np.isnan(sc), 0.6, sc)   # bajo nubes: neutral
        else:
            sc = np.full_like(t_f, 0.6)
        sp = _trap(p_ft, *e["p"]) if p_ft is not None else np.full_like(t_f, 0.7)
        sp = np.where(np.isnan(sp), 0, sp)
        habitat = (np.nan_to_num(st) ** 0.45) * (sc ** 0.2) * (sp ** 0.35)
        estructura = 1 - (1 - e["wt"] * ft) * (1 - e["wc"] * fc) * (1 - e["wv"] * fv) * (1 - e.get("we", 0) * fe)
        s = habitat * (0.3 + 0.7 * estructura)
        pad = np.pad(s, 1, mode="edge")
        s = np.mean(np.stack([pad[i:i + s.shape[0], j:j + s.shape[1]] for i in range(3) for j in range(3)]), axis=0)
        # escala relativa: 100 = lo mejor de la region hoy, 50 = la mitad del mar es mejor que este punto
        v = s[mar & (s > 0.02)]
        if v.size > 50:
            orden = np.sort(v); rango = np.searchsorted(orden, s, side="right") / orden.size
            s = np.where(s > 0.02, rango, 0)
        s = np.where(mar, np.round(s * 1000) / 10, np.nan)
        out[k] = s
    return la, lo, out


def _png_ia(score, archivo, f=10):
    """Zonas IA como rayado magenta fino con borde delgado (se distingue de cualquier capa de colores).
    Solo el 15% mejor del mar; mas denso donde es mejor. El puntaje se interpola para que los bordes salgan suaves."""
    ny, nx = score.shape
    yi = np.clip((np.arange(ny * f) + 0.5) / f - 0.5, 0, ny - 1); xi = np.clip((np.arange(nx * f) + 0.5) / f - 0.5, 0, nx - 1)
    i0 = np.clip(np.floor(yi).astype(int), 0, max(ny - 2, 0)); j0 = np.clip(np.floor(xi).astype(int), 0, max(nx - 2, 0))
    dy = (yi - i0)[:, None]; dx = (xi - j0)[None, :]
    i1 = np.minimum(i0 + 1, ny - 1); j1 = np.minimum(j0 + 1, nx - 1)
    g = score
    s = g[np.ix_(i0, j0)] * (1 - dy) * (1 - dx) + g[np.ix_(i1, j0)] * dy * (1 - dx) + g[np.ix_(i0, j1)] * (1 - dy) * dx + g[np.ix_(i1, j1)] * dy * dx
    cerca = np.repeat(np.repeat(g, f, 0), f, 1)
    s = np.where(np.isnan(s), cerca, s)
    s = np.where(np.isnan(cerca), np.nan, s)          # no pintar sobre tierra
    ok = ~np.isnan(s) & (s >= 85)
    ii, jj = np.indices(s.shape)
    paso = np.where(s >= 95, 7, 11)
    raya = ok & (((ii + jj) % paso) == 0)
    borde = ok & ~(np.roll(ok, 1, 0) & np.roll(ok, -1, 0) & np.roll(ok, 1, 1) & np.roll(ok, -1, 1))
    rgba = np.zeros(s.shape + (4,))
    rgba[ok] = (1.0, 0.17, 0.84, 0.07)
    rgba[raya] = (1.0, 0.17, 0.84, 0.8)
    rgba[borde] = (1.0, 0.17, 0.84, 0.85)
    plt.imsave(archivo, np.flipud(rgba))


def ia_salida(carpeta, sufijo, la, lo, sst_c, chl_grid, prof_m, paso, alt_grid=None):
    """Calcula las zonas IA y escribe sus PNG. Devuelve (imagenes, grillas_json)."""
    lz, oz, sc = zonas_ia(la, lo, sst_c, chl_grid, prof_m, paso, alt=alt_grid)
    imgs, grids = {}, {}
    for k, s in sc.items():
        nom = f"ia_{k}{sufijo}.png"
        _png_ia(s, os.path.join(carpeta, nom))
        imgs[k] = dict(archivo=nom, limites=_limites(lz, oz))
        grids[k] = _grilla_json(lz, oz, s, 1)
    return imgs, grids


def _bilineal(fuente, la, lo):
    """Interpola una grilla gruesa (lats, lons, valores) a la/lo (bilineal; NaN si falta un vecino)."""
    if fuente is None:
        return None
    fl, fo, fg = [np.asarray(x) for x in fuente]
    fi = np.interp(la, fl, np.arange(len(fl))); fj = np.interp(lo, fo, np.arange(len(fo)))
    i0 = np.clip(np.floor(fi).astype(int), 0, len(fl) - 2); j0 = np.clip(np.floor(fj).astype(int), 0, len(fo) - 2)
    di = (fi - i0)[:, None]; dj = (fj - j0)[None, :]
    a = fg[np.ix_(i0, j0)]; b = fg[np.ix_(i0 + 1, j0)]; c = fg[np.ix_(i0, j0 + 1)]; d = fg[np.ix_(i0 + 1, j0 + 1)]
    return a * (1 - di) * (1 - dj) + b * di * (1 - dj) + c * (1 - di) * dj + d * di * dj


def _en_grilla(fuente, la, lo):
    """Lleva una grilla (lats, lons, valores) a la grilla la/lo (vecino mas cercano)."""
    if fuente is None:
        return None
    fl, fo, fg = fuente
    return _regrid(np.asarray(fl), np.asarray(fo), fg, la, lo)


# ---- linea de tiempo: 4 dias atras, hoy y pronostico ----
CW = "https://coastwatch.noaa.gov/erddap"
PAC = "https://pae-paha.pacioos.hawaii.edu/erddap"
SST_DIA = ("noaacwLEOACSPOSSTL3SnrtCDaily", "sea_surface_temperature")   # todos los satelites y pases del dia
SST_BLEND = ("noaacwBLENDEDsstDNDaily", "analysed_sst")                 # analisis sin huecos (para rellenar nubes)


def _regrid(la_s, lo_s, g, la, lo):
    i = np.abs(la_s[None, :] - la[:, None]).argmin(1); j = np.abs(lo_s[None, :] - lo[:, None]).argmin(1)
    return g[np.ix_(i, j)]


def _dia(fecha, hora="12:00:00"):
    return f"({fecha}T{hora}Z)"


def sst_con_relleno(fecha, la=None, lo=None, base=None):
    """Temperatura (C) del dia: satelites del dia; huecos de nubes rellenados con el analisis Blended (marcados).
    Si se pasa una base (p.ej. el pase de la tarde), primero se usa esa."""
    if base is None:
        la, lo, g, _ = bajar_vars(CW, SST_DIA[0], [SST_DIA[1]], _dia(fecha), stride=2)
        base = g[SST_DIA[1]]
    else:
        base = base.copy()
        try:
            la_c, lo_c, g, _ = bajar_vars(CW, SST_DIA[0], [SST_DIA[1]], _dia(fecha), stride=2)
            hueco = np.isnan(base); base[hueco] = _regrid(la_c, lo_c, g[SST_DIA[1]], la, lo)[hueco]
        except Exception as e:
            print("  aviso: sin compuesto del dia:", e)
    relleno = np.zeros(base.shape, dtype=bool)
    try:
        la_b, lo_b, g, _ = bajar_vars(CW, SST_BLEND[0], [SST_BLEND[1]], _dia(fecha))
        b = _regrid(la_b, lo_b, g[SST_BLEND[1]], la, lo)
        relleno = np.isnan(base) & ~np.isnan(b)
        obs = base.copy(); base = np.where(relleno, b, base)
        return la, lo, base, relleno, obs
    except Exception as e:
        print("  aviso: sin relleno Blended:", e)
        return la, lo, base, relleno, base


ZONA_SST_FINA = (11.0, 15.0, -92.6, -86.6)   # El Salvador, Guatemala y Golfo de Fonseca a 2 km


def sst_fina(fecha, atras):
    """Temperatura a resolucion completa (2 km) en la zona de pesca: pase de la tarde + otros satelites + relleno (rayado)."""
    tsel = f"last-{atras}" if atras else "(last)"
    la, lo, g, _ = bajar_vars(CW, SST["ds"], [SST["var"]], tsel, stride=1, caja=ZONA_SST_FINA)
    base = g[SST["var"]]
    try:
        la_c, lo_c, g2, _ = bajar_vars(CW, SST_DIA[0], [SST_DIA[1]], _dia(fecha), stride=1, caja=ZONA_SST_FINA)
        hueco = np.isnan(base); base[hueco] = _regrid(la_c, lo_c, g2[SST_DIA[1]], la, lo)[hueco]
    except Exception as e:
        print("  aviso: sin compuesto fino:", e)
    relleno = np.zeros(base.shape, dtype=bool)
    try:
        la_b, lo_b, gb, _ = bajar_vars(CW, SST_BLEND[0], [SST_BLEND[1]], _dia(fecha), caja=ZONA_SST_FINA)
        b = _bilineal((la_b, lo_b, gb[SST_BLEND[1]]), la, lo)
        relleno = np.isnan(base) & ~np.isnan(b)
        base = np.where(relleno, b, base)
    except Exception as e:
        print("  aviso: sin relleno fino:", e)
    return la, lo, base, relleno


GOES = ("https://coastwatch.pfeg.noaa.gov/erddap", "goes_west")   # GOES-West (G-18), temperatura cada hora, ~2 km, con pocas horas de atraso


def sst_goes(ref=None, horas=14, stride=3, caja=None):
    """Temperatura de HOY del satelite geoestacionario GOES (una imagen cada hora).
    Junta las ultimas `horas` horas (mediana de los pixeles de mejor calidad) y la ajusta al nivel del pase de la tarde
    (`ref` = (la, lo, sst_c)) para que los colores sean comparables. Devuelve (la, lo, sst_c, relleno, hora_ultima, n_horas)."""
    a0, a1, o0, o1 = caja or (LAT_MIN, LAT_MAX, LON_MIN, LON_MAX)   # toda la region (antes solo el recuadro de El Salvador)
    t0 = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=horas)).strftime("%Y-%m-%dT%H:00:00Z")
    texto, ultimo = None, None
    if GOES[0] in SIN_CONEXION:   # el servidor ya no respondio en esta corrida: no se espera otra vez
        raise RuntimeError(f"No se pudo bajar GOES: {GOES[0]} sin conexion en esta corrida")
    for lat_q in (f"({a0}):{stride}:({a1})", f"({a1}):{stride}:({a0})"):
        q = ",".join(f"{v}[({t0}):1:(last)][{lat_q}][({o0}):{stride}:({o1})]" for v in ("sea_surface_temperature", "quality_level"))
        url = f"{GOES[0]}/griddap/{GOES[1]}.csv?{q}".replace("[", "%5B").replace("]", "%5D")
        for intento in range(2):
            try:
                texto = urllib.request.urlopen(url, timeout=150).read().decode(); break
            except urllib.error.HTTPError as e:
                ultimo = e; break
            except Exception as e:
                ultimo = e
                if _no_conecta(e) or intento == 1:   # sin conexion o lento dos veces: no se sigue esperando (limite de 22 min)
                    SIN_CONEXION.add(GOES[0]); break
                import time; time.sleep(15)
        if texto or not isinstance(ultimo, urllib.error.HTTPError):   # el otro orden de latitud solo sirve si ERDDAP lo rechazo
            break
    if not texto:
        raise RuntimeError(f"No se pudo bajar GOES: {ultimo}")
    filas = list(csv.reader(io.StringIO(texto)))[2:]
    lats = np.array(sorted({float(f[1]) for f in filas})); lons = np.array(sorted({float(f[2]) for f in filas}))
    tiempos = sorted({f[0] for f in filas})
    li = {v: i for i, v in enumerate(lats)}; lj = {v: j for j, v in enumerate(lons)}; ti = {v: k for k, v in enumerate(tiempos)}
    cubo = np.full((len(tiempos), len(lats), len(lons)), np.nan)
    for f in filas:
        if f[3] in ("NaN", "") or f[4] != "5":      # solo la mejor calidad (sin nubes ni bordes de nube)
            continue
        cubo[ti[f[0]], li[float(f[1])], lj[float(f[2])]] = float(f[3])
    with np.errstate(all="ignore"):
        import warnings; warnings.simplefilter("ignore", RuntimeWarning)
        g = np.nanmedian(cubo, axis=0)
        horas_con = int(np.sum(np.any(~np.isnan(cubo), axis=(1, 2))))
    if np.sum(~np.isnan(g)) < 300:
        raise RuntimeError("GOES: casi todo nublado en las ultimas horas")
    sesgo = 0.0
    relleno = np.zeros(g.shape, dtype=bool)
    if ref is not None:
        r = _bilineal(ref, lats, lons)
        d = g - r; ok = ~np.isnan(d)
        if ok.sum() > 300:
            sesgo = float(np.median(d[ok]))
            g = g - sesgo                                 # mismo nivel que el pase de la tarde; GOES aporta la forma de hoy
        relleno = np.isnan(g) & ~np.isnan(r)
        g = np.where(relleno, r, g)
    print(f"  GOES: {horas_con} horas con datos, ultima {tiempos[-1]}, ajuste {sesgo:+.2f} °C, cubre {100 * (1 - relleno.mean()):.0f}%")
    return lats, lons, g, relleno, tiempos[-1], horas_con


CHL_RELLENO = None   # celdas de clorofila estimadas (bajo nubes), para dibujarlas rayadas


def chl_mosaico(c, dias):
    """Clorofila de un satelite: para cada punto, el valor MAS RECIENTE sin nubes de los ultimos `dias` dias
    (en vez de promediar, asi los cortes de color no se borronean)."""
    hoy = datetime.datetime.now(datetime.timezone.utc).date()
    t0 = (hoy - datetime.timedelta(days=dias)).isoformat()
    la, lo, g, tl = bajar_vars(c["server"], c["ds"], ["chlor_a"], f"({t0}T00:00:00Z):1:(last)", extra="[0]", stride=c["stride"])
    return la, lo, g["chlor_a"], tl[:10]


def chl_sin_huecos(chl, mar):
    """Rellena lo que sigue tapado por nubes con lo que hay alrededor (en escala logaritmica, de cerca hacia lejos).
    Devuelve (chl_lleno, mascara_rellenada). Solo para el mapa: se dibuja rayado como estimado."""
    g = np.log10(np.clip(chl, 0.01, 100)); falta = mar & np.isnan(g)
    if not falta.any():
        return chl, falta
    lleno = g.copy()
    for r in (2, 4, 8, 16, 32):
        hueco = mar & np.isnan(lleno)
        if not hueco.any():
            break
        v = np.where(np.isnan(lleno), 0.0, lleno); w = (~np.isnan(lleno)).astype(float)
        k = np.ones(2 * r + 1)
        conv = lambda a: np.apply_along_axis(lambda x: np.convolve(x, k, "same"), 1, np.apply_along_axis(lambda x: np.convolve(x, k, "same"), 0, a))
        sv, sw = conv(v), conv(w)
        with np.errstate(invalid="ignore", divide="ignore"):
            est = sv / sw
        lleno = np.where(hueco & (sw > 0.5), est, lleno)
    return np.where(mar, 10 ** lleno, np.nan), falta & ~np.isnan(lleno)


def chl_dia(fecha, dias=3):
    """Clorofila: promedio de Sentinel-3A y 3B de los ultimos `dias` dias hasta la fecha (menos huecos de nubes)."""
    f0 = datetime.date.fromisoformat(fecha)
    t0 = (f0 - datetime.timedelta(days=dias - 1)).isoformat()
    capas, la, lo = [], None, None
    for c in CHL:
        try:
            la, lo, g, _ = bajar_vars(c["server"], c["ds"], ["chlor_a"], f"({t0}T12:00:00Z):1:({fecha}T12:00:00Z)", extra="[0]", stride=2,
                                      promedio=True)
            capas.append(g["chlor_a"])
        except Exception as e:
            print("  aviso: sin", c["ds"], fecha, e)
    if not capas:
        return None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return la, lo, np.nanmean(np.stack(capas), axis=0)


def mar_dia(fecha, pronostico):
    """Viento y olas al mediodia (GFS / WaveWatch III, pasados o pronostico) y corrientes del dia si las hay."""
    res = {}
    t = _dia(fecha, "18:00:00")
    try:
        la, lo, g, _ = bajar_mar("viento", ["ugrd10m", "vgrd10m"], t)
        res["viento"] = (la, lo, g["ugrd10m"] * 1.94384, g["vgrd10m"] * 1.94384)
    except Exception as e:
        print("  aviso: sin viento", fecha, e)
    try:
        la, lo, g, _ = bajar_mar("olas", ["Thgt", "Tdir", "Tper"], t)
        res["olas"] = (la, lo, g["Thgt"] * 3.28084, g["Tdir"], g["Tper"])
    except Exception as e:
        print("  aviso: sin olas", fecha, e)
    if not pronostico:
        try:
            la, lo, g, _ = bajar_vars("https://cwcgom.aoml.noaa.gov/erddap", "miamicurrents", ["u_current", "v_current"], _dia(fecha, "00:00:00"))
            res["corr"] = (la, lo, g["u_current"] * 1.94384, g["v_current"] * 1.94384)
        except Exception as e:
            print("  aviso: sin corrientes", fecha, e)
    return res


RTOFS = "https://nomads.ncep.noaa.gov/pub/data/nccf/com/rtofs/prod"


class _Remoto(io.RawIOBase):
    """Archivo remoto de solo lectura por HTTP Range: permite leer solo nuestra zona de un netCDF global de 150 MB."""
    def __init__(self, url, bloque=1 << 19):
        self.url, self.bloque, self.pos, self.cache = url, bloque, 0, {}
        r = urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=60)
        self.size = int(r.headers["Content-Length"])
    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.pos
    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else (self.pos + off if whence == 1 else self.size + off); return self.pos
    def _blk(self, n):
        if n not in self.cache:
            a = n * self.bloque; b = min(self.size, a + self.bloque) - 1
            for intento in range(3):
                try:
                    req = urllib.request.Request(self.url, headers={"Range": f"bytes={a}-{b}"})
                    self.cache[n] = urllib.request.urlopen(req, timeout=120).read(); break
                except Exception:
                    if intento == 2: raise
                    import time; time.sleep(5)
        return self.cache[n]
    def readinto(self, buf):
        n = len(buf); out = bytearray()
        while len(out) < n and self.pos < self.size:
            k = self.pos // self.bloque; d = self._blk(k); o = self.pos - k * self.bloque
            parte = d[o:o + n - len(out)]; out += parte; self.pos += len(parte)
        buf[:len(out)] = out; return len(out)


def rtofs_pronostico(dias):
    """Pronostico del oceano NOAA RTOFS (temperatura y corrientes de superficie, un campo diario a las 00 UTC).
    Devuelve {fecha: (lats, lons, sst_C, u_kn, v_kn)}. Vacio si NOMADS no responde."""
    try:
        import h5py
    except ImportError:
        print("  aviso: falta h5py para el pronostico de temperatura"); return {}
    out = {}
    hoy = datetime.datetime.now(datetime.timezone.utc).date()
    idx = None; usadas = {}
    # cada dia sale de la corrida mas nueva que lo tenga: la de hoy a veces aun no publica los ultimos dias,
    # y entonces se completa con la de ayer (o antier)
    for f in sorted(dias):
        for atras in (0, 1, 2):
            corrida = hoy - datetime.timedelta(days=atras)
            n = (datetime.date.fromisoformat(f) - corrida).days + 1   # campo de las 00 UTC del dia siguiente = noche local de ese dia
            if n < 1 or n > 8:
                continue
            url = f"{RTOFS}/rtofs.{corrida.strftime('%Y%m%d')}/rtofs_glo_2ds_f{24 * n:03d}_prog.nc"
            try:
                h = h5py.File(_Remoto(url), "r")
                if idx is None:
                    lon = h["Longitude"][1500, :]; lat = h["Latitude"][:, 2500]
                    lonq = np.where(lon > 180, lon - 360, lon)
                    ja = np.where((lonq >= LON_MIN) & (lonq <= LON_MAX))[0]; ia = np.where((lat >= LAT_MIN) & (lat <= LAT_MAX))[0]
                    idx = (ia.min(), ia.max() + 1, ja.min(), ja.max() + 1)
                    i0, i1, j0, j1 = idx
                    la_s = h["Latitude"][i0:i1, j0].astype(float); lo_s = np.where(lonq[j0:j1] > 180, lonq[j0:j1] - 360, lonq[j0:j1]).astype(float)
                i0, i1, j0, j1 = idx
                lim = lambda a: np.where(np.abs(a) > 1e3, np.nan, a).astype(float)
                s = lim(h["sst"][0, i0:i1, j0:j1]); u = lim(h["u_velocity"][0, 0, i0:i1, j0:j1]); v = lim(h["v_velocity"][0, 0, i0:i1, j0:j1])
                out[f] = (la_s, lo_s, s, u * 1.94384, v * 1.94384); usadas[f] = str(corrida)
                break
            except Exception as e:
                print("  aviso: RTOFS", url.split("rtofs.")[-1], e)
    if out:
        print(f"  RTOFS: {len(out)} dias de pronostico de temperatura (corridas: {sorted(set(usadas.values()))})")
    return out


def _nombre_k(k):
    return ("m" if k < 0 else "p") + str(abs(k))


def generar_linea_tiempo(carpeta, f_obs, fmin, fmax, mascara_mar, sst_hoy=None, bati=None):
    """Marcos de la linea de tiempo: 4 dias de satelite antes del ultimo, y 5 dias de pronostico desde hoy.
    'Hoy' es el reporte principal. Escribe t/*.png y t/*.json; devuelve la lista para capas.json."""
    import json
    os.makedirs(os.path.join(carpeta, "t"), exist_ok=True)
    marcos = []
    obs = datetime.date.fromisoformat(f_obs)
    hoy = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-6))).date()
    pasado = [(-k, (obs - datetime.timedelta(days=k)).isoformat()) for k in range(4, 0, -1)]
    # el pronostico empieza el dia siguiente al ultimo dato de satelite (asi no queda un hueco) y llega hasta hoy + 4
    n_fut = min(6, max(5, (hoy - obs).days + 4))
    futuro = [(k, (obs + datetime.timedelta(days=k)).isoformat()) for k in range(1, n_fut + 1)]
    rt = rtofs_pronostico({f for _, f in futuro} | {hoy.isoformat(), obs.isoformat()})
    ref = rt.get(obs.isoformat()) or rt.get(hoy.isoformat())   # el modelo el dia del satelite: su cambio desde ahi se suma al satelite
    def suave(a):
        pad = np.pad(a, 2, mode="edge"); pila = np.stack([pad[i:i + a.shape[0], j:j + a.shape[1]] for i in range(5) for j in range(5)])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore"); return np.nanmean(pila, axis=0)
    for k, fecha in pasado + futuro:
        pron = k > 0
        print(f"  linea de tiempo {fecha} ({'pronostico' if pron else 'satelite'}) ...")
        n = _nombre_k(k); img = {}; datos = {}
        sst = None
        try:
            if pron:
                if fecha in rt and ref is not None and sst_hoy is not None:
                    # el modelo tiene sesgo frio: se usa su CAMBIO desde hoy, aplicado sobre el satelite de hoy
                    la_r, lo_r, s_r, _, _ = rt[fecha]
                    delta = suave(s_r - ref[2])
                    la, lo, s0 = sst_hoy
                    s = s0 + np.nan_to_num(_regrid(la_r, lo_r, delta, la, lo), nan=0.0)
                    sst = (la, lo, s, np.zeros(s.shape, bool), s)
                elif fecha in rt:
                    la, lo, s, _, _ = rt[fecha]; sst = (la, lo, s, np.zeros(s.shape, bool), s)
            else:
                sst = sst_con_relleno(fecha)
        except Exception as e:
            print("  aviso: sin temperatura", fecha, e)
        if sst is not None:
            la, lo, s, rell, obs_s = sst
            if mascara_mar is not None:
                m = _regrid(*mascara_mar, la, lo); s = np.where(m, s, np.nan); obs_s = np.where(m, obs_s, np.nan)
            _png_capa(a_f(s), os.path.join(carpeta, "t", f"sst_{n}.png"), CMAP_T, fmin, fmax, relleno=rell, fino=3)
            img["sst"] = dict(archivo=f"t/sst_{n}.png", limites=_limites(la, lo))
            datos["sst"] = _grilla_json(la[::2], lo[::2], a_f(s)[::2, ::2], 1)
            try:
                g = _gradiente(la, lo, obs_s)
                datos["cortes"] = _cortes_filtrados(la, lo, g)
            except Exception as e:
                print("  aviso: sin cortes", fecha, e)
        if not pron:
            c = chl_dia(fecha)
            if c is not None:
                la2, lo2, ch = c
                if mascara_mar is not None:
                    ch = np.where(_regrid(*mascara_mar, la2, lo2), ch, np.nan)
                _png_capa(ch, os.path.join(carpeta, "t", f"chl_{n}.png"), "viridis", norm=LogNorm(0.05, 5), color_nan="#1c232b")
                img["chl"] = dict(archivo=f"t/chl_{n}.png", limites=_limites(la2, lo2))
                datos["chl"] = _grilla_json(la2, lo2, ch, 2)
                try:
                    datos["cortes_color"] = cortes_color(la2, lo2, ch)
                except Exception as e:
                    print("  aviso: sin cortes de color", fecha, e)
        m = mar_dia(fecha, pron)
        if "olas" in m:
            ol, oo, hg, dr, per = m["olas"]
            _png_capa(hg, os.path.join(carpeta, "t", f"olas_{n}.png"), "YlGnBu", 0, 12, color_nan="#1c232b")
            img["olas"] = dict(archivo=f"t/olas_{n}.png", limites=_limites(ol, oo))
            datos["olas"] = _grilla_json(ol, oo, hg, 1); datos["olas_dir"] = _grilla_json(ol, oo, dr, 0); datos["olas_per"] = _grilla_json(ol, oo, per, 0)
        if "viento" in m:
            wl, wo, u, v = m["viento"]; datos["viento"] = _vec_json(wl, wo, u, v)
        if "corr" in m:
            cl_, co, u, v = m["corr"]; datos["corr"] = _vec_json(cl_, co, u, v)
        elif pron and fecha in rt:
            la, lo, _, u, v = rt[fecha]; datos["corr"] = _vec_json(la[::3], lo[::3], u[::3, ::3], v[::3, ::3])
        alt_g = None
        if not pron:
            try:
                al = bajar_altimetria(fecha)
                if al is not None:
                    im_a, da = alt_salida(os.path.join(carpeta, "t"), f"_{n}", al, mascara_mar)
                    im_a["archivo"] = "t/" + im_a["archivo"]; img["alt"] = im_a; datos.update(da)
                    alt_g = al
            except Exception as e:
                print("  aviso: sin altimetria", fecha, e)
        if sst is not None:
            try:
                la, lo, s, _, _ = sst
                ch = _en_grilla((la2, lo2, ch), la, lo) if (not pron and c is not None) else None
                pm = _en_grilla(bati, la, lo) if bati is not None else None
                ag = _bilineal(alt_g[:3], la, lo) if alt_g is not None else None
                ims, grs = ia_salida(os.path.join(carpeta, "t"), f"_{n}", la, lo, np.where(np.isnan(s), np.nan, s), ch, pm, 3, alt_grid=ag)
                for k2, im in ims.items():
                    im["archivo"] = "t/" + im["archivo"]; img["ia_" + k2] = im
                datos["ia"] = grs
            except Exception as e:
                print("  aviso: sin zonas IA", fecha, e)
        with open(os.path.join(carpeta, "t", f"d_{n}.json"), "w", encoding="utf-8") as fh:
            json.dump(datos, fh, separators=(",", ":"))
        marcos.append(dict(k=k, fecha=fecha, tipo="pronostico" if pron else "satelite", img=img, datos=f"t/d_{n}.json",
                           tiene=sorted(datos.keys())))
    return marcos


def generar_estaticos(carpeta, bati, bati_fina):
    """Archivos que casi no cambian (costa, esteros, profundidades, relieve). Se publican una vez."""
    import json
    json.dump({"tierra": TIERRA, "agua": AGUA}, open(os.path.join(carpeta, "costa.json"), "w", encoding="utf-8"), separators=(",", ":"))
    bl, bo, bp = bati
    prof = {"contornos": _contornos_mixtos(bati, bati_fina), "prof": _grilla_json(bl[::4], bo[::4], bp[::4, ::4], 0)}
    _png_relieve(bl, bo, bp, os.path.join(carpeta, "capa_fondo.png"))
    if bati_fina is not None:
        fl, fo, fp = bati_fina
        prof["prof_fina"] = _grilla_json(fl[::3], fo[::3], fp[::3, ::3], 0)
        _png_relieve(fl, fo, fp, os.path.join(carpeta, "capa_fondo_fino.png"))
    json.dump(prof, open(os.path.join(carpeta, "prof.json"), "w", encoding="utf-8"), separators=(",", ":"))


def _vec_json(lats, lons, u, v):
    g = _grilla_json(lats, lons, u, 1); g["u"] = g.pop("v")
    g["v"] = [None if np.isnan(x) else round(float(x), 1) for x in v.ravel()]
    return g


def generar_interactivo(carpeta, sst_t, sst_n, chl_t, bati, grad, fmin, fmax, reporte, titulo, hora, fuente_sst,
                        bati_fina=None, cortes_fc=None, fechas=None, mar=None, relleno=None, marcos=None, cortes_chl=None, ia=None, alt=None, sst_fina_=None, goes_=None):
    """Escribe index.html y lo que cambia cada dia: capa_*.png, datos.json, capas.json."""
    import json
    la, lo, sst = sst_t
    la2, lo2, chl = chl_t
    rell = (lambda g, n=None: rellenar_costa(g, n)) if TIERRA is not None else (lambda g, n=None: g)
    if relleno is not None:
        _png_capa(rell(a_f(sst)), os.path.join(carpeta, "capa_sst.png"), CMAP_T, fmin, fmax, relleno=relleno, fino=3)
    else:
        _png_capa(rell(a_f(sst), NUBES[0]), os.path.join(carpeta, "capa_sst.png"), CMAP_T, fmin, fmax, nubes=NUBES[0], fino=3)
    if CHL_RELLENO is not None and CHL_RELLENO.shape == chl.shape:
        _png_capa(rell(chl), os.path.join(carpeta, "capa_chl.png"), "viridis", norm=LogNorm(0.05, 5), color_nan="#1c232b", relleno=CHL_RELLENO, fino=2)
    else:
        _png_capa(rell(chl), os.path.join(carpeta, "capa_chl.png"), "viridis", norm=LogNorm(0.05, 5), color_nan="#1c232b")
    capas_img = {"sst": dict(archivo="capa_sst.png", limites=_limites(la, lo))}
    if sst_fina_ is not None:
        lf, of, sf, rf = sst_fina_
        _png_capa(rell(a_f(sf)), os.path.join(carpeta, "capa_sst_fino.png"), CMAP_T, fmin, fmax, relleno=rf, fino=4)   # 4x: bordes nitidos al hacer zoom
        capas_img["sst"]["archivo2"] = "capa_sst_fino.png"; capas_img["sst"]["limites2"] = _limites(lf, of)
    datos = {"sst": _grilla_json(la, lo, a_f(sst), 1), "chl": _grilla_json(la2, lo2, chl, 2)}
    if sst_fina_ is not None:
        datos["sst_fino"] = _grilla_json(sst_fina_[0], sst_fina_[1], a_f(sst_fina_[2]), 1)
    if goes_ is not None:   # temperatura de hoy (GOES, cada hora), ajustada al pase de la tarde
        lg, og, gg, rg, tg, nh = goes_
        _png_capa(rell(a_f(gg)), os.path.join(carpeta, "capa_goes.png"), CMAP_T, fmin, fmax, relleno=rg, fino=4)
        capas_img["goes"] = dict(archivo="capa_goes.png", limites=_limites(lg, og))
        datos["goes"] = _grilla_json(lg, og, a_f(gg), 1)
        fechas = dict(fechas or {}); fechas["goes"] = tg; fechas["goes_horas"] = nh
    if sst_n is not None:
        ln, lon_n, gn = sst_n
        _png_capa(rell(a_f(gn)), os.path.join(carpeta, "capa_nubes.png"), CMAP_T, fmin, fmax, fino=2)
        capas_img["nubes"] = dict(archivo="capa_nubes.png", limites=_limites(ln, lon_n))
        datos["nubes"] = _grilla_json(ln, lon_n, a_f(gn), 1)
    capas_img["chl"] = dict(archivo="capa_chl.png", limites=_limites(la2, lo2))
    if alt:
        capas_img["alt"] = alt[0]
        datos["alt"] = alt[1]["alt"]
        fechas = dict(fechas or {}); fechas["alt"] = alt[1]["alt_fecha"]
    if ia:
        for k, im in ia[0].items():
            capas_img["ia_" + k] = im
        datos["ia"] = ia[1]
    mar = mar or {}
    fechas = dict(fechas or {})
    # si el servidor de viento/olas (PacIOOS) no respondio, conserva los de la corrida anterior del mismo dia
    if "viento" not in mar or "olas" not in mar:
        try:
            meta = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT18:00:00Z")
            d_ant = json.load(open(os.path.join(carpeta, "datos.json"), encoding="utf-8"))
            c_ant = json.load(open(os.path.join(carpeta, "capas.json"), encoding="utf-8"))
            f_ant = c_ant.get("fechas", {})
            if "viento" not in mar and "viento" in d_ant and f_ant.get("viento") == meta:
                datos["viento"] = d_ant["viento"]; fechas["viento"] = f_ant["viento"]
                print("  aviso: viento de la corrida anterior (mismo dia)")
            if "olas" not in mar and "olas" in d_ant and f_ant.get("olas") == meta \
                    and "olas" in c_ant.get("imagenes", {}) and os.path.exists(os.path.join(carpeta, "capa_olas.png")):
                for k in ("olas", "olas_dir", "olas_per"):
                    if k in d_ant: datos[k] = d_ant[k]
                capas_img["olas"] = c_ant["imagenes"]["olas"]; fechas["olas"] = f_ant["olas"]
                print("  aviso: olas de la corrida anterior (mismo dia)")
        except Exception as e:
            print("  aviso: sin viento/olas anteriores:", e)
    if "olas" in mar:
        ol, oo, hg, dr, per, t = mar["olas"]
        _png_capa(rell(hg), os.path.join(carpeta, "capa_olas.png"), "YlGnBu", 0, 12, color_nan="#1c232b")
        capas_img["olas"] = dict(archivo="capa_olas.png", limites=_limites(ol, oo))
        datos["olas"] = _grilla_json(ol, oo, hg, 1); datos["olas_dir"] = _grilla_json(ol, oo, dr, 0)
        datos["olas_per"] = _grilla_json(ol, oo, per, 0); fechas["olas"] = t
    if "viento" in mar:
        wl, wo, u, v, t = mar["viento"]; datos["viento"] = _vec_json(wl, wo, u, v); fechas["viento"] = t
    if "corr" in mar:
        cl_, co, u, v, t = mar["corr"]; datos["corr"] = _vec_json(cl_, co, u, v); fechas["corr"] = t
    if bati is not None:
        bl, bo, bp = bati
        capas_img["fondo"] = dict(archivo="capa_fondo.png", limites=_limites(bl, bo), fijo=True)
        if bati_fina is not None:
            fl, fo, fp = bati_fina
            capas_img["fondo"]["archivo2"] = "capa_fondo_fino.png"
            capas_img["fondo"]["limites2"] = _limites(fl, fo)

    from matplotlib import colors
    def escalones(cmap, pasos):
        c = plt.get_cmap(cmap); nb = len(pasos) - 1; partes = []
        for k in range(nb):
            col = colors.to_hex(c((k + 0.5) / nb)); a, b = 100 * k / nb, 100 * (k + 1) / nb
            partes.append(f"{col} {a:.1f}%, {col} {b:.1f}%")
        return ", ".join(partes)

    def degradado(cmap, n=9):
        c = plt.get_cmap(cmap)
        return ", ".join(colors.to_hex(c(i / (n - 1))) for i in range(n))

    capas = dict(
        imagenes=capas_img,
        fechas=fechas or {},
        leyendas={"sst": dict(bajo=f"{fmin:g} °F", alto=f"{fmax:g} °F", grad=degradado(CMAP_T, 24)),
                  "nubes": dict(bajo=f"{fmin:g} °F", alto=f"{fmax:g} °F", grad=degradado(CMAP_T, 24)),
                  "goes": dict(bajo=f"{fmin:g} °F", alto=f"{fmax:g} °F", grad=degradado(CMAP_T, 24)),
                  "chl": dict(bajo="0.05 mg/m³", alto="5 mg/m³", grad=degradado("viridis")),
                  "fondo": dict(bajo="20 000 ft", alto="0 ft", grad="#04122B, #0B3D7A, #1F7BB8, #58B9D8, #BDEBF2"),
                  "olas": dict(bajo="0 ft", alto="12 ft", grad=degradado("YlGnBu")),
                  "alt": dict(bajo="−15 cm", alto="+15 cm", grad=degradado("RdBu_r"))},
        cortes=cortes_fc if cortes_fc is not None else _cortes_filtrados(la, lo, grad),
        cortes_color=cortes_chl if cortes_chl is not None else dict(type="FeatureCollection", features=[]),
        especies={k: e["nombre"] for k, e in ESPECIES.items()},
        remolinos=alt[1]["remolinos"] if alt else [],
        alt_lineas=alt[1]["alt_lineas"] if alt else dict(type="FeatureCollection", features=[]),
        marcos=marcos or [],
        marcas=[dict(m, etiqueta=ESTILO_MARCAS.get(m["tipo"], ("", "#DDDDDD", m["tipo"]))[2],
                     color=ESTILO_MARCAS.get(m["tipo"], ("", "#DDDDDD", ""))[1]) for m in MARCAS],
        zonas=[dict(nombre=n, esquinas=e) for n, e in ZONAS.items()],
        puntos=[dict(nombre=n, lat=a, lon=b, radio=r) for n, a, b, r in PUNTOS],
        puertos=[dict(nombre=n, lat=a, lon=b) for n, (a, b) in PUERTOS.items()],
        zoom_inicial=[[ZOOM_SV[0], ZOOM_SV[2]], [ZOOM_SV[1], ZOOM_SV[3]]],
        region=[[LAT_MIN, LON_MIN], [LAT_MAX, LON_MAX]],
    )
    with open(os.path.join(carpeta, "datos.json"), "w", encoding="utf-8") as fh:
        json.dump(datos, fh, separators=(",", ":"))
    with open(os.path.join(carpeta, "capas.json"), "w", encoding="utf-8") as fh:
        json.dump(capas, fh, ensure_ascii=False, separators=(",", ":"))

    import html as _h
    usuarios = []
    ruta_j = [os.path.join(carpeta, "usuarios.json"), os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "usuarios.json")]
    ruta_u = os.path.join(os.path.dirname(os.path.abspath(__file__)), "usuarios.csv")
    for rj in ruta_j:
        if os.path.exists(rj):
            try:
                usuarios = [dict(u=x["u"], h=x["h"], v=x.get("v", ""), r=x.get("r", "prueba"), activo=x.get("activo", True)) for x in json.load(open(rj, encoding="utf-8"))]
                break
            except Exception as e:
                print("  aviso: usuarios.json ilegible:", e)
    if not usuarios and os.path.exists(ruta_u):
        for fila in csv.reader(l for l in open(ruta_u, encoding="utf-8") if l.strip() and not l.startswith("#")):
            if fila and fila[0] != "usuario" and len(fila) >= 2:
                usuarios.append(dict(u=fila[0].strip().lower(), h=fila[1].strip(), v=(fila[2].strip() if len(fila) > 2 else ""), r=(fila[3].strip() if len(fila) > 3 else "prueba")))
    pagina = PLANTILLA.replace("__USUARIOS__", json.dumps(usuarios)).replace("__TITULO__", _h.escape(titulo)).replace("__HORA__", _h.escape(hora)) \
                      .replace("__REPORTE__", _h.escape(reporte)) \
                      .replace("__VER__", datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S"))
    with open(os.path.join(carpeta, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(pagina)


PLANTILLA = r"""<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#07131F">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>Pelagia · __TITULO__</title>
<link rel="manifest" href="manifest.webmanifest">
<link rel="apple-touch-icon" href="icono-192.png">
<link rel="icon" type="image/png" sizes="32x32" href="favicon-32.png">
<link rel="icon" type="image/png" sizes="48x48" href="icono-48.png">
<meta property="og:title" content="Pelagia">
<meta property="og:description" content="Cartas satelitales de pesca del Pacífico de Centroamérica">
<meta property="og:image" content="compartir.png">
<meta name="twitter:card" content="summary_large_image">
<link rel="stylesheet" href="lib/leaflet.css">
<style>
/* VOICE: instrumento de lancha, sobrio. IDEA: consola de plotter. PICTURE: el mapa a pantalla completa.
   COLOUR: noche azul + cian; modo Sol en blanco y negro. TYPE: system, números tabulares. LAYOUT: mapa + franja + barra al pulgar + panel deslizable. */
:root{color-scheme:dark;--bg:#07131F;--panel:#0F2232;--panel2:#16324A;--ink:#E6F1F5;--mute:#8FA9B8;--acc:#3DD6D0;--line:#24435A;
  --sb:env(safe-area-inset-bottom,0px);--st:env(safe-area-inset-top,0px)}
body.sol{color-scheme:light;--bg:#ffffff;--panel:#ffffff;--panel2:#EEF2F4;--ink:#000;--mute:#333;--acc:#0A6E6A;--line:#888}
*{box-sizing:border-box;min-width:0;-webkit-tap-highlight-color:transparent}
html,body{margin:0;height:100%;overflow:hidden;background:var(--panel);color:var(--ink);font:16px/1.4 system-ui,-apple-system,sans-serif}
button,label.btn{font:inherit}
#app{position:fixed;left:0;right:0;top:0;bottom:0;display:flex;flex-direction:column}
#mapa{flex:1;background:#14261F}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
</style></head>
<body>
<div id="login" hidden>
<form id="f_login" autocomplete="on">
<img src="logo-blanco.png" alt="Pelagia" class="login-logo">
<p class="nota" style="text-align:center;margin:0 0 14px">Cartas satelitales de pesca</p>
<label class="lbl" for="l_usu">Usuario</label><input id="l_usu" class="txt" name="username" autocomplete="username" autocapitalize="none" autocorrect="off" required>
<label class="lbl" for="l_cla">Clave</label><input id="l_cla" class="txt" name="password" type="password" autocomplete="current-password" required>
<button class="btn prim" type="submit" style="width:100%;margin-top:14px">Entrar</button>
<p id="l_msg" class="nota" role="alert" style="text-align:center;min-height:18px"></p>
</form>
</div>
<div id="app">
<style>
.chip{position:absolute;z-index:500;top:calc(30px + var(--st));box-sizing:border-box;height:56px;left:10px;background:rgba(7,19,31,.88);color:var(--ink);border:1px solid var(--line);border-radius:12px;padding:6px 12px;min-height:44px;display:flex;flex-direction:column;justify-content:center;cursor:pointer}
body.sol .chip{background:#fff}
.chip img{height:20px;width:auto;display:block;margin:1px 0 3px}.chip .logo-c{display:none}body.sol .chip .logo-o{display:none}body.sol .chip .logo-c{display:block}.chip small{color:var(--mute);font-size:12px;white-space:nowrap}
.chip{max-width:30vw}
.solbtn{position:absolute;z-index:500;top:calc(36px + var(--st));box-sizing:border-box;height:44px;right:10px;min-width:44px;min-height:44px;border-radius:12px;border:1px solid var(--line);background:rgba(7,19,31,.88);color:var(--ink);font-weight:700;padding:0 10px;cursor:pointer;display:flex;align-items:center;justify-content:center}.solbtn svg{width:24px;height:24px}
body.sol .solbtn{background:#000;color:#fff}
#leyenda{position:absolute;z-index:500;left:50%;transform:translateX(-50%);top:calc(36px + var(--st));box-sizing:border-box;height:44px;display:flex;flex-direction:column;justify-content:center;background:rgba(7,19,31,.88);border-radius:10px;padding:4px 15px;width:min(160px,38vw);font-size:12px;pointer-events:auto;cursor:pointer;touch-action:none}
body.sol #leyenda{background:#fff;border:1px solid #888}
#leyenda .barra{height:8px;border-radius:4px;margin:3px 0}
#leyenda .ext{display:flex;justify-content:space-between;color:var(--mute)}
#leyenda .ext{white-space:nowrap}#leyenda .ext .paso{display:none}
#leyenda::before,#leyenda::after{position:absolute;top:50%;transform:translateY(-50%);color:var(--mute);font-size:16px;font-weight:700}
#leyenda::before{content:"‹";left:3px}#leyenda::after{content:"›";right:3px}
#leyenda .nom{display:none;text-align:center;color:var(--ink);font-weight:600;font-size:13px}
#leyenda.real .barra,#leyenda.real .ext{display:none}#leyenda.real .nom{display:block}
.chip small i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px;vertical-align:1px;background:#3ad16b}
.chip small i.v2{background:#FFB347}.chip small i.v3{background:#FF5A4E}
#t_pill{position:absolute;z-index:550;left:50%;transform:translateX(-50%);bottom:8px;min-height:40px;padding:0 14px;border-radius:20px;border:1px solid var(--line);background:rgba(7,19,31,.9);color:var(--ink);font-size:14px;font-weight:700;cursor:pointer;white-space:nowrap}
#t_pill.otro{border-color:var(--acc);color:var(--acc)}
body.sol #t_pill{background:#fff;color:#000;border-color:#000}
#toast{position:absolute;z-index:900;left:50%;transform:translateX(-50%);top:calc(100px + var(--st));background:rgba(7,19,31,.95);color:#E6F1F5;border:1px solid var(--acc);border-radius:12px;padding:8px 14px;font-size:14px;font-weight:600;white-space:nowrap;pointer-events:none;transition:opacity .5s;opacity:0}
#toast.on{opacity:1}
body.rojo #app{filter:grayscale(1) brightness(.8) contrast(1.1)}
body.rojo::after{content:"";position:fixed;inset:0;background:#ff1a00;mix-blend-mode:multiply;pointer-events:none;z-index:99999}
.tour{font-size:16px;line-height:1.5}.tour .ico{font-size:40px;line-height:1;margin:4px 0 10px}
.pqbtn{font-size:22px;line-height:1}.infobtn.pqbtn{margin:0 10px 8px 0!important}.pqbtn.on{background:#FFE600!important;border-color:#000!important}
.pq{width:22px;height:22px;border-radius:50%;background:#fff;border:2px solid #000;font-size:13px;line-height:18px;text-align:center}
.pql{padding:8px 0;border-bottom:1px solid var(--line);font-size:14px;display:flex;gap:8px;align-items:center}.pql span{flex:1}
.pql button{min-height:40px;min-width:40px;border:1px solid var(--line);background:var(--panel2);color:var(--ink);border-radius:10px;cursor:pointer}
.hot-l{display:flex;gap:8px;align-items:center;padding:8px 0;border-top:1px solid var(--line)}.hot-l:first-of-type{border-top:0}.hot-l div{flex:1;font-size:15px}
.hot-l .n{width:28px;height:28px;flex:none;border-radius:50%;background:#E0006B;color:#fff;font-weight:700;text-align:center;line-height:28px}
#marco_lbl{position:absolute;z-index:500;left:50%;transform:translateX(-50%);top:calc(88px + var(--st));background:rgba(7,19,31,.92);color:var(--ink);border:1px solid var(--acc);border-radius:10px;padding:5px 10px;font-size:13px;font-weight:600;white-space:nowrap;pointer-events:none;max-width:60vw;overflow:hidden;text-overflow:ellipsis}
#marco_lbl.pron{border-style:dashed;border-color:#FFB347}
body.sol #marco_lbl{background:#fff;color:#000}
#tiempo{display:flex;align-items:stretch;gap:6px;padding:6px 8px;border-bottom:1px solid var(--line);background:var(--panel)}
#tiempo[hidden]{display:none}
#t_play{width:44px;min-height:44px;border-radius:12px;border:1px solid var(--line);background:var(--panel2);color:var(--acc);font-size:18px;cursor:pointer;flex:none}
#t_dias{flex:1;display:flex;gap:3px;min-width:0}
#t_dias button{flex:1;min-width:0;min-height:44px;border-radius:9px;border:1px solid var(--line);background:transparent;color:var(--ink);font-size:13px;font-weight:700;line-height:1.05;padding:2px 0;cursor:pointer;font-variant-numeric:tabular-nums}
#t_dias button small{display:block;font-size:10px;font-weight:500;color:var(--mute)}
#t_dias button.pron{border-style:dashed;border-color:#5a4a2a}
#t_dias button.hoy small{color:var(--acc)}
#t_dias button.hoyreal small{color:var(--acc);font-weight:700}
#t_dias button.on{background:var(--acc);color:#07131F;border-color:var(--acc)}
#t_dias button.on small{color:#07131F}
body.sol #t_dias button.on{background:#000;color:#fff}
</style>
<div id="mapa" role="application" aria-label="Mapa de temperatura del mar"></div>
<button class="chip" id="b_chip" aria-label="Pelagia — abrir reporte"><img class="logo-o" src="logo-blanco.png" alt="Pelagia"><img class="logo-c" src="logo-oscuro.png" alt=""><small id="chip_f">__TITULO__</small></button>
<button class="solbtn ajbtn" id="b_aj" aria-label="Ajustes"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z"/></svg></button>
<div id="marco_lbl" aria-live="polite" hidden></div>
<div id="leyenda" role="button" aria-label="Cambiar capa: desliza o toca"><div class="nom"></div><div class="barra"></div><div class="ext"><span></span><span class="paso"></span><span></span></div></div>

<style>
#abajo{position:relative;z-index:600;background:var(--panel);border-top:1px solid var(--line);padding-bottom:min(var(--sb),14px)}
#lect{display:none;flex-wrap:wrap;align-items:flex-start;gap:4px 8px;padding:8px 10px 8px 12px;background:var(--panel2);font-size:15px;font-variant-numeric:tabular-nums}
#lect.on{display:flex}
#lect span{flex:1;line-height:1.35;padding-top:2px}
#lect_x{min-width:44px;min-height:44px;border:0;background:transparent;color:var(--ink);font-size:22px;cursor:pointer;margin:-6px -6px 0 0}
#lect .lacc{flex-basis:100%;display:grid;grid-template-columns:repeat(5,1fr);gap:6px}
#lect .lacc button{min-height:44px;border-radius:10px;border:1px solid var(--line);background:var(--panel);color:var(--ink);font-size:13px;font-weight:600;padding:0 2px;cursor:pointer}
#lect .lacc button:first-child{background:var(--acc);color:#07131F;border:0}
body.sol #lect .lacc button:first-child{color:#fff}
#inst{display:grid;grid-template-columns:1fr 1fr 2fr;border-bottom:1px solid var(--line)}
#inst[hidden]{display:none}
#inst div{padding:6px 10px;border-right:1px solid var(--line)}
#inst div:last-child{border-right:0}
#inst small{display:block;color:var(--mute);font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#inst b{font-size:26px;font-weight:700;font-variant-numeric:tabular-nums;line-height:1.15;white-space:nowrap}
#inst #i_wp{font-size:18px}
body.sol #inst b{font-size:30px}body.sol #inst #i_wp{font-size:20px}
#barra{display:grid;grid-template-columns:repeat(5,1fr)}
#barra button{min-height:58px;border:0;border-right:1px solid var(--line);background:transparent;color:var(--ink);font-size:12px;white-space:nowrap;letter-spacing:-.2px;padding:0 2px;font-weight:600;cursor:pointer;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px}
#barra button:last-child{border-right:0}
#barra button.on{color:var(--acc)}
#barra svg{width:24px;height:24px}
</style>
<div id="abajo">
<div id="tiempo" hidden><button id="t_play" aria-label="Correr los días">▶</button><div id="t_dias" role="group" aria-label="Día"></div></div>
<div id="lect" aria-live="polite"><span id="lect_t"></span><button id="lect_x" aria-label="Cerrar lectura">×</button><div class="lacc"><button id="lect_wp">+ WP</button><button id="lect_ir">Navegar</button><button id="lect_med">Medir</button><button id="lect_pq">Pique</button><button id="lect_sh">Compartir</button></div></div>
<div id="inst" aria-live="polite" hidden>
<div><small id="i_sogn">Nudos</small><b id="i_sog">--</b></div>
<div><small>Rumbo</small><b id="i_cog">--</b></div>
<div><small id="i_wpn">Waypoint</small><b id="i_wp">--</b></div>
</div>
<nav id="barra" aria-label="Controles">
<button id="b_capas"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M12 3 2 8l10 5 10-5-10-5Z"/><path d="m2 13 10 5 10-5"/></svg>Capas</button>
<button id="b_centrar"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4"/></svg><span id="t_centrar">Mi posición</span></button>
<button id="b_wp"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M12 22s7-6.5 7-12a7 7 0 0 0-14 0c0 5.5 7 12 7 12Z"/><path d="M12 7v6M9 10h6"/></svg>Ruta</button>
<button id="b_bita"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 4.5A2.5 2.5 0 0 1 6.5 2H20v17H6.5A2.5 2.5 0 0 0 4 21.5z"/><path d="M4 21.5A2.5 2.5 0 0 1 6.5 19H20v3H6.5"/><path d="M9 7h7M9 11h5"/></svg>Bitácora</button>
<button id="b_mas"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16"/></svg>Reporte</button>
</nav>
</div>

<style>
#velo{position:fixed;inset:0;z-index:900;background:rgba(0,0,0,.35);display:none}
#velo.on{display:block}
.hoja{position:fixed;left:0;right:0;bottom:0;z-index:1000;max-height:82dvh;overflow-y:auto;background:var(--panel);border-radius:18px 18px 0 0;
  border-top:1px solid var(--line);padding:6px 16px calc(20px + min(var(--sb),14px));transform:translateY(105%);transition:transform .22s ease;max-width:760px;margin:0 auto}
.hoja.on{transform:none}
.asa{display:flex;align-items:center;justify-content:space-between;position:sticky;top:-6px;background:var(--panel);padding:8px 0;z-index:1}
.asa h2{margin:0;font-size:20px}
.asa button{min-width:44px;min-height:44px;border:0;background:var(--panel2);color:var(--ink);border-radius:12px;font-size:22px;cursor:pointer}
.seg{display:grid;grid-template-columns:repeat(2,1fr);gap:8px;margin:6px 0 14px}
.seg button{min-height:64px;border-radius:14px;border:2px solid var(--line);background:var(--panel2);color:var(--ink);font-size:16px;font-weight:600;cursor:pointer;padding:6px}
.seg button small{display:block;font-weight:400;color:var(--mute);font-size:12px}
.seg button.on{border-color:var(--acc);box-shadow:inset 0 0 0 2px var(--acc)}
details.mas{border-top:1px solid var(--line);padding-top:6px}
details.mas summary{min-height:44px;display:flex;align-items:center;font-weight:600;cursor:pointer}
.tg{display:flex;align-items:center;justify-content:space-between;min-height:48px;border-bottom:1px solid var(--line);font-size:16px}
.tg input{width:24px;height:24px;accent-color:var(--acc)}
.btn{display:inline-flex;align-items:center;justify-content:center;min-height:48px;padding:0 14px;border-radius:12px;border:1px solid var(--line);background:var(--panel2);color:var(--ink);font-size:15px;cursor:pointer}
.btn.prim{background:var(--acc);border:0;color:#07131F;font-weight:700}
body.sol .btn.prim{color:#fff}
.fila{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0}
.desde{background:var(--panel2);border-radius:12px;padding:12px 14px;margin:6px 0;font-size:16px;line-height:1.5}
.desde b{font-size:17px}.desde .f{color:var(--mute);font-size:13px}
pre{white-space:pre-wrap;font:15px/1.5 system-ui,sans-serif;background:var(--panel2);padding:12px 14px;border-radius:12px;margin:6px 0}
h3{font-size:17px;margin:18px 0 6px}
.wp{display:grid;grid-template-columns:1fr auto;gap:4px 10px;padding:10px 0;border-bottom:1px solid var(--line)}
.wp input{font-size:16px;min-height:44px;width:100%;background:var(--bg);color:var(--ink);border:1px solid var(--line);border-radius:10px;padding:0 10px}
.wp .dat{grid-column:1/-1;color:var(--mute);font-size:14px;font-variant-numeric:tabular-nums}
.wp .acc{grid-column:1/-1;display:flex;gap:8px}
.wp .acc .btn{flex:1}
.imgs img{width:100%;border-radius:10px;margin:6px 0;background:#fff}
.nota{color:var(--mute);font-size:13px}
#login{position:fixed;inset:0;z-index:3000;background:var(--bg);display:flex;align-items:center;justify-content:center;padding:24px}
#login[hidden]{display:none}
#f_login{width:min(340px,100%);display:flex;flex-direction:column}
#f_login .txt{width:100%;box-sizing:border-box;margin-bottom:10px;min-height:48px}
.login-logo{height:48px;width:auto;align-self:center;margin-bottom:6px}
.lbl{font-size:14px;color:var(--mute);margin:4px 0}
.nota a{color:var(--acc)}
.terms{padding-left:18px;margin:6px 0;line-height:1.45;font-size:15px}.terms li{margin:6px 0}

.seg3{grid-template-columns:repeat(3,1fr)}.seg3 button{min-height:48px}
.chips{display:flex;flex-wrap:wrap;gap:8px}
.chips button{min-height:44px;padding:0 14px;border-radius:22px;border:2px solid var(--line);background:var(--panel2);color:var(--ink);font-size:15px;cursor:pointer}
.chips button.on{border-color:var(--acc);background:rgba(61,214,208,.18)}
body.sol .chips button.on{background:#000;color:#fff}
.sel{flex:1;min-width:0;min-height:48px;font-size:16px;background:var(--panel2);color:var(--ink);border:1px solid var(--line);border-radius:12px;padding:0 10px}
.num,.txt{font-size:16px;min-height:44px;background:var(--bg);color:var(--ink);border:1px solid var(--line);border-radius:10px;padding:0 10px}
.num{width:76px;text-align:right}.txt{flex:1;min-width:140px}
#seg_combo button.mia{border-style:dashed}
[hidden]{display:none!important}
.tg .num{width:76px;height:44px}
.acerca{padding:14px 0 4px}.acerca img{height:40px;width:auto}.acerca .logo-c{display:none}body.sol .acerca .logo-o{display:none}body.sol .acerca .logo-c{display:inline}
#aviso{background:#3a2a10;color:#FFD38A;padding:10px 12px;border-radius:10px;font-size:14px;display:none;margin:8px 0}
body.sol #aviso{background:#FFF1C9;color:#000}
</style>
<div id="velo"></div>
<section class="hoja" id="h_capas" aria-label="Capas" role="dialog">
<div class="asa"><h2>Capas</h2><button data-cierra aria-label="Cerrar">×</button></div>
<h3 style="margin-top:4px">Fondo del mapa</h3>
<div class="seg" id="seg_base"></div>
<h3>Flechas</h3>

<div id="tgs_flechas" class="chips"></div>
<h3>Zonas probables (IA)</h3>
<p class="nota" style="margin:0">Dónde se juntan la temperatura, el color del agua y la profundidad que busca cada especie, cerca de cortes y veriles. Rayado magenta: el 15% mejor del mar (más denso, mejor). Los números son las 3 mejores zonas a tu alcance (lo cambias en Ajustes › Mi lancha).</p>
<div class="seg" id="seg_ia" style="grid-template-columns:repeat(3,1fr)"></div>
<h3>Mis combinaciones</h3>
<p class="nota" style="margin:0" id="combo_vacio">Arma las capas como te gusten (fondo, encima, flechas y más capas) y guárdalas aquí. Después las pones de un toque.</p>
<div class="seg" id="seg_combo"></div>
<div class="fila" style="margin-top:-4px"><input id="combo_nom" class="txt" type="text" maxlength="24" placeholder="Nombre (ej. Marlín)" aria-label="Nombre de la combinación">
<button class="btn prim" id="b_combo_g">Guardar como nueva</button></div>
<div class="fila" id="combo_acc" hidden><button class="btn" id="b_combo_a" style="flex:1">Actualizar</button><button class="btn" id="b_combo_b">Borrar</button></div>
<details class="mas"><summary>Más fondos, capa encima y más capas</summary>
<h3>Más fondos</h3>
<div class="seg" id="seg_base2"></div>
<h3>Encima</h3>
<p class="nota" style="margin:0">Una segunda capa transparente sobre el fondo.</p>
<div class="seg" id="seg_enc" style="grid-template-columns:repeat(3,1fr)"></div>
<label class="tg" for="r_op"><span>Transparencia de la capa de encima</span><input id="r_op" type="range" min="15" max="90" value="50" style="width:45%"></label>
<h3>Más capas</h3><div id="tgs"></div></details>
</section>
<section class="hoja" id="h_rep" aria-label="Reporte y waypoints" role="dialog">
<div class="asa"><h2>Reporte del __TITULO__</h2><button data-cierra aria-label="Cerrar">×</button></div>
<h3 id="t_puerto" style="margin-top:4px">Puerto de salida</h3>
<div class="chips" id="fav_rap" style="margin:6px 0"></div>
<div class="fila" style="margin-top:0"><select id="sel_puerto" class="sel" aria-label="Puerto de salida"></select><button class="btn" id="b_fav" aria-pressed="false">☆ Favorito</button></div>
<p class="nota" style="margin:0">Distancias, rumbos y el reporte se miden desde aquí (o desde tu posición con el GPS activo).</p>
<h3 id="t_donde" style="margin-top:4px">¿Dónde pescar hoy?</h3>
<div class="chips" id="donde_esp"></div>
<div id="donde" class="desde" hidden></div>
<h3>Condiciones</h3>
<div id="desde" class="desde"></div>
<details><summary class="nota" style="min-height:44px;display:flex;align-items:center">Reporte técnico completo</summary><pre>__REPORTE__</pre></details>
<p class="nota">Actualizado __HORA__</p>
<h3>Imágenes para compartir</h3>
<div class="imgs"><img src="temperatura_sv.png?v=__VER__" alt="Temperatura El Salvador" loading="lazy"><img src="cortes.png?v=__VER__" alt="Cortes" loading="lazy">
<img src="clorofila.png?v=__VER__" alt="Clorofila" loading="lazy"><img src="temperatura.png?v=__VER__" alt="Temperatura regional" loading="lazy"></div>

</section>
<section class="hoja" id="h_ruta" aria-label="Ruta y waypoints" role="dialog">
<div class="asa"><h2>Ruta</h2><button data-cierra aria-label="Cerrar">×</button></div>
<div id="aviso"></div>
<div class="fila"><button class="btn prim" id="b_shpos" style="flex:1">Compartir mi posición</button><button class="btn" id="b_wpaqui">+ Waypoint aquí</button></div>
<div class="fila" style="margin-top:0"><button class="btn" id="b_parar" style="flex:1">Dejar de navegar</button><button class="btn" id="b_gps" hidden>Apagar GPS</button></div>
<p class="nota" style="margin:0">El GPS se enciende con «Mi posición». «Waypoint aquí» usa tu posición (o el centro del mapa). También puedes tocar un punto del mapa y elegir «+ WP», «Navegar» o «Compartir».</p>
<h3>Ir a coordenadas</h3>
<style>.cfila{display:flex;align-items:center;gap:4px;margin:6px 0}.cnom{width:40px;font-size:14px;opacity:.8}.cc{flex:1;min-width:0;text-align:center;padding-left:4px;padding-right:4px}.cu{font-size:18px;opacity:.8;width:10px}.chem{min-width:44px;padding:0 8px}</style>
<div class="cfila"><span class="cnom">Lat</span><input id="cla_g" class="txt cc" type="text" inputmode="decimal" enterkeyhint="next" autocomplete="off" placeholder="13" aria-label="Lat grados"><span class="cu">°</span><input id="cla_m" class="txt cc" type="text" inputmode="decimal" enterkeyhint="next" autocomplete="off" placeholder="20" aria-label="Lat minutos"><span class="cu">'</span><input id="cla_s" class="txt cc" type="text" inputmode="decimal" enterkeyhint="next" autocomplete="off" placeholder="30" aria-label="Lat segundos"><span class="cu">"</span><button class="btn chem" id="cla_h" aria-label="Cambiar hemisferio">N</button></div>
<div class="cfila"><span class="cnom">Lon</span><input id="clo_g" class="txt cc" type="text" inputmode="decimal" enterkeyhint="next" autocomplete="off" placeholder="89" aria-label="Lon grados"><span class="cu">°</span><input id="clo_m" class="txt cc" type="text" inputmode="decimal" enterkeyhint="next" autocomplete="off" placeholder="45" aria-label="Lon minutos"><span class="cu">'</span><input id="clo_s" class="txt cc" type="text" inputmode="decimal" enterkeyhint="next" autocomplete="off" placeholder="12" aria-label="Lon segundos"><span class="cu">"</span><button class="btn chem" id="clo_h" aria-label="Cambiar hemisferio">W</button></div>
<div class="fila" style="margin-top:4px"><button class="btn prim" id="b_coord" style="flex:1">Poner pin</button><button class="btn" id="b_pegar">Pegar ubicación</button></div>
<p class="nota" style="margin:0">Grados, minutos y segundos: al poner 2 cifras pasa sola a la siguiente casilla. Si tu GPS da minutos con decimales (20.50), escribe el punto y sigue; deja segundos vacío. Toca N/W para cambiar a S/E. Luego elige «+ WP» o «Navegar». «Pegar ubicación» lee un mensaje copiado (de Pelagia, Google Maps o coordenadas sueltas) y pone el pin.</p>
<h3>Waypoints</h3>
<div id="l_wps"></div>
<div class="fila"><label class="btn" for="f_gpx">Importar GPX</label><input id="f_gpx" type="file" accept=".gpx,application/gpx+xml" hidden>
<button class="btn" id="b_copiagpx">Copiar GPX</button><button class="btn" id="b_wpborra">Borrar todos</button><span id="msg_wp" class="nota"></span></div>
</section>
<section class="hoja" id="h_bita" aria-label="Bitácora" role="dialog">
<div class="asa"><h2>Bitácora</h2><button data-cierra aria-label="Cerrar">×</button></div>
<h3 style="margin-top:4px">Mis piques</h3>
<p class="nota" style="margin:0">Anota cada pique con el botón 🎣 del mapa (usa tu posición del GPS y la última especie que anotaste) o tocando un punto del mapa. Toca ✎ para cambiar especie, resultado o nota. Se guardan en este teléfono con la temperatura, el color del agua y la profundidad de ese momento. Con el tiempo sirven para afinar las zonas IA a tu manera de pescar.</p>
<div id="l_pq"></div>
<div class="fila"><button class="btn" id="b_pqcsv">Copiar lista</button></div>
<h3>Tracks</h3>
<p class="nota" style="margin:0">Con el GPS encendido, tu ruta se guarda sola en este teléfono: un track por día (se guardan los últimos 30). Con la pantalla apagada o en otra app el teléfono no le da GPS a la página, así que ese tramo queda sin línea. «GPX» lo exporta para el plotter, Navionics o Google Earth.</p>
<div id="l_trk"></div>
<div class="fila"><button class="btn" id="b_rastro">Borrar track de hoy</button></div>
</section>
<section class="hoja" id="h_pique" aria-label="Registrar pique" role="dialog">
<div class="asa"><h2 id="pq_tit">Registrar pique</h2><button data-cierra aria-label="Cerrar">×</button></div>
<p class="nota" id="pq_donde" style="margin:0"></p>
<h3>Especie</h3>
<div class="chips" id="pq_esp"></div>
<h3>Resultado</h3>
<div class="chips" id="pq_res"></div>
<label class="tg" for="pq_nota"><span>Nota (opcional)</span></label>
<input id="pq_nota" class="txt" type="text" maxlength="80" placeholder="Ej. 2 picudos en el corte, carnada viva" style="width:100%">
<div class="fila"><button class="btn prim" id="b_pqok" style="flex:1">Guardar pique</button><button class="btn" id="b_pqdel" hidden>Borrar</button></div>
</section>
<section class="hoja" id="h_tour" aria-label="Guía rápida" role="dialog">
<div class="asa"><h2 id="tour_t"></h2><button data-cierra aria-label="Cerrar">×</button></div>
<div id="tour_c" class="tour"></div>
<div class="fila"><span class="nota" id="tour_n" style="flex:1;align-self:center"></span><button class="btn" id="b_tour_s">Saltar</button><button class="btn prim" id="b_tour_ok">Siguiente</button></div>
</section>
<section class="hoja" id="h_terms" aria-label="Términos de uso" role="dialog">
<div class="asa"><h2>Antes de usar Pelagia</h2><button data-cierra aria-label="Cerrar">×</button></div>
<ul class="terms">
<li><b>No es equipo de navegación.</b> Usa siempre las cartas oficiales, tu GPS/plotter y buen juicio marinero. Posiciones, rumbos, tiempos y combustible son aproximados.</li>
<li><b>Datos tal cual.</b> La información viene de satélites y modelos públicos; puede tener errores, nubes o días de atraso. El pronóstico y las zonas probables (IA) son estimaciones, no garantías de pesca.</li>
<li><b>Tu responsabilidad.</b> Revisa el clima y el estado del mar antes de salir. Cumple las leyes de pesca, licencias, tallas y vedas. Las zonas pueden caer en aguas de otro país (se necesita permiso) o en áreas protegidas.</li>
<li><b>Límites aproximados.</b> Las fronteras marítimas y la zona de municiones que muestra Pelagia son aproximadas y no oficiales.</li>
<li><b>Privacidad.</b> Pelagia no pide cuenta ni recoge datos personales. Tu posición GPS, waypoints y ajustes se quedan solo en tu teléfono.</li>
<li><b>Sin afiliación.</b> Pelagia es independiente: no está afiliada a NOAA, Copernicus, OpenStreetMap ni a otras apps de pesca.</li>
</ul>
<p class="nota">Al usar Pelagia aceptas estos términos. Pelagia se ofrece sin garantía y no se hace responsable por daños derivados de su uso.</p>
<div class="fila"><button class="btn prim" id="b_acepto" style="flex:1">Entendido</button></div>
</section>
<section class="hoja" id="h_aj" aria-label="Ajustes" role="dialog">
<div class="asa"><h2>Ajustes</h2><button data-cierra aria-label="Cerrar">×</button></div>
<h3 style="margin-top:4px">Mi lancha</h3>
<label class="tg" for="aj_vel"><span>Velocidad de crucero</span><span><input id="aj_vel" class="num" type="number" inputmode="decimal" min="1" max="150" step="1"> <span id="aj_velu">nudos</span></span></label>
<label class="tg" for="aj_gph"><span>Consumo</span><span><input id="aj_gph" class="num" type="number" inputmode="decimal" min="0" max="500" step="1" placeholder="0"> gal/h</span></label>
<p class="nota" style="margin:8px 0 0">Distancia máxima para las zonas recomendadas</p><div class="chips" id="aj_alc"></div>
<p class="nota">El reporte y la lectura al tocar el mapa usan esto para darte tiempo de llegada y, si pones el consumo, los galones de ida y vuelta.</p>
<h3>Unidades</h3>
<p class="nota" style="margin:0">Temperatura</p><div class="seg seg3" id="u_t"></div>
<p class="nota" style="margin:0">Profundidad</p><div class="seg seg3" id="u_p"></div>
<p class="nota" style="margin:0">Velocidad</p><div class="seg seg3" id="u_v"></div>
<h3>Profundidades</h3>
<p class="nota" style="margin:0 0 6px">Líneas que se dibujan (toca para quitar o poner):</p>
<div class="chips" id="aj_niv"></div>
<label class="tg" for="aj_etqp"><span>Números en las líneas</span><input id="aj_etqp" type="checkbox"></label>
<label class="tg" for="aj_etqpto"><span>Nombres de los puertos</span><input id="aj_etqpto" type="checkbox"></label>
<p class="nota" style="margin:8px 0 0">Nombres de los waypoints</p><div class="chips" id="aj_etqwp"></div>
<h3>Pantalla</h3>
<label class="tg" for="aj_tiempo"><span>Días abiertos abajo del mapa</span><input id="aj_tiempo" type="checkbox"></label>
<p class="nota" style="margin:8px 0 0">Modo de pantalla: Noche, Sol (alto contraste, a pleno sol) o Rojo (de noche, no encandila)</p><div class="seg seg3" id="aj_modo"></div>
<label class="tg" for="aj_wake"><span>Mantener la pantalla encendida</span><input id="aj_wake" type="checkbox"></label>
<p class="nota">Con el GPS activo la pantalla ya se queda encendida; esto la deja encendida siempre que Pelagia esté abierta.</p>
<h3>Datos y sin señal</h3>
<div class="desde" id="aj_off">Revisando…</div>
<div class="fila"><button class="btn prim" id="b_actualizar">Actualizar ahora</button><span class="nota" id="msg_act"></span></div>
<h3>Ayuda</h3>
<div class="fila"><button class="btn" id="b_sim">Simular viaje</button><button class="btn" id="b_tour">Ver guía rápida</button></div>
<p class="nota" style="margin:0">«Simular viaje» mueve la lancha sola hacia el waypoint activo para probar la navegación en tierra.</p>
<h3>Cuenta</h3>
<div class="fila"><span id="aj_sesion" class="nota" style="flex:1;align-self:center"></span><button class="btn" id="b_salir">Cerrar sesión</button></div>
<div class="fila"><button class="btn prim" id="b_admin" hidden style="flex:1">Administrar usuarios ›</button></div>
<h3>Términos de uso</h3>
<div class="fila"><button class="btn" id="b_terminos">Ver términos y privacidad</button></div>
<h3>Acerca de</h3>
<div class="acerca"><img class="logo-o" src="logo-blanco.png" alt="Pelagia"><img class="logo-c" src="logo-oscuro.png" alt="Pelagia"></div>
<p>Cartas satelitales de pesca del Pacífico de Centroamérica: temperatura, clorofila, nubes, profundidades, viento, olas y corrientes. Se actualiza cada mañana.</p>
<h4 style="margin:12px 0 4px">Fuentes de datos</h4>
<p class="nota">Temperatura: NOAA ACSPO / MUR. Clorofila: contains modified Copernicus Sentinel data <span class="anio_chl">2026</span> (procesado por NOAA CoastWatch). Profundidades: NOAA ETOPO 2022 (en pies). Viento: NOAA GFS. Olas: NOAA WaveWatch III. Corrientes: NOAA AOML. Pronóstico de temperatura y corrientes: NOAA RTOFS. Temperatura de hoy: NOAA GOES-West (ACSPO, por hora), ajustada al nivel del pase de la tarde. La clorofila usa el dato más reciente sin nubes de Sentinel-3A y 3B (hasta 7 días); lo que sigue tapado se estima con lo de alrededor y se dibuja rayado. Las preferencias de marlín, pez vela y atún de las zonas IA se afinan con capturas de dominio público de la flota cerquera de la CIAT (IATTC), cruzadas con temperatura HadISST y clorofila VIIRS de cada mes. Relleno bajo nubes (rayado): NOAA Geo-polar Blended. Color real: imágenes de NASA GIBS (Global Imagery Browse Services), VIIRS NOAA-20. Altimetría: NOAA CoastWatch (Jason, Sentinel, CryoSat, SARAL), sin la tendencia regional. Los datos de NOAA son de dominio público; Pelagia no está afiliada ni respaldada por NOAA, la Unión Europea ni OpenStreetMap.</p>
<p class="nota">Costa, esteros, marcas náuticas y fronteras marítimas: contiene información de <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">© colaboradores de OpenStreetMap</a> / OpenSeaMap, disponible bajo la <a href="https://opendatacommons.org/licenses/odbl/1-0/" target="_blank" rel="noopener">Open Database License (ODbL)</a>. Los datos derivados que usa Pelagia (costa.json, zee.json, marcas) se ofrecen bajo la misma licencia.</p>
<p class="nota">Límites de aguas entre países: aproximados por equidistancia, no son límites oficiales. Zona de municiones: posición aproximada; confírmala en una carta náutica oficial.</p>
<p class="nota">Zonas probables (IA): modelo de hábitat de Pelagia con las preferencias conocidas de cada especie; es una guía, no una garantía. Mapa: Leaflet (BSD).</p>
<p class="nota">Actualizado __HORA__</p>
<h3>Restablecer</h3>
<p class="nota" style="margin:0">Vuelve a los ajustes de fábrica. Tus waypoints no se borran.</p>
<div class="fila"><button class="btn" id="b_reset">Restablecer ajustes</button></div>
</section>
</div>
<script src="lib/leaflet.js"></script>
<script>
{
const VER = "__VER__";
// iPhone, abierto desde el icono de inicio: el sistema reporta la pantalla mas corta (le resta la barra de estado) y deja
// una franja vacia abajo. Se estira la pagina entera (html, body y la app) al alto real de la pantalla.
const altoIcono = () => {
  if (!window.navigator.standalone) return;
  const vertical = matchMedia("(orientation: portrait)").matches, h = (vertical ? Math.max(screen.width, screen.height) : Math.min(screen.width, screen.height)) + "px";
  for (const el of [document.documentElement, document.body, document.getElementById("app")]) if (el) { el.style.height = h; el.style.minHeight = h; }
  const app = document.getElementById("app"); if (app) app.style.bottom = "auto";
};
altoIcono(); window.addEventListener("orientationchange", () => setTimeout(altoIcono, 400)); window.addEventListener("resize", altoIcono);
let LIB = {lat: 13.49, lon: -89.32, nombre: "La Libertad"};
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const gm = (v, eje) => { const a = Math.abs(v); let g = Math.floor(a), m = (a - g) * 60;
  if (m >= 59.995) { g += 1; m = 0; }
  return g + "°" + m.toFixed(2).padStart(5, "0") + "'" + (eje === "lat" ? (v >= 0 ? "N" : "S") : (v < 0 ? "W" : "E")); };
const R = Math.PI / 180, NM = 3440.065;
const distRumbo = (a, b) => { const la1 = a.lat * R, la2 = b.lat * R, dlo = (b.lng - a.lng) * R;
  const d = 2 * Math.asin(Math.sqrt(Math.sin((la2 - la1) / 2) ** 2 + Math.cos(la1) * Math.cos(la2) * Math.sin(dlo / 2) ** 2)) * NM;
  const br = (Math.atan2(Math.sin(dlo) * Math.cos(la2), Math.cos(la1) * Math.sin(la2) - Math.sin(la1) * Math.cos(la2) * Math.cos(dlo)) / R + 360) % 360;
  return [d, br]; };
const destino = (p, br, nm) => { const d = nm / NM, b = br * R, la1 = p.lat * R, lo1 = p.lng * R;
  const la2 = Math.asin(Math.sin(la1) * Math.cos(d) + Math.cos(la1) * Math.sin(d) * Math.cos(b));
  const lo2 = lo1 + Math.atan2(Math.sin(b) * Math.sin(d) * Math.cos(la1), Math.cos(d) - Math.sin(la1) * Math.sin(la2));
  return L.latLng(la2 / R, lo2 / R); };
const guardar = (k, v) => { try { localStorage.setItem("pelagia_" + k, JSON.stringify(v)); } catch (e) {} };
const leer = (k, d) => { try { const v = JSON.parse(localStorage.getItem("pelagia_" + k)); return v == null ? d : v; } catch (e) { return d; } };
const pies = m => Math.round(m / 0.3048 / 10) * 10;
const rumboTxt = g => ["N", "NE", "E", "SE", "S", "SO", "O", "NO"][Math.round(((g % 360) + 360) % 360 / 45) % 8];
function vec(gr, lat, lon) { if (!gr) return null; const i = Math.round((lat - gr.lat0) / gr.dlat), j = Math.round((lon - gr.lon0) / gr.dlon);
  if (i < 0 || j < 0 || i >= gr.nlat || j >= gr.nlon) return null; const u = gr.u[i * gr.nlon + j], v = gr.v[i * gr.nlon + j];
  return u == null || v == null ? null : {vel: Math.hypot(u, v), hacia: (Math.atan2(u, v) / R + 360) % 360}; }
function tSst(D, lat, lon) { const f = valor(D.sst_fino, lat, lon); return f != null ? f : valor(D.sst, lat, lon); }
function valor(gr, lat, lon) {
  if (!gr) return null;
  const i = Math.round((lat - gr.lat0) / gr.dlat), j = Math.round((lon - gr.lon0) / gr.dlon);
  if (i < 0 || j < 0 || i >= gr.nlat || j >= gr.nlon) return null;
  return gr.v[i * gr.nlon + j];
}

// --- acceso con usuario y clave ---
let USUARIOS = __USUARIOS__;
const hoyISO = () => { const d = new Date(); return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0"); };
const hashClave = async (u, c) => { const b = await crypto.subtle.digest("SHA-256", new TextEncoder().encode("pelagia|" + u + "|" + c));
  return [...new Uint8Array(b)].map(x => x.toString(16).padStart(2, "0")).join(""); };
const usuarioDe = s => s && USUARIOS.find(x => x.u === s.u && x.h === s.h);
const sesionOk = () => { if (!USUARIOS.length) return true; const u = usuarioDe(leer("sesion", null)); return !!u && u.activo !== false && !(u.v && hoyISO() > u.v); };
const fechaLarga = f => { const m = ["ene","feb","mar","abr","may","jun","jul","ago","sep","oct","nov","dic"], p = f.split("-"); return (+p[2]) + " " + m[+p[1] - 1] + " " + p[0]; };
if (!sesionOk()) { const s = usuarioDe(leer("sesion", null)); $("login").hidden = false;
  if (s && s.v) $("l_msg").textContent = "Tu acceso de prueba venció el " + fechaLarga(s.v) + "."; }
$("f_login").addEventListener("submit", async e => { e.preventDefault();
  const u = $("l_usu").value.trim().toLowerCase(), h = await hashClave(u, $("l_cla").value);
  const x = USUARIOS.find(y => y.u === u && y.h === h);
  if (!x) { $("l_msg").textContent = "Usuario o clave incorrectos."; return; }
  if (x.activo === false) { $("l_msg").textContent = "Este usuario está dado de baja."; return; }
  if (x.v && hoyISO() > x.v) { $("l_msg").textContent = "Este acceso de prueba venció el " + fechaLarga(x.v) + "."; return; }
  guardar("sesion", {u: x.u, h: x.h}); $("login").hidden = true; $("l_cla").value = "";
  if (!leer("terminos", 0)) setTimeout(() => abrir("h_terms"), 300); pintaSesion(); });
// lista de usuarios al dia (la cambia el administrador): si el acceso ya no vale, se cierra la sesion
fetch("usuarios.json?r=" + Date.now(), {cache: "no-store"}).then(r => r.ok ? r.json() : null).then(L => {
  if (!Array.isArray(L) || !L.length) return; USUARIOS = L; pintaSesion();
  if (!sesionOk() && $("login").hidden) { const s = usuarioDe(leer("sesion", null));
    try { localStorage.removeItem("pelagia_sesion"); } catch (e) {}
    cerrar(); $("login").hidden = false;
    $("l_msg").textContent = !s ? "Tu clave cambió o tu acceso fue retirado. Entra de nuevo." : s.activo === false ? "Este usuario está dado de baja." : "Tu acceso de prueba venció el " + fechaLarga(s.v) + "."; }
}).catch(() => {});

// --- ajustes (unidades, lancha, profundidades, pantalla) ---
const NIVELES = [60, 120, 180, 300, 600, 1000, 2000, 3000, 5000, 10000, 15000];
const AJ0 = {t: "F", p: "ft", v: "kn", vel: 22, gph: 0, niv: NIVELES.slice(), etqProf: true, etqPto: true, etqWp: "zoom", wake: false, favs: ["La Libertad"], tiempo: true, dias: false, alc: 50};
let AJ = Object.assign({}, AJ0, leer("ajustes", {}));
const guardaAJ = () => guardar("ajustes", AJ);
const fT = (f, d) => { if (f == null) return "sin dato"; if (d == null) d = 1;
  return AJ.t === "C" ? ((f - 32) * 5 / 9).toFixed(1) + " °C" : f.toFixed(d) + " °F"; };
const fP = m => AJ.p === "m" ? Math.round(m).toLocaleString("es") + " m" : AJ.p === "bz" ? Math.round(m / 1.8288).toLocaleString("es") + " brazas" : pies(m).toLocaleString("es") + " ft";
const fPc = m => fP(m).replace(" brazas", " bz");
const fV = (kn, d) => AJ.v === "kmh" ? (kn * 1.852).toFixed(d || 0) + " km/h" : kn.toFixed(d || 0) + " nudos";
const fOla = ft => AJ.p === "m" ? (ft * 0.3048).toFixed(1) + " m" : ft.toFixed(1) + " ft";
const fTiempo = h => { const m = Math.max(1, Math.round(h * 60)); return m >= 60 ? Math.floor(m / 60) + " h" + (m % 60 ? " " + (m % 60) + " min" : "") : m + " min"; };
const viaje = d => { const h = d / AJ.vel; return "≈ " + fTiempo(h) + (AJ.gph > 0 ? " · " + Math.round(2 * h * AJ.gph) + " gal ida y vuelta" : ""); };

// --- modo Sol ---
// modos de pantalla: noche (normal), sol (alto contraste) y rojo (de noche en la lancha, no encandila)
const MODOS = ["noche", "sol", "rojo"], MODON = {noche: "Noche", sol: "Sol", rojo: "Rojo"};
let modo = leer("modo", leer("sol", false) ? "sol" : "noche"); if (!MODOS.includes(modo)) modo = "noche";
const ponerModo = m => { modo = m; document.body.classList.toggle("sol", m === "sol"); document.body.classList.toggle("rojo", m === "rojo");
  guardar("modo", m); guardar("sol", m === "sol");
  const s = $("aj_modo"); if (s) s.querySelectorAll("button").forEach(b => { b.classList.toggle("on", b.dataset.m === m); b.setAttribute("aria-pressed", b.dataset.m === m); }); };
const ponerSol = on => ponerModo(on ? "sol" : "noche");
MODOS.forEach(m => { const b = document.createElement("button"); b.dataset.m = m; b.textContent = MODON[m]; b.addEventListener("click", () => ponerModo(m)); $("aj_modo").appendChild(b); });
ponerModo(modo);
$("b_aj").addEventListener("click", () => abrir("h_aj"));

// --- hojas deslizables ---
const velo = $("velo");
const abrir = id => { document.querySelectorAll(".hoja").forEach(h => h.classList.toggle("on", h.id === id)); velo.classList.add("on"); };
const cerrar = () => { document.querySelectorAll(".hoja").forEach(h => h.classList.remove("on")); velo.classList.remove("on"); };
velo.addEventListener("click", cerrar);
document.querySelectorAll("[data-cierra]").forEach(b => b.addEventListener("click", cerrar));
document.querySelectorAll(".hoja").forEach(h => { let y0 = null;
  h.addEventListener("touchstart", e => { y0 = h.scrollTop <= 0 ? e.touches[0].clientY : null; }, {passive: true});
  h.addEventListener("touchend", e => { if (y0 != null && e.changedTouches[0].clientY - y0 > 80) cerrar(); y0 = null; }, {passive: true}); });
$("b_capas").addEventListener("click", () => abrir("h_capas"));
// guia rapida (3 pantallas) despues de aceptar los terminos; tambien en Ajustes
const TOUR = [["👆", "Toca el mapa", "Toca cualquier punto y te da temperatura, color del agua, profundidad y la distancia desde tu puerto. Desde ahí guardas un waypoint, navegas, mides, anotas un pique o lo compartes."],
  ["↔️", "Cambia de capa deslizando", "Desliza (o toca) la barra de colores de arriba para pasar entre temperatura, clorofila, color real y fondo. En «Capas» está todo lo demás: flechas de viento y corriente, zonas IA y tus combinaciones."],
  ["📅", "Días, Reporte y Bitácora", "El botón de días, abajo del mapa, te deja ver 4 días atrás y 5 de pronóstico. «Reporte» te da las 3 mejores zonas por especie, con tiempo y combustible. 🎣 anota un pique en tu posición y en «Bitácora» están tus piques y tracks."]];
let tourI = 0;
const pintaTour = () => { const [ico, ti, tx] = TOUR[tourI]; $("tour_t").textContent = ti;
  $("tour_c").innerHTML = '<div class="ico" aria-hidden="true"></div><p></p>'; $("tour_c").querySelector(".ico").textContent = ico; $("tour_c").querySelector("p").textContent = tx;
  $("tour_n").textContent = (tourI + 1) + " de " + TOUR.length; $("b_tour_ok").textContent = tourI === TOUR.length - 1 ? "Listo" : "Siguiente"; };
window.__tour = () => { tourI = 0; pintaTour(); abrir("h_tour"); };
$("b_tour_ok").addEventListener("click", () => { if (tourI < TOUR.length - 1) { tourI++; pintaTour(); } else { guardar("tour", 1); cerrar(); } });
$("b_tour_s").addEventListener("click", () => { guardar("tour", 1); cerrar(); });
$("b_terminos").addEventListener("click", () => abrir("h_terms"));
$("b_acepto").addEventListener("click", () => { guardar("terminos", 1); cerrar(); iniciaCred(); if (!leer("tour", 0)) setTimeout(() => window.__tour && window.__tour(), 350); });
if (!leer("terminos", 0) && sesionOk()) setTimeout(() => abrir("h_terms"), 400)
else if (!leer("tour", 0) && sesionOk()) setTimeout(() => window.__tour(), 1500);
function pintaSesion() { const s = usuarioDe(leer("sesion", null)); $("aj_sesion").textContent = s ? s.u + (s.v ? " · vence " + fechaLarga(s.v) : "") : (USUARIOS.length ? "" : "Acceso libre");
  $("b_salir").hidden = !USUARIOS.length; $("b_admin").hidden = !(s && s.r === "admin") || /claude\.ai|claudeusercontent/.test(location.hostname); }
pintaSesion();
$("b_admin").addEventListener("click", () => { location.href = "admin.html"; });
{
  $("b_salir").addEventListener("click", () => { try { localStorage.removeItem("pelagia_sesion"); } catch (e) {} location.reload(); }); }
$("b_mas").addEventListener("click", () => abrir("h_rep"));
$("b_wp").addEventListener("click", () => abrir("h_ruta"));
$("b_bita").addEventListener("click", () => abrir("h_bita"));
$("b_chip").addEventListener("click", () => abrir("h_rep"));

const mapa = L.map("mapa", {zoomSnap: 0.25, preferCanvas: true, maxZoom: 13, zoomControl: false, attributionControl: false});
if (matchMedia("(pointer:fine)").matches) L.control.zoom({position: "topright"}).addTo(mapa);
// escala en millas nauticas
// creditos al abrir (se esconden a los 5 s o al mover el mapa; siguen en Ajustes > Acerca de)
const cred = {addTo: m => { const d = L.DomUtil.create("div", "creditos-ctl", m.getContainer());
  d.innerHTML = '<a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">© OpenStreetMap</a> (ODbL) · NOAA · Copernicus Sentinel <span class="anio_chl">2026</span>';
  L.DomEvent.disableClickPropagation(d); }};
const quitaCred = () => { const d = document.querySelector(".creditos-ctl"); if (d) d.classList.add("fuera"); };
let credIni = false;
const iniciaCred = () => { if (credIni) return; credIni = true; setTimeout(quitaCred, 5000);
  mapa.once("dragstart click", quitaCred); $("mapa").addEventListener("wheel", quitaCred, {once: true, passive: true}); };
// boton "Acerca de" (fuentes y creditos)
cred.addTo(mapa);
const escalaMN = L.control({position: "bottomleft"});
escalaMN.onAdd = () => { const d = L.DomUtil.create("div", "escala-mn"); d.innerHTML = "<span></span>"; return d; };
escalaMN.addTo(mapa);
const pintaEscala = () => { const el = document.querySelector(".escala-mn"); if (!el) return;
  const y = mapa.getSize().y / 2, a = mapa.containerPointToLatLng([0, y]), b = mapa.containerPointToLatLng([100, y]);
  const mnPor100 = a.distanceTo(b) / 1852;
  const v = mnPor100 * 0.8;   // recuadro fijo de 80 px; cambia el numero, no el tamano
  el.style.width = "80px"; el.firstChild.textContent = (v >= 10 ? Math.round(v) : v >= 1 ? v.toFixed(1) : v.toFixed(2)) + " mn"; };
mapa.on("zoomend moveend", pintaEscala);
// regla: dos pines (A y B) que se arrastran para medir distancia y rumbo
let reglaOn = false; const capaRegla = L.layerGroup();
const pinRegla = l => L.divIcon({className: "", html: '<div class="pinr">' + l + '</div>', iconSize: [34, 34], iconAnchor: [17, 17]});
const rA = L.marker([0, 0], {icon: pinRegla("A"), draggable: true, autoPan: true, zIndexOffset: 900}).addTo(capaRegla);
const rB = L.marker([0, 0], {icon: pinRegla("B"), draggable: true, autoPan: true, zIndexOffset: 900}).addTo(capaRegla);
const rLinea = L.polyline([], {color: "#FFE600", weight: 3, dashArray: "8 6", interactive: false}).addTo(capaRegla);
const rEtq = L.marker([0, 0], {interactive: false, icon: L.divIcon({className: "", html: "", iconSize: null})}).addTo(capaRegla);
const pintaRegla = () => { const a = rA.getLatLng(), b = rB.getLatLng(); rLinea.setLatLngs([a, b]);
  const [d, br] = distRumbo(a, b), km = d * 1.852;
  const txt = (d >= 10 ? d.toFixed(1) : d.toFixed(2)) + " mn" + (AJ.v === "kmh" ? " (" + km.toFixed(1) + " km)" : "") + " · " + Math.round(br) + "° " + rumboTxt(br);
  rEtq.setLatLng(L.latLng((a.lat + b.lat) / 2, (a.lng + b.lng) / 2));
  rEtq.setIcon(L.divIcon({className: "", iconSize: null, html: '<div class="etqr">' + txt + '<small>' + viaje(d) + '</small></div>'})); };
rA.on("drag", pintaRegla); rB.on("drag", pintaRegla);
const regla = L.control({position: "bottomleft"});
regla.onAdd = () => { const b = L.DomUtil.create("button", "infobtn reglabtn"); b.type = "button"; b.setAttribute("aria-label", "Medir distancia");
  b.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M3 17 17 3l4 4L7 21z"/><path d="m7 13 2 2M10 10l2 2M13 7l2 2"/></svg>';
  L.DomEvent.disableClickPropagation(b);
  b.addEventListener("click", () => reglaOn ? apagaRegla() : prendeRegla());
  return b; };
const prendeRegla = llA => { reglaOn = true; const bt = document.querySelector(".reglabtn"); if (bt) bt.classList.add("on");
  const s = mapa.getSize();
  if (llA) { const pa = mapa.latLngToContainerPoint(llA); rA.setLatLng(llA); rB.setLatLng(mapa.containerPointToLatLng([pa.x > s.x / 2 ? pa.x - s.x * 0.35 : pa.x + s.x * 0.35, pa.y + 40])); }
  else { rA.setLatLng(mapa.containerPointToLatLng([s.x * 0.3, s.y * 0.45])); rB.setLatLng(mapa.containerPointToLatLng([s.x * 0.7, s.y * 0.55])); }
  capaRegla.addTo(mapa); pintaRegla(); const lx = document.getElementById("lect_x"); if (lx) lx.click(); };
const apagaRegla = () => { reglaOn = false; const bt = document.querySelector(".reglabtn"); if (bt) bt.classList.remove("on"); capaRegla.remove(); };
// aviso corto sobre el mapa
let toastT = null;
const toast = (tx, ms) => { let d = document.getElementById("toast"); if (!d) { d = document.createElement("div"); d.id = "toast"; d.setAttribute("role", "status"); $("mapa").appendChild(d); }
  d.textContent = tx; d.classList.add("on"); clearTimeout(toastT); toastT = setTimeout(() => d.classList.remove("on"), ms || 2500); };
regla.addTo(mapa);

const FIJO = "e1";   // version de los archivos fijos (costa, profundidades, relieve): se guardan en el telefono
const fechaCorta = f => { if (!f) return "?"; const m = ["ene","feb","mar","abr","may","jun","jul","ago","sep","oct","nov","dic"]; const p = f.split("-"); return (+p[2]) + " " + m[+p[1] - 1]; };
Promise.all([fetch("capas.json?v=" + VER, {cache: "no-store"}).then(r => r.json()), fetch("datos.json?v=" + VER, {cache: "no-store"}).then(r => r.json()),
             fetch("costa.json?e=" + FIJO).then(r => r.json()).catch(() => ({}))]).then(([C, D, COSTA]) => {
  C.tierra = COSTA.tierra; C.agua = COSTA.agua;
  const ESP = C.especies || {};
  let ZEE = null; const capaZee = L.layerGroup();
  const paisEn = ll => { if (!ZEE) return null; const g = ZEE.grid, i = Math.round((ll.lat - g.lat0) / g.dlat), j = Math.round((ll.lng - g.lon0) / g.dlon);
    if (i < 0 || j < 0 || i >= g.nlat || j >= g.nlon) return null; const v = g.v[i * g.nlon + j]; return v < 0 ? null : (String(v) === ZEE.sv ? null : ZEE.nombres[v]); };
  fetch("zee.json?e=" + FIJO).then(r => r.json()).then(z => { ZEE = z;
    L.geoJSON(z.lineas, {interactive: false, style: {color: "#E8EEF2", weight: 1.6, dashArray: "2 6", opacity: 0.85}}).addTo(capaZee); reporteDesde(); }).catch(() => {});
  let espIA = ESP[leer("ia", "")] ? leer("ia", "") : null;
  const capaHot = L.layerGroup();
  if (C.fechas && C.fechas.sst) { const hoyL = new Date(), f0 = new Date(C.fechas.sst + "T12:00:00"),
    dias = Math.round((new Date(hoyL.getFullYear(), hoyL.getMonth(), hoyL.getDate(), 12) - f0) / 864e5);
    // NOAA publica con 1 a 2 dias de atraso: verde hasta 2 dias, naranja 3, rojo 4 o mas
    $("chip_f").innerHTML = '<i class="' + (dias <= 2 ? "" : dias === 3 ? "v2" : "v3") + '"></i>datos ' + fechaCorta(C.fechas.sst);
    $("b_chip").setAttribute("aria-label", "Pelagia — datos del " + fechaCorta(C.fechas.sst) + " (" + (dias <= 0 ? "de hoy" : dias === 1 ? "de ayer" : "de hace " + dias + " días") + "). Abrir reporte"); }
  if (C.fechas && C.fechas.chl) document.querySelectorAll(".anio_chl").forEach(s => s.textContent = C.fechas.chl.slice(0, 4));
  // profundidades: se cargan solo cuando hacen falta (zoom cercano, capa Fondo o al tocar el mapa)
  let PROF = null, cargandoProf = null;
  const cargarProf = () => cargandoProf || (cargandoProf = fetch("prof.json?e=" + FIJO).then(r => r.json()).then(P => {
    PROF = P; D.prof = P.prof; D.prof_fina = P.prof_fina; armarProf(P.contornos); refrescarLect(); return P; }).catch(() => null));
  const todo = L.latLngBounds(C.region);
  mapa.setMaxBounds(todo.pad(0.05));
  mapa.setMinZoom(Math.max(4, mapa.getBoundsZoom(todo, false) - 0.25));
  mapa.fitBounds(leer("vista", null) || C.zoom_inicial); pintaEscala();
  if (leer("terminos", 0)) iniciaCred();
  mapa.on("moveend", () => { const b = mapa.getBounds(); guardar("vista", [[b.getSouth(), b.getWest()], [b.getNorth(), b.getEast()]]); });
  mapa.createPane("datos").style.zIndex = 350;
  mapa.createPane("tierra").style.zIndex = 390;
  if (C.tierra) L.geoJSON(C.tierra, {pane: "tierra", renderer: L.svg({pane: "tierra"}), interactive: false,
    style: {color: "#B8C9BF", weight: 1, fillColor: "#14261F", fillOpacity: 1}}).addTo(mapa);

  // --- capas base: botones grandes ---
  const NOMBRES = {sst: ["Temperatura", "pase de la tarde"], nubes: ["Sin nubes", "promedio de temperatura"], chl: ["Clorofila", "color del agua"],
    fondo: ["Fondo", "relieve y profundidad"], olas: ["Olas", "altura en pies, mediodía"], alt: ["Altimetría", "remolinos (altura del mar)"],
    real: ["Color real", "foto del satélite (NASA)"], goes: ["Hoy (GOES)", "temperatura de hoy, por hora"]};
  const horaGoes = () => { const f = C.fechas && C.fechas.goes; if (!f) return ""; const d = new Date(f);
    const h = d.getHours(), m = d.getMinutes(); return (h % 12 || 12) + (m ? ":" + String(m).padStart(2, "0") : "") + (h < 12 ? " am" : " pm"); };
  if (C.fechas && C.fechas.goes) NOMBRES.goes[1] = "hoy hasta las " + horaGoes();
  const base = {};
  // NASA GIBS: VIIRS (NOAA-20); si esa capa no responde, se cambia a MODIS Terra o VIIRS S-NPP
  const GIBS_CAPAS = ["VIIRS_NOAA20_CorrectedReflectance_TrueColor", "MODIS_Terra_CorrectedReflectance_TrueColor", "VIIRS_SNPP_CorrectedReflectance_TrueColor"];
  let gibsI = 0, gibsErr = 0, gibsFecha = null;
  const gibsUrl = f => { gibsFecha = f; return "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/" + GIBS_CAPAS[gibsI] + "/default/" + f + "/GoogleMapsCompatible_Level9/{z}/{y}/{x}.jpg"; };
  const ayer = (() => { const d = new Date(Date.now() - 864e5); return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0"); })();
  const diaReal = (C.fechas && C.fechas.sst && C.fechas.sst > ayer) ? ayer : ((C.fechas && C.fechas.sst) || ayer);
  base.real = L.tileLayer(gibsUrl(diaReal), {pane: "datos", maxNativeZoom: 9, maxZoom: 13, minZoom: 3, errorTileUrl: "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"});
  base.real.on("tileerror", () => { if (++gibsErr >= 4 && gibsI < GIBS_CAPAS.length - 1) { gibsI++; gibsErr = 0; base.real.setUrl(gibsUrl(gibsFecha)); } });
  for (const k of Object.keys(C.imagenes)) {
    const im = C.imagenes[k];
    const sufijo = im.fijo ? "?e=" + FIJO : "?v=" + VER;
    const capasIm = [L.imageOverlay(im.archivo + sufijo, im.limites, {pane: "datos"})];
    if (im.archivo2) capasIm.push(L.imageOverlay(im.archivo2 + sufijo, im.limites2, {pane: "datos"}));
    base[k] = capasIm.length > 1 ? L.layerGroup(capasIm) : capasIm[0];
  }
  let actual = base[leer("base", "sst")] ? leer("base", "sst") : "sst";
  base[actual].addTo(mapa);
  const pintaLey = () => { const d = $("leyenda"); d.classList.toggle("real", actual === "real"); d.querySelector(".nom").textContent = NOMBRES[actual] ? NOMBRES[actual][0] : "";
    const l = C.leyendas[actual] || C.leyendas.sst;
    d.querySelector(".barra").style.background = "linear-gradient(90deg," + l.grad + ")";
    const s = d.querySelectorAll(".ext span"), k = C.leyendas[actual] ? actual : "sst";
    const conv = x => { const n = parseFloat(String(x).replace(/\s/g, "")); if (isNaN(n)) return x;
      if (k === "sst" || k === "nubes" || k === "goes") return fT(n, n % 1 ? 1 : 0); if (k === "fondo") return fPc(n * 0.3048); if (k === "olas") return fOla(n).replace(".0", ""); return x; };
    s[0].textContent = conv(l.bajo); s[2].textContent = conv(l.alto);
    s[1].textContent = l.pasos && l.pasos.length > 1 ? "cada " + (AJ.t === "C" ? ((l.pasos[1] - l.pasos[0]) / 1.8).toFixed(2) + "°" : (l.pasos[1] - l.pasos[0]) + "°") : ""; };
  const seg = $("seg_base"), PRINC = ["sst", "goes", "chl", "real"];
  const pintaSeg = () => document.querySelectorAll("#seg_base button,#seg_base2 button").forEach(b => { b.classList.toggle("on", b.dataset.k === actual); b.setAttribute("aria-pressed", b.dataset.k === actual); });
  for (const k of ["sst", "goes", "chl", "real", "fondo", "olas", "nubes", "alt"]) { if (!base[k]) continue;
    const b = document.createElement("button"); b.dataset.k = k; b.innerHTML = "<span></span><small></small>";
    b.firstChild.textContent = NOMBRES[k][0]; b.lastChild.textContent = NOMBRES[k][1];
    b.addEventListener("click", () => { ponerBase(k); cerrar(); });
    (PRINC.includes(k) ? seg : $("seg_base2")).appendChild(b); }
  function ponerBase(k) { if (!base[k]) return; mapa.removeLayer(base[actual]); actual = k; base[k].addTo(mapa); guardar("base", k); pintaLey(); pintaSeg();
    if (k === "fondo") cargarProf(); refrescarLect(); setTimeout(ponerEnc, 0); if (window.__trasBase) setTimeout(window.__trasBase, 0); }
  // barra de colores: deslizar (o tocar) cambia entre los fondos principales
  const ciclo = PRINC.filter(k => base[k]);
  const pasaBase = s => { const i = ciclo.indexOf(actual), k = ciclo[((i < 0 ? 0 : i + s) % ciclo.length + ciclo.length) % ciclo.length];
    ponerBase(k); toast(NOMBRES[k][0]); };
  { const ley = $("leyenda"); let x0 = null;
    ley.addEventListener("pointerdown", e => { x0 = e.clientX; });
    ley.addEventListener("pointerup", e => { if (x0 == null) return; const dx = e.clientX - x0; x0 = null;
      if (Math.abs(dx) > 25) pasaBase(dx < 0 ? 1 : -1); else pasaBase(1); });
    L.DomEvent.disableClickPropagation(ley); }
  pintaLey(); pintaSeg();
  // ----- capa encima, con transparencia -----
  const encima = {};
  for (const k of Object.keys(C.imagenes)) { const im = C.imagenes[k], suf = im.fijo ? "?e=" + FIJO : "?v=" + VER;
    const cs = [L.imageOverlay(im.archivo + suf, im.limites, {pane: "encima"})];
    if (im.archivo2) cs.push(L.imageOverlay(im.archivo2 + suf, im.limites2, {pane: "encima"}));
    encima[k] = cs; }
  mapa.createPane("encima").style.zIndex = 360;
  let encK = leer("encima", null), opac = leer("opac", 50);
  $("r_op").value = opac;
  const ponerEnc = () => { Object.values(encima).forEach(cs => cs.forEach(c => mapa.removeLayer(c)));
    if (encK && encK !== actual && encima[encK]) encima[encK].forEach(c => c.setOpacity(opac / 100).addTo(mapa));
    $("seg_enc").querySelectorAll("button").forEach(b => { const on = (b.dataset.k || null) === (encK && encK !== actual ? encK : null);
      b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); }); };
  [["", "Nada"], ...["sst", "goes", "chl", "fondo", "olas", "nubes", "alt"].filter(k => base[k]).map(k => [k, NOMBRES[k][0]])].forEach(([k, n]) => {
    const b = document.createElement("button"); b.dataset.k = k; b.textContent = n; b.style.minHeight = "48px";
    b.addEventListener("click", () => { encK = k || null; guardar("encima", encK); if (encK === "fondo") cargarProf(); ponerEnc(); });
    $("seg_enc").appendChild(b); });
  $("r_op").addEventListener("input", e => { opac = +e.target.value; guardar("opac", opac); Object.values(encima).forEach(cs => cs.forEach(c => c.setOpacity(opac / 100))); });
  ponerEnc();
  const listaPuertos = C.puertos.concat(C.puntos.map(p => ({nombre: p.nombre, lat: p.lat, lon: p.lon})))
    .filter((p, i, a) => a.findIndex(q => q.nombre === p.nombre) === i);
  const elegido = leer("puerto", "La Libertad");
  const pp0 = listaPuertos.find(p => p.nombre === elegido) || listaPuertos.find(p => p.nombre === "La Libertad") || listaPuertos[0];
  if (pp0) LIB = {lat: pp0.lat, lon: pp0.lon, nombre: pp0.nombre};
  const selP = $("sel_puerto");
  const ponerPuerto = p => { LIB = {lat: p.lat, lon: p.lon, nombre: p.nombre}; guardar("puerto", p.nombre); pintaP(); refrescarLect(); reporteDesde(); };
  function pintaP() {
    selP.innerHTML = "";
    const fav = listaPuertos.filter(p => AJ.favs.includes(p.nombre)), resto = listaPuertos.filter(p => !AJ.favs.includes(p.nombre));
    for (const [lab, arr] of [["Favoritos", fav], ["Todos", resto]]) { if (!arr.length) continue;
      const g = document.createElement("optgroup"); g.label = lab;
      arr.forEach(p => { const o = document.createElement("option"); o.value = p.nombre; o.textContent = p.nombre; g.appendChild(o); }); selP.appendChild(g); }
    selP.value = LIB.nombre;
    const es = AJ.favs.includes(LIB.nombre); $("b_fav").textContent = es ? "★ Favorito" : "☆ Favorito"; $("b_fav").setAttribute("aria-pressed", es);
    const fr = $("fav_rap"); fr.innerHTML = "";
    fav.forEach(p => { const b = document.createElement("button"); b.textContent = p.nombre; b.classList.toggle("on", p.nombre === LIB.nombre && !pos);
      b.addEventListener("click", () => ponerPuerto(p)); fr.appendChild(b); });
    const o = document.createElement("button"); o.textContent = "Otro puerto…"; o.addEventListener("click", () => { const sp = $("sel_puerto"); sp.focus(); try { sp.showPicker(); } catch (e) {} }); fr.appendChild(o);
  }
  selP.addEventListener("change", () => { const p = listaPuertos.find(q => q.nombre === selP.value); if (p) ponerPuerto(p); });
  $("b_fav").addEventListener("click", () => { const n = LIB.nombre;
    AJ.favs = AJ.favs.includes(n) ? AJ.favs.filter(x => x !== n) : AJ.favs.concat(n); guardaAJ(); pintaP(); });

  // --- capas extra ---
  const sobre = {};
  let etiqProf = L.layerGroup();
  const capaProf = L.layerGroup();
  sobre.prof = ["Líneas de profundidad", capaProf, true];
  let FCPROF = null;
  function armarProf(fc) {
    if (!fc) return; FCPROF = fc; capaProf.clearLayers(); etiqProf.clearLayers();
    const quiere = f => AJ.niv.includes(pies(f.properties.m));
    L.geoJSON(fc, {filter: quiere, style: f => ({color: "#000", weight: f.properties.m >= 300 ? 1.4 : 1, opacity: 0.85})})
      .bindTooltip(l => fP(l.feature.properties.m), {sticky: true}).addTo(capaProf);
    fc.features.forEach(f => { const c = f.geometry.coordinates; if (c.length < 25 || !quiere(f)) return;
      for (const k of [Math.floor(c.length / 3), Math.floor(2 * c.length / 3)])
        etiqProf.addLayer(L.marker([c[k][1], c[k][0]], {interactive: false, icon: L.divIcon({className: "prof", iconSize: null, html: fPc(f.properties.m)})})); });
    etiquetas();
  }
  const fuerzaTxt = (f, color) => f == null ? "" : color ? " (cambio fuerte de color)" : ": " + (AJ.t === "C" ? (f / 1.8).toFixed(2) + " °C" : f.toFixed(2) + " °F") + " por milla";
  const estiloCorte = f => ({color: "#fff", weight: [2, 1.5, 2.5, 4][(f.properties && f.properties.c) || 2], opacity: 0.95});
  const capaCortes = L.geoJSON(C.cortes, {style: estiloCorte, onEachFeature: (f, l) => l.bindTooltip(() => "Corte de temperatura" + fuerzaTxt(f.properties.f), {sticky: true})});
  sobre.cortes = ["Cortes de temperatura", capaCortes, true];
  const capaCortesColor = L.geoJSON(C.cortes_color || null, {style: f => ({color: "#7CFFB2", weight: [2, 1.5, 2.2, 3.2][(f.properties && f.properties.c) || 2], dashArray: "7 5", opacity: 0.95}),
    onEachFeature: (f, l) => l.bindTooltip("Corte de color del agua (verde a azul)", {sticky: true})});
  sobre.cortes_color = ["Cortes de color del agua", capaCortesColor, false];
  sobre.zee = ["Límites de aguas entre países (aprox.)", capaZee, true];
  const capaRem = L.layerGroup();
  const armarRem = (lineas, centros) => { capaRem.clearLayers();
    if (lineas) L.geoJSON(lineas, {interactive: false, style: f => { const v = f.properties.cm;
      return {color: v > 0 ? "#FF5A4E" : "#4EA8FF", weight: Math.abs(v) >= 10 ? 2.4 : 1.4, dashArray: Math.abs(v) >= 10 ? null : "5 5", opacity: 0.95}; }}).addTo(capaRem);
    (centros || []).forEach(r => { const cal = r.cm > 0;
      L.marker([r.lat, r.lon], {interactive: false, icon: L.divIcon({className: "rem " + (cal ? "cal" : "fri"), iconSize: null,
        html: (cal ? "▲ +" : "▼ −") + Math.abs(r.cm).toFixed(0) + " cm"})}).addTo(capaRem); }); };
  armarRem(C.alt_lineas, C.remolinos);
  if ((C.remolinos || []).length || (C.alt_lineas && C.alt_lineas.features.length)) sobre.remolinos = ["Remolinos (altimetría)", capaRem, false];
  sobre.zonas = ["Zonas", L.layerGroup(C.zonas.map(z => L.polygon(z.esquinas, {color: "#FF8C00", weight: 2, dashArray: "8 6", fill: false, interactive: false})
      .bindTooltip(esc(z.nombre), {permanent: true, direction: "center", className: "zona"}))), true];
  sobre.puntos = ["Mis puntos", L.layerGroup(C.puntos.map(p => L.marker([p.lat, p.lon], {icon: L.divIcon({className: "", html: '<div class="diamante"></div>', iconSize: [16, 16]}), interactive: false})
      .bindTooltip(esc(p.nombre), {permanent: true, direction: "bottom", offset: [0, 6], className: "punto"}))), true];
  sobre.marcas = ["Marcas náuticas (OpenSeaMap)", L.layerGroup(C.marcas.map(m => L.circleMarker([m.lat, m.lon], {radius: 5, color: "#000", weight: 1, fillColor: m.color, fillOpacity: 1, interactive: false}))), false];
  // ----- flechas (viento y corrientes) -----
  const flechas = (g, escala, max, paso) => { const lin = [];
    for (let i = 0; i < g.nlat; i += paso) for (let j = 0; j < g.nlon; j += paso) {
      const u = g.u[i * g.nlon + j], v = g.v[i * g.nlon + j]; if (u == null || v == null) continue;
      const vel = Math.hypot(u, v); if (vel < 0.05) continue;
      const lat = g.lat0 + i * g.dlat, lon = g.lon0 + j * g.dlon, k = escala * Math.min(vel, max) / max / vel, c = Math.cos(lat * R);
      const la2 = lat + v * k, lo2 = lon + u * k / c, ang = Math.atan2(v, u), h = escala * 0.28;
      lin.push([[lat, lon], [la2, lo2]]);
      for (const s of [0.5, -0.5]) { const b = ang + Math.PI + s; lin.push([[la2, lo2], [la2 + h * Math.sin(b), lo2 + h * Math.cos(b) / c]]); }
    } return lin; };
  const pasoF = (g, sep) => Math.max(1, Math.round(sep / Math.abs(g.dlat || sep)));   // una flecha cada ~sep grados, sea cual sea la grilla
  const FL = {}, LINF = {};
  LINF.viento = [L.polyline(D.viento ? flechas(D.viento, 0.32, 25, pasoF(D.viento, 0.5)) : [], {color: "#000", weight: 4, opacity: 0.5, interactive: false}),
    L.polyline(D.viento ? flechas(D.viento, 0.32, 25, pasoF(D.viento, 0.5)) : [], {color: "#fff", weight: 2, interactive: false})];
  if (D.viento) FL.viento = ["Viento (mediodía)", L.layerGroup(LINF.viento)];
  LINF.corr = [L.polyline(D.corr ? flechas(D.corr, 0.2, 2, 1) : [], {color: "#000", weight: 3.5, opacity: 0.5, interactive: false}),
    L.polyline(D.corr ? flechas(D.corr, 0.2, 2, 1) : [], {color: "#FFD23F", weight: 1.8, interactive: false})];
  if (D.corr) FL.corr = ["Corrientes", L.layerGroup(LINF.corr)];
  const pintaFlechas = X => { if (X.viento) LINF.viento.forEach(l => l.setLatLngs(flechas(X.viento, 0.32, 25, pasoF(X.viento, 0.5)))); else LINF.viento.forEach(l => l.setLatLngs([]));
    if (X.corr) LINF.corr.forEach(l => l.setLatLngs(flechas(X.corr, 0.2, 2, 1))); else LINF.corr.forEach(l => l.setLatLngs([])); };
  const estF = leer("flechas", {}), TF = {};
  if (!Object.keys(FL).length) $("tgs_flechas").innerHTML = '<p class="nota">Viento y corrientes todavía no están disponibles en este reporte.</p>';
  for (const [k, [nom, capa]] of Object.entries(FL)) {
    if (estF[k]) capa.addTo(mapa);
    const bt = document.createElement("button"); bt.type = "button";
    const pinta = on => { bt.textContent = (on ? "✓ " : "") + nom; bt.classList.toggle("on", on); bt.setAttribute("aria-pressed", on); };
    pinta(!!estF[k]);
    TF[k] = on => { pinta(on); on ? capa.addTo(mapa) : mapa.removeLayer(capa); estF[k] = on; guardar("flechas", estF); };
    bt.addEventListener("click", () => TF[k](!estF[k]));
    $("tgs_flechas").appendChild(bt); }
  const puertosLbl = L.layerGroup(), puertosPt = L.layerGroup();
  C.puertos.forEach(p => { puertosPt.addLayer(L.circleMarker([p.lat, p.lon], {radius: 5, color: "#fff", weight: 2, fillColor: "#e33", fillOpacity: 1, interactive: false}));
    puertosLbl.addLayer(L.marker([p.lat, p.lon], {interactive: false, icon: L.divIcon({className: "pto", iconSize: null, html: esc(p.nombre)})})); });
  sobre.puertos = ["Puertos", puertosPt, true];
  // ----- mis piques: bitacora de pesca en el telefono -----
  const PQ_ESP = ["Marlín", "Vela", "Dorado", "YFT", "Wahoo"], PQ_RES = ["Sacado", "Liberado", "Perdido"];
  let piques = leer("piques", []), pqLL = null, pqEsp = leer("pq_ult", "Marlín"), pqRes = "Sacado", pqEdit = null, pqEditEsp = null;
  if (!PQ_ESP.includes(pqEsp)) pqEsp = PQ_ESP[0];
  { const VIEJO = {"Soltado": "Liberado", "Se fue": "Perdido"};   // nombres anteriores del resultado
    if (piques.some(q => VIEJO[q.res])) { piques.forEach(q => { if (VIEJO[q.res]) q.res = VIEJO[q.res]; }); guardar("piques", piques); } }
  const capaPq = L.layerGroup();
  sobre.piques = ["Mis piques", capaPq, true];
  const fechaHora = iso => { const d = new Date(iso); return ["dom", "lun", "mar", "mié", "jue", "vie", "sáb"][d.getDay()] + " " + d.getDate() + " " +
    ["ene","feb","mar","abr","may","jun","jul","ago","sep","oct","nov","dic"][d.getMonth()] + " " + d.getHours() + ":" + String(d.getMinutes()).padStart(2, "0"); };
  const pqTxt = q => fechaHora(q.t) + " · " + q.esp + " · " + q.res + (q.temp != null ? " · " + fT(q.temp) : "") + (q.chl != null ? " · " + clase(q.chl) : "") + (q.prof ? " · " + fP(q.prof) : "") + (q.nota ? " · " + q.nota : "");
  function pintaPiques() {
    capaPq.clearLayers();
    piques.forEach(q => L.marker([q.lat, q.lon], {icon: L.divIcon({className: "", iconSize: [22, 22], iconAnchor: [11, 11], html: '<div class="pq">🐟</div>'})})
      .bindTooltip(esc(pqTxt(q)), {direction: "top", offset: [0, -10]}).on("click", () => abrePique(L.latLng(q.lat, q.lon), q)).addTo(capaPq));
    const l = $("l_pq"); l.innerHTML = "";
    if (!piques.length) { l.innerHTML = '<p class="nota">Todavía no hay piques anotados.</p>'; return; }
    piques.slice().reverse().forEach(q => { const r = document.createElement("div"); r.className = "pql";
      r.innerHTML = "<span></span><button aria-label='Editar pique'>✎</button><button aria-label='Ver en el mapa'>◎</button><button aria-label='Borrar pique'>×</button>";
      r.querySelector("span").textContent = pqTxt(q);
      const [be, bv, bb] = r.querySelectorAll("button");
      be.addEventListener("click", () => abrePique(L.latLng(q.lat, q.lon), q));
      bv.addEventListener("click", () => { cerrar(); mapa.setView([q.lat, q.lon], Math.max(mapa.getZoom(), 10)); });
      bb.addEventListener("click", () => { piques = piques.filter(x => x !== q); guardar("piques", piques); pintaPiques(); });
      l.appendChild(r); });
  }
  const chipsPq = (id, ops, get, set) => { const c = $(id); c.innerHTML = "";
    ops.forEach(o => { const b = document.createElement("button"); b.textContent = o; b.classList.toggle("on", get() === o); b.setAttribute("aria-pressed", get() === o);
      b.addEventListener("click", () => { set(o); chipsPq(id, ops, get, set); }); c.appendChild(b); }); };
  // q: pique ya guardado (editar); sin q: pique nuevo con la ultima especie anotada
  function abrePique(ll, q, donde) { pqLL = ll; pqEdit = q || null;
    const esp = q ? q.esp : pqEsp;
    let espSel = esp; const opsEsp = PQ_ESP.includes(esp) ? PQ_ESP : PQ_ESP.concat([esp]);   // piques viejos con otra especie
    pqRes = q ? q.res : "Sacado"; $("pq_nota").value = q ? (q.nota || "") : "";
    $("pq_tit").textContent = q ? "Editar pique" : "Registrar pique"; $("b_pqok").textContent = q ? "Guardar cambios" : "Guardar pique";
    $("b_pqdel").hidden = !q;
    $("pq_donde").textContent = gm(ll.lat, "lat") + " " + gm(ll.lng, "lon") + " · " + fechaHora(q ? q.t : new Date().toISOString()) + (donde ? " · " + donde : "");
    chipsPq("pq_esp", opsEsp, () => espSel, v => { espSel = v; if (!pqEdit) pqEsp = v; else pqEditEsp = v; });
    pqEditEsp = q ? esp : null;
    chipsPq("pq_res", PQ_RES, () => pqRes, v => pqRes = v);
    abrir("h_pique"); }
  $("b_pqdel").addEventListener("click", () => { const b = $("b_pqdel"); if (!pqEdit) return;
    if (b.dataset.arm !== "1") { b.dataset.arm = "1"; b.textContent = "¿Seguro?"; setTimeout(() => { b.dataset.arm = ""; b.textContent = "Borrar"; }, 4000); return; }
    b.dataset.arm = ""; b.textContent = "Borrar"; piques = piques.filter(x => x !== pqEdit); pqEdit = null;
    guardar("piques", piques); pintaPiques(); cerrar(); toast("Pique borrado"); });
  $("b_pqok").addEventListener("click", () => { if (!pqLL) return; const ll = pqLL;
    if (pqEdit) { const q = pqEdit; q.esp = pqEditEsp || q.esp; q.res = pqRes; q.nota = $("pq_nota").value.trim().slice(0, 80);
      pqEdit = null; guardar("piques", piques); pintaPiques(); cerrar(); toast("Pique editado: " + q.esp); return; }
    let pf = valor(D.prof_fina, ll.lat, ll.lng); if (pf == null) pf = valor(D.prof, ll.lat, ll.lng);
    const tt = tSst(D0.sst ? Object.assign({}, D, {sst: D0.sst, sst_fino: D0.sst_fino}) : D, ll.lat, ll.lng), cc = valor(D0.chl || D.chl, ll.lat, ll.lng);
    piques.push({t: new Date().toISOString(), lat: +ll.lat.toFixed(5), lon: +ll.lng.toFixed(5), esp: pqEsp, res: pqRes, nota: $("pq_nota").value.trim().slice(0, 80),
      temp: tt == null ? null : +tt.toFixed(1), chl: cc == null ? null : +cc.toFixed(3), prof: pf && pf > 0 ? Math.round(pf) : null});
    guardar("piques", piques); guardar("pq_ult", pqEsp); pintaPiques(); cerrar(); $("lect_x").click(); toast("Pique guardado: " + pqEsp); });
  // pique rapido: GPS si esta activo; si no, una lectura del GPS; si no hay, el centro del mapa
  function piqueRapido() {
    if (pos && ultima && watchId != null && Date.now() - ultima.t < 120000) { abrePique(pos, null, "tu posición (GPS)"); return; }
    const centro = mapa.getCenter(); abrePique(centro, null, "buscando GPS…");
    if (!("geolocation" in navigator)) { $("pq_donde").textContent = $("pq_donde").textContent.replace("buscando GPS…", "centro del mapa (sin GPS)"); return; }
    navigator.geolocation.getCurrentPosition(p => { if (pqLL !== centro || pqEdit) return;
        const ll = L.latLng(p.coords.latitude, p.coords.longitude); pqLL = ll;
        $("pq_donde").textContent = gm(ll.lat, "lat") + " " + gm(ll.lng, "lon") + " · " + fechaHora(new Date().toISOString()) + " · tu posición (GPS ±" + Math.round(p.coords.accuracy) + " m)"; },
      () => { if (pqLL === centro) $("pq_donde").textContent = $("pq_donde").textContent.replace("buscando GPS…", "centro del mapa (sin GPS)"); },
      {enableHighAccuracy: true, maximumAge: 30000, timeout: 15000});
  }
  const btnPq = L.control({position: "bottomright"});
  btnPq.onAdd = () => { const b = L.DomUtil.create("button", "infobtn pqbtn"); b.type = "button"; b.setAttribute("aria-label", "Registrar pique"); b.textContent = "🎣";
    L.DomEvent.disableClickPropagation(b); b.addEventListener("click", piqueRapido); return b; };
  btnPq.addTo(mapa);
  $("b_pqcsv").addEventListener("click", () => {
    const csv = "fecha,lat,lon,especie,resultado,temp_F,clorofila,prof_m,nota\n" + piques.map(q => [q.t, q.lat, q.lon, q.esp, q.res, q.temp ?? "", q.chl ?? "", q.prof ?? "", '"' + (q.nota || "").replace(/"/g, "'") + '"'].join(",")).join("\n");
    navigator.clipboard.writeText(csv).then(() => toast("Lista copiada"), () => toast("No se pudo copiar")); });
  const estado = leer("sobre", {}), TG = {};
  const tgs = $("tgs");
  for (const [k, [nom, capa, def]] of Object.entries(sobre)) {
    const on = estado[k] == null ? def : estado[k];
    if (on) capa.addTo(mapa);
    const lab = document.createElement("label"); lab.className = "tg"; lab.innerHTML = "<span></span><input type='checkbox'>";
    lab.firstChild.textContent = nom; const inp = lab.querySelector("input"); inp.checked = on;
    TG[k] = on => { inp.checked = on; on ? capa.addTo(mapa) : mapa.removeLayer(capa); estado[k] = on; guardar("sobre", estado); etiquetas(); };
    inp.addEventListener("change", () => TG[k](inp.checked));
    tgs.appendChild(lab);
  }
  const etiquetas = () => { const z = mapa.getZoom();
    if (z >= 8 && !PROF) cargarProf();
    (AJ.etqProf && z >= 9.5 && mapa.hasLayer(capaProf)) ? etiqProf.addTo(mapa) : etiqProf.remove();
    (AJ.etqPto && z >= 7.5 && mapa.hasLayer(puertosPt)) ? puertosLbl.addTo(mapa) : puertosLbl.remove();
    // nombres de waypoints: por defecto solo al acercar (zoom 10+), para que muchos waypoints no tapen el mapa; el activo siempre se ve
    mapa.getContainer().classList.toggle("wpn_off", AJ.etqWp === "nunca" || (AJ.etqWp !== "siempre" && z < 10)); };
  mapa.on("zoomend", etiquetas); etiquetas();

  // --- lectura al tocar (sin burbuja) ---
  let lectLL = null;
  const mira = L.circleMarker([0, 0], {radius: 9, color: "#fff", weight: 3, fill: false, interactive: false});
  let extraAlt = null;
  const textoPunto = ll => { extraAlt = null;
    const tg = actual === "goes" && D.goes ? valor(D.goes, ll.lat, ll.lng) : null;
    const t = actual === "nubes" ? valor(D.nubes, ll.lat, ll.lng) : tg != null ? tg : tSst(D, ll.lat, ll.lng), c = valor(D.chl, ll.lat, ll.lng);
    let p = valor(D.prof_fina, ll.lat, ll.lng); if (p == null) p = valor(D.prof, ll.lat, ll.lng);
    const [d, br] = distRumbo(pos || L.latLng(LIB.lat, LIB.lon), ll);
    const partes = [];
    partes.push(fT(t) + (tg != null ? " hoy" : ""));
    if (c != null) partes.push(c < 0.15 ? "agua azul" : c < 0.4 ? "verde-azul" : "agua verde");
    if (p != null && p > 0) partes.push(fP(p));
    const w = vec(D.viento, ll.lat, ll.lng), cr = vec(D.corr, ll.lat, ll.lng), ol = valor(D.olas, ll.lat, ll.lng);
    const extra = [];
    if (w) extra.push("viento " + fV(w.vel) + " del " + rumboTxt(w.hacia + 180));
    if (ol != null) extra.push("olas " + fOla(ol));
    if (cr) extra.push("corriente " + fV(cr.vel, 1) + " al " + rumboTxt(cr.hacia));
    const pz = paisEn(ll); if (pz) extra.push("aguas de " + pz + " (aprox.)");
    if (D.alt) { const a = valor(D.alt, ll.lat, ll.lng); if (a != null && Math.abs(a) >= 4) extra.push("mar " + (a > 0 ? "+" : "−") + Math.abs(a).toFixed(0) + " cm, remolino " + (a > 0 ? "caliente" : "frío")); }
    if (D.alt) { const a = valor(D.alt, ll.lat, ll.lng); if (a != null && Math.abs(a) >= 4) extraAlt = (a > 0 ? "loma +" : "hoyo −") + Math.abs(a).toFixed(0) + " cm (remolino " + (a > 0 ? "caliente" : "frío") + ")"; }
    if (espIA && D.ia && D.ia[espIA]) { const s = valor(D.ia[espIA], ll.lat, ll.lng); if (s != null) partes.push(ESP[espIA] + (s < 50 ? " poco probable" : " " + (s >= 99.5 ? "top 1%" : "top " + Math.ceil(100 - s) + "%"))); }
    return "<b>" + partes.join(" · ") + "</b><br>" + gm(ll.lat, "lat") + " " + gm(ll.lng, "lon") + " · " + d.toFixed(1) + " mn " + br.toFixed(0) + "° " +
      (pos ? "de tu posición" : "de " + esc(LIB.nombre)) + " " + viaje(d) + (extra.length ? "<br>" + extra.join(" · ") : "");
  };
  const refrescarLect = () => { if (lectLL) $("lect_t").innerHTML = textoPunto(lectLL); };
  mapa.on("click", e => { if (reglaOn) { rB.setLatLng(e.latlng); pintaRegla(); return; }
    // toque cerca de un waypoint: abre su menu (navegar / borrar) en vez de la lectura
    { const pt = mapa.latLngToContainerPoint(e.latlng); let mi = -1, md = 26;
      wps.forEach((w, i) => { const d = pt.distanceTo(mapa.latLngToContainerPoint([w.lat, w.lon])); if (d < md) { md = d; mi = i; } });
      if (mi >= 0) { $("lect_x").click(); menuWp(mi); return; } }
    lectLL = e.latlng; mira.setLatLng(e.latlng).addTo(mapa); refrescarLect(); $("lect").classList.add("on"); if (!PROF) cargarProf(); });
  $("lect_x").addEventListener("click", () => { lectLL = null; mira.remove(); $("lect").classList.remove("on"); });
  $("lect_wp").addEventListener("click", () => { if (lectLL) { agregarWp(lectLL); toast("Waypoint guardado"); } $("lect_x").click(); });
  $("lect_ir").addEventListener("click", () => { if (!lectLL) return; agregarWp(lectLL); irA(wps.length - 1); toast("Navegando a " + wps[wps.length - 1].nombre); $("lect_x").click(); });
  $("lect_med").addEventListener("click", () => { if (lectLL) prendeRegla(lectLL); });
  // ----- ir a coordenadas: 3 casillas (grados, minutos, segundos) para latitud y 3 para longitud -----
  const CC = ["cla_g", "cla_m", "cla_s", "clo_g", "clo_m", "clo_s"];
  const leeEje = (pre, max) => { const n = ["_g", "_m", "_s"].map(k => $(pre + k).value.trim().replace(",", "."));
    if (!n[0] || n.some(x => x && !/^\d+(\.\d+)?$/.test(x))) return null;
    const [g, m, sg] = n.map(x => x ? parseFloat(x) : 0);
    if (m >= 60 || sg >= 60) return null;
    const v = g + m / 60 + sg / 3600; return v <= max ? v : null; };
  const ubicarCoord = () => { let la = leeEje("cla", 90), lo = leeEje("clo", 180);
    if (la == null) { toast("Revisa la latitud (grados, minutos, segundos)"); $("cla_g").focus(); return; }
    if (lo == null) { toast("Revisa la longitud (grados, minutos, segundos)"); $("clo_g").focus(); return; }
    if ($("cla_h").textContent === "S") la = -la; if ($("clo_h").textContent === "W") lo = -lo;
    document.activeElement && document.activeElement.blur && document.activeElement.blur();
    const ll = L.latLng(la, lo); cerrar(); mapa.setView(ll, Math.max(mapa.getZoom(), 9));
    lectLL = ll; mira.setLatLng(ll).addTo(mapa); refrescarLect(); $("lect").classList.add("on"); if (!PROF) cargarProf(); };
  $("b_coord").addEventListener("click", ubicarCoord);
  // ----- ubicaciones compartidas: enlace "Abrir en Pelagia" (#p=lat,lon) y "Pegar ubicacion" -----
  function leerUbicacion(tx) { if (!tx) return null; tx = String(tx); let m, la, lo;
    if ((m = tx.match(/[#&?]p=(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)/)) || (m = tx.match(/\((-?\d{1,2}\.\d+),\s*(-?\d{1,3}\.\d+)\)/)) ||
        (m = tx.match(/[?&](?:q|ll|query)=(-?\d+\.\d+),\s*(-?\d+\.\d+)/)) || (m = tx.match(/@(-?\d+\.\d+),(-?\d+\.\d+)/))) { la = +m[1]; lo = +m[2]; }
    else if ((m = tx.match(/(\d{1,2})°\s*(\d{1,2}(?:[.,]\d+)?)'?\s*([NS])[\s,;]+(\d{1,3})°\s*(\d{1,2}(?:[.,]\d+)?)'?\s*([EWO])/i))) {
      la = +m[1] + parseFloat(m[2].replace(",", ".")) / 60; lo = +m[4] + parseFloat(m[5].replace(",", ".")) / 60;
      if (/s/i.test(m[3])) la = -la; if (/[wo]/i.test(m[6])) lo = -lo; }
    else if ((m = tx.match(/(-?\d{1,2}\.\d{3,})\s*[,; ]\s*(-?\d{1,3}\.\d{3,})/))) { la = +m[1]; lo = +m[2]; }
    else return null;
    return Math.abs(la) <= 90 && Math.abs(lo) <= 180 ? L.latLng(la, lo) : null; }
  function irPunto(ll, aviso) { cerrar(); mapa.setView(ll, Math.max(mapa.getZoom(), 10));
    lectLL = ll; mira.setLatLng(ll).addTo(mapa); refrescarLect(); $("lect").classList.add("on"); if (!PROF) cargarProf(); if (aviso) toast(aviso); }
  $("b_pegar").addEventListener("click", () => {
    const usar = tx => { const ll = leerUbicacion(tx); if (ll) irPunto(ll, "Ubicación pegada: elige «+ WP» o «Navegar»"); else if (tx) toast("No encontré coordenadas en lo que pegaste"); };
    const pedir = () => usar(window.prompt("Pega aquí el mensaje con la ubicación:") || "");
    try { navigator.clipboard.readText().then(t => leerUbicacion(t) ? usar(t) : pedir(), pedir); } catch (e) { pedir(); } });
  { const llH = leerUbicacion(location.hash);   // abierto desde un enlace "Abrir en Pelagia"
    if (llH) { try { history.replaceState(null, "", location.pathname + location.search); } catch (e) {}
      setTimeout(() => irPunto(llH, "Ubicación compartida: elige «+ WP» o «Navegar»"), 900); }
    addEventListener("hashchange", () => { const ll = leerUbicacion(location.hash); if (ll) irPunto(ll, "Ubicación compartida"); }); }
  $("cla_h").addEventListener("click", e => { e.target.textContent = e.target.textContent === "N" ? "S" : "N"; });
  $("clo_h").addEventListener("click", e => { e.target.textContent = e.target.textContent === "W" ? "E" : "W"; });
  CC.forEach((id, i) => { const el = $(id);
    el.addEventListener("input", () => {
      // punto al inicio de minutos/segundos: era el decimal de la casilla anterior (13.3417 o 20.50): vuelve a ella
      if (!id.endsWith("_g") && /^[.,]/.test(el.value)) { const pr = $(CC[i - 1]); pr.value += "." + el.value.slice(1).replace(/[.,]/g, ""); el.value = ""; pr.focus(); return; }
      if (/^\d{2}$/.test(el.value) && i < CC.length - 1) $(CC[i + 1]).focus(); });   // 2 cifras: pasa a la siguiente casilla
    el.addEventListener("keydown", e => { if (e.key !== "Enter") return; e.preventDefault();
      const sig = i + (id.endsWith("_m") && /[.,]/.test(el.value) ? 2 : 1);   // minutos con decimales: no hay segundos, salta al otro eje
      sig < CC.length ? $(CC[sig]).focus() : ubicarCoord(); }); });
  $("clo_s").setAttribute("enterkeyhint", "go");
  $("lect_pq").addEventListener("click", () => { if (lectLL) abrePique(lectLL); });
  $("lect_sh").addEventListener("click", () => { if (!lectLL) return;
    const ll = lectLL, t0 = tSst(D, ll.lat, ll.lng), c0 = valor(D.chl, ll.lat, ll.lng);
    const tx = "Punto de pesca (Pelagia)\n" + coordTx(ll) + (t0 != null ? "\nAgua: " + fT(t0) : "") + (c0 != null ? " · " + clase(c0) : "") + "\n" + mapsUrl(ll);
    compartirTx(tx, "Punto de pesca"); });
  // ----- compartir: hoja del telefono; si no hay, copia al portapapeles; si tampoco, WhatsApp -----
  function coordTx(ll) { return gm(ll.lat, "lat") + " " + gm(ll.lng, "lon") + "\n(" + ll.lat.toFixed(5) + ", " + ll.lng.toFixed(5) + ")"; }
  function mapsUrl(ll) { return "Abrir en Pelagia: https://fjsaca-droid.github.io/pelagia/#p=" + ll.lat.toFixed(5) + "," + ll.lng.toFixed(5) +
    "\nGoogle Maps: https://maps.google.com/?q=" + ll.lat.toFixed(5) + "," + ll.lng.toFixed(5); }
  function compartirTx(tx, titulo) {
    const porWa = () => window.open("https://wa.me/?text=" + encodeURIComponent(tx), "_blank", "noopener");
    const copiar = () => { try { navigator.clipboard.writeText(tx).then(() => toast("Copiado: pégalo en WhatsApp o mensaje"), porWa); } catch (e) { porWa(); } };
    if (navigator.share) { navigator.share({title: titulo, text: tx}).catch(e => { if (!e || e.name !== "AbortError") copiar(); }); return true; }
    copiar(); return true;
  }

  // --- GPS y navegación ---
  let wps = leer("wps", []), activo = leer("activo", null), pos = null, ultima = null, sog = null, cog = null, seguir = true, watchId = null, simT = null, wake = null;
  const rastro = L.polyline([], {color: "#3DD6D0", weight: 3, opacity: 0.9, interactive: false}).addTo(mapa);
  const linea = L.polyline([], {color: "#FF2D95", weight: 3, dashArray: "8 8", interactive: false}).addTo(mapa);
  // ----- tracks: la ruta del GPS se guarda en el telefono, uno por dia: {dia, seg: [[[lat, lon, t_seg], ...], ...]} -----
  let trks = leer("tracks", []), trkGuardado = 0, trkVer = null;
  const trkOtro = L.polyline([], {color: "#FFB020", weight: 3, opacity: 0.95, interactive: false}).addTo(mapa);
  const guardarTrks = () => { trkGuardado = Date.now();
    for (;;) { try { localStorage.setItem("pelagia_tracks", JSON.stringify(trks)); return; }
      catch (e) { if (trks.length < 2) return; trks.shift(); } } };   // sin espacio: se borra el track mas viejo
  const trkDe = d => trks.find(x => x.dia === d);
  const pintarTrkHoy = () => { const t = trkDe(hoyISO()); rastro.setLatLngs(t ? t.seg.map(sg => sg.map(q => [q[0], q[1]])) : []); };
  function anotarTrk(ll, prec) {
    if (prec != null && prec > 100) return;   // posicion muy imprecisa: no se guarda
    const d = hoyISO(), ahora = Math.round(Date.now() / 1000);
    let t = trkDe(d); if (!t) { t = {dia: d, seg: []}; trks.push(t); trks.sort((a, b) => a.dia < b.dia ? -1 : 1); while (trks.length > 30) trks.shift(); }
    let sg = t.seg[t.seg.length - 1]; const u = sg && sg[sg.length - 1];
    if (!u || ahora - u[2] > 600) { sg = []; t.seg.push(sg); }   // mas de 10 min sin GPS: tramo nuevo (sin linea recta en el hueco)
    else if (distRumbo(L.latLng(u[0], u[1]), ll)[0] < 0.01 && ahora - u[2] < 60) return;   // menos de ~20 m y de 1 min: no hace falta
    sg.push([+ll.lat.toFixed(5), +ll.lng.toFixed(5), ahora]);
    const r = rastro.getLatLngs();   // linea de varios tramos: se agrega al ultimo tramo
    if (!Array.isArray(r[0]) || r.length !== t.seg.length) pintarTrkHoy(); else rastro.addLatLng(ll, r[r.length - 1]);
    if (Date.now() - trkGuardado > 15000) guardarTrks();
  }
  const trkStats = t => { let mn = 0, n = 0; t.seg.forEach(sg => { n += sg.length; for (let i = 1; i < sg.length; i++) mn += distRumbo(L.latLng(sg[i - 1][0], sg[i - 1][1]), L.latLng(sg[i][0], sg[i][1]))[0]; });
    const pts = t.seg.flat(), hh = x => { const f = new Date(x * 1000); return String(f.getHours()).padStart(2, "0") + ":" + String(f.getMinutes()).padStart(2, "0"); };
    return {mn, n, ini: pts.length ? hh(pts[0][2]) : "", fin: pts.length ? hh(pts[pts.length - 1][2]) : ""}; };
  function exportarTrk(t) {
    const iso = x => new Date(x * 1000).toISOString().replace(/\.\d{3}Z$/, "Z");
    const gpx = '<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="Pelagia" xmlns="http://www.topografix.com/GPX/1/1">\n<trk><name>Pelagia ' + t.dia + '</name>\n' +
      t.seg.filter(sg => sg.length).map(sg => '<trkseg>\n' + sg.map(q => '<trkpt lat="' + q[0] + '" lon="' + q[1] + '"><time>' + iso(q[2]) + '</time></trkpt>').join("\n") + '\n</trkseg>').join("\n") + '\n</trk>\n</gpx>\n';
    const nombre = "pelagia-track-" + t.dia + ".gpx", f = new File([gpx], nombre, {type: "application/gpx+xml"});
    const bajar = () => { const a = document.createElement("a"); a.href = URL.createObjectURL(f); a.download = nombre; document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 4000); };
    try { if (navigator.canShare && navigator.canShare({files: [f]})) { navigator.share({files: [f], title: nombre}).catch(e => { if (e && e.name !== "AbortError") bajar(); }); return; } } catch (e) {}
    bajar();
  }
  function verTrk(t) {
    if (trkVer === t.dia) { trkVer = null; trkOtro.setLatLngs([]); pintarTrks(); return; }
    trkVer = t.dia; const segs = t.seg.filter(sg => sg.length).map(sg => sg.map(q => [q[0], q[1]]));
    if (t.dia === hoyISO()) trkOtro.setLatLngs([]); else trkOtro.setLatLngs(segs);
    const b = L.latLngBounds(segs.flat()); if (b.isValid()) { cerrar(); seguir = false; mapa.fitBounds(b.pad(0.15), {maxZoom: 13}); }
    pintarTrks();
  }
  function pintarTrks() {
    const cont = $("l_trk"); if (!cont) return; cont.innerHTML = "";
    const lista = trks.filter(t => t.seg.some(sg => sg.length)).slice().reverse();
    if (!lista.length) { cont.innerHTML = '<p class="nota">Sin tracks todavía. Activa el GPS al salir y la ruta se irá guardando.</p>'; return; }
    const DS = ["dom", "lun", "mar", "mié", "jue", "vie", "sáb"];
    lista.forEach(t => { const st = trkStats(t), el = document.createElement("div"); el.className = "wp";
      el.innerHTML = '<b></b><span class="nota"></span><div class="dat"></div><div class="acc"><button class="btn"></button><button class="btn">GPX</button><button class="btn">Borrar</button></div>';
      el.querySelector("b").textContent = DS[new Date(t.dia + "T12:00:00").getDay()] + " " + fechaLarga(t.dia) + (t.dia === hoyISO() ? " · hoy" : "");
      el.querySelector(".dat").textContent = st.mn.toFixed(1) + " mn · " + st.ini + "–" + st.fin + " · " + st.n + " puntos";
      const [bV, bG, bB] = el.querySelectorAll(".acc button");
      bV.textContent = trkVer === t.dia ? "Ocultar" : "Ver"; if (trkVer !== t.dia) bV.classList.add("prim");
      bV.addEventListener("click", () => verTrk(t));
      bG.addEventListener("click", () => exportarTrk(t));
      let arm = false;
      bB.addEventListener("click", () => { if (!arm) { arm = true; bB.textContent = "¿Seguro?"; setTimeout(() => { arm = false; bB.textContent = "Borrar"; }, 4000); return; }
        trks = trks.filter(x => x !== t); if (trkVer === t.dia) { trkVer = null; trkOtro.setLatLngs([]); }
        guardarTrks(); pintarTrkHoy(); pintarTrks(); toast("Track borrado"); });
      cont.appendChild(el); });
  }
  const capaWps = L.layerGroup().addTo(mapa);
  const barcoIcono = rot => L.divIcon({className: "", iconSize: [34, 34], iconAnchor: [17, 17],
    html: '<svg viewBox="0 0 28 28" width="34" height="34" style="transform:rotate(' + (rot || 0) + 'deg)" aria-hidden="true"><path d="M14 2 L22 24 L14 19 L6 24 Z" fill="#FF2D95" stroke="#fff" stroke-width="2"/></svg>'});
  const barco = L.marker([0, 0], {icon: barcoIcono(0), interactive: false, zIndexOffset: 1000});
  const wpIcono = act => L.divIcon({className: "", iconSize: [26, 26], iconAnchor: [13, 13],
    html: '<svg viewBox="0 0 18 18" width="26" height="26" aria-hidden="true"><circle cx="9" cy="9" r="7" fill="' + (act ? "#FF2D95" : "#fff") + '" stroke="#000" stroke-width="2"/><circle cx="9" cy="9" r="2" fill="#000"/></svg>'});
  const aviso = t => { const a = $("aviso"); a.textContent = t; a.style.display = t ? "block" : "none"; };
  function guardarWps() { guardar("wps", wps); guardar("activo", activo); }
  function borrarWp(i) { wps.splice(i, 1); if (activo === i) activo = null; else if (activo > i) activo--; guardarWps(); pintarWps(); actualizar(); }
  function irA(i) { activo = i; guardarWps(); pintarWps(); actualizar(); }
  function agregarWp(ll) { wps.push({nombre: "WP " + (wps.length + 1), lat: +ll.lat.toFixed(5), lon: +ll.lng.toFixed(5)}); guardarWps(); pintarWps();
    $("msg_wp").textContent = "Waypoint guardado"; }
  const ICO = {
    nav: '<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M3 11 21 3l-8 18-2-8z" fill="currentColor"/></svg>',
    parar: '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><rect x="5" y="5" width="14" height="14" rx="2" fill="currentColor"/></svg>',
    editar: '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path d="M4 20h4L19 9l-4-4L4 16zM14 6l4 4" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/></svg>',
    borrar: '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/></svg>'};
  function menuWp(i) {
    const w = wps[i], div = document.createElement("div"); div.className = "wpm";
    div.innerHTML = '<b></b><input class="txt" type="text" maxlength="40" aria-label="Nombre del waypoint" enterkeyhint="done" hidden><div class="nota"></div>' +
      '<div class="wpb"><button class="prim"></button><button aria-label="Cambiar nombre">' + ICO.editar + '</button><button aria-label="Borrar waypoint">' + ICO.borrar + '</button></div>';
    const nom = div.querySelector("b"), inp = div.querySelector("input"); nom.textContent = w.nombre;
    const dr = pos ? distRumbo(pos, L.latLng(w.lat, w.lon)) : null;
    div.querySelector(".nota").textContent = gm(w.lat, "lat") + " " + gm(w.lon, "lon") + (dr ? " · " + dr[0].toFixed(1) + " mn · " + dr[1].toFixed(0) + "°" : "");
    const [bN, bE, bB] = div.querySelectorAll(".wpb button");
    bN.innerHTML = activo === i ? ICO.parar : ICO.nav; bN.setAttribute("aria-label", activo === i ? "Dejar de navegar" : "Navegar aquí");
    const pp = L.popup({closeButton: true, className: "wpmp"}).setLatLng([w.lat, w.lon]).setContent(div).openOn(mapa);
    let editando = false;
    const renombrar = () => { if (!editando) return; editando = false; const n = inp.value.trim();
      if (n && n !== w.nombre) { w.nombre = n; guardarWps(); pintarWps(); toast("Nombre guardado"); }
      nom.textContent = w.nombre; inp.hidden = true; nom.hidden = false; bE.classList.remove("on"); };
    bE.addEventListener("click", () => { if (editando) { renombrar(); return; }
      editando = true; inp.value = w.nombre; nom.hidden = true; inp.hidden = false; bE.classList.add("on"); inp.focus(); inp.select(); });
    inp.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); renombrar(); } });
    inp.addEventListener("blur", () => setTimeout(renombrar, 150));
    pp.on("remove", renombrar);   // si cierra el menu escribiendo, igual se guarda el nombre
    bN.addEventListener("click", () => { irA(activo === i ? null : i); mapa.closePopup(pp); });
    let arm = false;
    bB.addEventListener("click", () => { if (!arm) { arm = true; bB.classList.add("arm"); bB.setAttribute("aria-label", "Toca otra vez para borrar"); toast("Toca otra vez para borrar");
        setTimeout(() => { arm = false; bB.classList.remove("arm"); bB.setAttribute("aria-label", "Borrar waypoint"); }, 3000); return; }
      editando = false; borrarWp(i); mapa.closePopup(pp); });
  }
  function pintarWps() {
    capaWps.clearLayers();
    wps.forEach((w, i) => L.marker([w.lat, w.lon], {icon: wpIcono(activo === i)}).bindTooltip(esc(w.nombre), {permanent: true, direction: "right", offset: [10, 0], className: "wpn" + (activo === i ? " act" : "")})
      .on("click", ev => { L.DomEvent.stopPropagation(ev); menuWp(i); }).addTo(capaWps));
    const cont = $("l_wps"); cont.innerHTML = "";
    if (!wps.length) { cont.innerHTML = '<p class="nota">Sin waypoints todavía.</p>'; return; }
    wps.forEach((w, i) => {
      const el = document.createElement("div"); el.className = "wp";
      el.innerHTML = '<input type="text" aria-label="Nombre del waypoint"><span></span><div class="dat"></div><div class="acc"><button class="btn"></button><button class="btn">Borrar</button></div>';
      const inp = el.querySelector("input"); inp.value = w.nombre;
      inp.addEventListener("change", () => { w.nombre = inp.value.trim() || w.nombre; guardarWps(); pintarWps(); });
      const dr = pos ? distRumbo(pos, L.latLng(w.lat, w.lon)) : null;
      el.querySelector(".dat").textContent = gm(w.lat, "lat") + " " + gm(w.lon, "lon") + (dr ? " · " + dr[0].toFixed(1) + " mn · " + dr[1].toFixed(0) + "°" : "");
      const [bIr, bBo] = el.querySelectorAll(".acc button");
      bIr.textContent = activo === i ? "Dejar de navegar" : "Navegar"; if (activo !== i) bIr.classList.add("prim");
      bIr.addEventListener("click", () => { irA(activo === i ? null : i); if (activo === i) cerrar(); });
      bBo.addEventListener("click", () => borrarWp(i));
      cont.appendChild(el);
    });
  }
  function actualizar() {
    $("i_sogn").textContent = AJ.v === "kmh" ? "km/h" : "Nudos";
    $("i_sog").textContent = sog == null ? "--" : (AJ.v === "kmh" ? sog * 1.852 : sog).toFixed(1);
    $("i_cog").textContent = cog == null ? "--" : cog.toFixed(0) + "°";
    const w = activo != null ? wps[activo] : null;
    if (w && pos) {
      const [d, br] = distRumbo(pos, L.latLng(w.lat, w.lon)), eta = sog && sog > 0.5 ? d / sog : null;
      $("i_wpn").textContent = w.nombre;
      $("i_wp").textContent = d.toFixed(1) + " mn " + br.toFixed(0) + "°" + (eta == null ? "" : " · " + (eta >= 1 ? Math.floor(eta) + "h" : "") + Math.round((eta % 1) * 60) + "m");
      linea.setLatLngs([pos, [w.lat, w.lon]]);
    } else { $("i_wpn").textContent = w ? w.nombre : "Waypoint"; $("i_wp").textContent = w ? "sin posición" : "--"; linea.setLatLngs([]); }
    const nav = watchId != null || !!simT || activo != null, inst = $("inst");
    if (inst.hidden === nav) { inst.hidden = !nav; mapa.invalidateSize(); }
    $("b_gps").hidden = watchId == null;   // el GPS se enciende con «Mi posición»; aqui solo se apaga
    $("t_centrar").textContent = pos ? (seguir ? "Siguiendo" : "Centrar") : "Mi posición";
    $("b_centrar").classList.toggle("on", !!pos && seguir);
  }
  function nuevaPos(ll, velKn, rumboGr) {
    const ahora = Date.now();
    if (ultima && (velKn == null || rumboGr == null)) {
      const [d, br] = distRumbo(ultima.ll, ll), h = (ahora - ultima.t) / 3600000;
      if (d > 0.005 && h > 0 && d / h < 80) { if (velKn == null) velKn = d / h; if (rumboGr == null) rumboGr = br; }
    }
    pos = ll; if (velKn != null) sog = velKn; if (rumboGr != null) cog = rumboGr; ultima = {ll, t: ahora};
    if (!mapa.hasLayer(barco)) barco.addTo(mapa);
    barco.setLatLng(ll).setIcon(barcoIcono(cog || 0));
    if (simT) rastro.addLatLng(ll);   // la simulacion dibuja pero no se guarda como track
    if (seguir) mapa.panTo(ll, {animate: false});
    actualizar(); refrescarLect();
  }
  async function mantenerPantalla(on) { try { if (on && "wakeLock" in navigator) wake = await navigator.wakeLock.request("screen"); else if (!on && wake) { await wake.release(); wake = null; } } catch (e) {} }
  function gpsOn() {
    if (!("geolocation" in navigator)) { aviso("Este teléfono no da GPS a la página. Toca el mapa y usa «+ Waypoint»."); abrir("h_ruta"); return; }
    try {
      watchId = navigator.geolocation.watchPosition(p => { aviso("");
        anotarTrk(L.latLng(p.coords.latitude, p.coords.longitude), p.coords.accuracy);
        nuevaPos(L.latLng(p.coords.latitude, p.coords.longitude), p.coords.speed == null ? null : p.coords.speed * 1.94384,
          p.coords.heading == null || isNaN(p.coords.heading) ? null : p.coords.heading); },
        e => { if (e.code === 1) { aviso("GPS bloqueado aquí. Dentro de claude.ai el visor no da acceso al GPS: abre Pelagia desde su sitio propio, o usa «Simular viaje»."); gpsOff(); abrir("h_ruta"); }
               else aviso("Buscando señal GPS…"); },
        {enableHighAccuracy: true, maximumAge: 1000, timeout: 20000});
      seguir = true; mantenerPantalla(true);
    } catch (e) { aviso("GPS bloqueado en este visor. Usa «Simular viaje»."); abrir("h_ruta"); }
    actualizar();
  }
  function gpsOff() { if (watchId != null) try { navigator.geolocation.clearWatch(watchId); } catch (e) {} watchId = null; guardarTrks(); pintarTrks(); if (!AJ.wake) mantenerPantalla(false); actualizar(); }
  function simular() {
    if (simT) { clearInterval(simT); simT = null; $("b_sim").textContent = "Simular viaje"; pintarTrkHoy(); actualizar(); return; }
    if (!pos) nuevaPos(L.latLng(LIB.lat - 0.05, LIB.lon), 0, 180);
    $("b_sim").textContent = "Parar simulación"; seguir = true; cerrar(); rastro.setLatLngs([]);
    simT = setInterval(() => {
      let br = cog == null ? 180 : cog;
      if (activo != null && wps[activo]) { const [d, b] = distRumbo(pos, L.latLng(wps[activo].lat, wps[activo].lon)); br = b; if (d < 0.2) { simular(); return; } }
      ultima = null; nuevaPos(destino(pos, br, AJ.vel * 30 / 3600), AJ.vel, br);
    }, 1000);
  }
  $("b_centrar").addEventListener("click", () => {
    if (!pos) { gpsOn(); return; }
    seguir = !seguir || true; mapa.setView(pos, Math.max(mapa.getZoom(), 10)); actualizar(); });
  mapa.on("dragstart", () => { if (seguir) { seguir = false; actualizar(); } });
  $("b_wpaqui").addEventListener("click", () => { agregarWp(pos || mapa.getCenter()); });
  let borraArm = false;
  $("b_wpborra").addEventListener("click", () => { const b = $("b_wpborra");
    if (!wps.length) return;
    if (!borraArm) { borraArm = true; b.textContent = "Toca otra vez para borrar " + wps.length; setTimeout(() => { borraArm = false; b.textContent = "Borrar todos"; }, 4000); return; }
    borraArm = false; b.textContent = "Borrar todos"; wps = []; activo = null; guardarWps(); pintarWps(); actualizar(); toast("Waypoints borrados"); });
  $("b_gps").addEventListener("click", () => { watchId == null ? gpsOn() : gpsOff(); cerrar(); });
  // ----- compartir mi posicion: usa la del GPS si es reciente; si no, pide una lectura y luego comparte -----
  let posLista = null;   // lectura pedida solo para compartir: {ll, t, prec}
  const hhmm = t => { const f = new Date(t); return String(f.getHours()).padStart(2, "0") + ":" + String(f.getMinutes()).padStart(2, "0"); };
  function txMiPos(ll, t, prec) {
    const t0 = tSst(D0.sst ? Object.assign({}, D, {sst: D0.sst, sst_fino: D0.sst_fino}) : D, ll.lat, ll.lng);
    const mov = (watchId != null && sog != null && sog >= 0.5) ? "\nRumbo " + Math.round(cog || 0) + "° · " + sog.toFixed(1) + " kn" : "";
    return "Mi posición (Pelagia) " + hhmm(t) + "\n" + coordTx(ll) + (prec ? " ±" + Math.round(prec) + " m" : "") + mov +
      (t0 != null ? "\nAgua: " + fT(t0) : "") + "\n" + mapsUrl(ll);
  }
  $("b_shpos").addEventListener("click", () => { const b = $("b_shpos");
    if (simT) { toast("Estás en simulación: activa el GPS para compartir tu posición real"); return; }
    if (pos && ultima && Date.now() - ultima.t < 120000 && watchId != null) { compartirTx(txMiPos(pos, ultima.t), "Mi posición"); return; }
    if (posLista && Date.now() - posLista.t < 120000) { compartirTx(txMiPos(posLista.ll, posLista.t, posLista.prec), "Mi posición"); posLista = null; b.textContent = "Compartir mi posición"; return; }
    if (!("geolocation" in navigator)) { toast("Este teléfono no da GPS a la página"); return; }
    b.textContent = "Buscando GPS…"; b.disabled = true;
    navigator.geolocation.getCurrentPosition(p => {
      const ll = L.latLng(p.coords.latitude, p.coords.longitude); b.disabled = false;
      posLista = {ll, t: Date.now(), prec: p.coords.accuracy};
      // el telefono solo deja abrir "compartir" justo despues de un toque: se pide un segundo toque
      b.textContent = "Enviar mi posición (±" + Math.round(p.coords.accuracy) + " m)";
      toast("Posición lista: toca «Enviar mi posición»"); },
      e => { b.disabled = false; b.textContent = "Compartir mi posición";
        toast(e.code === 1 ? "GPS bloqueado: dale permiso de ubicación a Pelagia" : "No se pudo leer el GPS; intenta otra vez"); },
      {enableHighAccuracy: true, maximumAge: 30000, timeout: 20000});
  });
  $("b_sim").addEventListener("click", simular);
  $("b_parar").addEventListener("click", () => irA(null));
  { let arm = false; const b = $("b_rastro");
    b.addEventListener("click", () => { const t = trkDe(hoyISO());
      if (!t || !t.seg.some(sg => sg.length)) { rastro.setLatLngs([]); toast("No hay track de hoy"); return; }
      if (!arm) { arm = true; b.textContent = "Toca otra vez para borrar"; setTimeout(() => { arm = false; b.textContent = "Borrar track de hoy"; }, 4000); return; }
      arm = false; b.textContent = "Borrar track de hoy"; trks = trks.filter(x => x !== t); guardarTrks(); pintarTrkHoy(); pintarTrks(); toast("Track de hoy borrado"); }); }
  $("b_bita").addEventListener("click", pintarTrks);
  addEventListener("pagehide", () => { if (watchId != null) guardarTrks(); });
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden" && watchId != null) guardarTrks(); });
  pintarTrkHoy(); pintarTrks();
  mapa.on("contextmenu", e => { agregarWp(e.latlng); });
  $("f_gpx").addEventListener("change", ev => {
    const f = ev.target.files[0]; if (!f) return;
    f.text().then(txt => {
      const xml = new DOMParser().parseFromString(txt, "application/xml"); let n = 0;
      xml.querySelectorAll("wpt").forEach(w => { const la = parseFloat(w.getAttribute("lat")), lo = parseFloat(w.getAttribute("lon"));
        if (isFinite(la) && isFinite(lo)) { const nm = w.querySelector("name"); wps.push({nombre: nm ? nm.textContent.trim() : "WP " + (wps.length + 1), lat: la, lon: lo}); n++; } });
      guardarWps(); pintarWps(); $("msg_wp").textContent = n + " waypoints importados";
    }).catch(() => { $("msg_wp").textContent = "No se pudo leer el archivo"; });
  });
  $("b_copiagpx").addEventListener("click", () => {
    const x = s => String(s).replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
    const gpx = '<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="Pelagia" xmlns="http://www.topografix.com/GPX/1/1">\n' +
      wps.map(w => '  <wpt lat="' + w.lat + '" lon="' + w.lon + '"><name>' + x(w.nombre) + '</name></wpt>').join("\n") + "\n</gpx>\n";
    navigator.clipboard.writeText(gpx).then(() => { $("msg_wp").textContent = "GPX copiado"; }, () => { $("msg_wp").textContent = "No se pudo copiar"; });
  });
  // ----- reporte desde el puerto escogido (o tu posición) -----
  const clase = c => c == null ? "sin dato" : c < 0.15 ? "agua azul" : c < 0.4 ? "verde-azul" : "agua verde";
  const topTxt = s => s >= 99.5 ? "top 1%" : "top " + Math.ceil(100 - s) + "%";
  function hotspots(k, o) {
    const g = D.ia && D.ia[k]; if (!g) return [];
    const alcance = AJ.alc || 50, cand = [];
    for (let i = 1; i < g.nlat - 1; i++) for (let j = 1; j < g.nlon - 1; j++) {
      const s = g.v[i * g.nlon + j]; if (s == null || s < 90) continue;
      let max = true;
      for (let a = -1; a <= 1 && max; a++) for (let b = -1; b <= 1; b++) { const x = g.v[(i + a) * g.nlon + j + b]; if (x != null && x > s) { max = false; break; } }
      if (!max) continue;
      const ll = L.latLng(g.lat0 + i * g.dlat, g.lon0 + j * g.dlon), [d, br] = distRumbo(o, ll);
      if (d <= alcance) cand.push({ll, s, d, br});
    }
    cand.sort((a, b) => b.s - a.s || a.d - b.d);
    const out = [];
    for (const c of cand) { if (out.every(h => distRumbo(h.ll, c.ll)[0] >= 10)) out.push(c); if (out.length === 3) break; }
    out.forEach(h => { const m = [], t = tSst(D, h.ll.lat, h.ll.lng), ch = valor(D.chl, h.ll.lat, h.ll.lng);
      if (t != null) m.push(fT(t)); if (ch != null) m.push(clase(ch));
      let p = valor(D.prof_fina, h.ll.lat, h.ll.lng); if (p == null) p = valor(D.prof, h.ll.lat, h.ll.lng); if (p != null && p > 0) m.push(fP(p));
      let dc = null; (C.cortes.features || []).forEach(f => f.geometry.coordinates.forEach(([x, y]) => { const d = distRumbo(h.ll, L.latLng(y, x))[0]; if (dc == null || d < dc) dc = d; }));
      if (dc != null && dc < 8) m.push(dc < 1 ? "sobre un corte" : "corte a " + dc.toFixed(0) + " mn");
      const pz = paisEn(h.ll); if (pz) { m.push("⚠ aguas de " + pz + " (aprox.): necesitas permiso de ese país"); h.pais = pz; }
      h.motivos = m; });
    return out;
  }
  function pintaHot(o) {
    capaHot.clearLayers(); if (!espIA) return;
    hotspots(espIA, o).forEach((h, i) => {
      const mk = L.marker(h.ll, {icon: L.divIcon({className: "", iconSize: [30, 30], iconAnchor: [15, 15],
        html: '<div class="hot">' + (i + 1) + "</div>"}), zIndexOffset: 900}).addTo(capaHot);
      mk.on("click", ev => { L.DomEvent.stopPropagation(ev);
        const div = document.createElement("div");
        const wi = wps.findIndex(w => distRumbo(h.ll, L.latLng(w.lat, w.lon))[0] < 0.3);
        if (wi >= 0) { menuWp(wi); return; }
        div.innerHTML = "<b></b><div class='nota' style='margin:4px 0 8px'></div><div class='fila' style='margin:0'><button class='btn prim'>Navegar aquí</button><button class='btn'>Quitar zonas IA</button></div>";
        div.querySelector("b").textContent = ESP[espIA] + " · zona " + (i + 1) + " · " + topTxt(h.s) + " del mar";
        div.querySelector("div").textContent = gm(h.ll.lat, "lat") + " " + gm(h.ll.lng, "lon") + " · " + h.d.toFixed(1) + " mn al " + h.br.toFixed(0) + "° · " + viaje(h.d) + " · " + h.motivos.join(", ");
        const pp = L.popup().setLatLng(h.ll).setContent(div).openOn(mapa);
        div.querySelectorAll("button")[1].addEventListener("click", () => { mapa.closePopup(pp); ponerIA(""); toast("Zonas IA quitadas"); });
        div.querySelector("button").addEventListener("click", () => { agregarWp(h.ll); wps[wps.length - 1].nombre = ESP[espIA] + " " + (i + 1); irA(wps.length - 1); mapa.closePopup(pp); });
      });
    });
  }
  // ----- ¿Donde pescar hoy?: especie -> las 3 mejores zonas a tu alcance, con boton para navegar -----
  function pintaDonde(o, nombre) {
    const ch = $("donde_esp"), dv = $("donde");
    if (!ch.childElementCount) Object.keys(ESP).forEach(k => { const b = document.createElement("button"); b.dataset.k = k; b.textContent = ESP[k];
      b.addEventListener("click", () => ponerIA(espIA === k ? "" : k)); ch.appendChild(b); });
    ch.querySelectorAll("button").forEach(b => { const on = b.dataset.k === espIA; b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); });
    dv.innerHTML = "";
    if (!espIA || !D.ia || !D.ia[espIA]) { dv.hidden = false;
      dv.innerHTML = Object.keys(ESP).length ? '<div class="f">Escoge una especie y te doy las 3 mejores zonas a menos de ' + (AJ.alc || 50) + ' mn de ' + esc(nombre) + ', con distancia, tiempo y combustible.</div>' : '<div class="f">Las zonas aparecen con el próximo reporte.</div>'; return; }
    dv.hidden = false;
    const hs = hotspots(espIA, o);
    const b = document.createElement("b"); b.textContent = ESP[espIA] + " desde " + nombre + " (hasta " + (AJ.alc || 50) + " mn)"; dv.appendChild(b);
    if (!hs.length) { const d = document.createElement("div"); d.textContent = "No hay zonas fuertes a menos de " + (AJ.alc || 50) + " mn. Puedes subir la distancia en Ajustes › Mi lancha."; dv.appendChild(d); }
    hs.forEach((h, i) => { const r = document.createElement("div"); r.className = "hot-l";
      r.innerHTML = '<span class="n"></span><div></div><button class="btn prim">Ir</button>';
      r.querySelector(".n").textContent = i + 1;
      r.querySelector("div").textContent = h.d.toFixed(0) + " mn al " + h.br.toFixed(0) + "° · " + viaje(h.d) + " · " + topTxt(h.s) + " · " + h.motivos.join(", ");
      r.querySelector("button").setAttribute("aria-label", "Navegar a la zona " + (i + 1));
      r.querySelector("button").addEventListener("click", () => { agregarWp(h.ll); wps[wps.length - 1].nombre = ESP[espIA] + " " + (i + 1); irA(wps.length - 1); pintarWps(); cerrar();
        mapa.fitBounds(L.latLngBounds([o, h.ll]).pad(0.25)); toast("Navegando a " + ESP[espIA] + " " + (i + 1)); });
      dv.appendChild(r); });
    const f = document.createElement("div"); f.className = "f"; f.textContent = "Las zonas son estimaciones del modelo, no garantía. Revisa que no caigan en aguas de otro país."; dv.appendChild(f);
  }
  function reporteDesde() {
    const o = pos || L.latLng(LIB.lat, LIB.lon), nombre = pos ? "tu posición" : LIB.nombre;
    let mejor = null;
    (C.cortes.features || []).forEach(f => f.geometry.coordinates.forEach(([x, y]) => {
      const [d, br] = distRumbo(o, L.latLng(y, x)); if (!mejor || d < mejor.d) mejor = {d, br, lat: y, lon: x}; }));
    let azul = null; const g = D.chl || {nlat: 0, nlon: 0};
    for (let i = 0; i < g.nlat; i++) for (let j = 0; j < g.nlon; j++) { const v = g.v[i * g.nlon + j]; if (v == null || v >= 0.15) continue;
      const ll = L.latLng(g.lat0 + i * g.dlat, g.lon0 + j * g.dlon), [d, br] = distRumbo(o, ll); if (!azul || d < azul.d) azul = {d, br}; }
    const tAqui = tSst(D, o.lat, o.lng);
    const el = $("desde"); el.innerHTML = "";
    const add = (h, t) => { const e = document.createElement(h); e.textContent = t; el.appendChild(e); return e; };
    add("b", "Desde " + nombre);
    if (mejor && mejor.d <= 120) {
      const t = tSst(D, mejor.lat, mejor.lon), c = valor(D.chl, mejor.lat, mejor.lon);
      add("div", "Corte más cercano: " + mejor.d.toFixed(0) + " mn al " + mejor.br.toFixed(0) + "°" + (t == null ? "" : ", " + fT(t)) + ", " + clase(c) + ". " + viaje(mejor.d) + ".");
    } else add("div", "No hay cortes marcados a menos de 120 mn.");
    if (D.chl) add("div", azul ? "Agua azul más cercana: " + azul.d.toFixed(0) + " mn al " + azul.br.toFixed(0) + "°. " + viaje(azul.d) + "." : "No se ve agua azul en el área (puede haber nubes).");
    if (tAqui != null) add("div", "Temperatura frente a " + (pos ? "ti" : nombre) + ": " + fT(tAqui) + ".");
    const off = L.latLng(o.lat - 0.15, o.lng);   // un poco mar adentro
    const w = vec(D.viento, off.lat, off.lng), ol = valor(D.olas, off.lat, off.lng), per = valor(D.olas_per, off.lat, off.lng);
    if (w || ol != null) add("div", "Mediodía: " + (w ? "viento " + fV(w.vel) + " del " + rumboTxt(w.hacia + 180) : "") +
      (w && ol != null ? " · " : "") + (ol != null ? "olas " + fOla(ol) + (per != null ? " cada " + per.toFixed(0) + " s" : "") : "") + ".");
    const rems = (C.remolinosAct || C.remolinos || []).map(r => ({r, dr: distRumbo(o, L.latLng(r.lat, r.lon))})).filter(x => x.dr[0] <= 200).sort((a, b) => a.dr[0] - b.dr[0]);
    if (rems.length) add("div", "Remolinos: " + rems.slice(0, 2).map(x => (x.r.cm > 0 ? "caliente" : "frío") + " a " + x.dr[0].toFixed(0) + " mn al " + x.dr[1].toFixed(0) + "° (" + (x.r.cm > 0 ? "+" : "−") + Math.abs(x.r.cm).toFixed(0) + " cm)").join(" · ") + ". Las orillas son lo bueno.");
    pintaDonde(o, nombre);
    pintaHot(o);
    if (C.marcoTxt) add("div", "Viendo el día " + C.marcoTxt + ".").className = "f"; else add("div", "Temperatura del " + fechaCorta(C.fechas && C.fechas.sst) + " · clorofila del " + fechaCorta(C.fechas && C.fechas.chl) + " (NOAA publica con 1 a 3 días de atraso)" + (C.fechas && C.fechas.goes ? " · «Hoy (GOES)»: temperatura de hoy hasta las " + horaGoes() : "") + (C.fechas && C.fechas.viento ? " · viento y olas: pronóstico para hoy" : "") + ".").className = "f";
  }
  reporteDesde();
  $("b_mas").addEventListener("click", reporteDesde); $("b_chip").addEventListener("click", reporteDesde);
  pintarWps(); actualizar(); pintaPiques();
  // boton "¿Dónde pescar?" sobre el mapa

  // ----- zonas probables (IA) -----
  mapa.createPane("ia").style.zIndex = 370;
  const IAO = {}, IAORIG = {};
  Object.keys(ESP).forEach(k => { const im = C.imagenes["ia_" + k]; if (!im) return;
    IAORIG[k] = {url: im.archivo + "?v=" + VER, lim: im.limites};
    IAO[k] = L.imageOverlay(IAORIG[k].url, im.limites, {pane: "ia", opacity: 1, interactive: false}); });
  capaHot.addTo(mapa);
  const segIA = $("seg_ia");
  function ponerIA(k) { Object.values(IAO).forEach(o => mapa.removeLayer(o)); espIA = k && IAO[k] ? k : null; guardar("ia", espIA || "");
    if (espIA) IAO[espIA].addTo(mapa);
    segIA.querySelectorAll("button").forEach(b => { const on = (b.dataset.k || null) === espIA; b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); });
    refrescarLect(); reporteDesde(); }
  if (Object.keys(IAO).length) {
    [["", "Nada"], ...Object.keys(IAO).map(k => [k, ESP[k]])].forEach(([k, n]) => { const b = document.createElement("button"); b.dataset.k = k; b.textContent = n; b.style.minHeight = "48px";
      b.addEventListener("click", () => { ponerIA(k); if (k) cerrar(); }); segIA.appendChild(b); });
    ponerIA(espIA);
  } else segIA.outerHTML = '<p class="nota">Las zonas aparecen con el próximo reporte.</p>';

  // ----- linea de tiempo: dias atras, hoy y pronostico -----
  const MARCOS = (C.marcos || []).slice();
  const VACIO = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
  const CLAVES = ["sst", "sst_fino", "goes", "chl", "olas", "olas_dir", "olas_per", "viento", "corr", "ia", "alt"];
  const D0 = {}; CLAVES.forEach(k => D0[k] = D[k]); const CORTES0 = C.cortes, CCOLOR0 = C.cortes_color;
  const ORIG = {}; ["sst", "goes", "chl", "olas", "alt"].forEach(k => { const im = C.imagenes[k]; if (im) ORIG[k] = [{url: im.archivo + "?v=" + VER, lim: im.limites},
    im.archivo2 ? {url: im.archivo2 + "?v=" + VER, lim: im.limites2} : null]; });
  // pares [capa gruesa, capa fina] del fondo y de la capa de encima
  const paresDe = k => { const out = [], b = base[k], e = encima[k] || [];
    if (b) out.push(b.getLayers ? b.getLayers() : [b]); if (e.length) out.push(e); return out; };
  const cacheM = {};
  const cargaM = m => cacheM[m.datos] || (cacheM[m.datos] = fetch(m.datos + "?v=" + VER).then(r => r.json()).catch(() => ({})));
  let marcoAct = null, playT = null;
  const diaSem = f => ["dom", "lun", "mar", "mié", "jue", "vie", "sáb"][new Date(f + "T12:00:00").getDay()];
  const NOMB = {sst: "temperatura", chl: "clorofila", olas: "olas", nubes: "sin nubes", goes: "GOES (solo el día de hoy)", fondo: "fondo", alt: "altimetría", real: "foto (no hay en pronóstico)"};
  // dia (hora local) de la ultima imagen GOES: en ese dia de la linea de tiempo tambien se muestra la temperatura de hoy
  const diaGoes = (() => { const g = C.fechas && C.fechas.goes; if (!g) return null; const d = new Date(g);
    return isNaN(d) ? null : d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0"); })();
  async function ponerMarco(i) {
    marcoAct = i; const m = i == null ? null : TL[i];
    const lbl = $("marco_lbl");
    if (!m || m.hoy) {
      ["sst", "goes", "chl", "olas", "alt"].forEach(k => { if (ORIG[k]) paresDe(k).forEach(par => par.forEach((c, j) => { const o = ORIG[k][j]; if (o) { c.setUrl(o.url); c.setBounds(L.latLngBounds(o.lim)); } })); });
      if (base.real) base.real.setUrl(gibsUrl(diaReal));
      Object.entries(IAO).forEach(([k, o]) => { o.setUrl(IAORIG[k].url); o.setBounds(L.latLngBounds(IAORIG[k].lim)); });
      CLAVES.forEach(k => D[k] = D0[k]); capaCortes.clearLayers().addData(CORTES0); C.cortes = CORTES0; C.marcoTxt = null;
      armarRem(C.alt_lineas, C.remolinos); C.remolinosAct = null; capaCortesColor.clearLayers(); if (CCOLOR0) capaCortesColor.addData(CCOLOR0);
      lbl.hidden = true;
    } else {
      const X = await cargaM(m); if (marcoAct !== i) return;
      const goesHoy = !m.img.goes && !!ORIG.goes && m.fecha === diaGoes;
      // GOES solo existe para el dia de hoy: los otros dias la capa GOES muestra la temperatura de ese dia (satelite o pronostico)
      const goesSst = !m.img.goes && !goesHoy && !!m.img.sst;
      ["sst", "goes", "chl", "olas", "alt"].forEach(k => { const im = m.img[k] || (k === "goes" && goesSst ? m.img.sst : null); paresDe(k).forEach(par => par.forEach((c, j) => {
        if (k === "goes" && goesHoy) { const o = ORIG.goes[j]; if (o) { c.setUrl(o.url); c.setBounds(L.latLngBounds(o.lim)); } else c.setUrl(VACIO); }
        else if (im && j === 0) { c.setUrl(im.archivo + "?v=" + VER); c.setBounds(L.latLngBounds(im.limites)); } else c.setUrl(VACIO); })); });
      if (base.real) base.real.setUrl(m.tipo === "pronostico" ? VACIO : gibsUrl(m.fecha));
      CLAVES.forEach(k => D[k] = X[k] || null); if (goesHoy) D.goes = D0.goes; else if (goesSst && !D.goes) D.goes = X.sst || null;
      Object.entries(IAO).forEach(([k, o]) => { const im = m.img["ia_" + k]; if (im) { o.setUrl(im.archivo + "?v=" + VER); o.setBounds(L.latLngBounds(im.limites)); } else o.setUrl(VACIO); });
      capaCortes.clearLayers(); if (X.cortes) capaCortes.addData(X.cortes); C.cortes = X.cortes || {type: "FeatureCollection", features: []};
      C.marcoTxt = diaSem(m.fecha) + " " + fechaCorta(m.fecha) + (m.tipo === "pronostico" ? " (pronóstico: temperatura del modelo ajustada al satélite, viento, olas y corrientes)" : " (satélite)");
      capaCortesColor.clearLayers(); if (X.cortes_color) capaCortesColor.addData(X.cortes_color);
      armarRem(X.alt_lineas, X.remolinos); C.remolinosAct = X.remolinos || [];
      const falta = (["sst", "goes", "chl", "olas", "alt"].includes(actual) && !m.img[actual] && !(actual === "goes" && (goesHoy || goesSst))) || (actual === "real" && m.tipo === "pronostico");
      lbl.textContent = diaSem(m.fecha) + " " + fechaCorta(m.fecha) + " · " + (m.tipo === "pronostico" ? "pronóstico (modelo)" : "satélite") + (falta ? " · sin " + NOMB[actual] : "");
      lbl.classList.toggle("pron", m.tipo === "pronostico"); lbl.hidden = false;
    }
    pintaFlechas(D); refrescarLect(); reporteDesde(); pintaPill();
    $("t_dias").querySelectorAll("button").forEach((b, j) => { const on = j === (i == null ? iHoy : i); b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); });
  }
  function pintaPill() { const pl = $("t_pill"); if (!pl) return; const m = marcoAct == null ? null : TL[marcoAct];
    const ult = TL[iHoy], dia = !m || m.hoy ? (ult && ult.fecha && ult.fecha !== hoyLocal ? "Último · " + diaSem(ult.fecha) + " " + (+ult.fecha.slice(8)) : "Hoy") : diaSem(m.fecha) + " " + fechaCorta(m.fecha) + (m.tipo === "pronostico" ? " (pronóst.)" : "");
    pl.textContent = AJ.dias ? "Ocultar días ▾" : "📅 " + dia + " · días ▴"; pl.classList.toggle("otro", !!m && !m.hoy);
    pl.setAttribute("aria-expanded", !!AJ.dias); }
  function abreDias(on, ini) { AJ.dias = !!on; if (!ini) guardaAJ(); $("tiempo").hidden = !AJ.dias; mapa.invalidateSize(); pintaPill(); if ($("aj_tiempo")) $("aj_tiempo").checked = AJ.dias; }
  const hoyLocal = (() => { const d = new Date(); return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0"); })();
  const TL = MARCOS.filter(m => m.k < 0).concat([{hoy: true, fecha: C.fechas && C.fechas.sst}], MARCOS.filter(m => m.k > 0));
  const iHoy = TL.findIndex(m => m.hoy);
  if (MARCOS.length) {
    TL.forEach((m, i) => { const b = document.createElement("button");
      // el boton del ultimo dato de satelite dice "Hoy" solo si es de hoy; si no, su fecha y "último"
      const esHoyReal = m.fecha === hoyLocal;
      b.innerHTML = "<span></span><small></small>"; b.firstChild.textContent = m.hoy && esHoyReal ? "Hoy" : (m.fecha ? +m.fecha.slice(8) : "Hoy");
      b.lastChild.textContent = m.hoy ? (esHoyReal ? diaSem(m.fecha) : "último") : (esHoyReal ? "hoy" : diaSem(m.fecha));
      if (esHoyReal && !m.hoy) b.classList.add("hoyreal");
      if (m.tipo === "pronostico") b.classList.add("pron"); if (m.hoy) b.classList.add("hoy");
      b.setAttribute("aria-label", m.hoy ? "Último dato de satélite" + (m.fecha ? ", " + diaSem(m.fecha) + " " + fechaCorta(m.fecha) : "") : diaSem(m.fecha) + " " + fechaCorta(m.fecha) + (m.tipo === "pronostico" ? ", pronóstico" : ", satélite"));
      b.addEventListener("click", () => { pararPlay(); ponerMarco(m.hoy ? null : i); }); $("t_dias").appendChild(b); });
    const pararPlay = () => { if (playT) { clearInterval(playT); playT = null; $("t_play").textContent = "▶"; $("t_play").setAttribute("aria-label", "Correr los días"); } };
    window.__pararPlay = pararPlay;
    $("t_play").addEventListener("click", () => {
      if (playT) { pararPlay(); return; }
      MARCOS.forEach(m => { cargaM(m); Object.values(m.img).forEach(im => { const x = new Image(); x.src = im.archivo + "?v=" + VER; }); });
      $("t_play").textContent = "❚❚"; $("t_play").setAttribute("aria-label", "Parar");
      let i = marcoAct == null ? iHoy : marcoAct;
      const paso = () => { i = (i + 1) % TL.length; ponerMarco(TL[i].hoy ? null : i); };
      paso(); playT = setInterval(paso, 1400); });
    // boton "Días" sobre el mapa: abre o cierra la fila de dias (asi el mapa queda mas grande)
    const pill = document.createElement("button"); pill.id = "t_pill"; pill.type = "button"; $("mapa").appendChild(pill);
    L.DomEvent.disableClickPropagation(pill);
    pill.addEventListener("click", () => abreDias(!AJ.dias));
    window.__abreDias = abreDias;
    abreDias(AJ.dias, true);
    ponerMarco(null);
  }
  window.__trasBase = () => { if (marcoAct != null) ponerMarco(marcoAct); };

  // ----- combinaciones rapidas -----
  let misCombos = leer("combos", []), comboAct = leer("combo", null);
  const aplicar = cb => { ponerBase(cb.base); encK = cb.enc; opac = cb.op; $("r_op").value = opac; guardar("encima", encK); guardar("opac", opac);
    if (encK === "fondo") cargarProf(); ponerEnc();
    for (const [k, on] of Object.entries(cb.sobre || {})) if (TG[k]) TG[k](on);
    for (const [k, on] of Object.entries(cb.fl || {})) if (TF[k]) TF[k](on);
    if ("ia" in cb) ponerIA(cb.ia);
    comboAct = cb.n; guardar("combo", comboAct); pintaCombos(); };
  function pintaCombos() { const s = $("seg_combo"); s.innerHTML = "";
    misCombos.forEach(cb => { const b = document.createElement("button");
      b.innerHTML = "<span></span><small></small>"; b.firstChild.textContent = cb.n; b.lastChild.textContent = resumen(cb);
      b.classList.toggle("on", comboAct === cb.n); b.setAttribute("aria-pressed", comboAct === cb.n);
      b.addEventListener("click", () => { aplicar(cb); cerrar(); }); s.appendChild(b); });
    s.hidden = !misCombos.length; $("combo_vacio").hidden = !!misCombos.length;
    const act = misCombos.some(c => c.n === comboAct); $("combo_acc").hidden = !act;
    if (act) { $("b_combo_a").textContent = "Actualizar «" + comboAct + "»"; $("b_combo_b").textContent = "Borrar"; } }
  const resumen = cb => { const n = k => (NOMBRES[k] || [k])[0].toLowerCase(), fl = Object.entries(cb.fl || {}).filter(([, on]) => on).map(([k]) => k === "corr" ? "corrientes" : "viento");
    return [n(cb.base), cb.enc ? "+ " + n(cb.enc) : "", fl.length ? "+ " + fl.join(", ") : "", cb.ia && ESP[cb.ia] ? "+ IA " + ESP[cb.ia].toLowerCase() : ""].filter(Boolean).join(" "); };
  const foto = n => { const cb = {n, base: actual, enc: encK && encK !== actual ? encK : null, op: opac, sobre: {}, fl: {}, ia: espIA};
    for (const k of Object.keys(TG)) cb.sobre[k] = estado[k] == null ? !!sobre[k][2] : !!estado[k];
    for (const k of Object.keys(TF)) cb.fl[k] = !!estF[k];
    return cb; };
  $("b_combo_g").addEventListener("click", () => {
    const n = $("combo_nom").value.trim() || "Combinación " + (misCombos.length + 1);
    const cb = foto(n);
    misCombos = misCombos.filter(c => c.n !== n).concat(cb); guardar("combos", misCombos); comboAct = n; guardar("combo", n); $("combo_nom").value = ""; pintaCombos(); });
  $("b_combo_a").addEventListener("click", () => { misCombos = misCombos.map(c => c.n === comboAct ? foto(c.n) : c); guardar("combos", misCombos); pintaCombos();
    $("b_combo_a").textContent = "Actualizada ✓"; });
  $("b_combo_b").addEventListener("click", () => { misCombos = misCombos.filter(c => c.n !== comboAct); comboAct = null; guardar("combos", misCombos); guardar("combo", null); pintaCombos(); });
  // si el usuario cambia algo a mano, ya no es la combinacion
  pintaCombos();

  // ----- ajustes -----
  const segU = (id, clave, ops) => { const s = $(id); s.innerHTML = "";
    ops.forEach(([v, n]) => { const b = document.createElement("button"); b.textContent = n; b.classList.toggle("on", AJ[clave] === v); b.setAttribute("aria-pressed", AJ[clave] === v);
      b.addEventListener("click", () => { AJ[clave] = v; guardaAJ(); pintaAjustes(); refrescarUnidades(); }); s.appendChild(b); }); };
  const velMostrar = () => AJ.v === "kmh" ? Math.round(AJ.vel * 1.852) : Math.round(AJ.vel);
  function pintaAjustes() {
    segU("u_t", "t", [["F", "°F"], ["C", "°C"]]);
    segU("u_p", "p", [["ft", "Pies"], ["bz", "Brazas"], ["m", "Metros"]]);
    segU("u_v", "v", [["kn", "Nudos"], ["kmh", "km/h"]]);
    $("aj_vel").value = velMostrar(); $("aj_velu").textContent = AJ.v === "kmh" ? "km/h" : "nudos";
    $("aj_gph").value = AJ.gph || "";
    const al = $("aj_alc"); al.innerHTML = "";
    [20, 30, 40, 50, 60, 80, 100].forEach(n => { const b = document.createElement("button"), on = (AJ.alc || 50) === n; b.textContent = n + " mn";
      b.classList.toggle("on", on); b.setAttribute("aria-pressed", on);
      b.addEventListener("click", () => { AJ.alc = n; guardaAJ(); pintaAjustes(); reporteDesde(); }); al.appendChild(b); });
    const ew = $("aj_etqwp"); ew.innerHTML = "";
    [["zoom", "Al acercar"], ["siempre", "Siempre"], ["nunca", "Nunca"]].forEach(([k, t]) => { const b = document.createElement("button"), on = (AJ.etqWp || "zoom") === k; b.textContent = t;
      b.classList.toggle("on", on); b.setAttribute("aria-pressed", on);
      b.addEventListener("click", () => { AJ.etqWp = k; guardaAJ(); pintaAjustes(); etiquetas(); }); ew.appendChild(b); });
    const nv = $("aj_niv"); nv.innerHTML = "";
    NIVELES.forEach(ft => { const b = document.createElement("button"), on = AJ.niv.includes(ft); b.textContent = fPc(ft * 0.3048); b.classList.toggle("on", on); b.setAttribute("aria-pressed", on);
      b.addEventListener("click", () => { AJ.niv = on ? AJ.niv.filter(x => x !== ft) : AJ.niv.concat(ft); guardaAJ(); pintaAjustes(); if (FCPROF) armarProf(FCPROF); else cargarProf(); }); nv.appendChild(b); });
    $("aj_tiempo").checked = !!AJ.dias; $("aj_etqp").checked = AJ.etqProf; $("aj_etqpto").checked = AJ.etqPto; $("aj_wake").checked = AJ.wake;
  }
  function refrescarUnidades() { pintaLey(); if (FCPROF) armarProf(FCPROF); refrescarLect(); reporteDesde(); actualizar(); }
  $("aj_vel").addEventListener("change", e => { let v = parseFloat(e.target.value); if (!(v > 0)) v = 22; AJ.vel = AJ.v === "kmh" ? v / 1.852 : v; guardaAJ(); refrescarLect(); reporteDesde(); });
  $("aj_gph").addEventListener("change", e => { const v = parseFloat(e.target.value); AJ.gph = v > 0 ? v : 0; guardaAJ(); refrescarLect(); reporteDesde(); });
  $("aj_etqp").addEventListener("change", e => { AJ.etqProf = e.target.checked; guardaAJ(); etiquetas(); });
  $("aj_etqpto").addEventListener("change", e => { AJ.etqPto = e.target.checked; guardaAJ(); etiquetas(); });
  $("aj_tiempo").addEventListener("change", e => { if (window.__abreDias) window.__abreDias(e.target.checked); });
  $("aj_wake").addEventListener("change", e => { AJ.wake = e.target.checked; guardaAJ(); mantenerPantalla(AJ.wake || watchId != null); });
  if (AJ.wake) mantenerPantalla(true);
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && (AJ.wake || watchId != null)) mantenerPantalla(true); });
  let armado = false;
  $("b_reset").addEventListener("click", () => {
    if (!armado) { armado = true; $("b_reset").textContent = "Toca otra vez para confirmar"; setTimeout(() => { armado = false; $("b_reset").textContent = "Restablecer ajustes"; }, 4000); return; }
    ["ajustes", "base", "encima", "opac", "sobre", "flechas", "puerto", "sol", "modo", "combos", "combo", "vista"].forEach(k => { try { localStorage.removeItem("pelagia_" + k); } catch (e) {} });
    location.reload(); });
  // estado sin senal
  async function estadoOff() {
    const el = $("aj_off"), f = C.fechas || {}; el.innerHTML = "";
    const add = (tag, tx) => { const e = document.createElement(tag); e.textContent = tx; el.appendChild(e); return e; };
    add("b", "Reporte con temperatura del " + fechaCorta(f.sst) + " y clorofila del " + fechaCorta(f.chl));
    let tx = "";
    if (/claude\.ai|claudeusercontent/.test(location.hostname)) tx = "Este link no se guarda en el teléfono. Para usar Pelagia sin señal, ábrela desde fjsaca-droid.github.io/pelagia y agrégala a la pantalla de inicio.";
    else if (!("caches" in window)) tx = "Este navegador no permite guardar el reporte.";
    else { let ok = false; try { for (const k of await caches.keys()) { if (await (await caches.open(k)).match(new URL("datos.json", location.href).href, {ignoreSearch: true})) ok = true; } } catch (e) {}
      tx = ok ? "✓ Guardado en el teléfono: funciona sin señal en el mar." : "Todavía no está guardado. Ábrela una vez con señal y espera a que cargue el mapa."; }
    add("div", tx);
    add("div", navigator.onLine ? "Conexión: con señal." : "Conexión: sin señal (usando lo guardado).").className = "f";
  }
  $("b_actualizar").addEventListener("click", () => { const m = $("msg_act"); m.textContent = "Bajando…";
    Promise.all(["capas.json", "datos.json", "index.html"].map(u => fetch(u + "?r=" + Date.now(), {cache: "no-store"}).then(r => { if (!r.ok) throw 0; })))
      .then(() => { m.textContent = "Listo"; location.reload(); }).catch(() => { m.textContent = "Sin señal: se queda el reporte guardado."; }); });
  window.addEventListener("online", estadoOff); window.addEventListener("offline", estadoOff);
  const abreAj = () => { pintaAjustes(); estadoOff(); };
  document.querySelector(".ajbtn").addEventListener("click", abreAj);
  pintaP(); pintaAjustes(); estadoOff(); actualizar();
  $("b_tour").addEventListener("click", () => { cerrar(); setTimeout(() => window.__tour(), 250); });
  // aviso "listo sin señal": una vez por reporte, cuando el telefono ya guardo los datos
  const enClaude = /claude\.ai|claudeusercontent/.test(location.hostname);
  const revisaOff = async () => {
    if (!navigator.onLine) { toast("Sin señal · usando el reporte guardado", 4000); return true; }
    if (enClaude || !("caches" in window) || leer("offok", "") === VER) return true;
    try { let ok = 0; for (const k of await caches.keys()) { const c = await caches.open(k);
        for (const u of ["datos.json", "capas.json", "capa_sst.png"]) if (await c.match(new URL(u, location.href).href, {ignoreSearch: true})) ok++; }
      if (ok >= 3) { guardar("offok", VER); toast("✓ Listo para usar sin señal", 4000); return true; } } catch (e) {}
    return false; };
  setTimeout(async () => { if (!(await revisaOff())) setTimeout(revisaOff, 20000); }, 7000);
  window.addEventListener("offline", () => toast("Sin señal · usando el reporte guardado", 4000));
}).catch(err => { $("mapa").textContent = "No se pudo cargar el mapa: " + err; });

// --- instalar como app y uso sin señal (solo en el sitio propio; claude.ai no lo permite) ---
try { if ("serviceWorker" in navigator && !/claude\.ai|claudeusercontent/.test(location.hostname)) navigator.serviceWorker.register("sw.js").catch(() => {}); } catch (e) {}
}
</script>
<style>
.leaflet-container{font:13px/1.4 system-ui,sans-serif;background:#14261F}
.leaflet-top.leaflet-right{top:calc(86px + var(--st))}
.leaflet-control-zoom{border:1px solid var(--line)!important;border-radius:12px!important;overflow:hidden;box-shadow:none!important;margin-right:10px!important}
.leaflet-control-zoom a{display:flex!important;align-items:center;justify-content:center;width:44px!important;height:44px!important;line-height:1!important;font-size:24px!important;
  background:rgba(7,19,31,.88)!important;color:#E6F1F5!important;border:0!important;border-radius:0!important}
.leaflet-control-zoom a+a{border-top:1px solid var(--line)!important}
body.sol .leaflet-control-zoom a{background:#fff!important;color:#000!important}
.leaflet-popup-content-wrapper,.leaflet-popup-tip{background:var(--panel);color:var(--ink)}
.leaflet-popup-content{margin:12px 14px;font-size:15px}
.leaflet-tooltip{background:rgba(7,19,31,.85);color:#E6F1F5;border:0;box-shadow:none;font-size:13px}
.leaflet-tooltip.zona,.leaflet-tooltip.punto,body.sol .leaflet-tooltip.zona,body.sol .leaflet-tooltip.punto{background:transparent;border:0;box-shadow:none;padding:0;font-size:12px;line-height:1.2;white-space:nowrap;text-align:center}
.leaflet-tooltip.zona::before,.leaflet-tooltip.punto::before{display:none}
.leaflet-tooltip.zona,.leaflet-tooltip.punto,body.sol .leaflet-tooltip.zona,body.sol .leaflet-tooltip.punto{color:#000;font-weight:700;text-shadow:none}
body.sol .leaflet-tooltip{background:#fff;color:#000;border:1px solid #000;font-size:15px}
.leaflet-tooltip.wpn{background:transparent;border:0;box-shadow:none;padding:0 2px;color:#fff;font-size:13px;font-weight:600;text-shadow:0 0 3px #000,0 0 3px #000,0 0 2px #000}
.leaflet-tooltip.wpn::before{display:none}
.wpm b{display:block;font-size:16px;margin-right:18px;word-break:break-word}
.wpm input{width:100%;min-height:40px;font-weight:700;margin-right:18px}
.wpm .nota{margin:4px 0 8px;font-variant-numeric:tabular-nums}
.wpb{display:flex;gap:8px}
.wpb button{width:44px;height:44px;border-radius:12px;border:1px solid var(--line);background:var(--panel2);color:var(--ink);display:grid;place-items:center;cursor:pointer;padding:0}
.wpb button.prim{background:var(--acc);color:#07131F;border:0}
.wpb button.on{border-color:var(--acc);color:var(--acc)}
.wpb button.arm{background:#C0392B;border-color:#C0392B;color:#fff}
body.sol .wpb button.prim{color:#fff}
.leaflet-tooltip.wpn.act{color:#FF7AC0;font-weight:800}
body.sol .leaflet-tooltip.wpn{background:transparent;border:0;color:#000;font-size:14px;text-shadow:0 0 3px #fff,0 0 3px #fff,0 0 2px #fff}
body.sol .leaflet-tooltip.wpn.act{color:#C2006B}
.wpn_off .leaflet-tooltip.wpn:not(.act){display:none}
.creditos-ctl{position:absolute;z-index:800;left:50%;bottom:62px;transform:translateX(-50%);white-space:nowrap;background:rgba(7,19,31,.88);color:#C9D7DF;font-size:11px;line-height:1.3;padding:5px 10px;border-radius:10px;transition:opacity .6s}
.creditos-ctl a{color:#3DD6D0}.creditos-ctl.fuera{opacity:0;pointer-events:none}
body.sol .creditos-ctl{background:#fff;color:#000}
.infobtn{width:44px;height:44px;margin:0 0 6px 10px!important;border-radius:50%;border:1px solid var(--line);background:rgba(7,19,31,.88);color:var(--ink);display:flex;align-items:center;justify-content:center;padding:0;cursor:pointer}.infobtn svg{width:22px;height:22px}
body.sol .infobtn{background:#fff;color:#000;border-color:#000}
.escala-mn{text-align:center;border:2px solid #000;border-top:0;background:rgba(255,255,255,.85);color:#000;font-size:12px;font-weight:600;padding:0 4px;height:18px;line-height:16px;margin:0 0 6px 10px!important;box-sizing:border-box;white-space:nowrap}
.prof{color:#0b1b14;font-size:11px;font-weight:700;white-space:nowrap;text-shadow:0 0 2px #fff,0 0 2px #fff;transform:translate(-50%,-50%)}
.pto{color:#fff;font-size:12px;font-weight:600;white-space:nowrap;text-shadow:0 0 3px #000,0 0 3px #000;transform:translate(8px,-50%)}
body.sol .pto{color:#000;text-shadow:0 0 3px #fff,0 0 3px #fff;font-size:14px}
.diamante{width:16px;height:16px;background:#FFE600;border:2px solid #000;transform:rotate(45deg)}
.rem{font:700 12px/1 system-ui,sans-serif;white-space:nowrap;padding:3px 6px;border-radius:8px;transform:translate(-50%,-50%);color:#fff}
.rem.cal{background:rgba(200,40,30,.85)}.rem.fri{background:rgba(30,100,200,.85)}
.reglabtn.on{background:#FFE600!important;color:#000!important;border-color:#000!important}
.pinr{width:30px;height:30px;border-radius:50%;background:#FFE600;color:#000;border:2px solid #000;font:800 15px/26px system-ui,sans-serif;text-align:center;box-shadow:0 1px 4px rgba(0,0,0,.6)}
.etqr{transform:translate(-50%,-140%);white-space:nowrap;background:rgba(7,19,31,.92);color:#fff;border:1px solid #FFE600;border-radius:10px;padding:5px 9px;font:700 14px/1.25 system-ui,sans-serif;text-align:center;pointer-events:none}
.etqr small{display:block;font-weight:500;font-size:12px;color:#C9D7DF}
body.sol .etqr{background:#fff;color:#000;border-color:#000}body.sol .etqr small{color:#333}
.hot{width:26px;height:26px;border-radius:50%;background:#E0006B;color:#fff;border:2px solid #fff;font:700 14px/22px system-ui,sans-serif;text-align:center;box-shadow:0 0 0 2px rgba(0,0,0,.5)}
</style>
</body></html>
"""


def salida_previa_chl():
    """(lats, lons, chl, fecha) del datos.json/capas.json que ya esta en la carpeta de salida, o None."""
    import json
    try:
        carpeta = sys.argv[sys.argv.index("--salida") + 1]
        g = json.load(open(os.path.join(carpeta, "datos.json"), encoding="utf-8"))["chl"]
        fecha = json.load(open(os.path.join(carpeta, "capas.json"), encoding="utf-8"))["fechas"]["chl"]
        la = g["lat0"] + g["dlat"] * np.arange(g["nlat"]); lo = g["lon0"] + g["dlon"] * np.arange(g["nlon"])
        v = np.array([np.nan if x is None else x for x in g["v"]], float).reshape(g["nlat"], g["nlon"])
        return la, lo, v, fecha
    except Exception:
        return None


def main():
    es_demo = "--demo" in sys.argv
    print("Pelagia -", "DEMO (datos simulados)" if es_demo else "NOAA en vivo")
    sst_nubes = None
    NUBES[0] = None
    sst_atras = None
    if es_demo:
        (la, lo, sst, f_sst), (la2, lo2, chl, f_chl) = demo()
        bati = None
        fuente_sst = "simulado"
    else:
        try:
            la, lo, sst, f_sst = bajar(SST); sst_atras = 0
            fuente_sst = "pase de la tarde (NOAA ACSPO)"
        except Exception as e:
            try:   # a veces el pase mas reciente aun no tiene datos: probar el del dia anterior
                print("  aviso: sin el pase de la tarde mas reciente, pruebo el anterior:", e)
                la, lo, sst, f_sst = bajar(dict(SST, atras=1)); sst_atras = 1
                fuente_sst = "pase de la tarde (NOAA ACSPO)"
            except Exception as e2:
                print("  aviso: servidor principal de NOAA sin respuesta, uso el respaldo (MUR):", e2)
                try:
                    la, lo, sst, f_sst = bajar(SST_RESPALDO)
                    fuente_sst = "promedio sin nubes (MUR, respaldo)"
                except Exception as e3:
                    print("  aviso: MUR sin respuesta, uso el analisis Blended de NOAA:", e3)
                    la, lo, sst, f_sst = bajar(SST_RESPALDO_BLEND)
                    fuente_sst = "analisis sin nubes (NOAA Blended, respaldo)"
        try:
            sst_nubes = bajar(SST_SIN_NUBES)
        except Exception as e:
            print("  aviso: no se pudo bajar MUR:", e)
            try:
                sst_nubes = bajar(SST_RESPALDO_BLEND)
            except Exception as e4:
                print("  aviso: tampoco el Blended de NOAA:", e4)
        nubes = None
        if sst_nubes:   # mar segun MUR (sin nubes): lo que falta en el pase de la tarde sobre el mar son nubes
            mi = np.abs(sst_nubes[0][None, :] - la[:, None]).argmin(1)
            mj = np.abs(sst_nubes[1][None, :] - lo[:, None]).argmin(1)
            mar = ~np.isnan(sst_nubes[2][np.ix_(mi, mj)])
            nubes = mar & np.isnan(sst)
            frac = nubes.sum() / max(mar.sum(), 1)
            print(f"  nubes sobre el mar en el pase de la tarde: {frac:.0%}")
            if frac > 0.6:
                print("  demasiadas nubes, uso MUR sin nubes")
                la, lo, sst, f_sst = sst_nubes
                fuente_sst = "promedio sin nubes (MUR)"; nubes = None
        NUBES[0] = nubes
        relleno = None
        if fuente_sst.startswith("pase"):   # huecos de nubes: otros satelites del dia y, si falta, el analisis Blended (rayado)
            try:
                _, _, sst_full, relleno, sst_obs = sst_con_relleno(f_sst, la, lo, base=sst)
                sst_solo_obs, sst = sst_obs, sst_full
                print(f"  rellenado bajo nubes: {relleno.sum() / max((~np.isnan(sst)).sum(), 1):.0%} del mar")
            except Exception as e:
                print("  aviso: sin compuesto de temperatura:", e); relleno = None
        partes = []
        for c in CHL:   # lo mas reciente sin nubes de 3 dias; si queda hueco, de 7 dias
            try:
                l3 = chl_mosaico(c, 3)
                try:
                    l7 = chl_mosaico(c, 7)
                    if l7[2].shape == l3[2].shape:
                        l3 = (l3[0], l3[1], np.where(np.isnan(l3[2]), l7[2], l3[2]), l3[3])
                except Exception as e:
                    print("  aviso: sin 7 dias de", c["ds"], e)
                partes.append(l3)
            except Exception as e:
                print("  aviso: sin mosaico de", c["ds"], e)
                try:
                    partes.append(bajar(c))
                except Exception as e2:
                    print("  aviso: sin", c["ds"], e2)
        if not partes:
            print("  uso clorofila de respaldo (NOAA-20 VIIRS)")
            try:
                try:
                    partes = [bajar(CHL_RESPALDO)]
                except Exception as e:
                    print("  aviso:", e); partes = [bajar(CHL_RESPALDO_360)]
            except Exception as e:
                # ultimo recurso: la clorofila del reporte anterior (en la carpeta de salida), para no perder el reporte entero
                print("  aviso: sin clorofila de respaldo:", e)
                ant = salida_previa_chl()
                if ant is None:
                    raise
                print(f"  uso la clorofila del reporte anterior ({ant[3]})")
                partes = [ant]
        la2, lo2 = partes[0][0], partes[0][1]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            chl = np.nanmean(np.stack([p[2] for p in partes]), axis=0)
        f_chl = max(p[3] for p in partes)
        global MARCAS
        try:
            MARCAS = [m for m in bajar_marcas() if m["tipo"] not in ("gate", "bridge", "lock_basin")]
            print(f"  {len(MARCAS)} marcas nauticas")
        except Exception as e:
            print("  aviso: sin marcas de OpenSeaMap:", e)
        bati_fina = None
        try:
            bati_fina = bajar_batimetria_fina()
        except Exception as e:
            print("  aviso: sin batimetria fina:", e)
        try:
            bati = bajar_batimetria()
        except Exception as e:
            print("  aviso: sin batimetria:", e); bati = None

    mar = {} if es_demo else bajar_mar_y_viento()
    salida = "--salida" in sys.argv and sys.argv[sys.argv.index("--salida") + 1]
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "salida")
    carpeta = salida or os.path.join(base, f_sst + ("-demo" if es_demo else ""))
    os.makedirs(carpeta, exist_ok=True)
    fuente = "DATOS SIMULADOS" if es_demo else "NOAA CoastWatch"
    previo = os.path.join(carpeta, "reporte.txt")
    if not es_demo and "respaldo" in fuente_sst and os.path.exists(previo):   # no tapar un buen pase de la tarde con el respaldo
        txt = open(previo, encoding="utf-8").read(200)
        import re as _re
        mf = _re.search(r"Reporte del (\d{4}-\d{2}-\d{2})", txt)
        if "pase de la tarde" in txt and mf and mf.group(1) >= f_sst:
            print(f"  NOAA principal sin respuesta; se mantiene el reporte del pase de la tarde del {mf.group(1)}")
            return

    # quitar de la clorofila lo que es tierra en la temperatura (lagos, esteros)
    ii = np.abs(la[:, None] - la2[None, :]).argmin(0)
    jj = np.abs(lo[:, None] - lo2[None, :]).argmin(0)
    chl = np.where(np.isnan(sst[np.ix_(ii, jj)]), np.nan, chl)
    global CHL_RELLENO
    if not es_demo:
        try:
            chl, CHL_RELLENO = chl_sin_huecos(chl, ~np.isnan(sst[np.ix_(ii, jj)]))
            print(f"  clorofila: {CHL_RELLENO.sum() / max((~np.isnan(chl)).sum(), 1):.0%} del mar estimado bajo nubes")
        except Exception as e:
            print("  aviso: sin relleno de clorofila:", e)

    if es_demo:
        relleno = None
    sst_cortes = sst_solo_obs if (not es_demo and relleno is not None) else sst   # los cortes solo sobre dato real
    grad, (blat, blon, btemp, bgrad) = detectar_cortes(la, lo, sst_cortes)
    sst_f = a_f(sst)
    # escala de color ajustada a la zona de El Salvador y Guatemala (escala por region),
    # en pasos de medio grado para que se noten los cortes; fuera de esa zona los colores se saturan
    zona = (la[:, None] >= ZOOM_SV[0] - 0.5) & (la[:, None] <= ZOOM_SV[1] + 0.5) & (lo[None, :] >= ZOOM_SV[2] - 1.5) & (lo[None, :] <= ZOOM_SV[3] + 0.5)
    vals = sst_f[zona & ~np.isnan(sst_f)]
    if vals.size < 50:
        vals = sst_f[~np.isnan(sst_f)]
    # rango amplio (como las cartas de pesca): de lo mas frio a lo mas caliente de la zona, minimo 8 °F, en medios grados
    fmin, fmax = math.floor(np.percentile(vals, 0.5) * 2) / 2, math.ceil(np.percentile(vals, 99.5) * 2) / 2
    if fmax - fmin < 8:
        c = (fmin + fmax) / 2; fmin, fmax = math.floor((c - 4) * 2) / 2, math.ceil((c + 4) * 2) / 2

    cortes_fc = _cortes_filtrados(la, lo, grad)
    print(f"  {len(cortes_fc['features'])} cortes de temperatura")
    try:
        cortes_chl = cortes_color(la2, lo2, chl); print(f"  {len(cortes_chl['features'])} cortes de color del agua")
    except Exception as e:
        print("  aviso: sin cortes de color:", e); cortes_chl = None
    alt = None if es_demo else bajar_altimetria(f_sst)
    alt_out = None
    if alt is not None:
        try:
            mm_a = (sst_nubes[0], sst_nubes[1], ~np.isnan(sst_nubes[2])) if sst_nubes else (la, lo, ~np.isnan(sst))
            alt_out = alt_salida(carpeta, "", alt, mm_a)
            print(f"  altimetria del {alt[3]}: {len(alt_out[1]['remolinos'])} remolinos")
        except Exception as e:
            print("  aviso: sin capa de altimetria:", e)
    sst_fz = None
    if not es_demo and sst_atras is not None and fuente_sst.startswith("pase"):
        try:
            sst_fz = sst_fina(f_sst, sst_atras)
            if sst_nubes:   # la tierra segun MUR
                m = _regrid(sst_nubes[0], sst_nubes[1], ~np.isnan(sst_nubes[2]), sst_fz[0], sst_fz[1])
                sst_fz = (sst_fz[0], sst_fz[1], np.where(m, sst_fz[2], np.nan), sst_fz[3] & m)
            print(f"  temperatura fina (2 km): {sst_fz[2].shape}")
        except Exception as e:
            print("  aviso: sin temperatura fina:", e); sst_fz = None
    goes_ = None
    if not es_demo:
        try:
            goes_ = sst_goes((la, lo, sst))   # referencia de toda la region (la fina solo cubre El Salvador)
        except Exception as e:
            print("  aviso: sin temperatura de hoy (GOES):", e)
    ia = None
    try:
        ia = ia_salida(carpeta, "", la, lo, sst, _en_grilla((la2, lo2, chl), la, lo), _en_grilla(bati, la, lo) if bati is not None else None, 2,
                       alt_grid=_bilineal(alt[:3], la, lo) if alt is not None else None)
        print("  zonas IA listas")
    except Exception as e:
        print("  aviso: sin zonas IA:", e)
    bati_sv = (bati_fina if (not es_demo and bati_fina is not None) else bati)
    # El Salvador: grilla fina de 2 km (si hay), suavizada 3x, con su propia escala de color
    sv = (la, lo, sst_f, None)
    if sst_fz is not None:
        try:
            F = 3
            gf = _mas_fino(a_f(sst_fz[2]), F)
            ii = np.clip(np.round(np.linspace(0, sst_fz[2].shape[0] - 1, gf.shape[0])).astype(int), 0, sst_fz[2].shape[0] - 1)
            jj = np.clip(np.round(np.linspace(0, sst_fz[2].shape[1] - 1, gf.shape[1])).astype(int), 0, sst_fz[2].shape[1] - 1)
            sv = (np.linspace(sst_fz[0][0], sst_fz[0][-1], gf.shape[0]), np.linspace(sst_fz[1][0], sst_fz[1][-1], gf.shape[1]),
                  gf, sst_fz[3][np.ix_(ii, jj)] & ~np.isnan(gf))
        except Exception as e:
            print("  aviso: El Salvador sin grilla fina:", e)
    # escala de El Salvador: la usan las imagenes de El Salvador y todas las capas de temperatura del mapa
    # (fuera del recuadro los colores se saturan); temperatura.png y cortes.png siguen con la regional
    esc = escala_sv(sv[0], sv[1], sv[2]) or escala_sv(la, lo, sst_f) or (fmin, fmax)
    print(f"  escala El Salvador (mapa e imagenes): {esc[0]} a {esc[1]} °F")
    marcos = []
    if not es_demo and "--sin-tiempo" not in sys.argv:
        try:
            mm = (sst_nubes[0], sst_nubes[1], ~np.isnan(sst_nubes[2])) if sst_nubes else (la, lo, ~np.isnan(sst))
            marcos = generar_linea_tiempo(carpeta, f_sst, esc[0], esc[1], mm, sst_hoy=(la, lo, sst), bati=bati)
        except Exception as e:
            print("  aviso: sin linea de tiempo:", e)
    print("  generando mapas ...")
    mapa(sv[0], sv[1], sv[2], f"El Salvador · temperatura (°F) · {f_sst} · {fuente_sst}",
         os.path.join(carpeta, "temperatura_sv.png"), CMAP_T, "°F", bati=bati_sv, zoom=ZOOM_SV, vmin=esc[0], vmax=esc[1],
         cortes_fc=cortes_fc, estimado=sv[3])
    mapa(la, lo, sst_f, f"Cortes detectados (°F) · {f_sst} · {fuente}",
         os.path.join(carpeta, "cortes.png"), CMAP_T, "°F", bati=bati, vmin=fmin, vmax=fmax, cortes_fc=cortes_fc)
    mapa(la, lo, sst_f, f"Pacífico de Centroamérica · temperatura (°F) · {f_sst}",
         os.path.join(carpeta, "temperatura.png"), CMAP_T, "°F", bati=bati, vmin=fmin, vmax=fmax)
    mapa(la2, lo2, chl, f"Clorofila (mg/m³), promedio 5 días al {f_chl} · {fuente}",
         os.path.join(carpeta, "clorofila.png"), "viridis", "mg/m³", norm=LogNorm(0.05, 5), bati=bati)
    extra = ""
    if sst_nubes and fuente_sst.startswith("pase"):
        ln, lon_n, gn, fn = sst_nubes
        gn3 = _mas_fino(a_f(gn), 3)   # grilla de 5 km: suavizada 3x para que no se vean los cuadros
        ln, lon_n = np.linspace(ln[0], ln[-1], gn3.shape[0]), np.linspace(lon_n[0], lon_n[-1], gn3.shape[1])
        mapa(ln, lon_n, gn3, f"El Salvador · promedio sin nubes MUR (°F) · {fn}",
             os.path.join(carpeta, "sin_nubes_sv.png"), CMAP_T, "°F", bati=bati_sv, zoom=ZOOM_SV, vmin=esc[0], vmax=esc[1])
        extra = '<h2>Promedio sin nubes (MUR)</h2><img src="sin_nubes_sv.png" alt="Temperatura sin nubes El Salvador">'

    nm, rumbo = distancia_rumbo(PUERTOS["La Libertad"], (blat, blon))
    ci = np.abs(la2 - blat).argmin(); cj = np.abs(lo2 - blon).argmin()
    chl_pt = chl[ci, cj]
    agua = "sin dato (nubes)" if np.isnan(chl_pt) else ("agua azul limpia" if chl_pt < 0.15 else ("agua verde-azul" if chl_pt < 0.4 else "agua verde"))
    rmin, rmax = np.nanpercentile(sst, 2), np.nanpercentile(sst, 98)
    reporte = (
        f"PELAGIA - Reporte del {f_sst} ({fuente}, {fuente_sst})\n\n"
        f"Corte de temperatura más fuerte a menos de {RADIO_NM} mn de La Libertad: {gms(blat, 'lat')} {gms(blon, 'lon')}\n"
        f"  {nm:.0f} millas náuticas al {rumbo} de La Libertad\n"
        f"  Temperatura en el corte: {a_f(btemp):.1f} °F / {btemp:.1f} °C  (cambio de {bgrad:.2f} °C por km)\n"
        f"  Clorofila: {'' if np.isnan(chl_pt) else f'{chl_pt:.2f} mg/m³ - '}{agua}\n\n"
        f"Rango de temperatura en la zona: {a_f(rmin):.1f} a {a_f(rmax):.1f} °F ({rmin:.1f} a {rmax:.1f} °C)\n"
    )
    with open(os.path.join(carpeta, "reporte.txt"), "w", encoding="utf-8") as fh:
        fh.write(reporte)
    hora = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    generar_interactivo(carpeta, (la, lo, sst),
                        (sst_nubes[0], sst_nubes[1], sst_nubes[2]) if (sst_nubes and fuente_sst.startswith("pase")) else None,
                        (la2, lo2, chl), bati, grad, esc[0], esc[1], reporte, f_sst, hora, fuente_sst,
                        bati_fina=None if es_demo else bati_fina, cortes_fc=cortes_fc,
                        fechas={"sst": f_sst, "chl": f_chl}, mar=mar, relleno=relleno, marcos=marcos, cortes_chl=cortes_chl, ia=ia, alt=alt_out, sst_fina_=sst_fz, goes_=goes_)
    if "--estaticos" in sys.argv and bati is not None:
        print("  generando archivos fijos (costa, profundidades, relieve) ...")
        generar_estaticos(carpeta, bati, None if es_demo else bati_fina)
    print()
    print(reporte)
    print("Listo:", carpeta)


if __name__ == "__main__":
    main()
