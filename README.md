# Presupuesto IPD · tablero web con contraseña

Tablero de ejecución presupuestal 2026 y proyecto 2027 del IPD (Pliego 342, UE 001), con actualización automática desde los Datos Abiertos del MEF.

## Contenido
- `index.html`: el tablero, con pantalla de acceso por contraseña.
- `datos/datos.bin`: datos 2026, proyecto 2027 y Excel mensualizado, **cifrados** (AES-256-GCM, clave derivada con PBKDF2-SHA256, 310 000 iteraciones).
- `scripts/actualizar_mef.py`: actualiza la ejecución con el archivo público *2026-Gasto-Diario.csv* del MEF (Consulta Amigable, actualización diaria).
- `.github/workflows/actualizar.yml`: corre el actualizador dos veces al día y con el botón **Run workflow**.
- `datos/historial.csv`: un renglón por corte publicado (fecha, registros, PIM, certificado, compromiso y devengado en millones).
- `herramientas/cifrar.py`: genera `datos.bin` desde cero (uso técnico).
- `herramientas/cambiar_clave.py`: cambia la contraseña de `datos.bin` sin perder datos.

Manual completo de uso, actualización y mantenimiento: ver el documento "Manual del tablero web de presupuesto IPD".

## Puesta en marcha (una sola vez)
1. Crear el repositorio `tablero-ipd` (público) y subir **todo** el contenido de esta carpeta, incluidos `.nojekyll` y `.github/`.
2. **Settings → Secrets and variables → Actions → New repository secret**: nombre `TABLERO_CLAVE`, valor = la contraseña del tablero.
3. **Settings → Pages → Source: Deploy from a branch → Branch: `main` / `(root)` → Save**.
4. **Actions**: si GitHub lo pide, habilitar los flujos. Luego **Actualizar ejecución → Run workflow** para la primera corrida.
5. El sitio queda en `https://<usuario>.github.io/tablero-ipd/`. Compartir el enlace y, por otro canal, la contraseña.

## Cómo se actualiza
- Todos los días a las 7:17 a. m. y 6:17 p. m. (hora de Lima) el flujo revisa si el MEF publicó un archivo nuevo. Si lo hay, lo descarga, toma solo la UE 994 (IPD) y actualiza PIM, certificado, compromiso anual y devengado por mes de cada registro.
- Se mantienen la programación 2026, la proyección del mes en curso (nunca menor que su devengado real) y la clasificación por UO, unidad y tipo. Los registros nuevos toman la UO de su meta.
- El Excel mensualizado que descarga el botón se actualiza en el mismo paso.
- Para actualizar a mano: **Actions → Actualizar ejecución → Run workflow**.
- Controles: no publica si el corte retrocede, si el devengado baja más de 2 % o si la clave no corresponde. En esos casos la corrida falla y GitHub avisa por correo.
- El corte es la fecha de publicación del archivo del MEF. Desde el 1/1/2027 los ajustes de cierre se publican como corte 31/12/2026.

## Actualizar con un ReporteGasto del SIAF
Sigue siendo posible: se genera `datos.bin` fuera del repositorio y se reemplaza el archivo (o se usa el botón de carga previsto en la siguiente versión).

Nunca subir al repositorio JSON, Excel o CSV sin cifrar (`.gitignore` los excluye).
