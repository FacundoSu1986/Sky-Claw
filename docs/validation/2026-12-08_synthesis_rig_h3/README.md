# Rig Synthesis — re-medición H3/U-08 (2026-12-08)

Paquete de evidencia de la muerte dura de Synthesis y de la reconciliación de arranque (U-08) en Windows 10 + MO2 portable 2.5.2 / USVFS 0.5.6.1 / Skyrim SE 1.6.1170. Base `6479b188ab31f3f31979b6df1fda0c1af78bd05d`, que **incluye `36d5edcb`** (verificado con `git merge-base --is-ancestor 36d5edcb HEAD` → 0). Sin cambios de producto y sin merge.

## Semáforo

| Caso | Estado | Evidencia |
|---|---|---|
| **P0** — inventario | **PASS** | `cases/p0-inventario.json`: G: NTFS; raíz y rollbacks; TX 29–33; lock |
| **P1** — estado inicial | **PASS** | `cases/p1-estado-inicial.json`: snapshot verificado por hash; raíz `fe9b…`; 0 rollbacks; lock libre |
| **H3-kill** — muerte dura | **PASS** | `cases/h3-kill.json`: backup único `…rollback-1796726174976461100`; raíz vacía; TX 34 `pending`; lock vivo hasta 07:46:14 |
| **H3-control** — lock vivo | **PASS** | `logs/h3-control-producto.log`: «Reconciliación de 'synthesis' salteada: el lock 'Synthesis.esp' sigue vivo»; raíz y backup intactos |
| **H3-recover** — lock vencido | **PASS** | `cases/h3-recover.json` y `logs/h3-recover-producto.log`: «Restaurado … desde el backup huérfano»; raíz `fe9b…`; 0 rollbacks |
| **H3-varios** — opcional | **NO EJECUTADO** | Sólo aplica si control/recover pasan; no es requisito de DONE |

**Estado final: `DONE`.**

## Método

- Candidato local: una sola línea, `sky_claw/local/mo2/brokered_synthesis.py:48 → _CONTENCION_SYNTHESIS_VERIFICADA = True`. Nunca se commiteó ni pusheó. `.exe` candidato SHA-256 `742fd615…` (56.347.072 B), smoke PASS.
- `SKYCLAW_ISOLATED=1` en driver, AppContext y recuperación; HOME aislado del rig; `TEMP/TMP=mo2\tmp`.
- H3-kill: watcher externo (`driver/h3_watch.py`) detecta el directorio `.rollback-<nonce>` nuevo, ejecuta `taskkill /F /T /PID <driver>` y captura el estado posterior. El driver no se auto-mata.
- H3-control/H3-recover: levantan **sólo AppContext** (`start_full`), con `bridge=False`; no usan el supervisor ni lanzan Synthesis. Esperan el retorno de `start_full`, no un sleep fijo.
- El log del producto va a `logs/<caso>-producto.log` mediante un handler de root a nivel DEBUG con redacción; el logger del driver queda separado y con `propagate=False`.
- Lock: se lee `get_lock_info("Synthesis.esp")` antes de cada recover y se registran `agent_id`, `acquired_at`, `expires_at`, `is_expired` y hora local. No se asume TTL.
- Cuarentena: el driver **no** llama `release_quarantine`. Antes de H3-kill hubo una cuarentena por lock de instancia huérfano de intentos previos; el operador verificó (0 workers/jobs vivos) y la liberó a mano con `driver/operator_release_quarantine.py`. Evidencia en `logs/quarantine-verificacion.json` y `logs/quarantine-release.log`.
- No se usó `DistributedLockManager.force_release()`. No se restauró la raíz a mano después de la muerte dura.

## Oráculos y resultado

### H3-kill
- `logs/h3-kill-producto.log` contiene `Transaction started` y `Directorio movido aparte para rollback: ... -> ...rollback-1796726174976461100`.
- `cases/h3-kill.json`: raíz posterior **vacía** (0 archivos), backup único con `Synthesis.esp` `fe9b7b8a…`, TX 34 `pending`, lock `synthesis-service` vivo con `expires_at` 07:46:14.

### H3-control (negativo, lock vivo)
- `logs/h3-control-producto.log` contiene:
  `Reconciliación de 'synthesis' salteada: el lock 'Synthesis.esp' sigue vivo (ritual en curso).`
- `cases/h3-control.json`: lock vivo antes y después; raíz vacía; backup intacto con `fe9b…`.

### H3-recover (positivo, lock vencido) — PASS
- Esperó a `expires_at + 30 s` (07:46:44) sin forzar nada.
- `logs/h3-recover-producto.log` contiene a las 07:46:45: «Restaurado '…Sky-Claw Synthesis Output' desde el backup huérfano de una muerte dura previa…».
- `cases/h3-recover.json`: raíz antes vacía → después `Synthesis.esp fe9b…`; 0 rollbacks; árbol restaurado == backup; lock posterior `None`; TX 34 sigue `pending` (observación sin aserción).
- Cierre `cases/cierre.json`: raíz buena, 0 rollbacks, lock `None`, 0 procesos del rig.
- Archivos: `cases/h3-recover.json`, `logs/h3-recover-producto.log`, `extracts/journal-h3-recover.json`.

