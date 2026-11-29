# Protocolo reproducible del RIG de certificación Golden Master

> **Audiencia:** operadores de rig, revisores técnicos y maintainers que deban reproducir o
> auditar la certificación P7-A…P7-G.
>
> **Estado:** protocolo **histórico y reproducible**, derivado de las campañas ejecutadas entre
> el 2026-11-23 y el 2026-11-28. No es un runbook de producto ni autoriza mutaciones.
>
> **Fuentes canónicas:** [ADR 0012](../adr/0012-frozen-runtime.md) para el contrato;
> [runbook P7](../operations/p7_golden_master_runbook.md) para el provisionamiento;
> [certificado consolidado](golden_master_final_certification.md) para los resultados. Ante
> contradicción con el código ejecutable, manda el código.
>
> **Última verificación:** 2026-11-29 sobre `origin/main`
> `4aff8a73224e613512db0ea116ff6b21fa5c0c6f`.

## 1. Qué publica y qué no publica este documento

Publica el **protocolo**: requisitos, preflight, matriz de escenarios, fronteras de
interrupción, criterios de dictamen y formato de evidencia.

**No publica el volcado del laboratorio.** Quedan fuera del repositorio, por diseño:

- los *harness* del RIG (ver §2.3);
- trazas ETL, PML y CSV;
- inventarios y manifiestos productivos completos;
- archivos del juego, DLL de terceros, mods, partidas y credenciales.

## 2. Requisitos de entorno

### 2.1 Host

| Requisito | Valor usado en la certificación | Nota |
|---|---|---|
| SO | Windows 10/11 x64 | El subsistema depende de NTFS, `os.replace`, MIC Win32 y ETW |
| Python | 3.11 y 3.12 | El repo corre la suite en ambas |
| Privilegios | Usuario estándar para el producto; **UAC solo para el agente de captura ETW** | La captura elevada es una necesidad del observador, no del producto |
| Espacio | ≥ 5 GiB libres en el volumen del RIG, más el volumen de trazas | Una captura de ~6 min puede superar 450 MB de ETL y 1,4 GB de CSV |
| Volumen de trazas | **Sin contención** | Una unidad saturada produce pérdida de eventos (se midió 58,8 % en una ventana) |
| Steam | Cliente instalado; **login del propietario** si la ventana incluye el arranque del cliente | No automatizable sin intervención humana |

**El RIG no es completamente automatizado.** Requiere, en algún punto: elevación por UAC para el
agente de captura, login del propietario en Steam, y arranque manual de MO2 → SKSE. Cualquier
descripción que lo presente como un pipeline desatendido es falsa.

### 2.2 Variables de entorno del protocolo

Los ejemplos usan variables; **ninguna ruta personal forma parte del protocolo**:

```text
<RIG_ROOT>          raíz del laboratorio desechable
<EVIDENCE_ROOT>     raíz de evidencia preservada (fuera del repositorio)
<REPO_WORKTREE>     worktree del repo, en el SHA bajo prueba
<PYTHON>            intérprete del venv del repo
<STORAGE_ROOT>      storage de Frozen Runtime
<CLONE_PARENT>      directorio padre de los Clones
<MANAGED_SOURCE>    raíz de la Managed Source (Steam)
```

### 2.3 Los *harness* del RIG son artefactos del RIG, no herramientas del repositorio

Los scripts que ejecutan las campañas —`capture_agent2.ps1`, `parse_etw2.py`, `calibrate.py`,
`run_controls2.ps1`, `child_write2.py`, `short_writer.py`, `attr_watch2.ps1`,
`surface_report.py`, `manifest_tree.py`, `diff_inventory.py`, `verify_etl.py`— **no se
distribuyen con el repositorio**. Se conservan con la evidencia de cada campaña.

Consecuencia práctica: reproducir una campaña exige el **arnés archivado** con su evidencia, o
bien **auditar la evidencia existente**. No existe un comando del producto que ejecute una
campaña de certificación. Reconstruir el arnés a partir de §6 y §7 **no es un sustituto**: esas
secciones describen escenarios, fronteras y estados, no *entrypoints*, comandos ni parámetros, y
P9 exige que los 11/11 SHA-256 **igualen** los del arnés original, que una reconstrucción no
reproduce byte a byte.

