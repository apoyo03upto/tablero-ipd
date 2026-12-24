"""Actualiza la ejecución del tablero IPD con los Datos Abiertos del MEF (gasto diario) o con un ReporteGasto del SIAF.

Uso (lo ejecuta GitHub Actions; también funciona en una PC):
  TABLERO_CLAVE=... python scripts/actualizar_mef.py --csv gasto_ipd.csv --corte 2026-12-21
  TABLERO_CLAVE=... python scripts/actualizar_mef.py --rg ReporteGasto.xls --corte 2026-12-24

- Lee datos/datos.bin (cifrado), lo descifra con la clave (variable de entorno TABLERO_CLAVE).
- Toma del CSV solo la UE 001 IPD (SEC_EJEC 994) y actualiza por registro: PIM, certificado, compromiso
  anual, devengado por mes y saldos. Mantiene la programación, la proyección del mes y la clasificación.
- La proyección del mes en curso nunca queda por debajo de su devengado real.
- Actualiza el Excel mensualizado que va dentro del paquete y vuelve a cifrar todo.
Nunca escribe datos sin cifrar en el repositorio.
"""
import argparse, base64, copy, gzip, io, json, os, re, struct, sys
import pandas as pd
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes

R = lambda v: round(float(v), 2)
RB = {'00': '00 Recursos Ordinarios', '09': '09 Recursos Directamente Recaudados', '13': '13 Donaciones y Transferencias',
      '18': '18 Canon y sobrecanon', '19': '19 Recursos por Operaciones Oficiales de Crédito'}
GN = {'1': '2.1 Personal y obligaciones sociales', '2': '2.2 Pensiones y prestaciones', '3': '2.3 Bienes y servicios',
      '4': '2.4 Donaciones y transferencias', '5': '2.5 Otros gastos', '6': '2.6 Activos no financieros'}
SEGN = {'A': 'A Continuo', 'B': 'B Intermitente', 'C': 'C Esporádico', 'D': 'D Solo certificado', 'E': 'E Sin certificar'}
CAT = {101: 'Programa 101', 9001: 'Acciones centrales', 9002: 'APNOP'}
USE = ['MES_EJE', 'SEC_EJEC', 'SEC_FUNC', 'PROGRAMA_PPTO', 'PRODUCTO_PROYECTO', 'PRODUCTO_PROYECTO_NOMBRE', 'ACTIVIDAD_ACCION_OBRA_NOMBRE',
       'META', 'FINALIDAD', 'META_NOMBRE', 'FUENTE_FINANCIAMIENTO_NOMBRE', 'RUBRO', 'GENERICA', 'GENERICA_NOMBRE', 'SUBGENERICA',
       'SUBGENERICA_DET', 'SUBGENERICA_DET_NOMBRE', 'ESPECIFICA', 'ESPECIFICA_NOMBRE', 'ESPECIFICA_DET', 'ESPECIFICA_DET_NOMBRE',
       'MONTO_PIA', 'MONTO_PIM', 'MONTO_CERTIFICADO', 'MONTO_COMPROMETIDO_ANUAL', 'MONTO_COMPROMETIDO', 'MONTO_DEVENGADO']
NUM = ['MONTO_PIA', 'MONTO_PIM', 'MONTO_CERTIFICADO', 'MONTO_COMPROMETIDO_ANUAL', 'MONTO_COMPROMETIDO', 'MONTO_DEVENGADO']


# ------------------------------------------------------------------ cifrado
def descifrar(b, clave):
    if b[:4] != b'IPD1': sys.exit('datos.bin no tiene el formato esperado')
    it = struct.unpack('>I', b[4:8])[0]; salt, iv = b[8:24], b[24:36]
    k = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=it).derive(clave.encode())
    try:
        return json.loads(gzip.decompress(AESGCM(k).decrypt(iv, b[36:], None)))
    except Exception:
        sys.exit('No se pudo descifrar datos.bin: la clave TABLERO_CLAVE no corresponde.')

def cifrar(p, clave, it=310000):
    salt, iv = os.urandom(16), os.urandom(12)
    k = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=it).derive(clave.encode())
    d = gzip.compress(json.dumps(p, ensure_ascii=False, separators=(',', ':')).encode(), 9)
    return b'IPD1' + struct.pack('>I', it) + salt + iv + AESGCM(k).encrypt(iv, d, None)


