"""Actualiza datos.json del tablero de variables.

Corre en GitHub Actions. Nunca inventa datos: si una fuente falla, deja el
valor anterior y lo anota en "errores".
  python actualizar.py            -> fuentes diarias (dólar, tasas, granos, A3)
  python actualizar.py --completo -> además las planillas mensuales (INDEC, REM, UTDT)
"""
import io
import json
import re
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

AQUI = Path(__file__).resolve().parent
SALIDA = AQUI / "datos.json"
AR = timezone(timedelta(hours=-3))
AHORA = datetime.now(AR)
MES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
MESES_LARGOS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
                "septiembre", "octubre", "noviembre", "diciembre"]
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"}
COMPLETO = "--completo" in sys.argv

errores = []
ok = []

# --- estado anterior -----------------------------------------------------------
try:
    prev = json.loads(SALIDA.read_text(encoding="utf-8"))
except Exception:
    prev = {}
items = prev.get("items", {}) or {}
fut = prev.get("fut")
series = prev.get("series", {}) or {}  # historia mensual para los gráficos: {id: {"pos": [[mes, valor], ...], ...}}
# Historia de cada variable (tooltips con gráfico, alertas): {id: [[periodo, valor], ...]} en orden.
# Diarias con período "dd/mm/yy"; mensuales con "mmm-yy". La corrida completa la rellena 12 meses hacia atrás.
hist = prev.get("hist", {}) or {}


def num(s):
    s = re.sub(r"[^\d,.\-]", "", str(s))
    return float(s.replace(".", "").replace(",", "."))


def html(url, timeout=45):
    r = requests.get(url, headers=UA, timeout=timeout)
    r.raise_for_status()
    r.encoding = r.encoding or "utf-8"
    return r.text


def binario(url, timeout=120):
    r = requests.get(url, headers=UA, timeout=timeout)
    r.raise_for_status()
    return r.content


def fmt_mes(d):
    return f"{MES[d.month - 1]}-{d.year % 100:02d}"


def mes_texto(v):
    """Celda de período -> 'nov-26'. Acepta fecha o texto ('Nov-26*', 'sept-26')."""
    if isinstance(v, datetime):
        return fmt_mes(v)
    t = str(v).strip().rstrip("*").strip().lower()
    t = re.sub(r"^sept", "sep", t)
    return t


def set_dato(id_, ultimo, periodo, nota, anterior="auto", acum=None, ia=None):
    old = items.get(id_)
    h = {"ultimo": float(ultimo), "periodo": periodo, "nota": nota}
    if anterior != "auto":
        h["anterior"] = anterior
    elif old and old.get("periodo") != periodo:
        h["anterior"] = old.get("ultimo")
    elif old:
        h["anterior"] = old.get("anterior")
    else:
        h["anterior"] = None
    if acum is not None:
        h["acum"] = acum
    if ia is not None:
        h["ia"] = ia
    items[id_] = h
    ok.append(id_)


def clave_per(p):
    """Orden cronológico de un período 'dd/mm/yy' o 'mmm-yy'."""
    if "/" in p:
        d, m, a = p.split("/")
        return (int(a), int(m), int(d))
    m, a = p.split("-")
    return (int(a), MES.index(m) + 1, 0)


def poner_hist(id_, pares):
    """Mezcla [(periodo, valor), ...] en la historia de id_ (el valor nuevo pisa al del mismo período)."""
    h = {p: v for p, v in hist.get(id_, [])}
    for p, v in pares:
        if p and isinstance(v, (int, float)):
            h[p] = round(float(v), 4)
    orden = sorted(h, key=clave_per)
    if orden:
        diaria = "/" in orden[-1]
        a, m, d = clave_per(orden[-1])
        limite = (a - 1, m, d) if diaria else (a - 3, m, 0)  # diarias: 12 meses; mensuales: 3 años
        orden = [p for p in orden if clave_per(p) >= limite]
    hist[id_] = [[p, h[p]] for p in orden]


def ddmmyy(d):
    return d.strftime("%d/%m/%y")