## 3. Separación entre laboratorio y producción

Esta separación es la invariante que hace válida la evidencia. Se verifica, no se asume.

| Regla | Cómo se verifica |
|---|---|
| El RIG vive en un árbol **desechable**, nunca sobre instalaciones reales | `<RIG_ROOT>` fuera de `<MANAGED_SOURCE>`, `<STORAGE_ROOT>` y `<CLONE_PARENT>` |
| El código bajo prueba se **importa**, no se copia | `PYTHONPATH=<REPO_WORKTREE>`; no se reimplementan las funciones certificadas |
| Cada proceso hijo corre con perfil aislado | `SKYCLAW_ISOLATED=1` y `HOME` / `USERPROFILE` / `APPDATA` / `LOCALAPPDATA` / `TEMP` / `TMP` redirigidos a `<RIG_ROOT>` |
| Un hijo no puede tocar producción | Guarda `sys.addaudithook` que aborta con **exit 40** si un hijo abre una ruta productiva en lectura o escribe fuera del RIG o de la evidencia |
| Los sensores productivos son solo-lectura | Script fijo sin guarda, declarado en el manifiesto de entorno |
| El RIG no comparte inodos ni redirecciones | 0 reparse points, 0 hardlinks dentro de `<RIG_ROOT>` |
| No hay procesos productivos vivos al iniciar | Inventario de procesos previo (Steam/MO2/Skyrim/Sky-Claw) |
| Sin escrituras laterales | 0 escrituras en registro, keyring, variables persistentes y backups históricos |

**Simulaciones declaradas** (no sustituyen funciones bajo prueba, y se registran como tales):
identidad de instancia MO2 del RIG por sonda inyectada, versión PE del ejecutable sintético, y
consentimiento del laboratorio mediante un registro en memoria.

## 4. Preflight

Se ejecuta antes de la primera mutación y su resultado se archiva.

| # | Comprobación | Evidencia esperada |
|---|---|---|
| P1 | `HEAD` y `tree` del worktree coinciden con el SHA bajo prueba | `git rev-parse HEAD` y `git rev-parse HEAD^{tree}`; `git status --porcelain` con 0 líneas |
| P2 | CI y CodeQL del SHA en verde | *check-runs* del commit, no del PR; `total > 0` |
| P3 | La referencia de `main` de la campaña es ancestro del head probado | **Certificación nueva:** `git merge-base --is-ancestor origin/main HEAD` = 0. **Reproducción histórica:** la misma comprobación contra el SHA de `main` registrado para esa campaña, no contra el `origin/main` actual, que puede haber avanzado |
| P4 | Ningún proceso MO2 / Skyrim / SKSE / Steam en ejecución cuando la ventana lo exija | `Get-CimInstance Win32_Process` |
| P5 | Estado durable limpio | `transition.json` = `NONE`; lock `RELEASED`; `recovery` vacío |
| P6 | Clone verificado | `verificar_runtime_clone` → `valid` |
| P7 | Superficies presentes y con atributos esperados | 9 superficies; appmanifest **escribible** |
| P8 | Espacio suficiente y volumen de trazas sin contención | `shutil.disk_usage` + medición de throughput |
| P9 | Las herramientas del RIG parsean y sus hashes coinciden con la referencia | 11/11 con SHA-256, uno por cada script del arnés (§2.3). **Reproducción histórica:** cada hash debe **igualar** el del script correspondiente en el arnés archivado de la campaña original. **Campaña nueva:** se registran y verifican los hashes de todas las herramientas aplicables antes de la primera mutación |
| P10 | Autorizaciones registradas | Ver §5 |

Si cualquiera falla: **no se ejecuta**. Un preflight incompleto no se compensa con más
escenarios.

## 5. Autorizaciones HITL

Ninguna mutación ocurre sin aprobación explícita del propietario, y cada una se registra con su
alcance:

