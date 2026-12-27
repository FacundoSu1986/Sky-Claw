# ADR 0007 - Sky-Claw como control plane y MO2 como broker USVFS

**Fecha:** 2026-07-21
**Estado:** Aceptada
**Contexto de origen:** hallazgo F8 de la auditoria externa `Plan claude.txt`.
Este F8 no es el F8 de la auditoria de resiliencia #319 documentada en
`pending_ooda_status.md`.

## Contexto

Los runners externos ejecutados por el daemon standalone no heredan la vista
virtual del perfil de MO2. Un proceso puede terminar con exit code 0 mientras
LOOT, xEdit u otra herramienta solo vio el `Data` fisico. El resultado es un
falso verde con outputs incompletos.

Lanzar `ModOrganizer.exe` no resuelve por si solo el lifecycle: Sky-Claw
necesita conocer el perfil efectivo, la identidad del worker, el resultado, la
cancelacion y los targets fisicos que cubre el rollback. `moshortcut://` no
ofrece ese contrato de forma confiable.

## Decision

Sky-Claw conserva scheduling, HITL, locks y journal. Un plugin Python minimo
cargado por MO2 solo acepta `health`, `launch_worker` y `cancel`; usa
`IOrganizer.startApplication` con perfil explicito para lanzar un worker fijo
de Sky-Claw bajo USVFS. El worker ejecuta una unica operacion allowlisted y
termina.

```mermaid
sequenceDiagram
    participant D as Sky-Claw daemon
    participant B as VfsExecutionBroker
    participant P as Plugin MO2
    participant W as Worker bajo USVFS
    participant T as Tool/nieto

    D->>D: preview + fingerprint
    D->>D: HITL sin worker vivo
    D->>B: VfsJob firmado
    B->>P: launch_worker(profile, manifest)
    P->>W: startApplication bajo USVFS (nace CORRIENDO: en onefile es el bootloader y su hijo Python puede nacer ANTES del assign)
    P->>P: AssignProcessToJobObject sobre el proceso lanzado
    P->>B: launch_ack (solo si el assign tuvo exito, NO prueba que el proceso Python efectivo este en el Job)
    B->>W: supervised (autenticado, ligado al job_id)
    W->>W: attestation del canary
    W->>T: probe nieto + tool allowlisted
    W->>B: VfsJobResult autenticado
    B-->>W: job_result_ack
    B-->>D: resultado, evidencia y outputs
```

### Contrato y seguridad

- IPC loopback con frames length-prefixed y HMAC-SHA256; protocolo versionado.
- Descriptor de sesion y manifests con permisos owner-only, expiracion y firma.
- Identidad de instancia derivada de la ruta MO2 sin exponerla en el ID.
- Cero executables arbitrarios desde IPC. El executable y prefijo del worker
  quedan fijados por `bridge_config.json`; el payload solo usa tool IDs.
- Un owner de broker y un job mutante por instancia MO2. El lock de instancia
  es interproceso y reclama PIDs caidos. Perfil, fingerprint y canary se
  revalidan dentro del worker antes de ejecutar.
