# Prueba del API de Datos Abiertos MEF (CKAN datastore_search) frente al CSV completo.
import json, sys, time, urllib.request, urllib.parse
B = 'https://api.datosabiertos.mef.gob.pe/DatosAbiertos/v1/'
RID = '615644aa-ef73-4358-b4e0-0c20931632f3'
out = []
def log(*a):
    s = ' '.join(str(x) for x in a); print(s); out.append(s)
def get(action, **p):
    q = urllib.parse.urlencode({k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in p.items()})
    url = B + action + ('?' + q if q else '')
    t = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'tablero-ipd'}), timeout=180) as r:
            body = r.read(); hdr = dict(r.headers)
    except Exception as e:
        log('ERROR', action, p, repr(e)[:400]); return None, None
    log(f'{action} {json.dumps(p)[:200]} -> {len(body)} bytes en {time.time()-t:.1f}s')
    log('respuesta:', body[:700].decode('utf-8','replace'))
    try: return json.loads(body), hdr
    except Exception: log('No es JSON:', body[:300]); return None, hdr
import traceback
try:
    j, h = get('resource_show', id=RID)
    if j: r = j.get('result', {}); log('resource:', r.get('name'), '| url:', r.get('url'), '| last_modified:', r.get('last_modified'), '| metadata_modified:', r.get('metadata_modified'), '| datastore_active:', r.get('datastore_active'))
    j, h = get('datastore_search', resource_id=RID, limit=1)
    if not j: raise SystemExit
    res = j['result']; log('total registros:', res.get('total')); log('campos:', [f['id'] + ':' + f.get('type', '') for f in res['fields']])
    log('primer registro:', json.dumps(res['records'][:1], ensure_ascii=False)[:1500])
    fids = [f['id'] for f in res['fields']]
    pl = next((f for f in fids if f.upper() == 'PLIEGO'), None); se = next((f for f in fids if f.upper() == 'SEC_EJEC'), None)
    log('campo pliego:', pl, '| campo sec_ejec:', se)
    best = None
    for flt in [{pl: '342', se: '994'}, {pl: 342, se: 994}, {pl: '342'}, {pl: 342}]:
        if None in flt: continue
        j, h = get('datastore_search', resource_id=RID, limit=1, filters=flt)
        if j and j.get('success'):
            t = j['result'].get('total'); log('filtro', flt, 'total', t)
            if t and best is None: best = flt
    if best is None: log('Ningún filtro devolvió filas.'); 
    else:
        recs, off, lim = [], 0, 32000
        while True:
            j, h = get('datastore_search', resource_id=RID, limit=lim, offset=off, filters=best)
            if not j: break
            rr = j['result']['records']; recs += rr
            if len(rr) < lim: break
            off += lim
        log('filas IPD bajadas:', len(recs))
        import pandas as pd
        d = pd.DataFrame(recs); d.to_csv('/tmp/api_ipd.csv', index=False)
        for c in ['MONTO_PIA', 'MONTO_PIM', 'MONTO_CERTIFICADO', 'MONTO_COMPROMETIDO_ANUAL', 'MONTO_DEVENGADO']:
            cc = next((x for x in d.columns if x.upper() == c), None)
            if cc: log('API', c, round(pd.to_numeric(d[cc], errors='coerce').sum(), 2))
        for c in ['ANO_EJE', 'MES_EJE', 'SEC_EJEC']:
            cc = next((x for x in d.columns if x.upper() == c), None)
            if cc: log('API', c, d[cc].astype(str).value_counts().sort_index().to_dict())
except SystemExit:
    pass
except Exception:
    log('EXCEPCION', traceback.format_exc()[-1500:])
finally:
    open('prueba/resultado_api.txt', 'w').write('\n'.join(out) + '\n')
