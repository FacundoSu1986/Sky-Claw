# Rig Synthesis — cierre de huecos 2026-12-07

Paquete de medición en Windows 10 + MO2 portable 2.5.2 / USVFS 0.5.6.1 / Skyrim SE 1.6.1170. Base `d10a0bb6c778aa4c268236bcf8bb0d5f60666cd0`. **No incluye cambios de producto ni levanta el HOLD**: sólo documentación, evidencia redactada al capturar y el driver versionado.

## Semáforo

| Caso | Estado | Evidencia |
|---|---|---|
| **H0** — HOLD productivo | **PASS** | `cases/h0.json`: F8 de hold, `patchers_executed=[]`, 0 procesos .NET/shims, 0 HITL. Composición `AppContext + SupervisorAgent + tool`; GUI no ejercida. **Conexiones externas no muestreadas** (limitación) |
| **H1** — cancelación y huérfanos | **PASS 4/4** | `cases/h1-e4b-3/5/8.json` y `cases/h1-e4.json`: `cancelado`, `fase2_detectada` o trigger `restore`, +0/+2/+10/+30 s sin procesos nuevos del runner, `WinError 32=false`, output previo idéntico, `overwrite={}`. TX de cancelación `pending`, sin `committed` falso |
| **H2** — pertenencia al Job | **FAIL estricto** | `cases/h2-run1/2/3.json`: árbol del runner **N/N 3/3** (13/13, 12/12, 14/14) y sin fuera persistente; pero el Job tenía **1 miembro extra sin imagen** en 2/3 corridas (13/14, 13/14). No se puede afirmar “cada miembro N/N” |
| **H3** — muerte dura y reconciliación | **FAIL** | `cases/h3-kill.json`: `taskkill /F /T /PID 12264` a las 16:15:45, TX 32 `pending`, rollback `…1796670945504023900` con `Synthesis.esp fe9b7b8a…`, raíz vacía. `cases/h3-recovery.json`: la raíz siguió vacía y los 4 rollbacks siguieron; **no hubo restauración automática** ni mensaje del reconciliador |
| **H4** — driver versionado | **PASS con limitación** | `driver/huecos_driver.py` (SHA-256 `fe151c00…`) y `driver/h3_kill.py` (`a5e12ea2…`), comandos exactos abajo. El driver puede re-correr H0/H1/H5; H2/H3 reproducen los fallos documentados |
| **H5** — E1 en frío | **PASS** | `cases/h5.json`: caché 6211 archivos/906.026.930 B → 0 → 6211; CWD con `PipelineSettings.json`, `TEMP=mo2\tmp`, `dotnet_root` en `tools\Synthesis\dotnet10`; `success=true`, 3 patchers, `Synthesis.esp` `fe9b7b8a…`, TX 17 `committed` |

**Estado final: `DONE_WITH_LIMITATIONS`.** H2 estricto y H3 no pasan; H0/H1/H5 sí.

## Método

Driver de composición productiva (`driver/huecos_driver.py`) que arranca `AppContext` real, construye `SupervisorAgent` real, publica la entrada del dispatcher y usa `iniciar_run_synthesis` / `GestorDeTrabajosDeSynthesis`. No construye `SynthesisPipelineService` ni `BrokeredSynthesisRunner`.

- Productivo: worktree `rig-synthesis-huecos-20261207`, `.exe` con HOLD.
- Candidato: worktree `rig-synthesis-huecos-candidate-20261207`, **una sola línea** en `brokered_synthesis.py:48`; rama local nunca pusheada; `.exe` candidato es el worker de MO2/USVFS.
- HITL: el driver sustituye el guard por aprobación explícita (declarado); no se usó la GUI.
- `SKYCLAW_ISOLATED=1`, HOME aislado y `TEMP/TMP=mo2\tmp` en todos los procesos. MO2 se abrió con `Abrir_MO2_Rig.bat`.
- La raíz `Sky-Claw Synthesis Output` **no se restauró a mano**. H3 intentó la recuperación automática y falló; se documenta.

## H1 — cancelaciones

- E4b: 3 s, 5 s y 8 s desde Fase 2; `cerrar()` 0,116/0,6/0,74 s; estado `cancelado`; `fase2_detectada=true`.
- E4: trigger `dotnet restore` a 0,95 s; `cerrar()` 0,071 s; estado `cancelado`.
- Snapshots `+0/+2/+10/+30 s`: no hay `dotnet.exe`, `MSBuild`, `Synthesis.Bethesda.CLI`, shims ni patchers nuevos respecto de t0. Los únicos procesos nuevos son `powershell.exe`/`DeepSeek Harness.exe` del propio operador.
- Output previo y posterior: `Synthesis.esp` `fe9b7b8a…`; `overwrite={}`; `WinError 32=false`; journal de cancelación `pending`, sin `committed`.

## H2 — por qué FAIL estricto