# ------------------------------------------------------------------ lectura del CSV del MEF
def leer_csv(path):
    parts = []
    for ch in pd.read_csv(path, usecols=lambda c: c in USE + ['ANO_EJE'], chunksize=500_000, dtype=str,
                          encoding='utf-8', encoding_errors='replace', low_memory=False):
        ch = ch[pd.to_numeric(ch.SEC_EJEC, errors='coerce') == 994]
        if len(ch): parts.append(ch)
    if not parts: sys.exit('El CSV no tiene filas de la UE 994 (IPD).')
    d = pd.concat(parts, ignore_index=True)
    for c in NUM: d[c] = pd.to_numeric(d[c], errors='coerce').fillna(0.0)
    for c in ['MES_EJE', 'SEC_FUNC', 'RUBRO', 'PROGRAMA_PPTO', 'META']: d[c] = pd.to_numeric(d[c], errors='coerce').fillna(0).astype(int)
    ci = lambda c: pd.to_numeric(d[c], errors='coerce').fillna(0).astype(int).astype(str)
    d['clasif'] = '2.' + ci('GENERICA') + '.' + ci('SUBGENERICA') + '.' + ci('SUBGENERICA_DET') + '.' + ci('ESPECIFICA') + '.' + ci('ESPECIFICA_DET')
    d['PRODK'] = ci('PRODUCTO_PROYECTO')
    d['K'] = list(zip(d.SEC_FUNC, d.RUBRO.map(lambda r: f'{r:02d}'), d.clasif, d.PRODK))
    return d


def agregar(d):
    """Una fila por registro (meta, rubro, clasificador, producto) con montos anuales y devengado por mes."""
    g = d.groupby('K')
    out = g[['MONTO_PIA', 'MONTO_PIM', 'MONTO_CERTIFICADO', 'MONTO_COMPROMETIDO_ANUAL', 'MONTO_COMPROMETIDO']].sum()
    dv = d.pivot_table(index='K', columns='MES_EJE', values='MONTO_DEVENGADO', aggfunc='sum', fill_value=0.0)
    for m in range(1, 13): out[f'dev{m:02d}'] = dv[m] if m in dv.columns else 0.0
    first = g.first()
    for c in ['PROGRAMA_PPTO', 'PRODUCTO_PROYECTO_NOMBRE', 'ACTIVIDAD_ACCION_OBRA_NOMBRE', 'META', 'FINALIDAD', 'META_NOMBRE',
              'FUENTE_FINANCIAMIENTO_NOMBRE', 'GENERICA', 'GENERICA_NOMBRE', 'SUBGENERICA_DET_NOMBRE', 'ESPECIFICA_NOMBRE', 'ESPECIFICA_DET_NOMBRE']:
        out[c] = first[c]
    return out


