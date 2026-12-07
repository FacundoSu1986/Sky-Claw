# Informe final — Rig Synthesis E2E 2026-12-06

Base: `4fc5c67b2e2dabdc2c46aa5786c328b1b9a07ca9` (`origin/main`; incluye F1 #1099 y F2 #1096).
Rig: `G:\SkyClaw_R0_Rig_G\synthesis_20261205` (HOME aislado; MO2 portable 2.5.2; USVFS 0.5.6.1; Skyrim 1.6.1170.0).

## Resultado por caso

| Caso | Estado | Evidencia principal |
|---|---|---|
| E0 | **PASS** | `cases/e0.json`: `success=false`; mensaje F8 de hold; `patchers_executed=[]`; 0 procesos .NET; 0 HITL; 0 conexiones |
| E1 | **PASS 3/3 (caché caliente)** | `cases/e1-run1..3.json`: `success: true`, estado `exitoso`, 3 patchers, `Synthesis.esp` con hash estable; Job con 7 pids medido en la corrida 2; TX 6–8 `committed` |
| E2 | **PASS de verificación** | `cases/e2.json`: corrida `success: true`; `manifest.dotnet_root: tools\Synthesis\dotnet10` = `config.toml`; `DOTNET_ROOT` nulo; `where dotnet` global; el global no tiene 3.1 y el rig sí |
| E3 | **PASS** | `cases/e3.json`: `Fase1Error` «fijá el SynthesisPreset» antes de patchers; 0 HITL/red/dotnet/git/shims; preset restaurado con SHA idéntico |
| E4 | **PASS** | `cases/e4-restore.json`: trigger `restore` a 3,3 s; `cerrar()` en 0,07 s; estado `cancelado`; sin `committed` falso; sin muestra de procesos posterior al cierre. El output ya faltaba antes de E4; la TX 10 es anterior y se investiga aparte |
| E4b | **PASS 3/3** | `cases/e4b-3s.json`, `e4b-5s.json`, `e4b-8s.json`: `cerrar()` en Fase 2, `fase2_detectada: true`, estado `cancelado`, output previo preservado y `overwrite` vacío; sin muestra de procesos posterior al cierre |
| E5 | **PASS** | `extracts/e5-query.txt`: TX 1–3 `pending`, entradas `completed`, `rolled_back=0`, sin sweep |

**Estado final: `DONE_WITH_LIMITATIONS`.**

## E0 — HOLD productivo

- Binario productivo: `SkyClawApp_productivo_4fc5c67b.exe`, SHA-256 `ae8b04d6…`, 56.264.686 bytes, smoke PASS.
- Disparo: `AppContext` real + `SupervisorAgent` + `iniciar_run_synthesis` (tool del agente) con `GestorDeTrabajosDeSynthesis`.
- Resultado: `success=false`, `estado=fallido`, `return_code=-1`.
- Mensaje: «F8 guard: el backend 'brokered' está en WIRING_SECURITY_HOLD… No se construye BrokeredSynthesisRunner ni se lanza ninguna herramienta…».
- `patchers_executed=[]`; monitor sin `dotnet`, `MSBuild`, `SkyClawApp` ni shims; `aprobaciones=[]`; `conexiones_externas=[]`.
- **Límite:** no se disparó desde la GUI del `.exe`; se usó la composición productiva (mismo `AppContext`/`SupervisorAgent`/tool). El `.exe` sólo se usó para build/smoke.

## E1 — 3 corridas con candidato

Binario candidato: `SkyClawApp_candidato_4fc5c67b.exe`, SHA-256 `0e604b0b…`, 56.264.245 bytes; única diferencia: línea 48 de `brokered_synthesis.py` (HOLD invertido), sin commit ni push.

| Run | Evidencia | Resultado | Patchers | Salida |
|---|---|---|---|---|
| 1 | `e1-run1.json` (16:50:37) | `success: true`, `exitoso` | TofuPatcher, WaterDoesDamage, MinimalPatcher | `Synthesis.esp` `fe9b7b8a…` |
| 2 | `e1-run2.json` (16:51:49) | `success: true`, `exitoso` | idem | idem |
| 3 | `e1-run3.json` (16:53:09) | `success: true`, `exitoso` | idem | idem |

- Fase 1: 3 patchers con shim; Fase 2: CLI `Synthesis.Bethesda.CLI.exe run-pipeline` con `--BlockBuildingWithinMo2 --Shortcircuit`.
- Job Object (**solo corrida 2**): `Local\SkyClawVfs-6a877133b74b44ddeffa39039b0bb50e`; 7 pids en el Job: 4852 y 4448 (worker onefile, bootloader e hijo), 14396 (`Synthesis.Bethesda.CLI.exe`), 13708 (`SkyClawSynthesisShim.exe`), 18176 (`TofuPatcher.exe`), y 20792 y 15004, con pertenencia confirmada pero sin imagen capturada. La corrida 1 registró `pids: null` y la 3 no tiene registro de pertenencia. Extracto en `extracts/e1-job-membership.jsonl` y `extracts/e1-processes.json` (mapeo parcial: 5 de 7).
- 0 conexiones externas observadas; `plugins.txt`, `modlist.txt` y `PipelineSettings.json` con SHA idénticos antes/después; `overwrite` vacío.
- Journal: TX 6, 7 y 8 `committed` (ver `extracts/journal-tx.txt`).
- **Límite / requisito no cumplido:** **E1 no tiene una corrida fría verde.** Las corridas frías fallaron por setup (CWD sin `PipelineSettings.json`, luego shims fuera de raíces, luego `dotnet_root` fuera de raíces); las 3 verdes usaron caché de builds caliente y procesos separados. El circuit breaker impidió 3 corridas en un mismo `AppContext`.

## E2 — verificación de `dotnet_root` (PASS)

- `config.toml`: `synthesis_dotnet_path = G:\...\tools\Synthesis\dotnet10\dotnet.exe`.
- `PreparadorFase1.dotnet`: la misma ruta.
- `DOTNET_ROOT` / `DOTNET_ROOT_X64`: `None`.
- `where dotnet`: `C:\Program Files\dotnet\dotnet.EXE`.
- `dotnet --list-runtimes` global: 5.0/6.0/8.0/9.0; **sin 3.1**.
- Rig `tools\Synthesis\dotnet10`: **3.1.32**, 8.0.34, 9.0.23, 10.0.15.
- **Manifiesto firmado del worker** (`cases/e2.json`): `G:\...\tools\Synthesis\dotnet10`, exactamente la ruta de `config.toml`.
- La corrida termina `success: true`, los 3 patchers se ejecutan (incluido `WaterDoesDamage`, que usa el runtime 3.1) y la salida conserva `fe9b7b8a…`.
- **Corrección de medición:** la primera captura leyó un manifiesto de un job anterior (`ff0c98ab…`) y por eso reportó la ruta vieja. Al filtrar por el job actual (`6bfb9d46…`), la ruta es la del config. El error era de la captura, no del producto.
- **Límite:** esta corrida usó la fuente candidata (HOLD invertido) con el **worker productivo**, porque el `.exe` candidato ya estaba borrado. E1 sí usó el `.exe` candidato.

## E3 — preset ausente

- Preset apartado a `G:\Tests_Agentes\lead\synthesis_e3_preset_backup`; el directorio de presets quedó vacío.
- Resultado: `success=false`; mensaje exacto: «Fase 1 de Synthesis falló: Patcher 'wdd-tag' (git): sigue el tag '1.2' de tr4wzified/waterdoesdamagepatcher y no hay un commit fijado: fijá el SynthesisPreset del perfil (la Fase 1 no consulta la red por su cuenta)».
- `patchers_executed=[]`; `aprobaciones=[]`; `conexiones_externas=[]`; sin `dotnet`, `git`, `MSBuild`, `VBCSCompiler` ni shims; output previo intacto (`fe9b7b8a…`).
- Preset restaurado: 2 archivos, SHA-256 `58a9b203…` idéntico al backup.

## E4 — cancelación con evidencia real de `restore` (PASS)

- Trigger: `dotnet.exe restore ... TofuPatcher.csproj` visto a **3,3 s** (no apariencia de `dotnet.exe` genérico).
- Cancelación: `GestorDeTrabajosDeSynthesis.cerrar()`; cierre en **0,07 s**; estado `cancelado`; `resultado=None`.
- El driver no llamó `task.cancel()` por su cuenta; `cerrar()` cancela internamente las tareas sin terminar (`GestorDeTrabajosDeSynthesis.cerrar`). Sin `committed` falso.
- 0 conexiones externas. **Huérfanos no medidos:** el monitor del caso es de durante la corrida (con el `dotnet restore` vivo) y no hay una muestra posterior a `cerrar()`.
- **Corrección de atribución:** el JSON ya trae `pre.output={}` y `post.output={}`; el output faltaba antes de E4. La TX 10 se creó a las 19:57:03Z, 45 s antes del inicio de E4 (19:57:48Z); no la causa E4. Por código, la Fase 1 termina antes de `begin_transaction` y del `move-aside`.
- Aprobación HITL: el driver sustituyó el guard por una aprobación explícita (`HITL_AUTO_APPROVED category=download ...`), declarada; no se usó la GUI.
- **Pendiente aparte:** la corrida no registrada que dejó la TX 10 se documenta en `notes/tx10-tx11.md`; no es un fallo de E4. Reconstrucción del operador, no verificable desde el paquete: muerte dura del driver; la recuperación de arranque de U-08 (`sky_claw/local/tools/rollback_reconciler.py`, productor `synthesis`) se reportó sobre el backup huérfano de la TX 11 al arrancar E2; la de la TX 10 no se observó porque la reemplazó una restauración manual del operador (~16:58).

## E4b — cancelación en Fase 2 (PASS 3/3)

- 3 s: `fase2_detectada: true`; `cerrar()` en 0,30 s; estado `cancelado`; output previo `fe9b7b8a…`; `overwrite` vacío.
- 5 s: `fase2_detectada: true`; `cerrar()` en 0,60 s; estado `cancelado`; output previo preservado; `overwrite` vacío. Monitor con worker, CLI, Shim y TofuPatcher.
- 8 s: `fase2_detectada: true`; `cerrar()` en 0,74 s; estado `cancelado`; output previo preservado; `overwrite` vacío. Monitor con CLI, Shim, TofuPatcher y WaterDoesDamagePatcher.
- Sin `WinError 32`; sin `committed` falso. **Huérfanos no medidos:** los monitores de los tres JSON se tomaron durante la corrida (con worker, CLI y patchers vivos); no hay una muestra posterior a `cerrar()`, así que la ausencia de huérfanos tras el cierre no está probada.
- **Límite:** la fuente es candidata (HOLD invertido) y el worker es el productivo, porque el `.exe` candidato se había borrado. La pertenencia al Job se midió en la corrida 2 de E1, con el `.exe` candidato.
- **TX 13–15:** son las tres cancelaciones de E4b y quedan `pending` hasta el `sweep_stale_pending`, igual que C6b. La raíz conservó `Synthesis.esp` (`fe9b7b8a…`) y `overwrite` quedó vacío en las tres; no son pérdidas de la raíz.

## E5 — journal 2026-12-05 (read-only)

- Origen: `backups\state_c6b_20261205\journal.db`, SHA-256 `9f2cae35…`, 94.208 bytes; copia idéntica en `extracts/e5-journal-copia.db`.
- TX 1, 2 y 3: `pending`; `created_at` 2026-12-05 21:36:32/37/45; `owner_pid=14480`.
- `journal_entries` ids 1–3: `completed`; `rolled_back=0`.
- `stale_pending_sweep_receipts` existe con **0 filas**; no se abrió con la clase `Journal` ni se hizo sweep.

## Hallazgos y severidad

| # | Severidad | Hallazgo | Evidencia |
|---|---|---|---|
| 1 | **P2** | El primer intento de E2 leyó un manifiesto de un job viejo; la captura se corrigió filtrando por job | `cases/e2.json` |
| 2 | **Consistente con el código; causa no verificable desde el paquete** | **TX 10 — corrida no registrada:** `e4-restore1` cortado abruptamente en Fase 2 tras el `move-aside` (19:57:03Z); TX queda `pending`; sin `lease_lost`, veto de terminalidad ni error de move-aside en logs. Reconstrucción y rollback en `notes/tx10-tx11.md`. Reconstrucción del operador, no verificable desde el paquete: muerte dura del driver; la recuperación de arranque de U-08 (`sky_claw/local/tools/rollback_reconciler.py`, productor `synthesis`) se reportó sobre el backup huérfano de la TX 11 al arrancar E2; la de la TX 10 no se observó porque la reemplazó una restauración manual del operador (~16:58). El log de `e4-restore1` y el registro del reconciliador no están en el paquete: es la reconstrucción del operador | `notes/tx10-tx11.md`, journal (los logs citados no están incluidos) |
| 3 | **P2** | Lock `Synthesis.esp` rancio tras aborto; el TTL bloquea corridas y el circuit breaker corta la 3.ª en el mismo `AppContext` | journal, logs E1 |
| 4 | **P2** | Instalador del bridge falla por la etiqueta Low del árbol; bundle copiado a mano; worker Low necesita `TEMP` dentro de `mo2\tmp` | `environment.json`, logs |

## Reproducción (resumen)

1. Copiar el bundle del bridge a `mo2\plugins\skyclaw_bridge` y fijar `TEMP/TMP` a `mo2\tmp` (usar `Abrir_MO2_Rig.bat`). Fijar `worker_executable` según el caso: el `.exe` candidato para E1 y el productivo para E0, E2 y E4b (E2 y E4b usaron fuente candidata con el worker productivo).
2. Arrancar el driver de composición con el worktree que corresponda al caso (productivo o candidato); esperar `ABRIR_MO2_AHORA` y abrir MO2 desde el Explorador. **El driver no está en el paquete ni en el repo:** es local del rig y no se commiteó, y el candidato se reconstruye invirtiendo la línea 48 de `sky_claw/local/mo2/brokered_synthesis.py` sobre la base `4fc5c67b`, sin commitear. Sin ese driver, el paquete documenta la medición pero no la reproduce por sí solo.
3. Para E1/E2, correr un job por proceso (el circuit breaker corta repeticiones en el mismo contexto).
4. Para E3, apartar el preset fuera del árbol y restaurarlo al final.
5. Para E4/E4b, cancelar sólo con `GestorDeTrabajosDeSynthesis.cerrar()`.

## Cierre

- El binario candidato y su worktree se eliminan al cerrar; el cambio de HOLD no se commitea ni se pushea.
- Este paquete es **sólo evidencia**; no levanta el HOLD ni modifica `brokered_synthesis.py`.