- Corrida 1: árbol 13/13 identificado; Job 14, 13 identificados; 1 pid del Job sin imagen (no estaba en el árbol).
- Corrida 2: árbol 12/12; Job 14, 13 identificados; 1 extra; 1 fuera transitorio (7704), 0 persistente.
- Corrida 3: árbol 14/14; Job 14/14.
- **No hay proceso del árbol fuera del Job de forma persistente**, pero el requisito “cada miembro del Job con su imagen (N de N)” falla en 2 de 3. El pid extra no estaba en el árbol y ya no existía al primer muestreo; no se puede identificar. No se inventa una identidad.

## H3 — qué pasó

- El driver detectó el `move-aside` por la aparición del rollback `…1796670945504023900` y ejecutó `taskkill /F /T /PID 12264` (auto-kill) a las **16:15:45**.
- La TX 32 quedó `pending`; la raíz quedó vacía; el rollback contiene `Synthesis.esp` con SHA `fe9b7b8a…`.
- `h3-recover` arrancó `AppContext` + `SupervisorAgent` y esperó 8 s: raíz vacía, los 4 rollbacks intactos, sin mensaje de `rollback_reconciler`. **No se restauró a mano**.
- Una repetición con el rollback limpio (`cases/h3-kill-attempt2.json`) auto-mata a las 16:23:18, pero el producto falla el endurecimiento ACL del manifiesto y la TX 33 termina `rolled_back`; no es una muerte dura limpia.
- La TX 29 (intento anterior) también quedó `pending`; el lock `Synthesis.esp` se liberó con `DistributedLockManager.force_release()` tras el TTL vencido (log `logs/h3-release-lock.log`), porque el servicio seguía en lock contention.

## H4 — comandos exactos

Con el rig, MO2 cerrada, `bridge_config.json` apuntando al candidato y `Abrir_MO2_Rig.bat`:

```text
python driver/huecos_driver.py h0  --worktree <prod>
python driver/huecos_driver.py h5  --worktree <cand>
python driver/huecos_driver.py h1-e4b --worktree <cand> --delay 3 --label 3
python driver/huecos_driver.py h1-e4b --worktree <cand> --delay 5 --label 5
python driver/huecos_driver.py h1-e4b --worktree <cand> --delay 8 --label 8
python driver/huecos_driver.py h1-e4  --worktree <cand>
python driver/huecos_driver.py h2  --worktree <cand> --label 1
python driver/huecos_driver.py h2  --worktree <cand> --label 2
python driver/huecos_driver.py h2  --worktree <cand> --label 3
python driver/huecos_driver.py h3  --worktree <cand>
python driver/huecos_driver.py h3-recover --worktree <cand>
```

`h3` hace el taskkill desde un hilo del propio driver al ver el rollback nuevo; `driver/h3_kill.py` queda como killer externo alternativo.

## Evidencia

- `cases/`: JSON de cada corrida; `h2-run1-sampler-bug*.json` son intentos descartados por el sampler, no cuentan en el semáforo.
- `logs/`: logs del driver y logs de intentos (redactados).
- `extracts/journal-huecos.db`, `extracts/h3-journal.db`: copias read-only; `extracts/h3-journal.db` contiene TX 32 `pending`.
- `environment.json`, `binary-hashes.json`, `isolation.json`.
- `driver/huecos_driver.py`, `driver/h3_kill.py`, con SHA-256.

## Qué NO prueba

- H0 no se disparó desde la GUI del `.exe`: sin proveedor LLM local permitido; la composición es la misma, pero la superficie GUI queda **no ejercida**.
- H2 no acredita N/N de todos los miembros del Job en 2/3; sólo el árbol del runner.
- H3 no acredita la restauración automática U-08: la raíz quedó vacía y los rollbacks intactos. Es un hallazgo, no un PASS.
- H1/H5 usan HITL aprobado por el driver (declarado), no por la GUI.
- H3/H5/H1/H2 usan el worker candidato; H0 usa composición productiva, no el `.exe` GUI.
- Cualquier afirmación no enlazada a un archivo del paquete queda como **reportado por el operador, no verificable desde el paquete**.

## Anotación posterior — revisión de código (2026-12-07)

Agregada después de la medición, desde la revisión del código y de este mismo paquete. **No modifica la evidencia cruda** (`cases/`, `logs/`, `extracts/`, `driver/`) ni el semáforo de arriba, que queda como lo midió el rig.

**H3 se lee como INCONCLUSO, no como fallo demostrado de U-08**, por dos motivos verificables en el paquete:

1. **Los logs del reconciliador no se capturaron.** `setup_log` en `driver/huecos_driver.py` registra solo el logger `huecos` con `propagate=False`; los mensajes de `sky_claw.local.tools.rollback_reconciler` no llegan a ningún archivo. "Sin mensaje del reconciliador" no prueba que el barrido no haya corrido.
2. **El recover corrió con el lock vivo.** `logs/h3-release-lock.log` muestra el lock `Synthesis.esp` con `expires_at=1796671173.23` (16:19:33 local). Los dos `h3-recover` (`logs/h3-recovery.log`, 16:16:28 y 16:16:53) corrieron antes de ese vencimiento; con un lock vivo, `_bajo_el_lock_del_ritual` saltea el productor **por diseño** (no puede distinguir un dueño muerto de una corrida en vuelo). No se repitió el recover después del vencimiento.

**Defecto real encontrado al revisarlo (🔴 P1, integridad de datos):** con varios backups huérfanos del mismo destino, `_reconciliar_move_aside` restauraba el primero en orden alfabético —el **más viejo** por nonce— y lo reportaba como "último estado bueno". Con los 4 rollbacks de `cases/h3-recovery.json`, un recover tras el vencimiento habría restaurado `…1796587780982468000` y no `…1796670945504023900` (TX 32), aunque TX 30/31 commitearon entre medio. Se corrige en **#1124**: con más de un backup del mismo destino no se restaura ninguno, se preservan todos y se avisa (resolución manual).

**No verificado desde el paquete:** por qué TX 30–32 commitearon mientras la lease de TX 29 parecía viva; la hora del `force_release` (el log no la registra); el sistema de archivos donde falló el ACL del manifiesto; la identidad del miembro extra del Job en H2 (🟡, sin evidencia de defecto).

**Re-medición de H3 pendiente, después de #1124:** capturar los logs de `sky_claw` (handler en el root logger), partir de un estado con **un solo** backup del destino y correr el recover **después** del `expires_at` del lock.

### Fe de erratas y limitaciones del driver (revisión Codex sobre `34e0e7cb`)

Verificadas contra los archivos commiteados. Se corrigen acá, sin reescribir el driver ni los JSON de evidencia: el driver es el que corrió, y cambiarlo rompería la trazabilidad de H4.

- **Huella del driver.** El `driver/huecos_driver.py` commiteado mide **36.366 B** y su SHA-256 es `fc34dee343f63e3ea348862ea6180c6c850c6620ffb496935e973abf759ba827`. No coincide con ninguna de las huellas declaradas: `fe151c00…` (tabla de arriba), `f35338bf…` / 37.239 B (`binary-hashes.json`) ni `f35338bf…` / 36.177 B (`final-report.md`). No se puede afirmar qué revisión exacta del driver produjo cada `cases/*.json`, así que **H4 queda sin acreditar** hasta re-medir. `h3_kill.py` sí coincide (`a5e12ea2…`).
- **`extracts/` no está en el paquete.** El `.gitignore` del repo excluye `*.db`, así que `extracts/journal-huecos.db` y `extracts/h3-journal.db` no se commitearon. Las afirmaciones sobre el journal (TX 29/32 `pending`, TX 30/31 `committed`) se apoyan solo en `cases/h3-*.json` (campo `journal`) y no se pueden verificar contra la base.
- **H1 «`WinError 32=false`» no está observado.** `winerror32` busca solo en el archivo del logger `huecos` (`propagate=False`), que no recibe los logs del worker ni del servicio. Un `WinError 32` del producto pasaría sin verse.
- **H1: las ventanas de 3/5/8 s no son «después de Fase 2».** El driver toma `t_ini` antes de esperar la Fase 2 y duerme `delay − (ahora − t_ini)`. La espera se cuenta desde que arranca el sondeo, y si la Fase 2 tarda más que `delay`, cancela de inmediato. Los casos siguen probando la cancelación, pero no las ventanas que declaran.
- **H2: un error de la API se lee como Job vacío.** `job_pids` devuelve `[]` tanto si `OpenJobObjectW` o `QueryInformationJobObject` fallan como si el Job está vacío, y no registra el error. Un intervalo con la API fallando queda sin verificar en vez de fallar cerrado. H2 ya está en FAIL estricto; esto además debilita los conteos N/N.
- **🔴 El driver libera la cuarentena del broker VFS sin comprobar nada.** Con `bridge`, si el broker arranca con `quarantine_reason`, el driver llama a `release_quarantine` con una evidencia fija («no hay jobs vivos») sin verificar el job ni el worker anteriores. No es código de producto, pero en el rig puede levantar la barrera fail-closed con un writer vivo sobre el mismo output. **Una re-medición no puede liberar la cuarentena de forma automática**: queda como acción explícita del operador, con evidencia real de que no hay jobs vivos.

La re-medición de H3 (después de #1124) arregla además estos puntos del driver: captura de logs en el root logger, huella regenerada, `t_ini` tomado al detectar la Fase 2, errores de la API del Job fail-closed, sin liberación automática de la cuarentena y `extracts/` como evidencia no binaria (por ejemplo, un volcado de texto de las filas del journal).