| ID | Autoriza | Superficie |
|---|---|---|
| **A1** | Construir la referencia Stock independiente y aprobar su `reference_digest` | archivo de referencia, fuera de Stock |
| **A2** | Inicializar el storage de Frozen Runtime | `<STORAGE_ROOT>` |
| **A3** | Preparar la fuente candidata (Stock + SKSE/root files) | directorio nuevo, fuera de Stock y Steam |
| **A4** | Publicar Generation y crear Clone | storage + `<CLONE_PARENT>` |
| **A5** | Registrar Desired Runtime / binding MO2 | `active.json`, `modorganizer.ini`, config |
| **A6** | Ejecutar la campaña real (lanzamientos MO2/SKSE/Skyrim) | procesos, ventana controlada |

Reglas de la aprobación:

- El `reference_digest` aprobado se guarda en un archivo **aparte** y se hashea: el loader solo
  prueba integridad interna de la referencia, **no** que sea la aprobada. A2/A3 comparan contra
  ese registro.
- Una aprobación de transición se consume **exactamente una vez**; el tombstone `CONSUMED`
  registra `approval_id`, `approval_seq`, `scope_digest` y la transición que la consumió.
- Si el `PENDING` ya está publicado, la aprobación está gastada: reanudar en ese estado es
  **sólo diagnóstico y no escribe nada**.

## 6. Matriz de escenarios S1–S9

Cada escenario declara qué propiedad certifica. Un escenario negativo que produce el `HOLD`
correcto ante evidencia insuficiente es **PASS**; un `HOLD` en una transición recuperable es
**FAIL**.

| ID | Escenario | Qué certifica |
|---|---|---|
| **S1** | Control positivo dentro del RIG | Que el RIG es capaz de producir y observar la operación que luego se busca |
| **S2** | Interrupción en `IP-0` / `IP-1` | Que un `PENDING` sin registro de recuperación y un registro en `PREPARADO` se resuelven por la vía declarada |
| **S3** | Interrupción en cada frontera `IP-2a` … `IP-6` | Que el marcador causal persistido antes de la escritura permite distinguir «escrito» de «no escrito» |
| **S4** | Kill externo real en la ventana de mutación (`IP-3`, `IP-5`) | Que la recuperación funciona tras terminación abrupta, no solo tras excepción |
| **S5** | Rollback con autoridad completa | Que las cuatro superficies (`modorganizer.ini`, `config.toml`, entorno `SKYRIM_PATH`, `state/active.json`) vuelven a su estado previo **solo** si su autoría está acreditada |
| **S6** | Idempotencia (×3) | Que repetir la operación no duplica reservas ni finalizaciones |
| **S7** | Corrupción controlada sobre copias descartables | Que journal truncado, schema desconocido, digest inválido, reserva ajena, testigo divergente y store corrupto fallan **cerrado** |
| **S8** | Integridad y *write-set* | Que el RIG no escribió fuera de su árbol ni en superficies productivas |
| **S9** | Continuidad operativa | Que tras la interrupción el sistema vuelve a operar: `S9-A` forward desde C3; `S9-B` `IP-0` → aborto autorizado → aprobación nueva → `CREATE` completo |

## 7. Fronteras de interrupción y recuperación

### 7.1 Binder — marcador causal persistido **antes** de la escritura

| ID | Punto |
|---|---|
| IP-0 | journal `PENDING` persistido, sin registro de recuperación |
| IP-1 | registro de recuperación en fase `PREPARADO` |
| IP-2a | marcador `INI_ESCRITO` persistido, INI sin escribir |
| IP-2 | INI escrito |
| IP-3a | marcador `CONFIG_ESCRITA` persistido, config sin escribir |
| IP-3 | config escrita |
| IP-4a | marcador `ENTORNO_ACTUALIZADO` persistido, entorno sin actualizar |
| IP-4 | entorno actualizado (`SKYRIM_PATH` del proceso) |
| IP-5a / C3 | marcador `DESEADO_ACTUALIZADO` persistido, `active.json` sin CAS |
| IP-5 / C4 | `active.json` escrito por CAS, POST pendiente |
| IP-6 | `FINALIZED` escrito (F1b), registro de recuperación aún presente |

