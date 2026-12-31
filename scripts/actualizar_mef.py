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
        # tope: ni la estimación ni lo programado del mes superan lo que queda del PIM (nunca menos que lo ya devengado)
        cap = max(dcur, pim - es)
        p = max(dcur, min(float(r.get('p10') or 0), cap)); r.update(p10=R(p), p11=0.0, p12=0.0)
        r['pgm10'] = R(min(float(r.get('pgm10') or 0), cap))
        anual = R(es + p)
        for e in ('cons', 'base', 'opt'): r['ivt_' + e] = R(p); r['anual_' + e] = anual; r['saldo_' + e] = R(pim - anual)
        r['pg10'] = R(max(float(r.get('pgm10') or 0), dcur))
        # tope: lo programado no supera el PIM (se recorta lo pendiente, nunca lo ya devengado)
        g11, g12 = (float(r.get('pg11') or 0), float(r.get('pg12') or 0)) if M < 12 else (0.0, 0.0)
        if r['pg10'] + g11 + g12 > cap + 0.5:
            r['pg10'] = R(max(dcur, min(r['pg10'], cap))); rest = cap - r['pg10']; w = g11 + g12
            r['pg11'], r['pg12'] = (R(rest * g11 / w), R(rest * g12 / w)) if w > 0 else (0.0, 0.0)
        if M == 12: r['pg11'] = r['pg12'] = 0.0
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


# ------------------------------------------------------------------ año nuevo (2027 en adelante)
def devs_mes(r):
    """Devengado de los 12 meses de un registro (los meses anteriores al corte, más el mes del corte)."""
    mc = int(float(r.get('mes_corte') or 12))
    v = [float(r.get(f'd{m:02d}') or 0) for m in range(1, 13)]
    v[mc - 1] = float(r.get('dcur') or 0)
    for m in range(mc, 12): v[m] = 0.0
    return v


def pesos_ritmo(base):
    """Ritmo mensual del año anterior, en porcentaje, por finalidad+clasificador+rubro, por genérica y global."""
    K = lambda r: (str(r.get('fin', ''))[:7], str(r['clasif']).split(' ')[0], str(r['rubro'])[:2])
    acc, gen, tot = {}, {}, [0.0] * 12
    for r in base:
        v = [max(x, 0.0) for x in devs_mes(r)]
        for d, k in ((acc, K(r)), (gen, str(r['gen'])[:3])):
            a = d.setdefault(k, [0.0] * 12)
            for m in range(12): a[m] += v[m]
        for m in range(12): tot[m] += v[m]
    norm = lambda a: [x / sum(a) for x in a] if sum(a) > 0 else None
    return ({k: norm(a) for k, a in acc.items()}, {k: norm(a) for k, a in gen.items()}, norm(tot) or [1 / 12] * 12)


