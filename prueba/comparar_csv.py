import pandas as pd, sys
NUM = ['MONTO_PIA', 'MONTO_PIM', 'MONTO_CERTIFICADO', 'MONTO_COMPROMETIDO_ANUAL', 'MONTO_DEVENGADO']
acc = {c: 0.0 for c in NUM}; n = 0; meses = {}
for ch in pd.read_csv(sys.argv[1], usecols=lambda c: c in NUM + ['PLIEGO', 'SEC_EJEC', 'MES_EJE'], chunksize=500_000, dtype=str, encoding='utf-8', encoding_errors='replace'):
    ch = ch[(pd.to_numeric(ch.SEC_EJEC, errors='coerce') == 994) & ch.PLIEGO.str.strip().str.startswith('342')]
    n += len(ch)
    for c in NUM: acc[c] += pd.to_numeric(ch[c], errors='coerce').sum()
    for k, v in ch.MES_EJE.value_counts().items(): meses[k] = meses.get(k, 0) + v
with open('prueba/resultado_api.txt', 'a') as f:
    f.write(f'CSV filas IPD: {n}\n')
    for c in NUM: f.write(f'CSV {c} {round(acc[c], 2)}\n')
    f.write(f'CSV MES_EJE {dict(sorted(meses.items()))}\n')