## Comandos exactos

```powershell
# Base
git -C E:\Skyclaw_Main_Sync fetch origin
git -C E:\Skyclaw_Main_Sync merge-base --is-ancestor 36d5edcb origin/main

# Candidato (local, nunca push)
git -C E:\Skyclaw_Main_Sync worktree add -b rig/synthesis-h3-candidate-20261208 `
  E:\Skyclaw_Main_Sync\.worktrees\rig-synthesis-h3-candidate-20261208 6479b188
# editar la línea 48 a True
uv run --with pyinstaller pyinstaller sky_claw.spec --clean --noconfirm
python scripts/smoke_frozen_executable.py <exe>

# P0/P1
python driver/h3_driver.py p0 --worktree <base>
python driver/h3_driver.py p1 --worktree <base>

# H3-kill
python driver/h3_watch.py --control driver/h3-control.json --out cases/h3-kill.json --timeout 900
python driver/h3_driver.py h3-kill --worktree <candidate> --home <rig>\home
# esperar "ABRIR_MO2_AHORA" y recién ahí abrir MO2 con TEMP/TMP=<rig>\mo2\tmp

# H3-control y H3-recover
python driver/h3_driver.py h3-control --worktree <base> --home <rig>\home
python driver/h3_driver.py h3-recover --worktree <base> --home <rig>\home