# ------------------------------------------------------------------ lectura del ReporteGasto SIAF
def leer_rg(path):
    """ReporteGasto del SIAF (hoja SheetGasto): una fila por registro con devengado por mes. Devuelve lo mismo que agregar()."""
    try:
        d = pd.read_excel(path, dtype=str)
    except Exception:
        d = pd.read_html(path, header=0)[0].astype(str)   # algunas descargas del SIAF son HTML con extensión .xls
    d.columns = [str(c).strip().lower() for c in d.columns]
    falta = [c for c in ['ano_eje', 'pliego', 'sec_ejec', 'sec_func', 'rubro', 'generica', 'especifica_det', 'producto_proyecto',
                         'mto_pim', 'mto_certificado', 'mto_compro_anual', 'mto_devenga_12'] if c not in d.columns]
    if falta: sys.exit('El archivo no tiene el formato del ReporteGasto (faltan columnas: ' + ', '.join(falta) + ').')
    num = lambda c: pd.to_numeric(d[c], errors='coerce').fillna(0.0)
    d = d[(num('sec_ejec') == 994) & d.pliego.str.strip().str.startswith('342')]
    if not len(d): sys.exit('El archivo no tiene filas del Pliego 342 · UE 001 IPD (sec_ejec 994).')
    anios = set(num('ano_eje').astype(int))
    cod = lambda c: d[c].fillna('').str.split('.').str[0].str.strip()
    nom = lambda c: d[c].fillna('').str.split('.', n=1).str[1].fillna('').str.strip()
    ci = lambda c: pd.to_numeric(cod(c), errors='coerce').fillna(0).astype(int).astype(str)
    g = pd.DataFrame(index=d.index)
    g['SEC_FUNC'] = num('sec_func').astype(int)
    g['RUBRO'] = cod('rubro').str.zfill(2)
    g['clasif'] = '2.' + ci('generica') + '.' + ci('subgenerica') + '.' + ci('subgenerica_det') + '.' + ci('especifica') + '.' + ci('especifica_det')
    g['PRODK'] = ci('producto_proyecto')
    g['MONTO_PIA'] = num('mto_pia'); g['MONTO_PIM'] = num('mto_pim'); g['MONTO_CERTIFICADO'] = num('mto_certificado')
    g['MONTO_COMPROMETIDO_ANUAL'] = num('mto_compro_anual')
    g['MONTO_COMPROMETIDO'] = sum(num(f'mto_at_comp_{m:02d}') for m in range(1, 13) if f'mto_at_comp_{m:02d}' in d.columns)
    for m in range(1, 13): g[f'dev{m:02d}'] = num(f'mto_devenga_{m:02d}') if f'mto_devenga_{m:02d}' in d.columns else 0.0
    g['PROGRAMA_PPTO'] = pd.to_numeric(cod('programa_pptal'), errors='coerce').fillna(0).astype(int)
    g['PRODUCTO_PROYECTO_NOMBRE'] = nom('producto_proyecto'); g['ACTIVIDAD_ACCION_OBRA_NOMBRE'] = nom('activ_obra_accinv')
    g['META'] = num('meta').astype(int); g['FINALIDAD'] = cod('finalidad'); g['META_NOMBRE'] = nom('finalidad')
    g['FUENTE_FINANCIAMIENTO_NOMBRE'] = nom('fuente_financ'); g['GENERICA'] = ci('generica'); g['GENERICA_NOMBRE'] = nom('generica')
    g['SUBGENERICA_DET_NOMBRE'] = nom('subgenerica_det'); g['ESPECIFICA_NOMBRE'] = nom('especifica'); g['ESPECIFICA_DET_NOMBRE'] = nom('especifica_det')
    g['K'] = list(zip(g.SEC_FUNC, g.RUBRO, g.clasif, g.PRODK))
    S = ['MONTO_PIA', 'MONTO_PIM', 'MONTO_CERTIFICADO', 'MONTO_COMPROMETIDO_ANUAL', 'MONTO_COMPROMETIDO'] + [f'dev{m:02d}' for m in range(1, 13)]
    out = g.groupby('K')[S].sum()
    first = g.groupby('K').first()
    for c in [c for c in g.columns if c not in S + ['K']]: out[c] = first[c]
    return out, len(d), anios


# ------------------------------------------------------------------ Tabla de maestros
def es_maestros(path):
    """True si el Excel tiene la cabecera de la Tabla de maestros (sec_func y CONDICION_ESPECIFICA)."""
    try:
        import openpyxl
        ws = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            v = {str(c).strip().lower() for c in row if c is not None}
            if 'sec_func' in v and 'condicion_especifica' in v: return True
            if i > 15: break
    except Exception:
        pass
    return False


def leer_maestros(path):
    import openpyxl
    ws = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    h = next(i for i, r in enumerate(rows[:16]) if {'sec_func', 'condicion_especifica'} <= {str(c).strip().lower() for c in r if c is not None})
    col = {}
    for j, c in enumerate(rows[h]):
        n = str(c or '').strip().lower()
        if n and n not in col: col[n] = j
    need = ['año', 'sec_func', 'uo', 'unidad', 'tipo', 'linea de intervencion', 'dispositivo', 'condicion_especifica', 'tipo_restringido', 'tipo_resumen_ejecutivo']
    falta = [n for n in need if n not in col]
    if falta: sys.exit('La Tabla de maestros no tiene las columnas: ' + ', '.join(falta))
    t = lambda r, n: str(r[col[n]]).strip() if col[n] < len(r) and r[col[n]] is not None else ''
    met, cla = {}, {}
    for r in rows[h + 1:]:
        sf = t(r, 'sec_func')
        if sf.isdigit() and t(r, 'uo'):
            met[(t(r, 'año')[:4], int(sf))] = dict(uo=t(r, 'uo'), unidad=t(r, 'unidad'), tipo=t(r, 'tipo'),
                                                    linea=t(r, 'linea de intervencion'), disp=t(r, 'dispositivo'))
        ce = t(r, 'condicion_especifica').replace('.', '')
        if ce.isdigit() and t(r, 'tipo_resumen_ejecutivo'):
            cla[ce] = dict(habil=t(r, 'tipo_restringido'), tipo_ej=t(r, 'tipo_resumen_ejecutivo'))
    if len(met) < 20 or len(cla) < 20: sys.exit(f'La Tabla de maestros parece incompleta ({len(met)} metas, {len(cla)} clasificadores).')
    return met, cla