El orden es la propiedad: **primero el marcador, después la escritura**. Invertirlo convierte
una caída en una escritura no atribuible.

### 7.2 Finalización

`F1a` reserva durable en `state/finalization-seqs/` → `F1b` registro `FINALIZED` inmutable en
`state/transitions/` → `F2` rotación del journal a `NONE`.

### 7.3 Aborto autorizado

Secuencia `INTENCION → SUPERFICIES_VERIFICADAS → JOURNAL_NONE → COMPLETO`, persistida en
`state/aborted_transitions/<transition_id>.json` con esquema cerrado y `record_digest`
recalculado. Se prueban también las ventanas **inversas**: restauración antes del marcador,
rotación antes del marcador y retiro del registro de recuperación antes de `COMPLETO`. Mientras
un aborto esté incompleto, el journal queda bloqueado (D4).

Restricciones no negociables:

- el aborto **nunca** crea un registro `FINALIZED`, ni altera `finalization_seq`, ni toca
  reservas, tombstones o `previous_activation_target`;
- restaura solo con confirmaciones exactas `PRESENTE(sha256)` / `AUSENTE`, y **no** las etiqueta
  como autoría;
- un `transition_id` abortado queda vetado de forma permanente.

### 7.4 Recuperación hacia adelante C3/C4/C6/C7

| Frontera | Estado observable | Qué completa |
|---|---|---|
| **C3** | `PENDING` con marcador `DESEADO_ACTUALIZADO` y `active.json` sin CAS | Repite el CAS de forma idempotente |
| **C4** | `active.json` escrito, POST pendiente | Ejecuta el POST y finaliza |
| **C6** | Reserva `finalization-seqs/<seq>.json` presente, sin registro `FINALIZED` | Reutiliza la reserva sin duplicar ni renumerar |
| **C7** | Registro `FINALIZED` inmutable + journal `PENDING_*` | Completa **únicamente F2**; jamás recrea `FINALIZED` |

Un aborto incompleto, un `transition_id` vetado o un store `aborted_transitions/` corrupto
bloquean fail-closed la recuperación hacia adelante.

## 8. Controles de observabilidad

La observabilidad se **calibra**, no se asume. Una captura sin control positivo no dictamina.

### 8.1 Batería de control (13 clases)

Crear · escribir · append · **truncar** · replace atómico · rename · delete · **atributos set** ·
**atributos clear** · escritura de hijo · escritura de nieto · **proceso de vida corta** ·
create+delete inmediato.

Cada control se verifica además con un **ledger independiente de ETW**: existencia, tamaño,
hash y atributos del estado posterior. Ningún dictamen se apoya solo en «0 eventos perdidos».

Se ejecuta **dos veces** sobre archivos descartables: una al inicio y otra al cierre de la misma
captura. Si el cierre no pasa, la ventana no es válida aunque el inicio haya pasado.

### 8.2 Configuración ETW acreditada

```text
Microsoft-Windows-Kernel-File     {EDD08927-9CC4-4E65-B970-C2560FB5C289}
  keywords 0x1EF0 = FILENAME|CREATE|WRITE|DELETE_PATH|RENAME_SETLINK_PATH|
                    CREATE_NEW_FILE|FILEIO|OP_END
  level    0x4
  buffers  -bs 256 -nb 32 1024 -max 8192 -ct perf

Microsoft-Windows-Kernel-Process  {22FB2CD6-0E7B-422B-A0C7-2FAD1FD0E716}
  keywords 0x10 = WINEVENT_KEYWORD_PROCESS
  level    0x4
  buffers  -bs 256 -nb 32 256
```

Por qué `0x1EF0` y no el set histórico `0x1E90`: `FILEIO` (0x20) habilita `SetInformation`
(task 17) y `OP_END` (0x40) habilita `OperationEnd` (task 24). Sin ellos, **un truncamiento o un
cambio de atributos sobre una superficie de Steam es invisible**. Se midió: con `0x1E90` la
clase `truncate` no es observable; con `0x1EF0` se observa directo, vía
`FileEndOfFileInformation` y `FileBasicInformation`.

