# Laboratorio JobList — cadena integral y fallos nativos

Estado parcial del 14/11. **N1/N2 abiertos; NO-GO para reconstruir RC5.** No se
ejecutó Wrye Bash, no hubo push/merge/despliegue y no se liberó cuarentena previa.

## Cortes locales

- MIT inicial: `63610eab0b26218f416caef8946ffdeb6976dfee`.
- GPL inicial: `ccb92ce6a6544db6feb34c4c92516dd5c8d59009`.
- Arnés integral MIT: `dc3a30f5`, correcciones `3396785d`, layout `9abe23af`,
  selección efectiva/timing `279aace8cbf2f7f0df46880e712c62164c65b723`.
- Censo y preflight de las seis familias MIT: `a543f6c6b9b3fa4ee7c6eda85fcb8424c9d32372`.
- GPL: tests `4eceeac5`, instrumentación RED `69d0e7b1abe98254c4854c997cbe524989462771`,
  corrección de raíz/Job y fixture estricto `5940831c18cbc1d048b65fa100b8cc2ed09f027a`.

Raíz externa de evidencia:
`C:/SkyClaw_Spike_Sandbox/mo2-joblist-20261113-01/evidence/`.
Sólo VM `vm-rc-20261111-03/MO2-Audit.vmx`, controlada por CLI. Se conserva la
entrega anterior; este informe no la reemplaza ni reclasifica sus límites.

## Ejecuciones realizadas

| Ensayo | Resultado observado | Alcance/límite |
|---|---|---|
| `chain-integral-proof-01.zip` | Plugin.init completo, socket, broker, health y attestation worker/nieto ChainA; root wait + Job vacío | Primer caso exploratorio. Su PASS global parcial se rechaza como gate de campaña |
| `chain-integral-proof-03.zip` | Seis casos ejecutados; campaña FAIL. A: timeout del nieto; B: fingerprint cambió. Identidad/ACK-cancel/deadline/corte TCP alcanzados | Cancel/deadline/socket anteriores a hello; no acreditan worker/nieto activos en esos disparadores |
| `chain-report-04.json` | A y B PASS con init y preflight reales, worker actual, dos canaries virtuales distintos y nieto; ambos árboles terminados | GPL normal recompilado de ccb92c; MIT 279aace8. Colección parcial: campaña completa sigue false |
| `native-fault-api-red.json` | DLL normal no exporta ABI de fallos | RED de setup nativo, no prueba de fallo de creación |
| `native-fault-red-report-01.json` | Punto 3: raíz suspendida fuera del Job quedó viva, Job vacío, receipt unknown=1; ownership 4/4 | RED real del proveedor 69d0e7b; el fixture drenó por duplicado original, sin PID |
| `native-fault-false-positive-01.json` | El fixture antiguo aceptó puntos 3/6 sin EXE ni raíz | Evidencia rechazada. El validador nuevo rechaza ambos por tabla de fases/cuentas |
| `native-fault-report-02.json` | 13/13 PASS, matriz completa/finalizada, control ajeno y teardown correctos | Proveedor **componente** x64→x64, GPL 5940831; todavía no prueba el broker/plugin con esa DLL de fallos |

La campaña 04 inició cada MO2 con su perfil solicitado antes del preview. En 03 B
se iniciaba ChainA y MO2 normalizó el modlist de B al seleccionarlo después del
preview; el rechazo de fingerprint fue correcto. En A se observó un timeout de
10 s durante imports del nieto. Se deshabilitó la generación de caches en la
instrumentación privada y se añadió timing; la repetición pasó. Esto no demuestra
una corrección del worker ni establece por sí solo toda la causalidad del timeout.

## Corrección nativa y evidencia de ownership

`terminateScopedTree` comparte la prueba de terminalidad entre el fallo dentro
de CreateProcessHooked y el fallo del wrapper: termina el Job, termina/espera la
raíz por el objeto original retenido y espera contabilidad vacía. No abre PID/TID.
Se conserva causa primaria, closeError e incertidumbre; cerrar un handle consume
ownership una vez, sin reintentar un valor potencialmente reciclado.

La tabla del fixture exige raíz y fase esperadas, entradas del proveedor, cuentas
exactas de adquisición/consumo/transferencia, causas primarias/secundarias y prueba
de raíz/Job **antes** del cleanup. Puntos 7/8 dejan deliberadamente una raíz viva
contenida y receipt incierto: el fixture conserva cuarentena y luego drena por
objetos propios. Son fallos sintéticos después del CloseHandle real, no una
demostración de un fallo aleatorio del kernel al cerrar. Puntos 9/10 conservan
incertidumbre de cierre aunque la raíz y el Job ya estén terminales.

El hook de inyección de 5940831 ocurre dentro del inyector, después de escribir
stub/contexto y antes de resume. El normal no incorpora selector/export de ensayo.
Las fuentes se materializaron desde blobs Git canónicos y submódulos fijados;
hashes raw y logs de compilación se guardan sin normalizar CRLF/LF. No se afirma
reproducibilidad binaria por coincidencia semántica ni por SHA de fuente.

## Revisión y gates pendientes

Revisiones independientes `integral-harness-review-01.md` y
`gpl-fault-source-review-01.md`: detectaron aceptación parcial, causa de identidad
ambigua, control vacío, procedencia/teardown incompletos y falsos PASS sin raíz.
Los fixes posteriores tienen RED→GREEN focal; las revisiones anteriores no se
presentan como revisión del árbol posterior.

Pendiente de ejecución y cierre:

- Ejecutar normal 5940831 y seis familias Windows desde el corte MIT nuevo,
  con warnings de threads/unraisable bloqueantes. Frozen ausente permanece SKIP.
- Disparar cancel/deadline/socket después de hello del worker real; mantener
  deadline y corte TCP auténticos, preflight y handlers productivos.
- Llevar la matriz GPL al plugin completo instalado y broker real, con
  observación independiente por duplicados originales y cuarentena durable.
- Completar ramas/proxy/forced libraries que los ensayos x64→x64 no acreditan;
  revisión independiente final y auditoría de archivos/órfanos/locks.

## Licencias y preservación

MO2 2.5.2 core permanece sin modificar; el proveedor modificado es USVFS GPL,
externo al árbol MIT. Antes de distribuir esos binarios se deben conservar la
licencia/avisos, identificar modificaciones y entregar las fuentes correspondientes,
dependencias y material de build de la revisión efectivamente distribuida. No
invocar la excepción de binarios sin modificar para este proveedor modificado.
No incluir SDKs propietarios, credenciales VMware, juego ni perfiles personales.
Ver el detalle y límites en `2026-11-14_mo2_joblist_consumers.md`; no se certifica
un paquete redistribuible por la mera separación MIT/GPL.

ADR 0016 sigue asistido; ADR 0018 sigue propuesta. Las cuarentenas nuevas se
conservan separadas de la histórica, sin liberación automática.