def aplicar_maestros(regs, met, cla, anio):
    """Reemplaza UO, unidad, tipo, línea, dispositivo (por meta) y tipo de habilitación y de gasto (por clasificador)."""
    cambios = {}
    for r in regs:
        sf = int(float(r['sf'])); nuevo = dict(met.get((str(anio), sf), {}))
        code = str(r.get('clasif', '')).split(' ')[0].replace('.', '')
        nuevo.update(cla.get(code, {}))
        for k, v in nuevo.items():
            if k in r and v and str(r[k]).strip() != v:
                cambios.setdefault((sf, k, str(r[k]).strip(), v), 0); cambios[(sf, k, str(r[k]).strip(), v)] += 1
                r[k] = v
    return cambios


def maestros_excel(b64, met, cla, anio):
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(b64))); ws = wb['Detalle']
    r = 7
    while ws[f'A{r}'].value not in (None, ''):
        m = met.get((str(anio), int(ws[f'A{r}'].value)))
        if m:
            for c, k in (('E', 'uo'), ('F', 'unidad'), ('G', 'tipo'), ('H', 'linea')):
                if m[k]: ws[f'{c}{r}'] = m[k]
        c2 = cla.get(str(ws[f'K{r}'].value or '').replace('.', ''))
        if c2:
            ws[f'M{r}'] = c2['habil']; ws[f'N{r}'] = c2['tipo_ej']
        r += 1
    wb.calculation.fullCalcOnLoad = True
    bio = io.BytesIO(); wb.save(bio)
    return base64.b64encode(bio.getvalue()).decode()


def segmento(devs, M, cert):
    dc = devs[:M - 1]; w = dc[-3:]; n = sum(v > 0 for v in dc); nw = sum(v > 0 for v in w)
    if nw == 3: return 'A'
    if n >= 3 and nw >= 1: return 'B'
    if n >= 1: return 'C'
    return 'D' if cert > 0 else 'E'