Las capacidades del proveedor se verifican con `logman query providers` y
`wevtutil gp Microsoft-Windows-Kernel-File`, no se asumen.

## 9. Verificación de integridad del export

El gate de integridad es **condición de dictamen**: sin gate, no hay veredicto.

| Comprobación | Criterio |
|---|---|
| `BufferSize` | leído de `EventTrace/Header` del propio ETL — **nunca** un valor escrito a mano |
| `BuffersWritten` (cabecera) | igual a `BuffersProcessed` (decoder) |
| Búferes esperados | `etl_bytes % BufferSize == 0` y `etl_bytes == BuffersWritten × BufferSize` |
| `EventsLost` (cabecera ETW) | **0** |
| `Total Events Lost` (decoder) | **0** |
| Filas CSV | iguales a eventos procesados |

La comprobación que detecta el modo de fallo real es **`BuffersProcessed == BuffersWritten`**:
un exportador puede terminar con código 0 habiendo truncado el archivo (se midió 338 de 412,
con el evento buscado en los búferes faltantes). **El código de salida del exportador no es
criterio.**

## 10. Correlación de procesos y atribución

| Regla | Motivo |
|---|---|
| Atribuir por **árbol de procesos** (`pid` + `create_time`, `ppid`), no por igualdad con el PID lanzado | El launcher y el intérprete real son procesos distintos; el escritor puede ser un nieto de vida corta |
| Correlacionar `FileObject` / `FileKey` / `Irp` en **orden temporal, acotado y de consumo único** | Un mapa global mapea un mismo objeto a decenas de miles de rutas y fabrica atribuciones falsas |
| Modo estricto: una escritura recibe ruta solo si el último evento con nombre de ese `FileObject` provino **del mismo PID** | El *write-back* de caché aparece como PID 4 (System) con el `FileObject` de otro proceso |
| Ventana estrecha como criterio; la ventana ancha es solo nota | Con controles separados 250 ms, una ventana ancha acredita la operación vecina |
| Mapear dispositivos a letras de unidad (`QueryDosDevice`) | La ruta normalizada por cola, sin volumen, colisiona entre unidades |
| `Create` **no** lleva `DesiredAccess` | La apertura no prueba intención de escritura: se atribuye por `Write` / `SetInformation` / `RenamePath` / `DeletePath` |

**Límite declarado del método:** `Write` (task 16) y `SetInformation` (task 17) **no llevan
ruta**. Toda ruta es una inferencia correlacionada. La tasa de resolución se reporta por ventana:
100 % para archivos abiertos **dentro** de la captura; el residual son archivos abiertos **antes**
del inicio, no atribuibles por diseño.

## 11. Criterios PASS / FAIL

| Criterio | PASS | FAIL |
|---|---|---|
| Baseline | SHA y tree verificados; árbol limpio; CI y CodeQL verdes | cualquier divergencia |
| Aislamiento | guarda activa; 0 reparse; 0 hardlinks; 0 procesos productivos | una sola violación |
| Control positivo | 13/13 clases, atribución `EXACT`, al inicio **y** al cierre | cualquier clase no observable que el criterio requiera |
| Integridad del export | 6/6 comprobaciones por traza | cualquier truncamiento o pérdida |
| Recuperación | journal vuelve a estado operativo y superficies coherentes | journal corrupto o `UNKNOWN` no resuelto |
| Aborto autorizado | `PENDING → NONE` sin `FINALIZED` artificial | crea `FINALIZED`, duplica reservas o consume de más |
| Forward C3/C4/C6/C7 | completa sin consumir aprobación nueva | re-emite o renumera |
| Idempotencia | repetir no cambia el estado durable | duplica reservas o finalizaciones |
| Atribución | escrituras atribuidas por proceso, con control positivo en la misma captura | «0 escrituras» sin capacidad demostrada de ver escrituras |
| Datos ajenos | 0 pérdida de archivos fuera del RIG | cualquier pérdida |