HACE_UN_ANIO = (AHORA - timedelta(days=372)).replace(tzinfo=None)


def fuente(nombre):
    def deco(fn):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            errores.append(f"{nombre}: {type(e).__name__}: {e}")
            traceback.print_exc()
        return fn
    return deco


# =============================== DIARIAS =======================================
@fuente("Dólar BNA")
def _bna():
    c = html("https://www.bna.com.ar/Personas")
    i = c.find('id="billetes"')
    sec = c[i:] if i >= 0 else c
    m = re.search(r"Dolar U\.S\.A</td>\s*<td[^>]*>([\d.,]+)</td>\s*<td[^>]*>([\d.,]+)</td>", sec)
    if not m:
        raise ValueError("no se encontró la cotización")
    f = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", sec)
    per = f"{int(f[1]):02d}/{int(f[2]):02d}/{f[3][2:]}" if f else AHORA.strftime("%d/%m/%y")
    set_dato("bna", num(m[2]), per, f"Banco Nación, billete venta, {per}")


@fuente("Dólar CCL")
def _ccl():
    c = html("https://www.infobae.com/economia/")
    m = re.search(r'CONTADO CON LIQUI.*?exchange-dolar-amount">\$(?:<!-- -->)?([\d.,]+)', c, re.S)
    if not m:
        raise ValueError("no se encontró el CCL")
    per = AHORA.strftime("%d/%m/%y")
    set_dato("ccl", num(m[1]), per, f"Infobae / Reuters, {AHORA:%d/%m/%Y %H:%M}")


def bcra(id_):
    r = requests.get(f"https://api.bcra.gob.ar/estadisticas/v4.0/monetarias/{id_}?limit=5",
                     headers=UA, timeout=45)
    r.raise_for_status()
    res = r.json().get("results", [])
    if isinstance(res, dict):
        res = [res]
    obs = []
    for x in res:
        if x.get("detalle"):
            obs += x["detalle"]
        elif x.get("fecha"):
            obs.append(x)
    obs.sort(key=lambda o: o["fecha"], reverse=True)
    if not obs:
        raise ValueError("sin observaciones")
    return obs


@fuente("TAMAR (BCRA)")
def _tamar():
    o = bcra(44)
    d = datetime.fromisoformat(o[0]["fecha"][:10])
    set_dato("tamar", o[0]["valor"], d.strftime("%d/%m/%y"),
             f"API BCRA, TAMAR bancos privados (TNA), {d:%d/%m/%Y}",
             anterior=float(o[1]["valor"]) if len(o) > 1 else None)


@fuente("Dólar A3500 (BCRA)")
def _a3500():
    o = bcra(5)
    d = datetime.fromisoformat(o[0]["fecha"][:10])
    set_dato("a3500", o[0]["valor"], d.strftime("%d/%m/%y"),
             f"API BCRA, Com. A 3500, {d:%d/%m/%Y}",
             anterior=float(o[1]["valor"]) if len(o) > 1 else None)


def granos_cac():
    """Pizarra oficial de la Cámara Arbitral de Cereales de Rosario. Devuelve los ids cargados."""
    c = html("https://www.cac.bcr.com.ar/es/precios-de-pizarra")
    f = re.search(r"Precios Pizarra del d[ií]a (\d{2})/(\d{2})/(\d{4})", c)
    if not f:
        raise ValueError("no se encontró la fecha de la pizarra")
    fx = f"{f[1]}/{f[2]}/{f[3][2:]}"
    cargados = []
    for id_, clase in (("trigoros", "trigo"), ("maiz", "maiz"), ("girasol", "girasol")):
        b = re.search(rf'class="board board-{clase}\s*".*?<div class="price">(.*?)</div>', c, re.S)
        if not b:
            errores.append(f"Pizarra CAC: no se encontró {clase}")
            continue
        bloque = b[1]
        est = "S/C" in bloque
        m = re.search(r"\$([\d.,]+)", bloque)
        if not m:
            errores.append(f"Pizarra CAC: {clase} sin precio")
            continue
        nota = f"Pizarra Cámara Arbitral de Cereales de Rosario, {fx}"
        if est:
            nota += " (sin cotización: precio estimado por la Cámara)"
        set_dato(id_, num(m[1]), fx, nota)
        cargados.append(id_)
    return cargados