def construir_anio(ag, prev, p27, base, anio, corte, M):
    """Registros del año nuevo a partir de su ejecución. La programación reparte el PIM con el ritmo mensual del año
    anterior (en %), de la misma finalidad+clasificador+rubro; si no hay, el de su genérica; si no, el total.
    La proyección estimada aplica a esa programación el ritmo de avance del año (devengado frente a lo programado).
    Ninguna proyección supera el PIM."""
    wk, wg, wt = pesos_ritmo(base)
    K3 = lambda fin, cl, rb: (str(fin)[:7], cl, rb)
    porkey = {(int(r['sf']), r['rubro'][:2], r['clasif'].split(' ')[0], r['tipo_pp'].split(' ')[0]): r for r in prev}
    p27k, p27sf = {}, {}
    for r in p27:
        if r.get('origen') == '2026': continue
        p27k.setdefault((int(float(r['sf'])), str(r['rubro'])[:2], str(r['clasif']).split(' ')[0]), r)
        p27sf.setdefault(int(float(r['sf'])), r)
    b_fin, b_cl = {}, {}
    for r in base:
        b_fin.setdefault(str(r.get('fin', ''))[:7], r); b_cl.setdefault(str(r['clasif']).split(' ')[0], r)
    out, nid = [], max([int(float(r.get('id') or 0)) for r in prev] + [0])
    for K, x in ag.iterrows():
        sf, rb, cl, pk = int(K[0]), K[1], K[2], K[3]
        fin = str(x.FINALIDAD).strip().split('.')[0].zfill(7)
        old = porkey.get(K)
        if old: r = {k: v for k, v in old.items()}
        else:
            nid += 1
            m27 = p27k.get((sf, rb, cl)) or p27sf.get(sf) or {}
            bf, bc = b_fin.get(fin, {}), b_cl.get(cl, {})
            r = dict(id=nid, uo=m27.get('uo') or bf.get('uo') or 'Sin UO', unidad=m27.get('unidad') or bf.get('unidad') or 'Sin unidad',
                     tipo=m27.get('tipo') or bf.get('tipo') or 'Sin tipo', linea=bf.get('linea') or 'Sin línea', disp=bf.get('disp') or 'Sin dispositivo',
                     habil=m27.get('habil') or bc.get('habil') or 'Sin tipo', tipo_ej=m27.get('tipo_ej') or bc.get('tipo_ej') or 'Sin tipo')
        w = wk.get(K3(fin, cl, rb)); src = 'misma meta y clasificador'
        if not w: w = wg.get(GN.get(str(x.GENERICA), '')[:3]); src = 'su genérica'
        if not w: w = wt; src = 'total del año anterior'
        devs = [float(x[f'dev{m:02d}']) for m in range(1, 13)]
        es, dcur, pim = sum(devs[:M - 1]), devs[M - 1], float(x.MONTO_PIM)
        cap = max(dcur, pim - es)
        # programada: el PIM repartido con el ritmo; el mes en curso nunca por debajo de lo ya devengado
        pgm = pim * w[M - 1]; fut = [pim * w[m] for m in range(M, 12)]
        pgv = [max(pgm, dcur)] + fut
        if sum(pgv) > cap and sum(fut) > 0:
            f = max(cap - pgv[0], 0) / sum(fut); pgv = [pgv[0]] + [v * f for v in fut]
        if sum(pgv) > cap: pgv = [cap] + [0.0] * len(fut)
        # estimada: misma forma, al ritmo de avance real del año (entre 50% y 100% de lo programado)
        prog_hasta = pim * sum(w[:M - 1]); avance = min(1.0, max(0.5, es / prog_hasta)) if prog_hasta > 0 and M > 1 else 1.0
        pe = [max(pgm * avance, dcur)] + [v * avance for v in fut]
        if sum(pe) > cap: k = max(cap - pe[0], 0) / max(sum(pe[1:]), 1e-9); pe = [min(pe[0], cap)] + [v * k for v in pe[1:]]
        ib = sum(pe); ic = max(dcur, ib * 0.9); io_ = min(cap, max(ib, sum(pgv)))
        seg = segmento(devs, M, float(x.MONTO_CERTIFICADO))
        r.update(corte=corte, mes_corte=M, sf=sf, fin=fin, rubro=RB.get(rb, rb), gen=GN.get(str(x.GENERICA), str(x.GENERICA_NOMBRE)),
                 clasif=f"{cl} {str(x.ESPECIFICA_DET_NOMBRE).strip()}", tipo_pp=f"{pk} {str(x.PRODUCTO_PROYECTO_NOMBRE).strip()}",
                 meta=f"{sf:04d} {str(x.META_NOMBRE).strip()}", meta_n=str(int(x.META)) if str(x.META).strip().isdigit() else '',
                 fuente=str(x.FUENTE_FINANCIAMIENTO_NOMBRE).strip(), esp_n=str(x.ESPECIFICA_NOMBRE).strip(), sgd_n=str(x.SUBGENERICA_DET_NOMBRE).strip(),
                 gen_n=str(x.GENERICA_NOMBRE).strip(), act_n=str(x.ACTIVIDAD_ACCION_OBRA_NOMBRE).strip(), actividad=str(x.ACTIVIDAD_ACCION_OBRA_NOMBRE).strip(),
                 fin_n=str(x.META_NOMBRE).strip(), cat=CAT.get(int(x.PROGRAMA_PPTO), 'Sin categoría'),
                 pia=R(x.MONTO_PIA), pim=R(pim), cert=R(x.MONTO_CERTIFICADO), comp=R(x.MONTO_COMPROMETIDO_ANUAL), comp_mes=R(x.MONTO_COMPROMETIDO),
                 dcur=R(dcur), dev_fecha=R(es + dcur), saldo_fecha=R(pim - es - dcur), seg=SEGN[seg],
                 prog=1, prog_src=src, pgm10=R(min(pgm, cap)), pg10=R(pgv[0]), pg11=R(pgv[1]) if len(pgv) > 1 else 0.0, pg12=R(pgv[2]) if len(pgv) > 2 else 0.0,
                 pgv=[R(v) for v in pgv], pe=[R(v) for v in pe], p10=R(pe[0]), p11=R(pe[1]) if len(pe) > 1 else 0.0, p12=R(pe[2]) if len(pe) > 2 else 0.0,
                 ivt_prog=R(sum(pgv)), ivt_base=R(ib), ivt_cons=R(ic), ivt_opt=R(io_), clase='Año en curso', senales='',
                 c_rec=0.0, c_b1=0.0, c_b2=0.0, c_b3=0.0, c_b3n=0.0, h60=0.0, hsc=0.0, hproy=0.0)
        for m in range(1, 13): r[f'd{m:02d}'] = R(devs[m - 1]) if m < M else 0.0
        for e, t in (('prog', sum(pgv)), ('base', ib), ('cons', ic), ('opt', io_)):
            r['anual_' + e] = R(es + t); r['saldo_' + e] = R(pim - es - t)
        an = es + ib; al = []
        if an > pim + 1: al.append('Exceso sobre PIM')
        if pim >= 50000 and an < 0.8 * pim and seg != 'E' and M >= 10: al.append('Ejecución proyectada < 80%')
        if seg == 'E' and pim > 0 and M >= 3: al.append('PIM sin certificar ni devengar')
        if seg == 'D' and float(x.MONTO_CERTIFICADO) - float(x.MONTO_COMPROMETIDO_ANUAL) > 0 and dcur == 0: al.append('Certificado sin compromiso')
        r['alertas'] = '; '.join(al) if al else 'Sin alerta'
        out.append(r)
    vistos = {(int(r['sf']), r['rubro'][:2], r['clasif'].split(' ')[0], r['tipo_pp'].split(' ')[0]) for r in out}
    out += [r for k, r in porkey.items() if k not in vistos]   # registros que el archivo ya no trae: se conservan
    return out


