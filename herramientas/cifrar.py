"""Cifra los datos del tablero (AES-256-GCM, clave derivada con PBKDF2-SHA256).
Uso:
  python herramientas/cifrar.py --clave "CLAVE" --proy proyeccion.json --p2027 presupuesto_2027.json \
         --excel "Presupuesto ipd 2026 mensualizado.xlsx" --corte 2026-11-17
Genera datos/datos.bin. Nunca subas al repositorio los JSON o el Excel sin cifrar.
Requiere: pip install cryptography
"""
import argparse, base64, gzip, json, os, struct, sys
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes

ITER = 310000

def cifrar(paquete: dict, clave: str) -> bytes:
    salt, iv = os.urandom(16), os.urandom(12)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITER).derive(clave.encode('utf-8'))
    datos = gzip.compress(json.dumps(paquete, ensure_ascii=False, separators=(',', ':')).encode('utf-8'), 9)
    return b'IPD1' + struct.pack('>I', ITER) + salt + iv + AESGCM(key).encrypt(iv, datos, None)

if __name__ == '__main__':
    a = argparse.ArgumentParser()
    a.add_argument('--clave', required=True); a.add_argument('--proy', required=True); a.add_argument('--p2027', required=True)
    a.add_argument('--excel', required=True); a.add_argument('--corte', required=True)
    a.add_argument('--out', default=os.path.join(os.path.dirname(__file__), '..', 'datos', 'datos.bin'))
    x = a.parse_args()
    if len(x.clave) < 10: sys.exit('La clave debe tener al menos 10 caracteres.')
    paquete = dict(corte=x.corte, proy=json.load(open(x.proy, encoding='utf-8')), p2027=json.load(open(x.p2027, encoding='utf-8')),
                   excel=dict(nombre='Presupuesto ipd 2026 mensualizado.xlsx', b64=base64.b64encode(open(x.excel, 'rb').read()).decode()))
    out = cifrar(paquete, x.clave)
    open(x.out, 'wb').write(out)
    print(f'OK: {x.out} ({len(out)/1e6:.2f} MB) · {len(paquete["proy"])} registros 2026 · corte {x.corte}')