@fuente("Granos Rosario")
def _granos():
    try:
        if len(granos_cac()) == 3:
            return
    except Exception as e:  # noqa: BLE001
        print("Pizarra CAC falló, pruebo BCR:", e)
    c = html("https://www.bcr.com.ar/es/mercados/mercado-de-granos/cotizaciones/cotizaciones-locales-0")
    head = re.search(r"<thead.*?</thead>", c, re.S)
    fechas = re.findall(r"\d{2}/\d{2}/\d{4}", head[0] if head else "")
    for id_, pat in (("trigoros", "Trigo"), ("maiz", "Ma[ií]z"), ("girasol", "Girasol")):
        row = re.search(rf"<tr[^>]*>\s*<td[^>]*>\s*{pat}\s*</td>.*?</tr>", c, re.S)
        if not row:
            errores.append(f"Granos: no se encontró {pat}")
            continue
        cells = [re.sub(r"<[^>]+>", "", x).strip() for x in re.findall(r"<td[^>]*>(.*?)</td>", row[0], re.S)][2:]
        idx = next((k for k, v in enumerate(cells) if re.search(r"\d", v)), -1)
        if idx < 0:
            errores.append(f"Granos: {pat} sin cotización en la pizarra")
            continue
        ant = next((num(v) for v in cells[idx + 1:] if re.search(r"\d", v)), None)
        fx = (datetime.strptime(fechas[idx], "%d/%m/%Y").strftime("%d/%m/%y")
              if len(fechas) > idx else AHORA.strftime("%d/%m/%y"))
        set_dato(id_, num(cells[idx]), fx, f"Pizarra Cámara Arbitral Rosario (BCR), {fx}", anterior=ant)