# ------------------------------------------------------------------ actualización de registros
def actualizar_registros(proy, ag, corte, M):
    key = lambda r: (int(r['sf']), r['rubro'][:2], r['clasif'].split(' ')[0], r['tipo_pp'].split(' ')[0])
    idx = {key(r): i for i, r in enumerate(proy)}
    bysf = {}
    for r in proy: bysf.setdefault(int(r['sf']), r)
    nuevos, sin_dato = [], 0
    for K, x in ag.iterrows():
        if K in idx: continue
        base = bysf.get(int(K[0]))
        r = copy.deepcopy(base) if base else {k: (0.0 if isinstance(v, (int, float)) else '') for k, v in proy[0].items()}
        r.update(id=len(proy) + len(nuevos) + 1, rubro=RB.get(K[1], K[1]), gen=GN.get(str(x.GENERICA), str(x.GENERICA_NOMBRE)),
                 clasif=f"{K[2]} {str(x.ESPECIFICA_DET_NOMBRE).strip()}", tipo_pp=f"{K[3]} {str(x.PRODUCTO_PROYECTO_NOMBRE).strip()}",
                 meta=f"{int(K[0]):04d} {str(x.META_NOMBRE).strip()}", sf=int(K[0]), fuente=str(x.FUENTE_FINANCIAMIENTO_NOMBRE).strip(),
                 esp_n=str(x.ESPECIFICA_NOMBRE).strip(), sgd_n=str(x.SUBGENERICA_DET_NOMBRE).strip(), gen_n=str(x.GENERICA_NOMBRE).strip(),
                 act_n=str(x.ACTIVIDAD_ACCION_OBRA_NOMBRE).strip(), actividad=str(x.ACTIVIDAD_ACCION_OBRA_NOMBRE).strip(),
                 cat=CAT.get(int(x.PROGRAMA_PPTO), 'Sin categoría'), prog=0, pgm10=0.0, pg11=0.0, pg12=0.0, p10=0.0,
                 clase='Nuevo registro', senales='Registro nuevo', c_rec=0.0, c_b1=0.0, c_b2=0.0, c_b3=0.0, c_b3n=0.0, h60=0.0, hsc=0.0, hproy=0.0)
        if not base:
            r.update(uo='Sin UO', unidad='Sin unidad', linea='Sin línea', disp='Sin dispositivo', tipo='Sin tipo', habil='Sin tipo', tipo_ej='Sin tipo')
        nuevos.append(r); idx[K] = len(proy) + len(nuevos) - 1
    proy = proy + nuevos
    for K, i in idx.items():
        r = proy[i]
        if K not in ag.index: sin_dato += 1; continue
        x = ag.loc[[K]].iloc[0]
        devs = [float(x[f'dev{m:02d}']) for m in range(1, 13)]
        es = sum(devs[:M - 1]); dcur = devs[M - 1]; pim = float(x.MONTO_PIM)
        r.update(pim=R(pim), pia=R(x.MONTO_PIA), cert=R(x.MONTO_CERTIFICADO), comp=R(x.MONTO_COMPROMETIDO_ANUAL),
                 comp_mes=R(x.MONTO_COMPROMETIDO), dcur=R(dcur), dev_fecha=R(es + dcur), corte=corte, mes_corte=M)
        for m in range(1, M): r[f'd{m:02d}'] = R(devs[m - 1])
        seg = segmento(devs, M, float(x.MONTO_CERTIFICADO)); r['seg'] = SEGN[seg]
        p = max(float(r.get('p10') or 0), dcur); r.update(p10=R(p), p11=0.0, p12=0.0)
        anual = R(es + p)
        for e in ('cons', 'base', 'opt'): r['ivt_' + e] = R(p); r['anual_' + e] = anual; r['saldo_' + e] = R(pim - anual)
        r['pg10'] = R(max(float(r.get('pgm10') or 0), dcur))
        # tope: lo programado no supera el PIM (se recorta lo pendiente, nunca lo ya devengado)
        cap = max(dcur, pim - es); g11, g12 = float(r.get('pg11') or 0), float(r.get('pg12') or 0)
        if r['pg10'] + g11 + g12 > cap + 0.5:
            r['pg10'] = R(max(dcur, min(r['pg10'], cap))); rest = cap - r['pg10']; w = g11 + g12
            r['pg11'], r['pg12'] = (R(rest * g11 / w), R(rest * g12 / w)) if w > 0 else (0.0, 0.0)
        r['ivt_prog'] = R(r['pg10'] + float(r.get('pg11') or 0) + float(r.get('pg12') or 0))
        r['anual_prog'] = R(es + r['ivt_prog']); r['saldo_prog'] = R(pim - r['anual_prog']); r['saldo_fecha'] = R(pim - es - dcur)
        al = []
        if anual > pim + 1: al.append('Exceso sobre PIM')
        if pim >= 50000 and anual < 0.8 * pim and seg != 'E': al.append('Ejecución proyectada < 80%')
        if seg == 'E' and pim > 0: al.append('PIM sin certificar ni devengar')
        if seg == 'D' and float(x.MONTO_CERTIFICADO) - float(x.MONTO_COMPROMETIDO_ANUAL) > 0 and dcur == 0: al.append('Certificado sin compromiso')
        r['alertas'] = '; '.join(al) if al else 'Sin alerta'
    return proy, len(nuevos), sin_dato