# Cierre
python driver/h3_driver.py cierre --worktree <base> --home <rig>\home
```

## Intentos descartados

- `cases/p0-inventario-intento1.json` y `extracts/journal-p0-intento1.json`: bug de columna del primer P0; se corrigió y repitió.
- `cases/h3-driver-final.json`: H3-kill previo (PID 15140) abortado antes de lanzar; el caso válido es `cases/h3-kill.json`. *(Corregido en la revisión: el archivo registra que el supervisor de la GUI no publicó su dispatcher y `RuntimeError: el gestor no creó el trabajo`, no una cuarentena. Que la cuarentena fuera la causa de fondo es **no verificado**.)*

## Huellas

- `driver/h3_driver.py` SHA-256 `f529ff377aae4f27100b41f701fd615006b66920b80d9759836862cea611126e`, 26.276 B.
- `driver/h3_watch.py` SHA-256 `b75bb307cf358e0d1e4357db9977a0d1abce1ecd1453fb24887ffc88fe8657cb`, 7.305 B.
- `driver/operator_release_quarantine.py` SHA-256 `de255d56120366aa1eb2af5ea0ad25ac1f73cbe421fe0b5c8404eb26d9d6ea72`, 4.757 B.
- Candidato `.exe` SHA-256 `742fd615…`; se borra al cierre y se deja `Test-Path=False`.

## Qué NO prueba

- No prueba U-08 completo en todas las familias de move-aside: sólo `synthesis` con un único backup.
- No prueba H3-varios (varios backups del mismo destino); es opcional y no se ejecutó.
- No prueba la UI ni HITL real; H3-kill usa el candidato local con HITL auto-aprobado por el driver.
- No prueba una muerte dura por corte de luz/OOM; usa `taskkill /F /T`.
- No prueba el caso de lock vencido con un backup **no** huérfano ni el caso de destino con salida nueva presente.
- `fsutil` no tiene permiso en esta sesión; el filesystem se verificó con `GetVolumeInformationW` (NTFS) y se registra esa limitación.
- Cualquier afirmación no enlazada a un archivo del paquete queda como reportada por el operador, no verificable desde el paquete.

## Anotación posterior — revisión del paquete (2026-12-08)

Agregada al revisar el paquete contra su propia evidencia. No modifica `cases/`, `logs/`, `extracts/` ni `driver/`, ni el semáforo de arriba. **H3 sigue en `DONE`**: los oráculos de H3-control y H3-recover se cumplen tal como están escritos.

1. **🟡 El `taskkill` no terminó todo el árbol.** `cases/h3-kill.json` registra `kill.rc = 128`. En `stderr`, los PID **8364** (hijo de 2184) y **15320** (hijo de 8364) dicen «no se pudo terminar… La operación que se ha intentado no está permitida». La muestra de procesos siguiente (unos 3 s después) no los lista, pero esa muestra filtra por nombre y el paquete no registra cómo se llamaban, así que su ausencia **no prueba** que hayan terminado. La raíz y el backup no cambian en las muestras posteriores: no hay señal de escrituras después del kill. **No verificado:** qué eran esos procesos, si terminaron y, en ese caso, por qué. Si terminaron, lo más probable es el cierre del Job al morir el padre, pero el paquete no lo prueba. La muerte dura alcanzó al proceso que tenía el lock. Que el árbol entero muriera por `taskkill` no está acreditado.
2. **🟡 La cronología de la cuarentena que el paquete conserva no es la que dicen «Método», `final-report.md` y `environment.json`.** Esos tres textos hablan de un lock del **PID 1208** liberado **antes** de H3-kill. El único registro de liberación del paquete, `logs/quarantine-verificacion.json` (con su gemelo `logs/quarantine-release.log`), muestra otra cosa: un lock de instancia del **PID 2184** (el proceso de H3-kill, `create_time` 07:36:00), liberado a las **07:36:58**, después del kill (07:36:14) y antes de H3-control (07:37:11). `logs/h3-kill.log` sí muestra intentos previos de H3-kill (PID 15724 a las 07:30, PID 1208 a las 07:32 y PID 15140 a las 07:33, este último sin job), y «Intentos descartados» registra un abort por cuarentena. Así que una liberación previa del 1208 es plausible, pero **no está en el paquete**: `operator_release_quarantine.py` escribe ambos logs con `write_text`, y la corrida de las 07:36:58 pisó cualquier registro anterior. **Verificado:** la liberación del 2184, posterior al kill. **No verificado:** la del 1208. (Esta entrada corrige su primera versión, que afirmaba «no un intento previo» con más certeza que la evidencia.) **No afecta el resultado de H3:** control y recover levantan solo `AppContext` con `bridge=False`, y el barrido U-08 no pasa por el broker. Sí queda registrado que después de una muerte dura el broker entra en cuarentena (fail-closed, por diseño) y la siguiente corrida con broker necesita que el operador la libere. La recuperación automática cubre la raíz, no el broker.
3. **🟡 TX 34 sigue `pending` después de la restauración, y es lo esperado a esa altura.** El reconciliador U-08 restaura la raíz pero no toca el journal. Quien cierra una TX `pending` huérfana es `sweep_stale_pending` (`sky_claw/app/db/journal.py`), solo si tiene más de `UMBRAL_PENDING_HUERFANA_HORAS` (6 h) y su `owner_pid` ya no vive, y deja un receipt en `stale_pending_sweep_receipts`. H3-recover corrió unos 10 minutos después del kill, así que TX 34 no podía cumplir el umbral. Este paquete **no verifica** el cierre posterior. Para verificarlo, pasadas las 6 h y con el PID 2184 muerto: leer el estado de TX 34 y su receipt, y confirmar que `Sky-Claw Synthesis Output` sigue con `Synthesis.esp` `fe9b…`. Si sigue `pending`, registrarlo y no editar el journal a mano.

### Límites del driver para reusarlo (revisión de bots, 2026-12-08)

Ninguno de estos puntos invalida esta corrida. Cada uno dice qué se verificó en ella. **No reusar `driver/` tal cual** para otra medición: es evidencia congelada, no herramienta. Los tres son 🟡, límites de un arnés de un solo uso que conviene corregir en una copia nueva.

4. **🟡 `h3_watch.py` puede leer un `h3-control.json` viejo.** El watcher toma el primer archivo de control que encuentra y su PID, sin un identificador de corrida. Con el control de un intento anterior, podría matar un PID reusado o dejar vivo al driver actual. **En esta corrida no pasó:** `cases/h3-kill.json` muestra que el watcher usó el control con PID 2184 (`estado: pre-lanzamiento`). Es el mismo PID que tiene el lock, `owner_pid` de TX 34, y el que `taskkill` terminó. En una copia nueva: borrar o rotar el control antes de lanzar el watcher y exigir un nonce de corrida más el `create_time` del proceso.
5. **🟡 P1 no frena antes de mover si el lock está vivo.** `run_p1` solo registra el lock **después** de copiar y renombrar. Con un ritual en curso, podría restaurar un backup sobre el destino activo. **En esta corrida no se ejerció:** P1 no encontró rollbacks y el lock estaba libre (`cases/p1-estado-inicial.json`, sin acciones `rename` ni `mover`). En una copia nueva: abortar antes de tocar el disco si `get_lock_info` devuelve una lease vigente.
6. **🟡 `operator_release_quarantine.py` descarta las excepciones al inspeccionar procesos.** Un proceso que no se pueda inspeccionar no entra en `procesos`, y la lista vacía habilita `release_quarantine`. Desde el paquete **no se puede descartar** que pasara: `taskkill` reportó acceso denegado sobre 8364/15320 (punto 1), aunque la muestra de 07:36:17 ya no los lista y `psutil` con `attrs` suele devolver `None` en vez de lanzar. En una copia nueva: abortar ante cualquier error de inspección y cruzar los PID de los manifiestos de jobs antes de liberar.
7. **🟡 Con `--home`, el driver no recalcula `LOCKS_DB` ni `JOURNAL_DB`.** `main()` reasigna `HOME` y `CACHE`, pero las sondas de lock y journal siguen apuntando al `HOME` por defecto (`RIG/home`). **En esta corrida no tuvo efecto:** todos los casos registran `home = …\synthesis_20261205\home`, que es justamente ese valor por defecto. En una copia nueva: derivar ambas rutas del `HOME` efectivo.
8. **🟡 La verificación de cuarentena no inspeccionó los workers de los manifiestos.** `operator_release_quarantine.py` solo lista los nombres de los 8 manifiestos, no los PID de sus workers. «Sin workers vivos» queda como **afirmación del operador**, no verificada por el script (ver también el punto 6).
