# Fixtures sintéticos de listas para Wrye Bash 315

Este catálogo contiene 20 ESP pequeños (12.677 bytes en total): tres entradas
generadas y un baseline GUI por cada escenario `merge`, `delev`,
`delev-control`, `relev` y `relev-control`. Son copias exactas de los artefactos
históricos localizados por
`docs/validation/2026-11-07_etapa6_wb_sidecar/13-evidencia-port-v315.json`.
Los originales se conservaron sin modificaciones.

`matrix.json` es la entrada portable para el controlador. Sus rutas usan `/` y
son relativas a esta carpeta. Cada fila declara el orden activo previo al build
(`Skyrim.esm`, base, A, B; excluye el parche de salida),
las fuentes y etiquetas del patcher, `expected_inputs` (nombre de los tres ESP
de entrada → SHA-256), los archivos con sus tamaños, masters, identidades y
entradas esperadas, el baseline con SHA-256 y la precondición del master externo.
`provenance.json` enumera todos los archivos, sus rutas históricas informativas,
hashes y el origen de cada corrida. Allí se conserva separado el orden histórico
de cinco nombres, que también enumeraba el parche de salida. El SHA-256 del
documento histórico se calcula como UTF-8 con saltos LF (contenido del blob Git)
para tolerar checkouts con CRLF; los hashes de ESP son siempre de bytes exactos.
Ninguna ruta del host es necesaria para
validar el catálogo.

Cada ESP tiene únicamente TES4 y tres registros propios, `LVLI:01000800`,
`LVLN:01000801` y `LVSP:01000802`, con EDID `SkyClawProbe` + firma. Las listas
pertenecen a `SkyClawListBase.esp`; los otros ESP las sobreescriben. Los LVLO
contienen números de referencia a objetos, actores o hechizos de `Skyrim.esm`.
La inspección no encontró registros de Bethesda copiados dentro de estos ESP:
no hay registros con propietario `Skyrim.esm`, definiciones de objetos,
scripts ni recursos del juego. Los datos de listas son sintéticos.

`Skyrim.esm` y los ejecutables del juego no forman parte de este catálogo. Una
corrida real debe aportar legítimamente el master de SHA-256
`2bbc77fdec35a70ef96b710f8c525e50a1db9e63e11a391a0eb9ee8f56d36107`.
El validador offline comprueba su precondición declarada; el controlador debe
comprobar el archivo aportado antes de ejecutar. Preparar estos datos para USVFS
no demuestra una corrida bajo USVFS.

La evidencia histórica identifica el oráculo como un diálogo GUI instrumentado
de Wrye Bash 315 (`PatchDialog.PatchExecute`); no verificó el launcher stock ni
USVFS. El baseline conserva esa limitación. `Delev` elimina una entrada de la
base y mantiene la adición de A; su control conserva las tres. `Relev` conserva
el cambio de nivel 1 → 9 y cantidad 1 → 2 de B; su control conserva 1/1. Los
pares etiquetado/control comparten las mismas listas de entrada. El ESP B
etiquetado declara `{{BASH:Delev}}` o `{{BASH:Relev}}` en SNAM; el control usa
`Controlled synthetic conflicts`. Por eso B tiene un SHA-256 distinto, aunque
el comparador limpio de Sky-Claw que excluye SNAM confirme equivalencia de sus listas.

Aquí se conservan datos de prueba generados y salidas binarias sobre esos datos.
Que el programa productor del baseline sea GPL no equivale a incorporar su
motor GPL al código propio de Sky-Claw (GPL-3.0-or-later, separado del motor de
Wrye Bash): este cambio no contiene ni importa código
de Wrye Bash. Esta descripción documenta contenido y procedencia; no certifica
una conclusión jurídica ni asigna una licencia nueva a material de terceros.

Validación desde la raíz del repositorio:

```powershell
& E:/Skyclaw_Main_Sync/.venv/Scripts/python.exe -m pytest tests/test_wb315_fixture_catalog.py --basetemp=.rc1 -q
```

El módulo independiente `scripts/wb315_fixture_catalog.py` expone
`validate_catalog(root) -> list[Scenario]`. Usa el parser limpio de Sky-Claw y rechaza hashes,
masters, identidades, entradas, etiquetas, orden o rutas inconsistentes. No
fusiona listas ni ejecuta el motor. Las pruebas verifican los cinco casos,
contrastan los controles con el comparador limpio de Sky-Claw y ejercitan corrupciones.