**Regla del residual pre-captura.** El método no atribuye escrituras hechas por handles abiertos
**antes** del inicio de la captura (§10). Ese residual **no se oculta ni se compensa con
controles positivos**, y su efecto sobre el dictamen es explícito:

- Un resultado medido de cero se enuncia como «**0 escrituras atribuidas**», nunca como
  «0 escrituras» a secas. Un conteo distinto de cero se informa tal como se midió.
- Una operación mutante **sin ruta resuelta** que pueda afectar superficies protegidas y que
  involucre procesos bajo prueba **impide declarar PASS de aislamiento**. El control positivo no
  la compensa: demuestra capacidad de ver escrituras sobre objetos creados dentro de la ventana,
  no sobre handles abiertos antes del inicio.
- El dictamen es `FAIL` de aislamiento si la operación es atribuible a un proceso bajo prueba, y
  `NO_CONCLUYENTE` —que tampoco es PASS— si no puede atribuirse ni descartarse. En ambos casos la
  operación se declara en la evidencia con su PID, su objeto y su marca temporal.

## 12. Formato de evidencia

Un paquete de campaña se compone de:

```text
<EVIDENCE_ROOT>/<campaign-id>/
  <CAMPAIGN>_PROTOCOL.md            protocolo ejecutado y autorizaciones
  <CAMPAIGN>_RESULT.json            resultado estructurado y criterios
  <CAMPAIGN>_REPORT.md              informe legible
  preflight/                        manifiestos before/after de superficies
  scenarios/                        un JSON por escenario con su dictamen
  logs/                             salidas de los procesos del RIG
  capture/                          integridad del export por traza
  analysis/                         eventos procesados y reportes por superficie
  SHA256SUMS.txt                    hash de cada artefacto del paquete
```

Reglas de formato:

- cada artefacto entra en `SHA256SUMS.txt`; un paquete sin manifiesto no es evidencia;
- `SHA256SUMS.txt` **no se incluye a sí mismo**: queda excluido de sus propias entradas. Su hash
  se registra fuera del paquete, en `<EVIDENCE_ROOT>/<campaign-id>.SHA256SUMS.sha256`, que el
  manifiesto no cubre; sin ese ancla externa el manifiesto no es verificable;
- los hashes son de **64** caracteres: un valor de 63 es un error de transcripción y no se
  «corrige» re-hasheando el archivo, se corrige declarando el valor válido y su fuente;
- los informes históricos **no se reescriben**: una corrección se emite como documento nuevo que
  suplementa al anterior;
- los eventos se cuentan sobre el **stream procesado**, no sobre el informe previo; un desglose
  que no se reproduce se declara como discrepancia.

## 13. Cierre y preservación

| Paso | Acción |
|---|---|
| 1 | Cerrar sesiones ETW y verificar que `logman query -ets` queda vacío |
| 2 | Verificar que no quedan procesos de captura (`capture_agent`, `tracerpt`, `Procmon`) |
| 3 | Registrar el estado dejado: appmanifest (tamaño, atributos, SHA-256), sesiones, procesos |
| 4 | Confirmar que el código productivo no se modificó (`git status` limpio en el worktree) |
| 5 | Confirmar el conteo de PR / aprobaciones / Candidates / transiciones ejecutadas |
| 6 | Sellar el paquete con `SHA256SUMS.txt` y verificar el manifiesto |
| 7 | Preservar la evidencia histórica **sin alterarla**; toda corrección va en documento aparte |
| 8 | Retirar el worktree del RIG solo si esta invocación lo creó |

La evidencia **no se publica en el repositorio**. Lo que se publica es el protocolo, las
métricas agregadas y las referencias técnicas.

## 14. Lo que este protocolo no permite concluir

- No convierte una ventana acotada en una garantía universal: 382 s de observación no son
  monitoreo continuo.
- No cubre corte de energía: `POWER_LOSS_GUARANTEE = NOT_CLAIMED`.
- No sustituye un rig físico cuando la campaña usó un RIG sintético.
- No autoriza mutaciones por sí mismo: cada una requiere la aprobación de §5.
- No elimina la ventana residual *burn-first* (D1) ni convierte en continua la exclusión del SO
  (D7).
