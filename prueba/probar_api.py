import json, urllib.request, urllib.parse, time
B = 'https://api.datosabiertos.mef.gob.pe/DatosAbiertos/v1/'
RID = '615644aa-ef73-4358-b4e0-0c20931632f3'
out = []
def get(path):
    t = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(B + path, headers={'User-Agent': 'tablero-ipd'}), timeout=120) as r: b = r.read()
        out.append(f'## {path}\n{len(b)} bytes, {time.time()-t:.1f}s\n{b[:900].decode("utf-8","replace")}\n')
    except Exception as e: out.append(f'## {path}\nERROR {e!r}\n')
q = urllib.parse.quote
for p in [f'datastore_search?resource_id={RID}&limit=5',
          f'datastore_search?resource_id={RID}&limit=5&q=jones',
          f'datastore_search?resource_id={RID}&limit=2&q=342',
          f'datastore_search?resource_id={RID}&limit=2&filters=' + q('{"PLIEGO":"342"}'),
          f'datastore_search?resource_id={RID}&limit=2&offset=0&include_total=true',
          'datastore_search_sql?sql=' + q(f'SELECT * FROM "{RID}" LIMIT 2'),
          'package_search?q=gasto&rows=3', 'package_list', 'resource_search?query=name:Gasto',
          f'package_show?id=gasto-presupuestal-ejecucion-diaria']:
    get(p)
open('prueba/resultado_api.txt', 'w').write('\n'.join(out))