- **Fence de supervision.** `startApplication` deja al worker CORRIENDO y la asignacion
  al Job Object ocurre despues; un descendiente creado antes de esa asignacion queda
  FUERA del Job y sobrevive a su terminacion. Por eso el worker no crea el nieto de la
  attestation ni despacha la herramienta hasta recibir un mensaje `supervised`,
  autenticado y ligado a su `job_id`. El fence NO cubre lo que el interprete crea al
  arrancar (imports, anterior al `hello`): en Windows se observaron dos `cmd.exe /c ver`. El broker lo envia UNA vez,
  solo tras un `launch_ack` del bridge para ESE job (que el bridge emite unicamente si
  `AssignProcessToJobObject` tuvo exito), mientras el job siga vivo y no este siendo
  cancelado. Un ack de otro job o de un job no pendiente no autoriza nada; un launch
  fallido corta al worker. El plazo del worker (30 s) solo puede ABORTAR: jamas habilita.
  Un worker que no declara `supervision_fence` en su `hello` es rechazado (sin fallback
  silencioso). Esta revision no modifica el codigo del bridge del arbol: `launch_ack`
  existe desde su primera version (#350) y, en las cuatro versiones del historial, se
  emite despues de `assign`. La compatibilidad del bridge INSTALADO sigue sin verificarse
  y es condicion pendiente antes de retirar el HOLD.
  Actualizacion coordinada: daemon y worker son el mismo ejecutable.
  Limites documentados en `docs/audits/2026-11-02_fence_de_supervision_del_broker.md`.
- Worker y descendientes quedan contenidos en un Win32 Job Object
  `KILL_ON_JOB_CLOSE`. Cancelacion y timeout se envian al plugin y al worker;
  el broker no libera el job ni habilita rollback hasta recibir `worker_exit`
  del monitor de MO2. El worker no termina voluntariamente despues de reportar
  hasta recibir un `job_result_ack`; por eso `worker_exit` sin resultado
  aceptado es un fallo causal, no una carrera resuelta con una espera temporal.
- El cierre del broker se serializa: llamadas concurrentes comparten el mismo
  teardown y no compiten por sockets, descriptor o lock de instancia.
- Si falta bridge, canary, perfil, version compatible o attestation, la
  ejecucion falla cerrada antes de mutar.
- El broker valida que perfil, fingerprint, canary, prueba del nieto y outputs
  del resultado correspondan al `VfsJob` aprobado.

### Fingerprint del perfil (v2, #633)

El digest del estado del perfil se versiona como `skyclaw-vfs-profile-v2`. La v1
hasheaba byte a byte los cinco archivos del perfil y por eso fallo cerrado en el
rig real de PR-586C: MO2 reserializa `plugins.txt` durante `startApplication`
(`CreationGamePlugins::writePluginList`: header, CRLF, encoding System, sin BOM,
solo plugins no primarios) y el perfil paso de 141 B a 96 B sin cambiar que
plugins carga el motor.

v2 hashea `plugins.txt` por su **estado semantico** y tolera unicamente las
transformaciones demostradas como neutras en el lector de MO2: comentarios,
lineas vacias, espacios, BOM, LF/CRLF/CR, lineas sin estrella (para el lector
"deshabilitado" y "ausente" son el mismo estado) y lineas de todo
`primaryPlugins()` —los masters base mas el contenido de Creation Club que el
juego declara en `Skyrim.ccc` (`GameSkyrimSE::CCPlugins()`)—, que el lector
fuerza `ACTIVE` y el escritor omite. El conjunto primario se deriva del game
root que cada lado ya recibe (`physical_data_dir` en el preview,
`virtual_data_dir` en el worker; en produccion ambos son el mismo
`<juego>/Data`). **No** se usa un prefijo `cc`: un mod `ccAlgo.esp` que el juego
no declara sigue siendo estado. Sigue siendo estado el conjunto ordenado de
plugins habilitados no primarios; `modlist.txt`, `loadorder.txt` y los
`settings.*` siguen crudos.

Los nombres son nombres de archivo de Windows escritos con encoding `System`, no
texto ASCII: se aceptan los bytes imprimibles de cualquier pagina de codigo
(espacios interiores incluidos, como `Unofficial Skyrim Special Edition
Patch.esp`) y se rechaza solo lo que el parser no puede interpretar de forma
determinista —caracteres de control (UTF-16 ⇒ NULs), metacaracteres de Windows,
sin extension de plugin, repetido case-insensitive, o sin nombre. El cotejo
case-insensitive usa `lower()` sobre `latin-1` y no `casefold()`, para no
colapsar pares que Windows no considera iguales (`Straße.esp`/`Strasse.esp`). La **identidad** que entra al payload canonico es
esa clave normalizada, no la grafia del archivo: en un filesystem
case-insensitive `*RigCanary.esp` y `*rigcanary.esp` son el mismo plugin, y el
digest no puede depender de como lo escribio el ultimo escritor. La garantia
declarada de la clave es exacta para ASCII y para las paginas de codigo
occidentales/cirilicas del bloque de letras (cp1252/cp1251) y determinista para
cualquier otra entrada; no se afirma ser la tabla de mayusculas completa de
Windows.
Las secciones del digest llevan largo explicito para que el contenido de un
archivo no pueda reencuadrar las demas secciones.

### HITL y rollback

El preview solo calcula la attestation; no mantiene un worker vivo durante la
espera humana. Despues de la aprobacion, el servicio toma el lock y snapshot de
los targets fisicos, crea un worker nuevo y exige el mismo fingerprint. El
rollback sigue bajo `SnapshotTransactionLock` en el daemon, que es quien posee
los snapshots y el journal.

El quinto argumento de `startApplication` es un **nombre de mod de overwrite
forzado**, no una ruta. LOOT usa el overwrite normal de MO2 (string vacio) y
declara como targets los archivos fisicos del perfil. Una tool futura que
necesite salida dedicada debera enviar el nombre validado de un mod administrado,
nunca `<MO2>/overwrite` como path.

### Teardown brokered, deadline y cuarentena (#623, PR #695)

- **Deadline acotado con bridge conectado:** Cuando el bridge MO2 permanece
  conectado pero el worker no sale ni responde a la terminación, el broker no
  cuelga indefinidamente. Un deadline absoluto interno (`connected_worker_exit_deadline_seconds`,
  por defecto 90.0s) expira con `VfsTeardownDeadlineError`. Era 30.0s hasta que el propietario fijó la condición 4
  del HOLD (2026-11-21). El rig real midió colas de 35 s y 43 s entre `job_result` y el Job vacío, con el worker ya
  terminado, y con 30 s esas colas terminaban en cuarentena.
- **Pedido de cierre tras el resultado (cola lenta del proceso lanzado):** con el
  `job_result` ya recibido, si el `worker_exit` no llega dentro de
  `post_result_cancel_grace_seconds` (por defecto 5.0 s, positivo y finito), el broker
  le pide al bridge cerrar el Job con el `cancel` de siempre, **una vez**, y sigue
  esperando hasta el MISMO deadline duro (pedirlo no lo extiende: el envío queda acotado por ese deadline, así que un socket
  que no drena no puede dejar colgado a un job exitoso). Cubre `submit()` y
  las sesiones, que comparten `_await_job_completion`. No relaja nada: `worker_exit` solo
  se emite con el Job VACÍO, así que liberar al recibirlo conserva la garantía; si el
  bridge responde que no pudo terminarlo, o no lo confirma antes del deadline, la
  cuarentena sigue igual; un `job_unknown` es una carrera benigna y no la dispara. Si la
  gracia no es menor que el deadline duro, la política no se activa. *Motivo:* un MO2
  real midió 0,23–0,75 s entre `job_result` y `worker_exit` en lo normal y colas de ~22 s
  y ~43 s por la salida lenta del bootloader (1 de 24 corridas terminó en cuarentena
  con el resultado ya recibido; medición de otra sesión, no reproducida aquí).
- **El código de un cierre pedido no contradice al resultado (2026-12-27):** un `success=True` con salida distinta de 0
  se rechaza (`VfsResultValidationError`), pero el bridge cierra el Job con `TerminateJobObject(…, 1)`, así que el
  pedido del punto anterior volvía como código 1 y descartaba una corrida buena. Pasó en el rig (medición de otra
  sesión): BodySlide avisó que terminó bien y su proceso tardó 8,91 s en salir. Ese código se acepta solo si se cumplen
  las tres cosas: este broker pidió el cierre con el resultado ya recibido (`_send_bridge` lo anota al escribir el
  `cancel`, así que vale para la demora, para `close()` y para `cancel()` de una sesión), el código es el del cierre
  (1) y el bridge informa
  `job_empty_without_termination=False`. Todo lo demás se sigue rechazando: otro código, un worker que salió solo,
  un Job que cerró MO2, un cierre pedido antes del resultado o un `job_unknown`. No cambian el bridge ni el protocolo:
  el dato ya viajaba, y cambiar el bundle obligaría a reinstalar el plugin. *Límites:* el código original del worker no
  se conoce si el cierre lo tapó, y un worker que salga solo con 1 en el instante en que el bridge atiende el pedido
  no se distingue. En los dos casos el resultado ya se había recibido y validado. Anclas:
  `tests/test_vfs_teardown_deadline.py`.
- **Principio de terminalidad demostrada:** La ausencia de evidencia terminal
  (`timeout`, `bridge_error`, `job_unknown`) **no** equivale a terminalidad.
  El broker jamás asume que un worker está muerto (`set_result(None)`): ni con el
  bridge vivo ni después de perderlo. Si el bridge se desconecta y no reconecta en
  `fence_grace_seconds` (30 s por defecto), el fence vence con
  `VfsBridgeLostTeardownError` y cuarentena (F1, auditoría de código sobre `3f8547c8`:
  la premisa «sin reconexión = MO2 caído = kill-on-close» no se sostenía, porque el
  descriptor vencía a las 24 h y el bridge lo rechazaba con MO2 y el Job vivos). El
  descriptor se renueva cada hora (`descriptor_renewal_seconds`) mientras el broker
  vive, para que el bridge siempre pueda volver y traer el `worker_exit`. Ancla del
  censo de `set_result(None)`: `tests/test_vfs_teardown_deadline.py`.
- **Veto de rollback fail-closed:** Si la terminalidad del worker es desconocida,
  se marca `terminality_unknown = True` y `teardown_error` en la excepción.
  `SnapshotTransactionLock` y `DirectoryRollback` consultan `exception_forbids_rollback(exc)`
  y vetan la restauración de backups, protegiendo al disco de carreras contra un
  árbol de procesos que podría seguir mutando.
- **Cuarentena de instancia:** Una terminalidad indeterminada marca la instancia
  en memoria y persiste un archivo atómico `.{instance_id}.quarantine` en `state_dir`.
  Cualquier intento posterior de abrir sesión o enviar jobs mutantes en esa instancia
  falla inmediatamente con `VfsInstanceQuarantinedError`, incluso si el broker o daemon
  se reinicia.
- **Liberación de cuarentena:** La cuarentena sólo se levanta de dos formas:
  1. Automática: Si llega un `worker_exit` tardío que demuestra que el Job Object
     finalizó.
  2. Manual: Un operador invoca `release_quarantine(evidence="...")` proveyendo
     evidencia explícita (e.g., constatación en el Administrador de Tareas).
- **Limpieza local vs exclusividad:** `close()` en el broker limpia sockets,
  servidor y descriptor localmente aun cuando un job activo expire por teardown error,
  pero la exclusividad mutante queda protegida por el marcador de cuarentena.

## Alcance implementado

- Infraestructura completa del broker, worker, plugin, instalador y empaquetado.
- Operaciones worker `health` y `loot_sort`.
- Modos de operador `install-vfs-bridge` y `vfs-health` sin arrancar el daemon
  completo.
- Modo de operador `vfs-quarantine` (`status` / `release`), también sin arrancar
  el daemon: lee la cuarentena persistida y la libera con evidencia explicita y
  solo si no hay un dueño vivo del lock. Cubre las tres formas persistidas
  (marcador, lock envenenado y lock huerfano) porque borrar solo el marcador no
  alcanza: el proximo arranque reclamaria el lock y volveria a aislar la
  instancia. `lods_status` del agente expone `cuarentena_vfs` cuando existe.
- LOOT es el primer ritual productivo migrado en sus dos entry points: agente
  lock-only y Supervisor GUI con preview pre-HITL.
- El guard evita que esos paths reconstruyan un `LOOTRunner` standalone.

xEdit, Wrye Bash, Synthesis, DynDOLOD y los demas runners externos aun deben
migrarse al mismo broker antes de declarar cerrado el F8 transversal. No se
considera correcto ocultar esa deuda detras de que LOOT ya este protegido.

## Consecuencias

- Se distribuye y versiona un plugin MO2 adicional.
- Mover o reemplazar el executable de Sky-Claw exige reinstalar el bridge para
  actualizar el worker fijo.
- La compatibilidad debe revalidarse por version de MO2/USVFS; CI solo valida
  contratos y lifecycle con fakes y sockets locales.
- `moshortcut://` no forma parte del backend de produccion.

## Verificacion runtime

El 2026-07-22 se ejecuto `vfs-health` contra MO2 2.5.2 (`9c130cbf`) y USVFS
0.5.6.1, perfil `Default`, en Windows. Paso con exit code 0 tanto con el broker
arrancado antes de MO2 como con MO2 ya abierto. Worker y nieto leyeron el mismo
canary de `Realistic Water Two SE`, ausente del `Data` fisico, y no quedaron
procesos al cerrar.

El primer smoke detecto y este PR corrigio tres defectos que los fakes no
reproducian: `QTimer` creado desde el thread de carga del plugin, logging Unicode
que mataba el thread de reconexion del Python embebido y
`waitForApplication` invocado desde un `threading.Thread`. El bridge ahora usa
una senal Qt encolada, mensajes ASCII-safe y espera Win32 directa con cierre del
HANDLE propiedad del plugin.