@fuente("Hacienda INMAG (Mercado Agroganadero)")
def _inmag():
    # 13 meses completos hacia atrás: sirve para el último dato diario y para la serie mensual
    m0 = AHORA.month - 1 - 12
    ini = datetime(AHORA.year + m0 // 12, m0 % 12 + 1, 1).strftime("%d/%m/%Y")
    fin = AHORA.strftime("%d/%m/%Y")
    r = requests.post("https://www.mercadoagroganadero.com.ar/dll/hacienda2.dll/haciinfo000011",
                      data={"ID": "", "CP": "", "FLASH": "", "USUARIO": "SIN IDENTIFICAR", "OPCIONMENU": "",
                            "OPCIONSUBMENU": "", "txtFechaIni": ini, "txtFechaFin": fin},
                      headers=UA, timeout=45)
    r.raise_for_status()
    filas = re.findall(r"<TD[^>]*>\w{2}&nbsp;(\d{2}/\d{2}/\d{4})</TD>\s*<TD[^>]*>[^<]*</TD>\s*<TD[^>]*>[^<]*</TD>"
                       r"\s*<TD[^>]*>\s*([\d.]+,\d+)\s*</TD>", r.text, re.I)
    if not filas:
        raise ValueError("no hay días cerrados con índice en los últimos 13 meses")
    (f1, v1) = filas[-1]
    ant = num(filas[-2][1]) if len(filas) > 1 else None
    fx = f"{f1[:6]}{f1[-2:]}"
    set_dato("inmag", num(v1), fx, f"Mercado Agroganadero (Cañuelas), INMAG del {f1}. Anterior: {filas[-2][0] if len(filas) > 1 else 's/d'}",
             anterior=ant)
    # Serie mensual: promedio simple de los días con índice de cada mes
    meses = {}
    for f, v in filas:
        d = datetime.strptime(f, "%d/%m/%Y")
        meses.setdefault((d.year, d.month), []).append(num(v))
    claves = sorted(meses)[-13:]
    actual = (AHORA.year, AHORA.month)
    poner_hist("inmag", [(f"{f[:6]}{f[-2:]}", num(v)) for f, v in filas])
    series["inmag"] = {
        "pos": [[fmt_mes(datetime(a, m, 1)), round(sum(meses[(a, m)]) / len(meses[(a, m)]), 1), len(meses[(a, m)])]
                for a, m in claves],
        "parcial": fmt_mes(datetime(*actual, 1)) if claves and claves[-1] == actual else None,
        "nota": "Promedio mensual del INMAG diario (días con índice calculado)",
    }


@fuente("Dólar futuro A3")
def _a3():
    global fut
    snap = None
    with requests.get("https://a3mercados.com.ar/api/market-data/stream?streams=Dashboard",
                      headers={**UA, "Accept": "text/event-stream"}, stream=True, timeout=30) as r:
        r.raise_for_status()
        inicio = datetime.now()
        for line in r.iter_lines(decode_unicode=True):
            if line and line.startswith("data:") and '"dollar"' in line:
                snap = line[5:].strip()
                break
            if (datetime.now() - inicio).total_seconds() > 25:
                break
    if not snap:
        raise ValueError("no llegó la foto de precios")
    j = json.loads(snap)
    pos = []
    for x in j["data"]["dollar"]:
        m = re.fullmatch(r"DLR/([A-Z]{3})(\d{2})", x.get("ticker", ""))
        if not m:
            continue
        la = x.get("la")
        la = float(la) if la and float(la) > 0 else None
        pos.append([f"{m[1].lower()}-{m[2]}", la, float(x["pse"])])
        if len(pos) >= 12:
            break
    if not pos:
        raise ValueError("sin posiciones DLR")
    fut = {"captura": AHORA.strftime("%d/%m/%Y %H:%M"), "pos": pos}
    ok.append("fut")


# =============================== MENSUALES =====================================
def xls(url):
    import xlrd
    return xlrd.open_workbook(file_contents=binario(url))


def xls_celda(sh, r, c):
    import xlrd
    cell = sh.cell(r, c)
    if cell.ctype == xlrd.XL_CELL_DATE:
        return xlrd.xldate_as_datetime(cell.value, sh.book.datemode)
    return cell.value


def texto(v):
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def fila(sh, txt, col=0, hasta=80):
    for r in range(min(hasta, sh.nrows)):
        if texto(sh.cell_value(r, col)) == txt:
            return r
    return -1


def ult_col(sh, r):
    for c in range(sh.ncols - 1, -1, -1):
        if isinstance(sh.cell_value(r, c), float):
            return c
    return -1


def fila_cabecera(sh, c, hasta=12):
    """Fila de títulos (con el mes) en la columna c."""
    for r in range(hasta):
        v = xls_celda(sh, r, c)
        if isinstance(v, datetime) or re.match(r"^[a-zA-Z]{3,5}-\d{2}", str(v).strip()):
            return r
    return 5


if COMPLETO:
    @fuente("IPC (INDEC)")
    def _ipc():
        wb = xls("https://www.indec.gob.ar/ftp/cuadros/economia/sh_ipc_divisiones.xls")
        wm, wi, wx = wb.sheet_by_index(0), wb.sheet_by_index(1), wb.sheet_by_index(2)
        for id_, nom in (("ipc", "Nivel general"), ("ipcalim", "Alimentos y bebidas no alcohólicas")):
            rm, ri, rx = fila(wm, nom), fila(wi, nom), fila(wx, nom)
            if rm < 0:
                errores.append(f"IPC: no se encontró '{nom}'")
                continue
            c = ult_col(wm, rm)
            per = mes_texto(xls_celda(wm, fila_cabecera(wm, c), c))
            ia = round(wi.cell_value(ri, ult_col(wi, ri)), 1) if ri >= 0 else None
            acum = None
            if rx >= 0:
                cx = ult_col(wx, rx)
                hr = fila_cabecera(wx, cx)
                dic = f"dic-{int(per[-2:]) - 1:02d}"
                for k in range(cx, 0, -1):
                    if mes_texto(xls_celda(wx, hr, k)) == dic:
                        acum = round((wx.cell_value(rx, cx) / wx.cell_value(rx, k) - 1) * 100, 1)
                        break
            set_dato(id_, round(wm.cell_value(rm, c), 1), per, f"INDEC, series del IPC ({per})",
                     anterior=round(wm.cell_value(rm, c - 1), 1), acum=acum, ia=ia)
            hr = fila_cabecera(wm, c)
            poner_hist(id_, [(mes_texto(xls_celda(wm, hr, k)), round(wm.cell_value(rm, k), 1))
                             for k in range(max(1, c - 12), c + 1) if isinstance(wm.cell_value(rm, k), float)])

    @fuente("IPIM (INDEC)")
    def _ipim():
        wb = xls("https://www.indec.gob.ar/ftp/cuadros/economia/series_sipm_dic2015.xls")
        ws = wb.sheet_by_name("IPIM")
        for id_, cod in (("ipim", "NG"), ("ipimalim", "15")):
            r = fila(ws, cod)
            if r < 0:
                errores.append(f"IPIM: no se encontró el código {cod}")
                continue
            c = ult_col(ws, r)
            v0, v1, v2 = (ws.cell_value(r, k) for k in (c - 2, c - 1, c))
            # La columna C (índice 2) es dic-2015
            mes = c - 2
            d = datetime(2015 + (11 + mes) // 12, (11 + mes) % 12 + 1, 1)
            per = fmt_mes(d)
            v12 = ws.cell_value(r, c - 12)
            ia = round((v2 / v12 - 1) * 100, 1) if isinstance(v12, float) and v12 else None
            set_dato(id_, round((v2 / v1 - 1) * 100, 2), per,
                     f"INDEC, serie SIPM ({per}, variaciones calculadas sobre el índice)",
                     anterior=round((v1 / v0 - 1) * 100, 2), ia=ia)
            pares = []
            for k in range(c - 12, c + 1):
                a, b = ws.cell_value(r, k - 1), ws.cell_value(r, k)
                if isinstance(a, float) and isinstance(b, float) and a:
                    mk = k - 2
                    pares.append((fmt_mes(datetime(2015 + (11 + mk) // 12, (11 + mk) % 12 + 1, 1)), round((b / a - 1) * 100, 2)))
            poner_hist(id_, pares)

    @fuente("Carne al consumidor (INDEC)")
    def _carne():
        wb = xls("https://www.indec.gob.ar/ftp/cuadros/economia/sh_ipc_precios_promedio.xls")
        ws = wb.sheet_by_name("GBA")
        cortes = ["Asado", "Carne picada común", "Paleta", "Cuadril", "Nalga"]
        filas_c = [fila(ws, n) for n in cortes]
        if min(filas_c) < 0:
            raise ValueError("faltan cortes: " + ", ".join(n for n, r in zip(cortes, filas_c) if r < 0))
        c = min(ult_col(ws, r) for r in filas_c)
        prom = lambda k: sum(ws.cell_value(r, k) for r in filas_c) / len(filas_c)  # noqa: E731
        mes = MESES_LARGOS.index(str(ws.cell_value(3, c)).strip().lower())
        anio = None
        for k in range(c, 0, -1):
            m = re.search(r"(\d{4})", str(ws.cell_value(2, k)))
            if m:
                anio = int(m[1])
                break
        if anio is None:
            raise ValueError("no se encontró el año")
        per = fmt_mes(datetime(anio, mes + 1, 1))
        detalle = ", ".join(f"{n.lower()} $ {ws.cell_value(r, c):,.0f}".replace(",", ".") for n, r in zip(cortes, filas_c))
        set_dato("ipcva", round(prom(c)), per,
                 f"INDEC, precios promedio GBA ({per}). Promedio simple de 5 cortes: {detalle}",
                 anterior=round(prom(c - 1)))
        # Serie de 13 meses (para la variación interanual y el gráfico)
        pos = []
        d = datetime(anio, mes + 1, 1)
        for k in range(c, max(c - 13, 1), -1):
            pos.append([fmt_mes(d), round(prom(k))])
            d = datetime(d.year - (d.month == 1), (d.month - 2) % 12 + 1, 1)
        series["ipcva"] = {"pos": pos[::-1], "parcial": None,
                           "nota": "Promedio simple de asado, picada común, paleta, cuadril y nalga (GBA)"}
        poner_hist("ipcva", [(p[0], p[1]) for p in series["ipcva"]["pos"]])

    @fuente("Ventas supermercados (INDEC)")
    def _super():
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(binario("https://www.indec.gob.ar/ftp/cuadros/economia/serie_supermercados.xlsx")),
                           read_only=True, data_only=True)
        ws = wb["Cuadro 1"]
        filas, vacias = [], 0
        for a, _b, c3 in ws.iter_rows(min_col=1, max_col=3, values_only=True):
            if isinstance(c3, (int, float)):
                filas.append((a, float(c3)))
                vacias = 0
            else:
                vacias += 1
                if filas and vacias > 300:
                    break
        if len(filas) < 2:
            raise ValueError("sin datos en la columna C")
        (a1, v1), (_a0, v0) = filas[-1], filas[-2]
        per = mes_texto(a1)
        set_dato("super", round(v1, 1), per,
                 f"INDEC, Encuesta de supermercados, precios constantes, var. % i.a. ({per})", anterior=round(v0, 1))
        poner_hist("super", [(mes_texto(a), round(v, 1)) for a, v in filas[-13:]])

    def emae_filas(ws):
        """{(año, mes): nº de fila}. El año está en la columna A (sólo en enero) y el mes en la B."""
        filas, anio = {}, None
        for r in range(ws.nrows):
            a, m = ws.cell_value(r, 0), str(ws.cell_value(r, 1)).strip().lower().rstrip("*")
            if isinstance(a, float) and 2000 < a < 2100:
                anio = int(a)
            if anio and m in MESES_LARGOS:
                filas[(anio, MESES_LARGOS.index(m) + 1)] = r
        return filas

    def emae_cargar(id_, ws, col_idx, detalle):
        """Var. % i.a. calculada sobre el índice original; historia de 13 meses."""
        filas = emae_filas(ws)
        idx = {k: ws.cell_value(r, col_idx) for k, r in filas.items()}
        idx = {k: v for k, v in idx.items() if isinstance(v, float) and v}
        ia = lambda k: (idx[k] / idx[(k[0] - 1, k[1])] - 1) * 100  # noqa: E731
        claves = sorted(k for k in idx if (k[0] - 1, k[1]) in idx)
        if len(claves) < 13:
            raise ValueError("faltan meses en la planilla")
        u = claves[-1]
        n = u[1]
        acum = (sum(idx[(u[0], m)] for m in range(1, n + 1)) / sum(idx[(u[0] - 1, m)] for m in range(1, n + 1)) - 1) * 100
        per = fmt_mes(datetime(*u, 1))
        pct = lambda v: "0,0%" if abs(v) < 0.05 else f"{v:+.1f}%".replace(".", ",")  # noqa: E731
        nota = f"INDEC, EMAE {per} (provisorio), var. % i.a. Acumulado del año: {pct(acum)} i.a."
        set_dato(id_, round(ia(u), 2), per, nota + detalle(filas[u], pct), anterior=round(ia(claves[-2]), 2))
        poner_hist(id_, [(fmt_mes(datetime(*k, 1)), round(ia(k), 2)) for k in claves[-13:]])

    @fuente("EMAE nivel general (INDEC)")
    def _emae():
        ws = xls("https://www.indec.gob.ar/ftp/cuadros/economia/sh_emae_mensual_base2004.xls").sheet_by_index(0)
        if "Original" not in str(ws.cell_value(2, 2)) or "Desestacionalizada" not in str(ws.cell_value(2, 4)):
            raise ValueError("cambió el formato de la planilla")
        emae_cargar("emae", ws, 2,
                    lambda r, pct: f" Sin estacionalidad, contra el mes anterior: {pct(ws.cell_value(r, 5))}")

    @fuente("EMAE Comercio (INDEC)")
    def _emaecom():
        ws = xls("https://www.indec.gob.ar/ftp/cuadros/economia/sh_emae_actividad_base2004.xls").sheet_by_index(0)
        col = next((c for c in range(ws.ncols) if "Comercio" in str(ws.cell_value(2, c))), -1)
        if col < 0:
            raise ValueError("no se encontró la columna Comercio")
        emae_cargar("emaecom", ws, col, lambda r, pct: "")

    @fuente("REM (BCRA)")
    def _rem():
        from openpyxl import load_workbook
        base = "https://www.bcra.gob.ar/archivos/Pdfs/PublicacionesEstadisticas/informes/relevamiento-expectativas-mercado-tablas-{}.xlsx"

        def leer(d):
            wb = load_workbook(io.BytesIO(binario(base.format(f"{d:%Y-%m}"))), read_only=True, data_only=True)
            ws = wb.worksheets[0]
            res, n = {}, 0
            for row in ws.iter_rows(min_row=1, max_row=40, max_col=4, values_only=True):
                if str(row[2] or "").strip() == "var. % mensual":
                    res[mes_texto(row[1])] = float(row[3])
                    n += 1
                elif n:
                    break
            return res

        def mes_mas(d, k):
            m = d.month - 1 + k
            return datetime(d.year + m // 12, m % 12 + 1, 1)

        hoy = datetime(AHORA.year, AHORA.month, 1)
        act = enc = None
        for k in range(3):
            try:
                act, enc = leer(mes_mas(hoy, -k)), mes_mas(hoy, -k)
                break
            except Exception:  # noqa: BLE001
                continue
        if not act:
            raise ValueError("no se encontró la planilla del REM de los últimos meses")
        obj = fmt_mes(mes_mas(enc, 1))
        if obj not in act:
            raise ValueError(f"la planilla no trae {obj}")
        ant = None
        try:
            ant = leer(mes_mas(enc, -1)).get(obj)
        except Exception:  # noqa: BLE001
            pass
        set_dato("rem", round(act[obj], 2), obj,
                 f"REM de {fmt_mes(enc)}, mediana para {obj}. Anterior: lo que esperaba el REM previo para el mismo mes",
                 anterior=ant)

    @fuente("Confianza consumidor (UTDT)")
    def _icc():
        c = html("https://www.utdt.edu/ver_contenido.php?id_contenido=2575&id_item_menu=4982")
        ms = re.findall(r"CONSUMIDORES (CAE|SUBE) ([\d,]+)% EN (\w+)", c)
        ls = re.findall(r">\s*(Enero|Febrero|Marzo|Abril|Mayo|Junio|Julio|Agosto|Septiembre|Octubre|Noviembre|Diciembre) (\d{4})\s*<", c)
        if not ms or not ls:
            raise ValueError("no se encontró el último informe")
        v = lambda m: -num(m[1]) if m[0] == "CAE" else num(m[1])  # noqa: E731
        per = f"{MES[MESES_LARGOS.index(ls[0][0].lower())]}-{ls[0][1][2:]}"
        set_dato("icc", v(ms[0]), per, f"UTDT, informe ICC {ls[0][0]} {ls[0][1]}",
                 anterior=v(ms[1]) if len(ms) > 1 else None)
        # Informes anteriores listados en la misma página (mes del titular + año de la lista)
        pares = []
        for m, (mes_l, anio) in zip(ms, ls):
            if m[2].lower() == mes_l.lower():
                pares.append((f"{MES[MESES_LARGOS.index(mes_l.lower())]}-{anio[2:]}", v(m)))
        poner_hist("icc", pares)

# ============================ HISTORIA 12 MESES =================================
# Las diarias se rellenan hacia atrás en la corrida completa (o si todavía hay poca
# historia); en las demás corridas sólo se agrega el dato del día.
def falta(id_):
    return COMPLETO or len(hist.get(id_, [])) < 60


def ambito(ruta, col):
    u = f"https://mercados.ambito.com//{ruta}/historico-general/{HACE_UN_ANIO:%Y-%m-%d}/{AHORA:%Y-%m-%d}"
    r = requests.get(u, headers=UA, timeout=45)
    r.raise_for_status()
    return [(ddmmyy(datetime.strptime(f[0], "%d/%m/%Y")), num(f[col])) for f in r.json()[1:]]


if falta("bna"):
    @fuente("Historia BNA (Ámbito)")
    def _h_bna():
        poner_hist("bna", ambito("dolarnacion", 2))

if falta("ccl"):
    @fuente("Historia CCL (Ámbito)")
    def _h_ccl():
        poner_hist("ccl", ambito("dolarrava/cl", 1))

for _id, _var in (("tamar", 44), ("a3500", 5)):
    if falta(_id):
        @fuente(f"Historia {_id} (BCRA)")
        def _h_bcra():
            r = requests.get(f"https://api.bcra.gob.ar/estadisticas/v4.0/monetarias/{_var}",
                             params={"desde": f"{HACE_UN_ANIO:%Y-%m-%d}", "hasta": f"{AHORA:%Y-%m-%d}", "limit": 3000},
                             headers=UA, timeout=60)
            r.raise_for_status()
            res = r.json().get("results", [])
            obs = [o for x in (res if isinstance(res, list) else [res]) for o in (x.get("detalle") or [x])]
            poner_hist(_id, [(ddmmyy(datetime.fromisoformat(o["fecha"][:10])), o["valor"]) for o in obs if o.get("fecha")])

for _id, _prod in (("trigoros", 8), ("maiz", 3), ("girasol", 9)):
    # La consulta pagina de a 10 días: se recorre una sola vez (cuando falta historia);
    # después cada corrida suma el dato del día.
    if len(hist.get(_id, [])) < 150:
        @fuente(f"Historia {_id} (Cámara Arbitral)")
        def _h_granos():
            filas = []
            for pag in range(40):
                c = html("https://www.cac.bcr.com.ar/es/precios-de-pizarra/consultas?"
                         f"product={_prod}&type=any&date_start={HACE_UN_ANIO:%Y-%m-%d}&date_end={AHORA:%Y-%m-%d}"
                         f"&period=day&page={pag}", timeout=60)
                f = re.findall(r"<td[^>]*>\s*(\d{2}/\d{2}/\d{4})\s*</td>\s*<td[^>]*>(?:(?!</td>).)*</td>\s*<td[^>]*>\s*\$([\d.,]+)\s*</td>",
                               c, re.S)
                filas += f
                if not f or f"page={pag + 1}" not in c:
                    break
            if not filas:
                raise ValueError("la consulta no devolvió precios")
            poner_hist(_id, [(ddmmyy(datetime.strptime(f, "%d/%m/%Y")), num(v)) for f, v in filas])

# =============================== GUARDAR =======================================
# --- Historia de cada variable (para alertas y tendencias) --------------------
# hist[id] = [[periodo, valor], ...] en orden; un valor por período (el último del día
# en las diarias, el del mes en las mensuales). Si la fuente falla, no se agrega nada.
for id_, it in items.items():
    per, val = it.get("periodo"), it.get("ultimo")
    if per and isinstance(val, (int, float)):
        try:
            poner_hist(id_, [(per, val)])
        except Exception as e:  # noqa: BLE001
            errores.append(f"Historia {id_}: {e}")
# Brecha: (CCL / BNA - 1) en los días con ambos datos
try:
    bna_h = dict(map(tuple, hist.get("bna", [])))
    poner_hist("brecha", [(p, (v / bna_h[p] - 1) * 100) for p, v in hist.get("ccl", []) if bna_h.get(p)])
except Exception as e:  # noqa: BLE001
    errores.append(f"Historia brecha: {e}")

res = {
    "actualizado": AHORA.strftime("%d/%m/%Y %H:%M"),
    "items": items,
    "fut": fut,
    "series": series,
    "hist": hist,
    "ok": ok,
    "errores": errores,
}
SALIDA.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"OK: {', '.join(ok)} | Errores: {len(errores)}")
for e in errores:
    print(" -", e)
