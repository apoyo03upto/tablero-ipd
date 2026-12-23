"""Cambia la contraseña del tablero sin perder datos.

Uso (en una PC con Python 3 y la librería cryptography: pip install cryptography):
  python herramientas/cambiar_clave.py datos/datos.bin

Pide la contraseña actual y la nueva (no se muestran en pantalla), descifra datos.bin con la actual
y lo vuelve a cifrar con la nueva. Después:
  1. Subir el datos.bin nuevo al repositorio (reemplaza datos/datos.bin).
  2. Actualizar el secreto TABLERO_CLAVE con la contraseña nueva.
  3. Comunicar la contraseña nueva a los usuarios por un canal distinto al del enlace.
"""
import getpass, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
from actualizar_mef import descifrar, cifrar

if __name__ == '__main__':
    ruta = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'datos', 'datos.bin')
    actual = getpass.getpass('Contraseña actual: ').strip()
    p = descifrar(open(ruta, 'rb').read(), actual)
    nueva = getpass.getpass('Contraseña nueva (mínimo 12 caracteres): ').strip()
    if len(nueva) < 12: sys.exit('La contraseña nueva debe tener al menos 12 caracteres.')
    if getpass.getpass('Repite la contraseña nueva: ').strip() != nueva: sys.exit('Las contraseñas no coinciden.')
    open(ruta, 'wb').write(cifrar(p, nueva))
    print(f'Listo: {ruta} quedó cifrado con la contraseña nueva. Actualiza el secreto TABLERO_CLAVE antes de la próxima corrida.')
