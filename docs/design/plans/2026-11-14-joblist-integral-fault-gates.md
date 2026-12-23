# JobList integral y fallos nativos — plan de ejecución

> Ejecución inline. TDD y revisión independiente acotada, sin delegar implementación.

**Objetivo:** cerrar N1/N2 con la cadena completa y fuentes congeladas antes de
solicitar permiso para reconstruir RC5. No ejecutar WB, push, merge o despliegue.

## Cortes iniciales

- MIT: `63610eab0b26218f416caef8946ffdeb6976dfee`.
- GPL USVFS: `ccb92ce6a6544db6feb34c4c92516dd5c8d59009` (proveedor previo
  `6baeaf388237be5be50e4cdb6f6a9fb13dc6e62b`, fixture de overwrite congelado).
- Evidencia previa y ZIP del 14/11 quedan inmutables. Git almacena blobs
  canónicos; las nuevas cápsulas se materializan desde commits, con hashes raw.
- Directorio nuevo: `C:/SkyClaw_Spike_Sandbox/mo2-joblist-20261113-01/chain-integral-20261114-01`.
  VM exclusiva `vm-rc-20261111-03/MO2-Audit.vmx`, sin red ni carpetas compartidas.
  Nada de CUA, perfiles reales, Golden Master o FrozenRuntime.

## Diseño y archivos

`scripts/validation/joblist_integral/` contendrá preparación y controlador del
ensayo, con manifiesto de fuentes y dependencias. Se instala el bundle real en
`plugins/skyclaw_bridge`, incluyendo `bridge_config.json` efectivo. Se usa el
cliente real, el broker real y `python -m sky_claw --vfs-worker` del corte fijado;
no se reemplazan handlers ni el preflight del plugin.

Cada caso usa estado nuevo de broker y configuración privada, con MO2 detenido
entre cambios. Profiles A/B canónicos UTF-8 sin BOM, canaries virtuales distintos
y Data físico distinguible. Sólo herramientas allowlisted no mutantes (`health`).
La cancelación usa el API del broker; timeout usa timeout_seconds real y debe
terminar como VfsJobTimeoutError. Para desconexión se usa un relay TCP transparente
que conserva bytes/HMAC y corta la conexión real; no se simula un evento ni se
reemplaza por cancel(). Se conservan marcadores de cuarentena de ese caso.

La identidad negativa incluye colisión de un Job ajeno creado por el test y
rechazo del proveedor ante asociación incorrecta. El owner conserva el handle
original del control ajeno y comprueba sus flags/estado sin reapertura por PID.
La familia Windows conserva el negativo propio del worker fuera del Job.

En GPL, los puntos de fallo se compilan únicamente con
`USVFS_JOBLIST_FAULT_TESTS`. La DLL normal no exporta el selector. Se ensayan
creación, atributos JobList, verificación de asociación, inyección, resume,
transferencia de resultado y cierres. Cada fallo tiene un ledger de adquisiciones
y cierres por ownership, causas primarias/secundarias y comprobación independiente
por handles del creador. Los fallos de cierre no se convierten en éxito; si la
terminalidad no está acreditada se conserva cuarentena y se veta rollback.
No se agregan knobs de fallo controlados por ambiente al build de distribución.

## Pasos verificables

- [x] Congelar ambos árboles iniciales en commits locales; checks focales y
  registro `frozen-commits-20261114.json`.
- [x] TDD del relay/corte TCP y del registro de evidencia: no altera mensajes,
  no se declara PASS sólo por exit code, no acepta colección parcial.
- [x] Materializar commits, instalar plugin completo, iniciar broker y MO2;
  registrar configuración/pins, init y preflight reales, hello/fence/attestation
  del worker y del nieto, resultado y terminalidad.
- [x] Ejecutar A/B, identidad, cancelación, deadline y socket-loss; comprobar
  cierre del árbol o cuarentena. Cada caso declara lo realmente observado.
