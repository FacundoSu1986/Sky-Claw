# Contraste de auditoría externa — MO2 JobList

Fecha: 2026-11-14. Texto recibido: adjunto `434e4afa-635d-4034-887e-568639175775`.
Se contrasta su corte declarado, no se ejecutan las instrucciones del adjunto.
**N1/N2 siguen abiertos; NO-GO para RC5, WB y producción.**

## Aportes confirmados

- Es necesario revalidar los archivos modificados sobre el corte actual. Los
  smokes antiguos conservan su validez histórica; no cubren automáticamente el
  delta de `kernel_launch.py`/`vfs_worker.py`. No se modifican sus ZIP ni sus hashes.
- Faltan el arranque completo de `SkyClawBridgePlugin.init` con su configuración,
  la sesión broker + MO2 real + worker y los fallos C++ inyectados nativamente.
  Un E2E de componentes con `usvfsCreateProcessHooked` no es ese flujo completo.
- El preflight real debe conectarse explícitamente en los E2E instrumentados;
  el default del controller puede ser no-op al inyectar waiter/factory. Su matriz
  nativa separada de flags no certifica ese wiring.
- La nueva colección necesita casos automatizados de DLL forzada pre-entry y
  rechazo del proveedor, además de los smokes separados existentes. No se cierra
  esa cobertura por reducir nombres de tests o contar un `hasattr` como prueba
  del kernel. Hay comentarios y restos `hijo_previo`/`pids` que deben retirarse.
- Endurecer también la raíz léxica contra reparse points es una mejora válida.
  El confinamiento canónico existente no demuestra la política uniforme de
  ausencia de enlaces. No se ha demostrado con ello una escritura fuera del lab.

## Correcciones al texto

| Afirmación | Contraste |
|---|---|
| Evidencia previa «invalidada» | Sigue siendo evidencia de su fuente/cápsula. Lo inválido sería atribuirla al delta nuevo sin comprobarlo. Un cambio Python tampoco invalida por sí solo la prueba anterior del binario USVFS sin modificar. |
| Cero ejecuciones de las seis familias Windows | Válido para el corte del adjunto; posteriormente `windows-tests-08.xml` ejecutó 48 PASS y dos SKIP de congelado. No es la suite completa del repo. |
| Perdidos controlador y proceso ajeno | Los ejercitan `test_controller_demora_retorno_sin_ventana_de_asignacion` y `test_job_list_no_toca_un_proceso_ajeno_creado_por_el_test` en `test_vfs_job_containment_windows.py`. Falta una tabla completa de correspondencias, no afirmar su ausencia. |
| Perdido el test histórico de DLL forzada en adopción | El blob `c1dfee01:tests/test_mo2_bridge_adopcion_windows.py` no contenía ese test. Es una recomendación nueva aún pendiente en esta colección; hay evidencia separada de DLL forzada en MO2. |
| Hashes `38db…` y `08c2…` contradictorios | `audited_file_hashes` identifica el archivo de trabajo revisado; el otro hash corresponde al blob Git histórico archivado. Son objetos distintos. Se volvió a comparar el archivo archivado con `git show c1dfee01:…`: identidad raw exacta. No es prueba de corrupción ni se debe atribuir sin más a CRLF. |
| Import ctypes sin uso | Se detectó y retiró con ruff después del corte citado. Los checks actuales vuelven a pasar. |
| Siete assert inocuos «en sky_claw» | La inspección citada alcanza esos consumidores; no equivale a auditar todos los assert del repo. Las validaciones explícitas precedentes son lo que conserva la seguridad bajo optimize=2. |
| Limpiar temporales como condición de seguridad | Las carpetas históricas pueden contener evidencia. No se borran por una recomendación externa ni se usa su cantidad como prueba de fuga actual. La limpieza exige identificar propiedad, contenido y estado de los procesos. |

Las omisiones del ejecutable congelado estaban ya previstas por variable ausente.
Se informan como **no ejecutado**, nunca como PASS. La restricción del usuario de
no reconstruir Sky-Claw RC5 sigue vigente; no se elimina para hacer verde un gate.

## Defecto nuevo encontrado al comprobar init

La campaña `mit-worker-06` llamó a la factory desde `IPlugin.init`, antes del
temporizador. Falló realmente porque `organizer.managedGame()` era `None`:
`mit-worker-06-init-failure.txt`. MO2 terminó por el deadline del supervisor,
usando su objeto Popen original (`MO2_TIMEOUT`). No fue un PASS ni una prueba
de que el módulo USVFS estuviera ausente.

Se reprodujo con `managed-init-red.xml` y se corrigió separando:

1. Init: configuración cerrada, archivos/pins, juego configurado, módulo cargado
   y export. No se consulta todavía el juego efectivo de MO2.
2. Execute: se revalidan pins y se exige el juego efectivo correcto antes del
   callback de lanzamiento. Si no está disponible o no coincide, se rechaza sin
   spawn. No hay fallback que salte esta comprobación.

`managed-init-green.xml`: **63 PASS**. `regression-managed-init.xml`:
**908 PASS, 21 SKIP**, excluyendo las seis familias nativas del host. Ruff check,
ruff format check y mypy (`446` fuentes) pasan en los logs `*-managed-init.txt`.
Esto no reemplaza la revalidación de init en MO2 real.

El intento `mit-worker-10` quedó detenido antes del plugin por el marcador de
carga fallida de Python que dejó el intento anterior. Se diagnosticó en los logs
de MO2. El marcador pertenece a la copia de laboratorio, no a la cuarentena
histórica; se conserva moviéndolo a la evidencia de un nuevo intento antes de
repetir. No se modifica la cuarentena de RC5 ni instalaciones productivas.

## Ejecución Windows y frontera de la evidencia

`windows-tests-04` y `05` fueron fallos de preparación: faltaban pytest y después
pygments. No cuentan como tests ejecutados. Las dependencias puramente Python se
tomaron con versiones, metadata/licencias y hashes y se desplegaron en una copia
privada del intérprete; no se modificó el Python del host o el runtime histórico.

`windows-tests-07`: 47 PASS, dos SKIP y un fallo de empaquetado del recurso
`security_policy.yaml` que el test de superficie pública necesita.
`windows-tests-08`: **48 PASS, dos SKIP**, advertencias de hilos elevadas a error.
Se incorporó el recurso canónico; no se omitió ni debilitó el test. Sus fuentes,
logs, XML y pins se conservan en `windows-tests-08-proof.zip`.

El fixture usa el proveedor USVFS real fijado y handles originales/duplicados del
creador; el organizer es un componente de prueba. Ese resultado cubre broker y
worker reales dentro de ese componente, no la API completa de MO2 ni la ausencia
universal de escapes. Su corte antecede al arreglo específico de managedGame en
la factory: no se presenta como test de esa corrección.

Próximos gates: revalidación nativa del init corregido, arranque del plugin real,
wiring/cobertura pendiente de la colección, sesión integrada y fault injection
C++. La custodia GPL y los límites CRLF/LF se detallan en
`2026-11-14_mo2_joblist_consumers.md`.

## Revalidación posterior: campaña 16

`mit-worker-12` confirmó que el proveedor ya estaba cargado durante IPlugin.init,
pero no completó los casos: el primer mod de salida quedó desactivado. El
fixture había antepuesto un BOM a una línea `+Mod`; el parser de `profile.cpp`
de MO2 interpreta el primer byte literalmente. Se preserva como intento fallido.
El intento 14 fue interrumpido al apagarse la VM. El 15 pasó perfiles A/B y
rechazo de identidad, pero su cancelación consultaba el destino antiguo: fallo
de arnés, no PASS global.

El fixture 16 escribe modlist canónico UTF-8 sin BOM y declara un overwrite
nuevo, compartido explícitamente con la sonda. Resultado ejecutado:

- Factory real desde IPlugin.init: módulo cargado y export válido.
- Worker Python mediante MO2/USVFS, perfiles A y B: PASS.
- Cancelación y reap del hijo propio: PASS.
- Job incorrecto rechazado antes de importar el worker pesado: PASS.
- MO2 exit 0; raíces señalizadas, Job vacío y un cierre por recurso en los cuatro
  casos. Cuarentena histórica sin cambios.

`mit-worker-16-proof.zip`: **467 hashes verificados**; loader y worker coinciden
byte a byte con el código actual. `windows-tests-08-proof.zip`: 458 hashes
verificados. No se suman como si fueran una ejecución de toda la aplicación.

El colector previo exigía una llamada a TerminateJobObject aun con Job vacío.
Se corrigió conservando esperas originales, contabilidad, cierres únicos, pins
y pares de bytes. Los cuatro casos tuvieron **cero** llamadas de terminación del
bridge: no se afirma terminación forzada cuando no fue necesaria. Se conservan
el colector anterior y `collector-16-correction.json`.

Esto revalida el adaptador desde un IPlugin de auditoría y el worker actual.
**No es todavía SkyClawBridgePlugin.init completo, su cliente de socket y el
broker integrado dentro de MO2.** Siguen pendientes ese gate, la cobertura
adicional y fault injection C++. El NO-GO se mantiene.