# ------------------------------------------------------------------ enlace con el PIA 2027
def enlazar_2027(p27, proy):
    """Recalcula en los registros 2027 los montos 2026 vigentes (PIM, devengado y cierre estimado).
    Enlace: finalidad + clasificador + rubro. Si una clave 2026 tiene varias líneas 2027, el monto se reparte
    según el peso que tenía cada línea; las claves 2026 sin línea 2027 se agregan como 'solo 2026'."""
    K = lambda r: (str(r.get('fin', ''))[:7], str(r['clasif']).split(' ')[0], str(r['rubro'])[:2])
    cur = {}
    for r in proy:
        a = cur.setdefault(K(r), [0.0, 0.0, 0.0, r])
        a[0] += float(r['pim']); a[1] += float(r['dev_fecha']); a[2] += float(r['anual_base'])
    grupos = {}
    for i, r in enumerate(p27):
        if r.get('origen') != '2027': grupos.setdefault(K(r), []).append(i)
    for k, idx in grupos.items():
        pim, dev, est, _ = cur.get(k, [0.0, 0.0, 0.0, None])
        w = [abs(float(p27[i].get('pim26') or 0)) for i in idx]
        if sum(w) == 0: w = [abs(float(p27[i].get('ppto') or 0)) for i in idx]
        if sum(w) == 0: w = [1.0] * len(idx)
        t = sum(w)
        for i, wi in zip(idx, w):
            f = wi / t
            p27[i].update(pim26=R(pim * f), dev26=R(dev * f), est26=R(est * f))
    nid = max([int(r.get('id') or 0) for r in p27] + [0])
    nuevos = 0
    for k, (pim, dev, est, b) in cur.items():
        if k in grupos or (abs(pim) < 0.005 and abs(dev) < 0.005 and abs(est) < 0.005): continue
        nid += 1; nuevos += 1
        p27.append(dict(id=nid, origen='2026', sf=int(b['sf']), fin=k[0], meta=b['meta'], uo=b.get('uo', ''), unidad=b.get('unidad', ''),
                        tipo=b.get('tipo', ''), rubro=b['rubro'], gen=b['gen'], clasif=b['clasif'], esp_n=b.get('esp_n', ''), sgd_n=b.get('sgd_n', ''),
                        tipo_ej=b.get('tipo_ej', ''), habil=b.get('habil', ''), tipo_pp=b.get('tipo_pp', ''), actividad=b.get('actividad', ''),
                        ppto=0.0, pim26=R(pim), dev26=R(dev), est26=R(est)))
        grupos[k] = [len(p27) - 1]
    return p27, nuevos


# ------------------------------------------------------------------ Excel mensualizado
def actualizar_excel(b64, ag, proy, corte_dmy, M, F, siaf=False):
    import openpyxl
    from openpyxl.utils import get_column_letter as L, column_index_from_string as CI
    from openpyxl.formatting.formatting import ConditionalFormattingList
    wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(b64))); ws = wb['Detalle']
    last0 = 6
    while ws[f'A{last0 + 1}'].value not in (None, ''): last0 += 1
    num = lambda c: float(ws[c].value or 0) if not str(ws[c].value).startswith('=') else 0.0
    DEVC = [L(CI('AT') + m) for m in range(12)]
    vistos = set()
    for r in range(7, last0 + 1):
        K = (int(ws[f'A{r}'].value), str(ws[f'I{r}'].value)[:2], str(ws[f'K{r}'].value), str(ws[f'C{r}'].value).split(' ')[0])
        vistos.add(K)
        if K not in ag.index: continue
        x = ag.loc[[K]].iloc[0]
        pim0 = num(f'O{r}') + sum(num(f'{L(c)}{r}') for c in range(CI('P'), CI('AB') + 1))
        cer0 = sum(num(f'{L(c)}{r}') for c in range(CI('AE'), CI('AQ') + 1))
        ws[f'AB{r}'] = R(num(f'AB{r}') + float(x.MONTO_PIM) - pim0)
        ws[f'AQ{r}'] = R(num(f'AQ{r}') + float(x.MONTO_CERTIFICADO) - cer0)
        ws[f'AS{r}'] = R(x.MONTO_COMPROMETIDO_ANUAL)
        for m, c in enumerate(DEVC): ws[f'{c}{r}'] = R(x[f'dev{m + 1:02d}'])
    pk = {(int(p['sf']), p['rubro'][:2], p['clasif'].split(' ')[0], p['tipo_pp'].split(' ')[0]): p for p in proy}
    nuevos = [K for K in ag.index if K not in vistos]
    for n, K in enumerate(nuevos):
        r = last0 + 1 + n; x = ag.loc[[K]].iloc[0]; z = pk.get(K, {})
        for c in range(1, ws.max_column + 1):
            s = ws.cell(last0, c); t = ws.cell(r, c); t._style = copy.copy(s._style)
            t.value = re.sub(rf'(?<=[A-Z]){last0}\b', str(r), s.value) if isinstance(s.value, str) and s.value.startswith('=') else 0
        vals = dict(A=int(K[0]), B=z.get('meta', ''), C=z.get('tipo_pp', K[3]), D=z.get('cat', ''), E=z.get('uo', ''), F=z.get('unidad', ''),
                    G=z.get('tipo', ''), H=z.get('linea', ''), I=RB.get(K[1], K[1]), J=z.get('gen', ''), K=K[2],
                    L=str(x.ESPECIFICA_DET_NOMBRE).strip(), M=z.get('habil', ''), N=z.get('tipo_ej', ''), O=R(x.MONTO_PIA),
                    AA=R(x.MONTO_PIM - x.MONTO_PIA), AQ=R(x.MONTO_CERTIFICADO), AS=R(x.MONTO_COMPROMETIDO_ANUAL),
                    BH=R(z.get('pgm10', 0)) if z.get('prog') == 1 else 0, BP='Registro nuevo')
        for c, v in vals.items(): ws[f'{c}{r}'] = v
        for m, c in enumerate(DEVC): ws[f'{c}{r}'] = R(x[f'dev{m + 1:02d}'])
    last = last0 + len(nuevos)
    if last != last0:
        pat = re.compile(rf'(\$?[A-Z]{{1,3}}\$?){last0}\b')
        for sh in wb:
            for row in sh.iter_rows():
                for c in row:
                    if isinstance(c.value, str) and c.value.startswith('=') and str(last0) in c.value and (sh.title != 'Detalle' or c.row == 6):
                        c.value = pat.sub(rf'\g<1>{last}', c.value)
        ws.auto_filter.ref = f'A5:{L(ws.max_column)}{last}'
        rules = [(str(g.sqref), g.rules) for g in ws.conditional_formatting]
        ws.conditional_formatting = ConditionalFormattingList()
        for sq, rl in rules:
            for rule in rl: ws.conditional_formatting.add(sq.replace(str(last0), str(last)), rule)
    ws['A2'] = re.sub(r'Corte \d{2}/\d{2}/\d{4}', f'Corte {corte_dmy}', str(ws['A2'].value))
    corta = f'ReporteGasto SIAF al {corte_dmy[:5]}' if siaf else f'Datos Abiertos MEF (gasto diario) al {corte_dmy[:5]}'
    larga = f'ReporteGasto SIAF al {corte_dmy}' if siaf else f'Datos Abiertos MEF – gasto diario al {corte_dmy}'
    ws['A2'] = re.sub(r'(ReporteGasto SIAF|Datos Abiertos MEF \(gasto diario\)) al \d{2}/\d{2}', corta, str(ws['A2'].value))
    n = wb['Notas']; n['B2'] = corte_dmy
    n['B3'] = re.sub(r'(ReporteGasto SIAF|Datos Abiertos MEF – gasto diario) al \d{2}/\d{2}/\d{4}', larga, str(n['B3'].value))
    n['B5'] = (M - 1 + F) / 12
    wb.calculation.fullCalcOnLoad = True
    bio = io.BytesIO(); wb.save(bio)
    return base64.b64encode(bio.getvalue()).decode(), len(nuevos)