def excel_anio(proy, anio, corte_dmy):
    """Excel mensualizado del año nuevo: una fila por registro, con devengado y programación por mes."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter as L
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = 'Detalle'
    MES = ['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun', 'Jul', 'Ago', 'Set', 'Oct', 'Nov', 'Dic']
    ws['A1'] = f'PRESUPUESTO IPD {anio} MENSUALIZADO – Pliego 342, UE 001'; ws['A1'].font = Font(bold=True, size=13)
    ws['A2'] = f'Corte {corte_dmy}. Programación: PIM repartido con el ritmo mensual del año anterior (%). Montos en S/.'
    cab = ['Sec. func.', 'Meta', 'Producto/proyecto', 'Categoría', 'UO', 'Unidad', 'Tipo', 'Línea', 'Rubro', 'Genérica', 'Clasificador',
           'Tipo de habilitación', 'Tipo de gasto', 'PIA', 'PIM', 'Certificado', 'Compromiso anual', 'Devengado a la fecha', 'Saldo PIM'] + \
          [f'Dev. {m}' for m in MES] + [f'Prog. {m}' for m in MES] + ['Cierre programado', 'Cierre estimado']
    for j, h in enumerate(cab, 1):
        c = ws.cell(4, j, h); c.font = Font(bold=True, color='FFFFFF'); c.fill = PatternFill('solid', fgColor='CB2F1D')
        c.alignment = Alignment(wrap_text=True, vertical='center')
    M = int(proy[0]['mes_corte']) if proy else 1
    for i, r in enumerate(sorted(proy, key=lambda r: (int(r['sf']), r['clasif'])), 5):
        devs = devs_mes(r); prog = [devs[m] for m in range(M - 1)] + list(r.get('pgv') or []); prog += [0.0] * (12 - len(prog))
        fila = [int(r['sf']), r['meta'], r['tipo_pp'], r['cat'], r['uo'], r['unidad'], r['tipo'], r['linea'], r['rubro'], r['gen'], r['clasif'],
                r['habil'], r['tipo_ej'], r['pia'], r['pim'], r['cert'], r['comp'], r['dev_fecha'], R(float(r['pim']) - float(r['dev_fecha']))] + \
               devs + prog + [r['anual_prog'], r['anual_base']]
        for j, v in enumerate(fila, 1):
            c = ws.cell(i, j, v)
            if j >= 14: c.number_format = '#,##0.00'
    ws.freeze_panes = 'C5'; ws.auto_filter.ref = f'A4:{L(len(cab))}{max(5, 4 + len(proy))}'
    for j in range(1, len(cab) + 1): ws.column_dimensions[L(j)].width = 14 if j >= 14 else (38 if j in (2, 3, 11) else 16)
    n = wb.create_sheet('Notas'); n['A1'] = 'Corte'; n['B1'] = corte_dmy; n['A2'] = 'Fuente'; n['B2'] = 'SIAF / Datos Abiertos MEF'
    bio = io.BytesIO(); wb.save(bio)
    return base64.b64encode(bio.getvalue()).decode()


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


def descifrar_archivo(path, clave, outdir):
    """Descifra un archivo .ipdx (cifrado en el navegador por el botón ⬆ Actualizar) y devuelve la ruta del original."""
    b = open(path, 'rb').read()
    if b[:4] != b'IPDF': sys.exit('El archivo no es un .ipdx del tablero.')
    it = struct.unpack('>I', b[4:8])[0]; salt, iv = b[8:24], b[24:36]
    k = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=it).derive(clave.encode())
    try:
        d = gzip.decompress(AESGCM(k).decrypt(iv, b[36:], None))
    except Exception:
        sys.exit('No se pudo descifrar el .ipdx: se cifró con otra contraseña.')
    n = struct.unpack('>H', d[:2])[0]; nombre = os.path.basename(d[2:2 + n].decode('utf-8')) or 'archivo.xls'
    os.makedirs(outdir, exist_ok=True); out = os.path.join(outdir, nombre)
    open(out, 'wb').write(d[2 + n:]); return out


if __name__ == '__main__':
    a = argparse.ArgumentParser()
    a.add_argument('--csv', help='gasto diario de Datos Abiertos MEF'); a.add_argument('--rg', help='ReporteGasto del SIAF (.xls/.xlsx)')
    a.add_argument('--corte', help='AAAA-MM-DD (obligatorio con --csv o --rg)')
    a.add_argument('--maestros', help='Tabla de maestros (.xlsx): reasigna UO, unidad, tipo, línea y tipo de gasto')
    a.add_argument('--detectar', help='imprime "maestros" o "reportegasto" según el tipo de archivo y termina')
    a.add_argument('--descifrar-archivo', help='descifra un .ipdx subido a entrada/ e imprime la ruta del original')
    a.add_argument('--salida', default='/tmp/entrada', help='carpeta donde se escribe el archivo descifrado')
    a.add_argument('--bin', default=os.path.join(os.path.dirname(__file__), '..', 'datos', 'datos.bin'))
    a.add_argument('--anio', type=int, help='año del archivo del MEF (con --rg se toma del archivo)')
    a.add_argument('--mef-publicado', default='', help='fecha y hora de publicación del archivo del MEF')
    x = a.parse_args()
    if x.descifrar_archivo:
        clave = (os.environ.get('TABLERO_CLAVE') or '').strip() or sys.exit('Falta la variable TABLERO_CLAVE')
        print(descifrar_archivo(x.descifrar_archivo, clave, x.salida)); sys.exit(0)
    if x.detectar:
        print('maestros' if es_maestros(x.detectar) else 'reportegasto'); sys.exit(0)
    clave = (os.environ.get('TABLERO_CLAVE') or '').strip() or sys.exit('Falta la variable TABLERO_CLAVE')
    p = descifrar(open(x.bin, 'rb').read(), clave)
    activo = int(p.get('anio') or 2026); p.setdefault('hist', {})
    from datetime import datetime
    from zoneinfo import ZoneInfo
    ahora = datetime.now(ZoneInfo('America/Lima')).strftime('%Y-%m-%dT%H:%M')

    if x.maestros:
        met, cla = leer_maestros(x.maestros)
        cambios = aplicar_maestros(p['proy'], met, cla, activo)
        c27 = aplicar_maestros(p.get('p2027', []), met, cla, activo + 1) if activo == 2026 and any(k[0] == str(activo + 1) for k in met) else {}
        if activo == 2026: p['excel']['b64'] = maestros_excel(p['excel']['b64'], met, cla, activo)
        else: p['excel'] = dict(p['excel'], b64=excel_anio(p['proy'], activo, pd.Timestamp(p['corte']).strftime('%d/%m/%Y')))
        p['maestros_actualizado'] = ahora
        open(x.bin, 'wb').write(cifrar(p, clave))
        print(f'Tabla de maestros: {len(met)} metas y {len(cla)} clasificadores leídos; se aplicó al año {activo}.')
        if not any(k[0] == str(activo) for k in met): print(f'Atención: la tabla no tiene metas del año {activo}; solo se aplicaron los clasificadores.')
        if not cambios and not c27: print('Ningún registro cambió: el tablero ya coincidía con la tabla.')
        for (sf, k, de, a_), n in sorted(cambios.items()): print(f'  meta {sf:04d} · {k}: «{de}» → «{a_}» ({n} registros)')
        for (sf, k, de, a_), n in sorted(c27.items()): print(f'  {activo + 1} meta {sf:04d} · {k}: «{de}» → «{a_}» ({n} líneas)')
        sys.exit(0)

    if bool(x.csv) == bool(x.rg): sys.exit('Indique --csv (MEF) o --rg (ReporteGasto), uno de los dos.')
    if not x.corte: sys.exit('Falta --corte')
    T = lambda s: round(s / 1e6, 2)
    if x.rg:
        ag, nfil, anios = leer_rg(x.rg)
        if len(anios) != 1: sys.exit(f'El ReporteGasto mezcla años {sorted(anios)}: descargue un solo año.')
        Y = anios.pop(); fuente = 'SIAF'
    else:
        Y = x.anio or activo
        d = leer_csv(x.csv); ag = agregar(d); nfil = len(d); fuente = 'MEF'
    corte = min(pd.Timestamp(x.corte), pd.Timestamp(f'{Y}-12-31'))
    if corte.year < Y:
        print(f'El archivo {Y} todavía no trae ejecución de {Y} (corte {corte.date()}): no se actualiza.'); sys.exit(0)
    sc = corte.strftime('%Y-%m-%d'); M = corte.month; F = corte.day / corte.days_in_month
    print(f'{"ReporteGasto SIAF" if x.rg else "CSV MEF"} {Y}: {nfil} filas IPD · PIM {T(ag.MONTO_PIM.sum())} · cert {T(ag.MONTO_CERTIFICADO.sum())} · '
          f'comp {T(ag.MONTO_COMPROMETIDO_ANUAL.sum())} · dev {T(ag[[f"dev{m:02d}" for m in range(1, 13)]].sum().sum())} (millones)')

    nuevo_anio = False
    if Y == activo + 1:
        # primer archivo del año nuevo: el año anterior queda guardado tal como está y el tablero pasa al año nuevo
        p['hist'][str(activo)] = {k: p.get(k) for k in ('proy', 'excel', 'corte', 'fuente', 'actualizado', 'mef_publicado')}
        p.update(anio=Y, proy=[], corte=f'{Y}-01-01'); p.pop('mef_publicado', None); activo = Y; nuevo_anio = True
        print(f'Cambio de año: {Y - 1} queda guardado con corte {p["hist"][str(Y - 1)]["corte"]}; el tablero pasa a {Y}.')
    if Y == activo: blk = p
    elif str(Y) in p['hist']: blk = p['hist'][str(Y)]
    else: sys.exit(f'El archivo es del año {Y}; el tablero tiene {activo} y {sorted(p["hist"])}.')

    if not nuevo_anio:
        dev_prev = sum(float(r['dev_fecha']) for r in blk['proy']); dev_new = float(ag[[f'dev{m:02d}' for m in range(1, M + 1)]].sum().sum())
        if pd.Timestamp(blk['corte']) > corte:
            # caso normal cuando ya se subió un ReporteGasto más reciente que el archivo del MEF: no es un error
            print(f'El tablero ya tiene datos {Y} al {blk["corte"]} ({blk.get("fuente", "MEF")}), más recientes que {sc}: no se actualiza.'); sys.exit(0)
        if dev_new < dev_prev * 0.98: sys.exit(f'El devengado del archivo ({T(dev_new)}) es menor que el publicado ({T(dev_prev)}): revisar antes de actualizar.')

    if Y == 2026:
        proy, nn, sd = actualizar_registros(blk['proy'], ag, sc, M)
        b64, nx = actualizar_excel(blk['excel']['b64'], ag, proy, corte.strftime('%d/%m/%Y'), M, F, siaf=bool(x.rg))
        blk['excel']['b64'] = b64
        p['p2027'], n27 = enlazar_2027(p.get('p2027', []), proy)
        print(f'Enlace 2026-2027: {len(p["p2027"])} líneas ({n27} nuevas solo 2026)')
    else:
        base = (p['hist'].get(str(Y - 1)) or {}).get('proy') or []
        n0 = len(blk['proy'])
        proy = construir_anio(ag, blk['proy'], p.get('p2027', []) if Y == 2027 else [], base, Y, sc, M)
        nn, sd, nx = max(len(proy) - n0, 0), 0, len(proy)
        blk['excel'] = {'b64': excel_anio(proy, Y, corte.strftime('%d/%m/%Y')), 'nombre': f'Presupuesto ipd {Y} mensualizado.xlsx'}
    blk.update(corte=sc, proy=proy, fuente=fuente, actualizado=ahora)
    if x.mef_publicado:
        try: blk['mef_publicado'] = pd.Timestamp(x.mef_publicado).tz_convert('America/Lima').strftime('%Y-%m-%dT%H:%M')
        except Exception: blk['mef_publicado'] = x.mef_publicado
    open(x.bin, 'wb').write(cifrar(p, clave))
    s = lambda k: T(sum(float(r[k]) for r in proy))
    print(f'OK {Y} corte {sc} ({fuente}): {len(proy)} registros ({nn} nuevos, {sd} sin fila en el archivo) · PIM {s("pim")} · cert {s("cert")} · '
          f'comp {s("comp")} · dev {s("dev_fecha")} · estimada {s("anual_base")} · programada {s("anual_prog")} · Excel {nx} filas')
    with open(os.path.join(os.path.dirname(x.bin), 'historial.csv'), 'a') as h:
        h.write(f'{sc},{len(proy)},{s("pim")},{s("cert")},{s("comp")},{s("dev_fecha")}\n')
