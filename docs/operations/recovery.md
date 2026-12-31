# Recuperación

> **Audiencia:** operadores ante startup parcial, cancelación o fallo de una
> operación.
>
> **Estado:** Implementado con límites específicos por runner.
>
> **Fuentes canónicas:** `sky_claw/app_context.py`,
> `sky_claw/app/core/db_lifecycle.py`,
> `sky_claw/app/db/`, `sky_claw/app/db/rollback_veto.py`,
> `sky_claw/local/mo2/profile_sandbox.py` y
> `sky_claw/local/mo2/vfs_broker.py`.
>
> **Última verificación integral:** 2026-07-25 sobre `origin/main` `c6ab35e`.
>
> **Sincronización DB/lifecycle:** 2026-08-16 sobre `main` `7156718`.
>
> **Contrato de cuarentena VFS:** 2026-10-07 (Issue #623 / PR #695).

## Principio

Detener productores, preservar evidencia y recuperar desde la última frontera
durable conocida. No borrar archivos de control para forzar un estado limpio.

## Startup o shutdown parcial

`AppContext` registra recursos en `AsyncExitStack`. Ante fallo de startup,
revierte lo ya adquirido. En shutdown, cierra servicios antes de completar el
lifecycle de base de datos. Una cancelación no autoriza a omitir el cierre.

Si el proceso no termina:

1. no iniciar una segunda instancia;
2. revisar logs y handles;
3. identificar broker, worker y nietos;
4. confirmar que la base cerró o reportó cierre incompleto;
5. escalar con la evidencia antes de matar procesos.

Para SQLite gestionado, un cierre solicitado impide nuevas admisiones y espera
el trabajo ya admitido antes del checkpoint/cierre. Un
`DatabaseLifecycleShuttingDownError` durante esta fase indica rechazo deliberado
de trabajo nuevo; no debe resolverse abriendo una conexión paralela ni llamando
`aiosqlite.connect()` por fuera del lifecycle.

Si `shutdown_all()` reporta cierre incompleto, conservar la evidencia y reintentar
el shutdown de forma explícita. `init_all()` no debe usarse para ocultar un cierre
incompleto: el lifecycle rechaza esa reapertura hasta resolver el estado retenido.

## Operación transaccional

Revisar en este orden:

1. journal de operación y transacción;
2. propiedad y lease del lock;
3. snapshot o backup;
4. estado del artefacto;
5. resultado de rollback.

`ProfileSandbox` clona el directorio del perfil y comparte `overwrite`. La
promoción compara el baseline para detectar drift. Si una escritura falla,
restaura desde backup; si el rollback también falla, conserva el backup y
eleva `SandboxRollbackError`. Ese backup no debe eliminarse.

## SQLite/WAL

No borrar `-wal` ni `-shm`. El lifecycle manager coordina checkpoints y cierre;
la eliminación manual puede destruir evidencia o datos no checkpointed.

En consumidores lifecycle-backed, `get_connection(path)` no conserva el derecho
de uso de la conexión después de retornar. Para diagnosticar o corregir código,
una unidad SQL debe permanecer dentro de `operation(path)` o
`transaction(path)`, según corresponda. Sacar el SQL del boundary puede
reintroducir la carrera en la que shutdown cierra la conexión entre resolución y
uso.

Un `-wal`/`-shm` presente después del cierre no prueba por sí solo corrupción: si
el checkpoint TRUNCATE completó y existe otro owner abierto sobre el mismo
archivo, SQLite puede conservar los sidecars hasta que cierre la última
conexión. Usar los logs/resultados del checkpoint y ownership real antes de
clasificar el incidente.

## Cuarentena de instancia VFS (Issue #623 / PR #695)

Cuando un teardown brokered VFS sufre timeout de espera de salida (`worker_exit`)
o fallo de terminación de Job Object con bridge vivo, la terminalidad del worker
queda indeterminada (`terminality_unknown = True`). Lo mismo pasa si el bridge MO2
se desconecta y **no reconecta** dentro de `fence_grace_seconds` (30 s por defecto,
`VfsBridgeLostTeardownError`): que el bridge no vuelva no prueba que MO2 cayó ni
que el Job quedó vacío, así que el broker no asume el worker muerto (F1, auditoría
de código sobre `3f8547c8`). El descriptor del broker se renueva cada hora mientras
el broker vive, así que un bridge que reconecta más tarde (MO2 vivo) puede traer el
`worker_exit`. Eso **no libera la cuarentena**: deja registrada la prueba de que el
worker terminó, y la libera el operador (ver «Prueba terminal tardía»).
Cerrar Sky-Claw con un job en vuelo y MO2 caído deja la cuarentena persistida para
el próximo arranque. En este escenario:

1. **Principio de seguridad operacional:** `timeout != terminalidad`. Rollbacks
   automáticos y nuevas operaciones mutantes son vetados (`VfsInstanceQuarantinedError`).
2. **Marcador persistente:** El broker crea un archivo atómico en disco:
   `<runtime_state_dir>/.<instance_id>.quarantine`
   que contiene metadatos JSON auditables (`job_id`, `session_id`, `pid`, `reason`, `error_type`, `detail`, `timestamp`).
   En caso de fallo de E/S al escribir dicho marcador, el broker activa el camino fail-closed de emergencia
   envenenando el descriptor de file lock `<runtime_state_dir>/.<instance_id>.lock` con `"quarantined": true`
   y retiene el lock al cerrarse.
3. **Persistencia entre reinicios:** Nuevas aperturas de sesión VFS (`open_session`,
   `submit`) sobre la misma instancia serán rechazadas mientras el archivo de cuarentena
   o el envenenamiento del lock existan.

### Procedimiento del operador

Para prevenir locks huérfanos y elegir entre la GUI y la CLI, consultá
[Operar Sky-Claw en un rig](../../AGENTS.md#operar-sky-claw-en-un-rig).

Si se detecta `VfsInstanceQuarantinedError`:

1. **Inspeccionar árbol de procesos:**
   Verificar si el proceso worker o procesos hijos (xEdit, LOOT, DynDOLOD, dlls inyectadas por USVFS)
   siguen vivos en el sistema operativo:
   ```powershell
   Get-Process -Name "*DynDOLOD*", "*xEdit*", "*LOOT*", "*usvfs*" -ErrorAction SilentlyContinue
   ```
2. **Prueba terminal tardía:**
   Si el broker sigue en ejecución y el worker del job en cuarentena finalmente sale, su `worker_exit`
   tardío queda anotado en el marcador como `late_terminal_proof` (sólo si coinciden `job_id` y
   `job_object`; un evento de otro job no cambia nada). **La instancia sigue bloqueada:** que el worker haya
   terminado no prueba que el perfil y los archivos hayan quedado bien, y eso el broker no lo puede
   comprobar. Con esa prueba ya no hace falta buscar el proceso: revisá el perfil y los archivos del job,
   y liberá con evidencia por el paso 4 (o `--mode vfs-quarantine` con Sky-Claw cerrado).
3. **Lock huérfano sin trabajos (GUI):**
   Si un Sky-Claw anterior se cerró sin limpiar, el arranque siguiente reclama su lock y deja la instancia
   en cuarentena **sin job registrado** (razón «reclamación de lock huérfano…»). Si el broker nuevo no tiene
   trabajos propios en curso, el panel de la etapa 9 muestra «Liberar cuarentena». «Sin job registrado» no
   prueba que no quede trabajo: el Sky-Claw anterior pudo morir a mitad de uno sin escribir el marcador. Por
   eso el botón pide escribir qué se verificó: que no queda otro Sky-Claw abierto ni nada que haya lanzado
   (el worker `SkyClawApp.exe --vfs-worker`, TexGen, DynDOLOD, LODGen…). Después llama a
   `AppContext.liberar_cuarentena_vfs`, que vuelve a comprobar
   que la cuarentena es liberable y usa `release_quarantine` del broker vivo (registro `CRITICAL` con la
   evidencia). Cualquier otra cuarentena (con job, marcador ilegible, lock envenenado) no ofrece el botón
   y sigue por los pasos de abajo (rig MVP 2026-12-07, P12).
4. **Recuperación manual del operador:**
   Si se confirma documental y operativamente que el árbol de procesos está 100% muerto
   (por ejemplo, tras terminación forzada y verificación de handles liberados):
   - **Broker en ejecución:** Usar la operación autorizada de API:
     `await broker.release_quarantine(evidence="verificacion_operador_procesos_muertos")`.
     Esta operación es transaccional y fail-closed: valida evidencia no vacía, elimina el marcador
     en disco, reconcilia el payload del lock de instancia y limpia el estado en memoria. Si el disco
     falla al sanearse, la operación falla y mantiene la instancia en cuarentena.
   - **Intervención manual en disco (broker detenido):** Sólo cuando el proceso del broker ya finalizó,
     se puede remover manualmente el archivo de marcador `.<instance_id>.quarantine` y verificar que el
     archivo `.<instance_id>.lock` no contenga `"quarantined": true` antes de reiniciar el broker.
     (Si el broker continúa en ejecución, borrar únicamente el archivo en disco no desactiva la cuarentena
     en memoria del proceso activo; debe usarse la API).

## Reserva de load-order pendiente (rig MVP 10/12, P24)

Si una corrida de LOOT o Grass no pudo acreditar su cierre, la reserva durable del orden de carga queda tomada y
ninguna corrida nueva entra. La reserva no expira: ni el tiempo ni un reinicio la borran. La recuperación es del
operador, por la GUI («Recuperar orden de carga» en el resultado de LOOT) o por
`--mode load-order-cutover --cutover-action reservation-status|reservation-release` (ver `docs/api/cli_ref.md`):

1. Cerrá Sky-Claw (o esperá a que no haya ritual en curso) y confirmá en el Administrador de tareas que no queda
   ningún proceso que coopere con el orden de carga: otro Sky-Claw (cualquier versión), LOOT ni
   `SkyClawApp.exe --vfs-worker`. La primitiva sólo ve las operaciones de su propio proceso; un lease perdido o vencido
   no prueba que la operación terminó, así que esto lo confirmás vos antes de tocar archivos o la reserva.
2. Revisá cada archivo que nombran los snapshots del resultado (`plugins.txt` y `loadorder.txt` del perfil y, si
   figuran, sus copias de `%LOCALAPPDATA%`); los que no estén como los querés, restauralos desde esos snapshots
   (`.skyclaw_backups/snapshots/...`).
3. Recuperá la reserva con lo que verificaste como evidencia. Queda en el log como `CRITICAL`.

La primitiva se niega con otro token, con un lease vigente o con una operación en vuelo en el proceso.

Desde este cambio, un LOOT que nunca llegó a lanzarse (MO2 cerrado: el puente no se conectó) ya no deja la reserva
pendiente: el broker marca el job como no remitido y LOOT lo informa como precondición («abrí MO2»).

## Cierre de incidente

Una recuperación termina sólo cuando el perfil, el artefacto, el journal, el
lock y el árbol de procesos son coherentes. Documentar cualquier punto no
verificado.

La sincronización DB/lifecycle de 2026-08-16 no reverifica integralmente los
procedimientos de `ProfileSandbox`, VFS ni todos los runners.
