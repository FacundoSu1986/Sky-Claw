# AGENTS.md — MO2, perfiles y USVFS

Aplican [`../AGENTS.md`](../AGENTS.md), que es el SOP canónico, y las reglas
raíz. Para el cierre y la recuperación, seguí
[Operar Sky-Claw en un rig](../../../AGENTS.md#operar-sky-claw-en-un-rig).

## Fuentes obligatorias

`profile_sandbox.py`, `vfs_broker.py`, `vfs_worker.py`,
`vfs_attestation.py`, `vfs_contracts.py` y ADR 0007.

## Invariantes

- Instancia y perfil explícitos; drift falla cerrado.
- **La identidad de un nombre de mod no distingue mayúsculas** (#838): MO2 resuelve
  `mods/<Nombre>` contra NTFS, así que `X` y `x` son el mismo mod. Todo mutador del
  `modlist.txt` (`add_mod_to_modlist` —sus dos ramas y las dos formas de pedir máxima
  prioridad—, `remove_mod_from_modlist`, `toggle_mod_in_modlist`) compara con la única clave
  `vfs._clave_de_nombre_de_mod`, que usa `lower()` y **no** `casefold()` (NTFS sí
  distingue `Straße` de `Strasse`) — la misma identidad que asume
  `ganadores._exigir_enabled` y `vfs_attestation._case_insensitive_key`. Al escribir se
  conserva la grafía que ya estaba en el archivo; sólo se usa la del caller si el mod
  no estaba. Ancla: `tests/test_mo2_modlist_identidad_sin_mayusculas.py` (enumera las
  ramas, el límite `lower`/`casefold`, los mutadores y los callers).
- El canary debe probar visibilidad virtual, no sólo el directorio físico.
- La promoción usa baseline, backup, escritura transaccional y rollback.
- Si falla el rollback, preservar el backup.
- Timeout/cancelación termina y recolecta (`reap`) el worker y todo su árbol de
  procesos descendientes.
- **El bridge anuncia UNO de dos proveedores de contención** (`protocol.PROVEEDORES_DE_LANZAMIENTO`, conjunto cerrado).
  `late_assign_v1` es el de MO2 stock, o sea toda instalación normal: asigna al Job, por HANDLE, el proceso que
  devolvió `startApplication`. `job_list_v1` crea el proceso ya dentro del Job y hoy sólo existe en la pareja de
  laboratorio WB315; `TOOL_IDS_QUE_EXIGEN_JOB_LIST` (`wrye_bash`) no corre sin él. Un JobList configurado y roto falla
  cerrado: no degrada a `late_assign_v1`. La capacidad se acredita antes de lanzar, el ack identifica al Job por nombre
  y tiene que declarar el mismo proveedor que el `hello`; sin uno admitido se rechaza el launch antes del spawn. Un PID
  o PPID no autoriza adopción posterior. Ancla: `tests/test_vfs_proveedor_dual.py`. El análisis H-01 (#877) conserva su valor histórico para el código que
  consultaba descendientes y para consumidores standalone de `psutil.Process.children` ajenos al lanzamiento VFS.
- **El worker no crea el nieto de la attestation ni despacha la herramienta antes de estar
  supervisado.** Espera `supervised` (autenticado, ligado a su `job_id`) ANTES de la
  attestation, que crea el proceso nieto. El broker lo envía una vez, solo tras el
  `launch_ack` con el `containment` que anunció el bridge y el nombre del Job pedido. El plazo solo
  puede abortar, nunca habilitar; un worker sin `supervision_fence` en el `hello` se rechaza.
  Anclas: `tests/test_vfs_fence_de_supervision.py` (protocolo, enumera `ALLOWED_VFS_TOOL_IDS`),
  `tests/test_vfs_fence_e2e_proceso_real.py` (worker real) y
  `tests/test_vfs_job_containment_windows.py` (Job Objects reales). Un consumidor nuevo del
  broker hereda el fence: no lo reimplementes por herramienta.
- **El worker efectivo prueba que vive en el Job de ese launch antes de hablar con el broker** (P2). En un
  `.exe` PyInstaller *onefile* Python puede correr en un hijo del bootloader. El broker elige por launch un nombre de Job
  inadivinable (`Local\SkyClawVfs-<128 bits>`, `_registrar_job`: el único punto por el que pasan `submit` y
  `open_session`); el bridge crea el Job con ese nombre (rechaza uno preexistente y concede solo consulta en su
  DACL) y lo confirma en el `launch_ack`; el worker lo abre con `JOB_OBJECT_QUERY`, pregunta
  `IsProcessInJob(<este proceso>, <ESE handle>)` —**nunca `NULL`**: contra `NULL` el SO responde `TRUE` para
  CUALQUIER Job—, exige `KILL_ON_JOB_CLOSE` sin breakaway y contabilidad consistente del Job (`activos >= 1`,
  `totales >= activos`), y **cierra su handle** (`KILL_ON_JOB_CLOSE` solo dispara al cerrarse el último). Desde
  #1246 el worker no enumera, adopta ni termina descendientes por PID/PPID: ante falla, `abortar_por_identidad`
  (`vfs_arranque.py`) registra `ERROR`/`CRITICAL`, sale con 72 sin abrir un socket y deja la terminación al
  bridge, que solo alcanza a los procesos de SU Job: uno creado antes de la asignación por handle queda fuera y puede
  seguir vivo. Cualquier falla, incluida la de construir la API de Windows, es un `JobIdentityError`
  (no un error crudo); si la verificación y el cierre del handle fallan a la vez, viaja la causa de la verificación
  y el cierre se registra. El broker solo autoriza con el nombre pedido en el ack **y** en el
  `hello`. El HMAC acredita la autenticidad del canal y la consulta del Job acredita pertenencia.
  Anclas: `tests/test_vfs_job_identity.py` (lógica, API falsa), `tests/test_vfs_job_identity_anclas.py` (enumeran
  quién toca `job_object`, quién suelta un job y quién fabrica una prueba),
  `tests/test_vfs_job_identity_windows.py` y `tests/test_vfs_job_identity_e2e_windows.py` (procesos y Job reales;
  el e2e corre también contra el `.exe` congelado con `SKYCLAW_FROZEN_EXE`). `_CONTENCION_DEL_WORKER_VERIFICADA`
  (PR #854, DynDOLOD) se levantó a `True` el 2026-11-22, y `_CONTENCION_SYNTHESIS_VERIFICADA`
  (`brokered_synthesis.py`, Synthesis) se levantó a `True` el 2026-12-08, ambas con evidencia sobre el binario
  final y `APTO` del auditor independiente con evidencia propia; ambos levantamientos preceden a #1246,
  permanecen en `True` por decisión del propietario (SEC-01 de contención VFS, 2026-12-25; no es el SEC-01 de
  `generate_lods`) y tienen pendiente la re-verificación en rig real Windows + MO2/USVFS sobre el árbol post-#1246.
  LOOT brokered usa la misma contención sin barrera propia y su rig (2026-12-12) también es anterior a #1246: le falta
  la misma re-verificación. Volver cualquiera de los dos literales a
  `False` reimpone su HOLD (ver `docs/audits/2026-11-01_e3r3_job_object_supervision_fence.md` y PR #1142).
- **A Skyrim se lo reconoce por un HANDLE abierto dentro del Job; un PID sólo sirve para pedir ese handle** (NGIO,
  `vfs_proceso_del_job.py`). `skse64_loader.exe` crea al juego y termina, así que el worker nunca lo tiene como hijo
  propio. El kernel lista los miembros del Job y, sobre el handle de cada uno, se comprueban pertenencia, imagen y hora
  de creación; ese handle se conserva hasta leer la salida, de modo que un PID reciclado o el Skyrim que abrió el usuario
  no se pueden confundir. Dos juegos, otra instalación o un Job ilegible fallan cerrado; un miembro que no se pudo leer
  deja la foto incompleta y no acredita a nadie. El worker no termina procesos: el árbol lo cierra el Job, y por eso el
  handle del Job se suelta en cada foto. `ATRIBUCION_DE_SKYRIM_VERIFICADA` (`vfs_contracts.py`) es el único interruptor:
  en `False` reimpone el rechazo de #1246 en broker, worker, servicio, runner y aprobación. Anclas:
  `tests/test_vfs_proceso_del_job.py` (decisiones y nombres prohibidos por AST),
  `tests/test_vfs_proceso_del_job_windows.py` y `tests/test_vfs_ngio_e2e_windows.py` (procesos y Job reales) y
  `tests/test_grass_generacion_e2e_windows.py` (el servicio completo, con una caída y su relanzamiento).
- **La cuarentena del broker se libera con UNA sola pieza y con evidencia** (H-4). La cuarentena persiste de tres
  formas (marcador `.<instancia>.quarantine`, lock envenenado `quarantined: true` y lock de un broker que murió sin
  cerrar) y borrar solo una no alcanza: el próximo arranque reclama el lock huérfano y la reimpone.
  `vfs_quarantine.py` contesta «¿está en cuarentena y por qué?» y la libera (`--mode vfs-quarantine`); para decidir si
  un lock está huérfano reusa `vfs_broker.lock_de_instancia_tiene_dueno_vivo`, la ÚNICA definición (el broker la usa
  para reclamar), y para el dueño de un lock envenenado `vfs_broker.proceso_dueno_sigue_vivo` (PID **y** `create_time`:
  un PID reciclado por otro proceso —incluido el de quien consulta— no es el dueño; un lock antiguo sin `create_time` se asume vivo): no las copies.
  Los DOS escritores del lock envenenado guardan `create_time` (lo ancla un test por AST). Exige evidencia no vacía, se niega con un dueño vivo del lock (un broker vivo la
  volvería a persistir desde su memoria), borra el lock —releído y sin cambios— ANTES que el marcador (un fallo a mitad
  deja siempre cuarentena entera) y registra `CRITICAL`. **Límite conocido:** entre la relectura y el `unlink` del lock
  queda una ventana mínima en la que un broker que arranque justo entonces podría reclamar el huérfano; es la misma
  ventana de `_acquire_instance_file_lock` (reclamo = `unlink` + `O_EXCL`, sin mutex entre procesos), por eso el
  procedimiento pide cerrar Sky-Claw antes. Cerrarla de verdad exige que el broker participe de un protocolo de lock
  distinto: no se arregla desde el liberador. Todo escritor nuevo del estado de cuarentena es un mutador más:
  tiene que entrar al conjunto congelado. Anclas: `tests/test_vfs_quarantine.py` (fabrica cada estado con el broker REAL
  y exige que lo que dice el módulo coincida con lo que el broker hace al arrancar) y
  `tests/test_vfs_quarantine_anclas.py` (enumera por AST quién muta el marcador/lock, los sitios que arman la ruta de
  estado y que todo `--mode` esté documentado).
- **El bridge prueba qué bundle EJECUTA y el broker solo acepta el de su producto** (H-5, B-1). `PROTOCOL_VERSION` no
  distingue versiones del plugin (no cambió con #856, #860 ni #877), así que el `hello` del bridge lleva `bundle_digest`:
  el SHA-256 de todos los archivos de `plugin_bundle/skyclaw_bridge/` (`protocol.bundle_digest`: ruta relativa + contenido,
  sin `__pycache__`, bytecode ni la `bridge_config.json` por instancia; un enlace dentro del bundle es un error). Una sola
  fuente para el producto: `bridge_bundle.digest_del_bundle_del_producto`, que consumen el instalador (registra el digest en
  `bridge_config.json` y verifica la copia contra la fuente) y el broker (`_verificar_el_bundle_del_bridge`; un bridge sin
  digest o con otro se rechaza con la instrucción de reinstalar y reabrir MO2). El plugin lo calcula **una vez al cargar el
  módulo**, nunca por `hello`: un reinstall con MO2 abierto cambia el disco, no el código en ejecución. El `hello` del bridge
  se arma solo con `runtime.bridge_hello`; el del worker no lleva digest (es el mismo ejecutable que el daemon). Anclas:
  `tests/test_mo2_bridge_identidad_del_bundle.py` (enumera cada archivo real del bundle y el único literal de `hello`
  de bridge por AST). Un archivo nuevo en el bundle participa solo; un literal de `hello` nuevo rompe el ancla.
- **El outbox del bridge se consume en UN solo lugar y un evento que no se pudo enviar vuelve al FRENTE** (H-14, B-2).
  `runtime.flush_outbox` es el único que saca eventos de `BridgeEventOutbox`; si `send` falla, `requeue_front` lo devuelve al
  frente (sin tocar `unfinished_tasks`, para que el apagado lo siga esperando) y el error se propaga. Un `put` de lo que se
  sacó lo mandaría al final y, tras reconectar, `worker_exit` saldría antes que `launch_ack`. Nadie más consume el outbox:
  `plugin.py` solo lo produce (`put`) o espera (`wait_until_drained`). Anclas: `tests/test_mo2_bridge_orden_de_eventos.py`
  (reconexión, propiedad con productor concurrente y AST de consumidores). **Cerrar MO2 a mitad de una corrida** puede dejar la
  instancia en cuarentena (el drenaje del apagado es de 2 s y el broker no puede probar que el worker terminó sin su
  `worker_exit`): es lo esperado y se libera con `--mode vfs-quarantine`; no lo «arregles» ampliando el plazo.
- **Al operador no se le pregunta por una corrida que el backend no puede servir** (H-6, B-3). Toda pregunta anterior al
  `spawn` pasa antes por `preflight_del_backend` (`dyndolod_runner.py`, la ÚNICA pieza que lee la capability
  `preflight_backend` de la strategy; es obligatoria: una strategy sin ella es «no lista»). La brokered mira primero
  `broker.quarantine_reason` (estado local; `open_session`/`submit` la rechazan aunque el bridge esté conectado) y después espera
  con `broker.wait_until_ready()`, devolviendo el motivo del broker sin reescribirlo (el del bundle viejo de B-1 ya trae la
  instrucción de reinstalar); `VfsRequiredDynDOLODSpawnStrategy` (la barrera de contención) responde «no listo» con su razón.
  Sólo espera: no abre sesiones ni lanza jobs. Una strategy de spawn nueva declara `preflight_backend` o rompe
  `tests/test_dyndolod_preflight_del_backend.py`, que también clasifica TODO sitio de `request_approval` (la compuerta HITL
  del dispatcher se protege con `GenerateLodsStrategy.prepare_for_approval`): una pregunta nueva antes del spawn necesita su preflight.
- `ganadores.py` (NP-A0d) contesta UNA vez «¿qué capa provee esta ruta virtual en el overlay del perfil?». Recibe `enabled` ya
  normalizado por `vfs_attestation.read_enabled_mods` (no parsea el modlist: un test lo ancla), recorre con
  `links.iter_archivos_propios` (no entra a enlaces), trata `overwrite` como la capa más alta y un `*.mohidden` como ausente, y
  falla cerrado ante un mod habilitado sin carpeta, un nombre repetido o un árbol que pasa el tope. Es una vista ESTRUCTURAL:
  no prueba que USVFS mapee lo resuelto (eso es el canary del broker) ni considera el game data físico.
  Su único consumidor es `native_parallax/diagnostico_perfil.py` (NP-A0e/A0g, solo lectura: avisa cuando otro mod, `overwrite` o un
  mod de control tapa la entrada o la salida del generador); está clasificado en la Familia A del censo de
  `tests/test_mo2_modlist_priority.py` porque interpreta la prioridad, y el censo de `tests/test_native_parallax_diagnostico_perfil.py` congela
  que `indexar_ganadores` se llame solo desde ahí.

## Verificación segura

Los tests no sustituyen el
[smoke real](../../../docs/operations/real_rig_validation.md).