- [x] Añadir tests nativos RED para cada punto de fallo GPL, implementar los
  puntos bajo macro exclusivo y ejecutar el build de pruebas y el normal.
- [x] Verificar en cada fallo ledger, controles ajenos, root signal + Job vacío
  o incertidumbre persistida; nunca usar PID/PPID/snapshot como autoridad.
- [x] Corregir cobertura/wiring pendiente de las seis familias Windows y volver
  a ejecutarlas desde nuevos commits congelados. Congelado ausente sigue SKIP
  identificado, no PASS ni requisito eliminado.
- [x] Revisión independiente de fuente y evidencia, licencias y hashes; fijar
  los SHAs finales y el dictamen N1/N2. Sólo con cierre demostrado pedir permiso
  para reconstruir RC5 y repetir los cinco fixtures WB.

## Evidencia y límites

Cada modificación posterior al corte inicial recibe commit local y nueva cápsula.
Los hashes raw de código ejecutado se comparan con los blobs materializados; AST
y normalización CRLF/LF sólo sirven para comparaciones explícitamente delimitadas.
El laboratorio GPL conserva LICENSE, avisos y fuente correspondiente con scripts
de build; no redistribuye SDKs propietarios ni credenciales VMware. La cuarentena
histórica conserva su SHA256 `b5f971f9c7af3822d3a2b0e8c7e36f81ad0d6c2f5a16de795ed7f02806ece534`.

## Cierre ejecutado — 15/11

Campaña 12: 18/18 PASS, MIT `6ccb87db`, USVFS `2d77ca7`, MO2 `5b6a443`.
La extensión mínima MO2 evita el diálogo sólo dentro del alcance TLS; el primer
fallo real de creación conserva su RED y luego retornó antes de quit sin cleanup
del arnés. Native componente: 13/13; Windows10: 48 PASS/2 SKIP congelados ausentes.
485 archivos de producto/familias/fixture son raw idénticos al corte integral.

Final: fixed cierre original confundido con intento — extracción del comportamiento
anterior RED 3 fallos, gates hermanos RED 23 fallos → GREEN; retorno normal del
wrapper, intento único y errores sticky. Suite final de ocho archivos:
`python -B -m pytest tests/test_joblist_custody.py tests/test_joblist_integral_evidence.py tests/test_joblist_integral_supervision.py tests/test_joblist_native_fault_gate.py tests/test_joblist_native_fault_probe.py tests/test_joblist_native_preflight_wiring.py tests/test_joblist_tcp_relay.py tests/test_vfs_job_identity.py -q --noconftest -o addopts= -o asyncio_mode=auto`
→ 145 PASS/1 SKIP exclusivo fuera de Windows. XML y basetemp del comando completo
en `evidence/host-final-green-15.xml`. Ruff completo check/format PASS (1115 archivos),
mypy completo PASS (460 archivos), con exclusiones existentes del proyecto.

El colector de custodia tuvo un defecto adicional (glob sin descendientes): RED
1 fallo/3 PASS → GREEN 4 PASS, commit `53e7cb32`. El addendum 13 ejecutado conserva
el original y su hash; el audit 12 erróneo permanece archivado. El revisor
independiente contrastó ambos y cerró N1/N2 sólo para la cadena dev x64.

Decisiones y límites: la barrera de transporte sitúa cancel/deadline/socket tras
hello y antes de autorización; no acredita cancelación durante tool/nieto activo.
El build aislado congela catálogos para evitar mutar fuente; la opción de MO2
conserva default ON. Regeneración de traducciones y operaciones del candidato
congelado siguen sin acreditar por este laboratorio. Detalle y dictamen:
`docs/validation/2026-11-15_joblist_cierre_n1_n2.md`.

No se reconstruyó RC5 ni se ejecutó WB. La siguiente fase requiere la autorización
expresa solicitada por el usuario; este cierre no concede esa autorización.