if __name__ == '__main__':
    a = argparse.ArgumentParser()
    a.add_argument('--csv', help='gasto diario de Datos Abiertos MEF'); a.add_argument('--rg', help='ReporteGasto del SIAF (.xls/.xlsx)')
    a.add_argument('--corte', help='AAAA-MM-DD (obligatorio con --csv o --rg)')
    a.add_argument('--maestros', help='Tabla de maestros (.xlsx): reasigna UO, unidad, tipo, línea y tipo de gasto')
    a.add_argument('--detectar', help='imprime "maestros" o "reportegasto" según el tipo de archivo y termina')
    a.add_argument('--bin', default=os.path.join(os.path.dirname(__file__), '..', 'datos', 'datos.bin'))
    a.add_argument('--anio', type=int, default=2026)
    a.add_argument('--mef-publicado', default='', help='fecha y hora de publicación del archivo del MEF')
    x = a.parse_args()
    if x.detectar:
        print('maestros' if es_maestros(x.detectar) else 'reportegasto'); sys.exit(0)
    clave = (os.environ.get('TABLERO_CLAVE') or '').strip() or sys.exit('Falta la variable TABLERO_CLAVE')
    p = descifrar(open(x.bin, 'rb').read(), clave)
    if x.maestros:
        met, cla = leer_maestros(x.maestros)
        cambios = aplicar_maestros(p['proy'], met, cla, x.anio)
        c27 = aplicar_maestros(p.get('p2027', []), met, cla, x.anio + 1) if any(k[0] == str(x.anio + 1) for k in met) else {}
        p['excel']['b64'] = maestros_excel(p['excel']['b64'], met, cla, x.anio)
        p['maestros_actualizado'] = pd.Timestamp.now(tz='America/Lima').strftime('%Y-%m-%dT%H:%M')
        open(x.bin, 'wb').write(cifrar(p, clave))
        print(f'Tabla de maestros: {len(met)} metas y {len(cla)} clasificadores leídos.')
        if not cambios and not c27: print('Ningún registro cambió: el tablero ya coincidía con la tabla.')
        for (sf, k, de, a_), n in sorted(cambios.items()): print(f'  meta {sf:04d} · {k}: «{de}» → «{a_}» ({n} registros)')
        for (sf, k, de, a_), n in sorted(c27.items()): print(f'  2027 meta {sf:04d} · {k}: «{de}» → «{a_}» ({n} líneas)')
        sys.exit(0)
    if not x.corte: sys.exit('Falta --corte')
    corte = pd.Timestamp(x.corte)
    if corte.year != x.anio: sys.exit(f'Corte {x.corte} fuera del año {x.anio}: no se actualiza.')
    M = corte.month; F = corte.day / corte.days_in_month
    if bool(x.csv) == bool(x.rg): sys.exit('Indique --csv (MEF) o --rg (ReporteGasto), uno de los dos.')
    T = lambda s: round(s / 1e6, 2)
    if x.rg:
        ag, nfil, anios = leer_rg(x.rg)
        if anios != {x.anio}: sys.exit(f'El ReporteGasto es del año {sorted(anios)}, no de {x.anio}.')
        fuente = 'SIAF'
    else:
        d = leer_csv(x.csv); ag = agregar(d); nfil = len(d); fuente = 'MEF'
    print(f'{"ReporteGasto SIAF" if x.rg else "CSV MEF"}: {nfil} filas IPD · PIM {T(ag.MONTO_PIM.sum())} · cert {T(ag.MONTO_CERTIFICADO.sum())} · '
          f'comp {T(ag.MONTO_COMPROMETIDO_ANUAL.sum())} · dev {T(ag[[f"dev{m:02d}" for m in range(1, 13)]].sum().sum())} (millones)')
    # control: el corte no puede retroceder ni el devengado bajar
    dev_prev = sum(float(r['dev_fecha']) for r in p['proy']); dev_new = float(ag[[f'dev{m:02d}' for m in range(1, M + 1)]].sum().sum())
    if pd.Timestamp(p['corte']) > corte:
        # caso normal cuando ya se subió un ReporteGasto más reciente que el archivo del MEF: no es un error
        print(f'El tablero ya tiene datos al {p["corte"]} ({p.get("fuente", "MEF")}), más recientes que {x.corte}: no se actualiza.'); sys.exit(0)
    if dev_new < dev_prev * 0.98: sys.exit(f'El devengado del archivo ({T(dev_new)}) es menor que el publicado ({T(dev_prev)}): revisar antes de actualizar.')
    proy, nn, sd = actualizar_registros(p['proy'], ag, x.corte, M)
    b64, nx = actualizar_excel(p['excel']['b64'], ag, proy, corte.strftime('%d/%m/%Y'), M, F, siaf=bool(x.rg))
    p.update(corte=x.corte, proy=proy, fuente=fuente); p['excel']['b64'] = b64
    from datetime import datetime
    from zoneinfo import ZoneInfo
    p['actualizado'] = datetime.now(ZoneInfo('America/Lima')).strftime('%Y-%m-%dT%H:%M')
    if x.mef_publicado:
        try: p['mef_publicado'] = pd.Timestamp(x.mef_publicado).tz_convert('America/Lima').strftime('%Y-%m-%dT%H:%M')
        except Exception: p['mef_publicado'] = x.mef_publicado
    p['p2027'], n27 = enlazar_2027(p.get('p2027', []), proy)
    print(f'Enlace 2026-2027: {len(p["p2027"])} líneas ({n27} nuevas solo 2026)')
    open(x.bin, 'wb').write(cifrar(p, clave))
    s = lambda k: T(sum(float(r[k]) for r in proy))
    print(f'OK corte {x.corte} ({fuente}): {len(proy)} registros ({nn} nuevos, {sd} sin fila en el archivo) · PIM {s("pim")} · cert {s("cert")} · '
          f'comp {s("comp")} · dev {s("dev_fecha")} · estimada {s("anual_base")} · programada {s("anual_prog")} · Excel +{nx} filas')
    with open(os.path.join(os.path.dirname(x.bin), 'historial.csv'), 'a') as h:
        h.write(f'{x.corte},{len(proy)},{s("pim")},{s("cert")},{s("comp")},{s("dev_fecha")}\n')
