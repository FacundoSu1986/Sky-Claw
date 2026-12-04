# Smoke de LOOT desatendido r0_loot_2 — H1 (#1070) y R0–R8 en el rig Windows

- **Fecha de corrida:** 2026-12-04, 20:03–20:46 (America/Montevideo, UTC−3)
- **Base:** `261c3090` (`#1077`, `origin/main` del 2026-12-04), con `be8aa1f5` (`#1070`, «la carpeta de cada
  ejecutable declarado suma al sandbox (H1)») como ancestro verificado (`git merge-base --is-ancestor` rc=0).
- **Worktree:** `E:\Skyclaw_Main_Sync\.worktrees\r0-loot-2` (rama `docs/loot-smoke-r0-ronda2`, detached de
  `origin/main`, `git status --porcelain` vacío antes y después del build).
- **Binario:** `SkyClawApp.exe` de `dist/`, 62.815.220 B, SHA-256
  `6908de0989207e449d58a216bceccd1b94808ad82e32b3f458b425127b30eded`; receta
  `uv run --with pyinstaller pyinstaller sky_claw.spec --clean --noconfirm` (PyInstaller 6.22.3, Python
  3.11.9, rc=0), smoke `scripts/smoke_frozen_executable.py` rc=0, registro/verificación de hash rc=0.
- **Rig:** juego del rig `G:\SkyClaw_R0_Rig_G\skyrim` (1.6.1170, sin escrituras); instancia MO2 2.5.2
  **copia portable** del rig en `G:\Tests_Agentes\lead\loot_r0_2\mo2` (`instance_id=mo2-cfdfb1cfec9ec9ac`),
  perfil `R0_Descartable`, `HOME` aislado `...\loot_r0_2\home`, data root de LOOT
  `...\home\.sky_claw\state\loot\mo2-cfdfb1cfec9ec9ac\R0_Descartable`.
- **LOOT:** oficial 0.29.2 instalado **fuera de MO2 y de Skyrim** en `G:\Tools\LOOT\LOOT.exe`
  (4.582.400 B, SHA-256 `4487f04a…cec98`, `FileVersion 0.29.2`), declarado en `config.toml` (`loot_exe`) y
  en el entorno (`LOOT_EXE`). `XEDIT_PATH` = `G:\Modding\SSEDIT\SSEEdit 4.1.5f\SSEEdit.exe`.
- **Aislamiento (regla 7):** todo proceso Sky-Claw del lab corrió con `SKYCLAW_ISOLATED=1`, `HOME` y
  `USERPROFILE` = `...\loot_r0_2\home`, `APPDATA` = `...\appdata`, `LOCALAPPDATA` = `...\localappdata`,
  `TEMP`/`TMP` = `...\tmp`, `LOOT_EXE`/`XEDIT_PATH`/`SKYRIM_PATH`/`MO2_PATH` declarados. **El
  `%LOCALAPPDATA%` del usuario y el Skyrim de Steam del host no se usaron ni se tocaron** (mtimes previos a
  la sesión: `plugins.txt` 2026-11-02, `loadorder.txt` 2026-10-31).
- **Evidencia cruda:** fuera del repo, en `G:\Tests_Agentes\lead\loot_r0_2\corrida\` (`R0_gui`, `R1_gui`,
  `R2_gui`, `A_R0`, `A_R1_R2`, `A_R3`, `A_R4`, `A_R6`, `A_R7`, `A_R8`, `H1`, `_cierre`) y build en
  `...\loot_r0_2\logs\` + `exe_current\`.

> **Desviación de entorno declarada (no es defecto del producto):** el árbol `G:\SkyClaw_R0_Rig_G` (workspace
> del arnés) tiene ACLs heredables marcadas por el sandbox del arnés (`Mandatory Label\Low` +
> ACE de SID sintético). El endurecedor owner-only del producto (`file_permissions.py`) falla cerrado ahí
> (`install-vfs-bridge` falló con `PermissionError: … Mandatory Label\Low Mandatory Level`), así que el lab
> se reconstruyó fuera de ese árbol, en `G:\Tests_Agentes\lead\loot_r0_2`, tal como manda el `AGENTS.md`.
> Además el arnés fijaba `PYTHONUTF8=1`, que rompía la decodificación ANSI de `whoami`/`icacls` en Windows
> en español (`getpass.getuser()` tomaba el nombre del log); se quitó del entorno de los procesos del
> producto. Detalle en H-07.

## 1. Resultado en una línea

**DONE_WITH_LIMITATIONS.** H1 (#1070) quedó **verificado en el rig real**: el preflight de LOOT de la GUI
pasa a **VERDE** con LOOT instalado fuera de MO2/Skyrim, y una carpeta hermana sigue fuera del sandbox.
R0–R4 y R6–R8 **PASS** con evidencia (R0–R2 también por GUI; R1–R8 por la superficie agente con el runner
brokered de producción). **R5 quedó BLOCKED** (la sesión no está elevada y la regla de firewall acotada que
exige el runbook requiere autorización/elevación). La GUI no expone el dict estructurado del servicio, así
que la paridad GUI↔agente se verificó en R0–R2 por evidencia física.

## 2. H1 — ejecutable declarado fuera de MO2 (#1070)

| Paso | Qué se hizo | Resultado | Evidencia |
|---|---|---|---|
| a | LOOT.exe copiado a `G:\Tools\LOOT\LOOT.exe`, fuera de MO2 y de Skyrim; declarado en `LOOT_EXE` y en `loot_exe` de `config.toml` | `0.29.2`, SHA-256 `4487f04a…cec98`, 4.582.400 B | `corrida\H1\H1a_loot_exe.txt` |
| b | GUI de Sky-Claw abierta y Ritual LOOT disparado (R0): preflight de LOOT | **VERDE** (`loot_version=green`, banner `Preflight: green`); ninguna queja «fuera de todas las raíces» | `corrida\H1\H1b_gui_preflight_green.log`; journal `R0_gui\journal_entry_2.json` → `post_run_validation.preflight` = `green`, check `loot_version`: «LOOT 0.29.2 (≥0.29: libloot no resuelve symlinks)» |
| c | Carpeta hermana `G:\Tools\otra\prueba.txt` validada con el `PathValidator` del producto (raíces de `_construir_raices_sandbox`) | **RECHAZADA** (`PathViolationError`: `outside all sandbox roots`) | `corrida\H1\h1_probe.log` |
| d | Segunda herramienta declarada fuera de MO2: `XEDIT_PATH=…\SSEEdit 4.1.5f\SSEEdit.exe`; y otra carpeta de xEdit | `SSEEdit.exe` **ACEPTADO** (su carpeta suma como raíz); `…\Laboratorio\SSEEdit\SSEEdit.exe` **RECHAZADO**. La GUI sólo tiene preflight de LOOT, así que «(b)» para la segunda herramienta se verificó con la misma propiedad del sandbox en el código del producto (`_construir_raices_sandbox` + `PathValidator`), no con un panel de GUI que no existe | `corrida\H1\h1_probe.log` |

Raíces resultantes (recorte): `…\mo2`, `…\mo2\mods`, `G:\SkyClaw_R0_Rig_G\skyrim`,
**`G:\Tools\LOOT`**, **`G:\Modding\SSEDIT\SSEEdit 4.1.5f`**, `…\home\.sky_claw`…; ninguna raíz es la raíz
de una unidad. La verificación se hizo con el código real del producto (`_construir_raices_sandbox` +
`PathValidator`), no con una maqueta.

## 3. Escenarios R0–R8

Superficies: **GUI** = Ritual «Ordenar Mods» con «Modo local» ON (HITL auto-aprobado) en
`http://127.0.0.1:8080`; **Agente** = harness propio que arranca el mismo `AppContext` y ejecuta
`run_loot_sort` con el `AsyncToolRegistry` del `LLMRouter` (misma ruta que `/api/chat`/Telegram, sin LLM),
con `BrokeredLootRunner` de producción (USVFS real). GUI y agente no coexisten (lock exclusivo de instancia
del broker); se corrieron secuencialmente con MO2 abierto.

| # | Preparación | Esperado (runbook) | Observado | Veredicto | Evidencia |
|---|---|---|---|---|---|
| **R0** | Data root de LOOT borrado, con red | `changed` o `no_change`; sin «First-Time Tips»; `masterlist.acciones=descargado`; settings gestionados; masterlist/prelude completos; log sin descarga de masterlist | GUI: ritual completado, sin modal, preflight VERDE, `no_change` físico (hashes intactos), journal `committed`; data root recreado con `masterlist.yaml` 1.122.169 B (`567e3cc3…`) y `prelude.yaml` 173.654 B (`d766b2d9…`) y sidecars de fuente (`loot/skyrimse v0.29`); `settings.toml` con `lastVersion=0.29.2`, `useNoSortingChangesDialog=false`, `enableLootUpdateCheck=false`, `updateMasterlist=false` y `[[games]]` del rig (`path=G:\SkyClaw_R0_Rig_G\skyrim`, `local_path=…\profiles\R0_Descartable`); `LOOTDebugLog.txt` sin descarga y con `game path` del rig. Servicio (dict crudo): `outcome=no_change`, `witness=fresh`, `active_plugins_preserved=true`, **`masterlist.acciones={prelude: descargado, masterlist: descargado}`**, `vfs_attestation` con sha visible del plugin canario | **PASS** | `R0_gui\*` (settings.toml, LOOTDebugLog, snapshots, journal), `A_R0_service_1.json`, `_cierre\data_root_hashes.txt` |
| **R1** | Orden no canónico respecto de metadata de LOOT: `userlist.yaml` asigna `UIExtensions.esp` al grupo `Low Priority Overrides`; perfil con `*` en los 12 plugins | `changed`, `witness=fresh`, `active_plugins_preserved=true`; journal `COMMITTED` | Agente: `outcome=changed`, `outcome_detail` «LOOT … aplicó un load order distinto», `witness=fresh`, `active_plugins_preserved=true`, `rolled_back=false`; `plugins.txt` `77239c96…→76f4574e…` (UIExtensions pasa al final). GUI (pre-fix de activación): reordenó `plugins.txt` `fb0ef25f…→997051e4…`, journal `committed` | **PASS** (agente); GUI evidencia física | `A_R1_R2_1.json`, `A_R1_R2\hashes_*`, `R1_gui\*` |
| **R2** | Repetir R1 inmediatamente | `no_change`, `success=true`, `message=""`; hashes idénticos a R1; `COMMITTED` | Agente: `outcome=no_change`, `success=true`, `message=""`, hashes idénticos (`76f4574e…`, `68102619…`), witness fresco. GUI: hashes idénticos, journal `committed` | **PASS** (ambas) | `A_R1_R2_2.json`, `R2_gui\hashes_after.txt` |
| **R3** | GUI de LOOT abierta (mutex global `LOOT.Shell.Instance`), data root scratch propio | `execution_not_attributable`, testigo `sentinel_intact`; hashes idénticos | Agente: `success=false`, `failure_reason=execution_not_attributable`, `witness=sentinel_intact`, `outcome=fail`, `rolled_back=true`, hashes idénticos, LOOT GUI seguía vivo; journal `rolled_back` | **PASS** | `A_R3_1.json`, `A_R3\scratch_LOOTDebugLog.txt`, journal TX5 |
| **R4** | `userlist.yaml` cíclico (`BeardMaskFix.esp after DAV_HiddenEquipment.esp` y viceversa) | `process_error` con `Failed to sort plugins`, **o** `timeout` con esa línea en `outcome_detail`; archivos restaurados byte a byte; journal `ROLLED_BACK` | **Variante TIMEOUT** (runbook la admite): `failure_reason=timeout`, `success=false`, `message` «LOOT timed out after 120s», `loot_log.fatales` = `[error]: Failed to sort plugins. Details: Cyclic interaction detected: BeardMaskFix.esp --[User Load After]-> DAV_HiddenEquipment.esp --[User Load After]-> BeardMaskFix.esp`; `rolled_back=true`, hashes idénticos a la preparación; journal `rolled_back` (120 s exactos de TX) | **PASS** | `A_R4_1.json`, `A_R4\LOOTDebugLog_after.txt` |
| **R5** | Sin red (adaptador/regla de firewall acotada a `SkyClawApp.exe`/`LOOT.exe`) | (a) éxito con `masterlist.acciones=vigente/copia_anterior`; (b) `precondition_failed` sin lanzar LOOT | **NO EJECUTADO — BLOCKED.** La sesión no está elevada (`IsInRole(Administrator)=False`) y no existe una regla de firewall autorizada; el runbook y la regla dura de la sesión exigen la regla acotada y autorizada. `HTTPS_PROXY`/`HTTP_PROXY` no bloquean el egress (el gateway no usa `trust_env`), así que no se simuló | **BLOCKED** (entorno/autorización) | `_cierre\` (elevación), análisis del gateway |
| **R6** | `TerrainHelper.esp` movido fuera de su mod con **MO2 cerrado**; MO2 reabierto (la línea `*TerrainHelper.esp` **no** fue podada: `plugins.txt` quedó igual, `76f4574e…`) | `precondition_failed` con el nombre del plugin; LOOT no se lanza (sin `LOOTDebugLog` nuevo); hashes idénticos | Primer intento tras reabrir MO2: rechazo de **atestación VFS** (`process_error`, rolled_back; ver H-05, condición transitoria post-arranque). Segundo intento: `failure_reason=precondition_failed`, mensaje «Load order incompleto bajo USVFS: … **terrainhelper.esp**. … LOOT no se lanzó»; `SHA-256` del `LOOTDebugLog` **idéntico** antes/después (`2f888015…`); hashes del perfil idénticos; journal `rolled_back` | **PASS** (2.º intento; H-05) | `A_R6_1.json`, `A_R6b_1.json`, `A_R6\lootdebuglog_*.sha256` |
| **R7** | Rechazo de la atestación VFS entre preview y sort: preview de atestación → mutación deliberada del perfil (`loadorder.txt` + comentario, sha `3500dcda…`) → `sort_load_order` | Rechazo de atestación (perfil distinto), sin lanzar LOOT | `success=false`, mensaje exacto «attestation VFS falló: fingerprint del perfil cambió después del preview», `failure_reason=process_error` (observado; el runbook no fija la razón), `witness=null`, `rolled_back=true`; LOOT no se lanzó (`LOOTDebugLog` sha idéntico); perfil restaurado a baseline (`…68102619…`); journal `rolled_back` | **PASS** (adaptado: mutación del perfil de la sesión, no cambio de perfil activo de MO2; ver H-06) | `A_R7_1.json`, `A_R7\hashes_*`, journal TX9 |
| **R8** | Matar `ModOrganizer.exe` en cuanto aparece `LOOT.exe` (20:41:58) | ≈150 s; `timeout` o protocolo; `rollback_vetoed=true`; `snapshots` no vacío; archivos sin restaurar; journal `PENDING`; instancia en cuarentena | `success=false`, `failure_reason=timeout`, `rollback_vetoed=true`, `rolled_back=false`, **`snapshots`** = plugins.txt+loadorder.txt del perfil; `message` «El rollback automático se VETÓ … La transacción … PENDIENTE»; journal **TX10 `pending`**; **cuarentena persistida** con `job_id=96691953-…`, motivo «teardown sin confirmación de worker_exit: el bridge MO2 no reconectó en 30.0s…»; duración 196 s. Los archivos quedaron byte-idénticos al baseline porque LOOT no llegó a escribir (el veto impidió la restauración automática). Recuperación: 0 procesos → `--mode vfs-quarantine release --vfs-evidence …` rc=0 → status limpio → perfil restaurado desde baseline/snapshots (byte-idénticos) | **PASS** | `A_R8_1.json`, `A_R8\kill.log`, `_cierre\journal_transacciones.json`, cuarentena liberada |

### Criterios nuevos (testigo fresco)

- `LOOTDebugLog.txt` de **todas** las corridas con LOOT real: `Attempting to create a game handle … with
  game path "G:\\SkyClaw_R0_Rig_G\\skyrim" and game local path "…\\profiles\\R0_Descartable"` — el juego
  del rig, no el Skyrim de Steam del host (`_cierre\game_path_por_corrida.txt`).
- `files_touched` del journal: **sólo** `…\mo2\profiles\R0_Descartable\plugins.txt` y `loadorder.txt`
  (14 entradas de journal, **0 con rastros de `%LOCALAPPDATA%`**); snapshots sólo de esos dos archivos.
- `settings.toml`: las 4 claves gestionadas + `[[games]]` del rig con `path`/`local_path` correctos
  (H-04: LOOT además auto-detecta el install de Steam del host y agrega una segunda entrada, sin escrituras).

## 4. Hallazgos nuevos

| ID | Semáforo | Hallazgo |
|---|---|---|
| **H-01** | 🟢 | **H1 (#1070) verificado en rig real.** Con LOOT en `G:\Tools\LOOT`, la GUI muestra el preflight de LOOT **VERDE** (`loot_version=green`; antes de #1070: amarillo), la carpeta hermana `G:\Tools\otra` sigue rechazada por el validador y `XEDIT_PATH` fuera de MO2 también suma su carpeta. Sin raíces de unidad. |
| **H-02** | 🟡 | **La GUI no expone el resultado estructurado** (`outcome`, `failure_reason`, `verification`, `snapshots`, `loot_log`, `masterlist`): sólo toast + panel + journal + logs. Reitera H5 de D-01. La paridad GUI↔agente completa no es observable sin cambiar el producto; por eso R1–R8 se capturaron por la superficie agente (mismo servicio, runner brokered). Evidencia: `R0_gui\gui_stdout.log`, journal. |
| **H-03** | 🟡 | **La tool del agente descarta `masterlist`.** `system_tools.run_loot_sort` copia una lista blanca de claves (`outcome`, `outcome_detail`, `failure_reason`, `rolled_back`, `rollback_vetoed`, `snapshots`, `loot_log`, `verification`) y **no** `masterlist`, aunque el servicio sí lo devuelve. R0 `masterlist.acciones=descargado` sólo pudo capturarse invocando el `LootSortingService` de producción directamente (harness `--mode service`). |
| **H-04** | 🟡 | **`settings.toml` con doble `[[games]]`.** Tras R0, LOOT auto-detecta el install de Steam del host y agrega `Skyrim Special Edition (Steam)` además de la entrada del rig (con `path`/`local_path` correctos y `--game-path` prevaleciente). El criterio del runbook «una única entrada `[[games]]`» no se cumple literalmente; no hubo escrituras en el host (el `LOOTDebugLog` y el perfil del rig lo prueban). Repite H4 de D-01. |
| **H-05** | 🟡 | **Primer sort tras (re)abrir MO2 puede fallar por atestación VFS**: `attestation VFS falló: fingerprint del perfil cambió después del preview` (`process_error`, rollback), y el reintento inmediato pasa. Es una condición transitoria tipo F-03 (MO2 escribe/normaliza el estado del perfil después del arranque); en el rig se necesitó un *warm-up* de una corrida tras reabrir MO2. Evidencia: TX7 (fallo) y TX8 (PASS de R6). |
| **H-06** | 🟡 | **El guard de R7 no es «el perfil activo de MO2»**: el fingerprint atestiguado cubre el perfil **de la sesión** (`plugins.txt` semántico, `loadorder.txt`, `modlist.txt`, `settings.ini`, `settings.txt`, canario). Un cambio de perfil activo en la UI de MO2 no cambia ese fingerprint; el rechazo se reprodujo mutando el perfil entre `prepare_vfs_attestation` y `sort_load_order`. Discrepancia con la letra del runbook, que se documenta sin cambiar el contrato a ojo. No se usó UI Automation sobre MO2. |
| **H-07** | 🟡 | **Entorno/arnés (no producto):** (a) las ACLs heredables que el sandbox del arnés deja en `G:\SkyClaw_R0_Rig_G` (etiqueta Low + SID sintético) hacen fallar el endurecedor owner-only del producto (bridge, broker, tokens) — el lab se movió a `G:\Tests_Agentes\lead\loot_r0_2`; (b) `PYTHONUTF8=1` en el entorno rompe `getpass.getuser()`/decodificación ANSI de `whoami`/`icacls` en Windows en español y hacía fallar el mismo endurecedor — se retiró. Una corrida futura debe nacer fuera del árbol etiquetado y sin `PYTHONUTF8`. |
| **H-08** | 🟡 | **LOOT 0.29.2 brokered reescribe `plugins.txt` pero deja `loadorder.txt` byte-idéntico** en R1/R2 (observado por SHA-256). El producto valida el orden semántico y la activación, y MO2 usa `plugins.txt` como fuente; se registra como observación de contrato, no como violación. |
| **H-09** | 🟢 | **R4 produjo la variante `timeout`** (no `process_error`), con la firma fatal `Failed to sort plugins … Cyclic interaction detected` en `loot_log.fatales` y restauración byte a byte. El runbook admite ambas salidas y pide anotar cuál ocurrió. |
| **H-10** | 🟢 | **R8 (veto de rollback, PENDING, cuarentena) se comportó como el contrato**: timeout a los 120 s + 30 s de gracia del bridge, `rollback_vetoed=true`, snapshots informados, TX `pending` y marcador de cuarentena persistido; la recuperación documentada (verificar 0 procesos → `vfs-quarantine release` con evidencia → restaurar desde snapshots) se ejecutó con rc=0 y status final limpio. |
| **H-11** | 🟡 | **R5 no es ejecutable desatendido en esta sesión**: sin elevación no se puede crear la regla de firewall acotada que exige el runbook, y los proxies no bloquean el `NetworkGateway`. Queda BLOCKED por autorización/entorno (no por el producto). |

## 5. Cierre

| Verificación | Resultado |
|---|---|
| Procesos LOOT/MO2/SkyClaw/usvfs al cierre | **0** |
| Cuarentena | liberada con evidencia (rc=0); status final: instancia sin cuarentena |
| Perfil `R0_Descartable` | restaurado al baseline de la sesión (`plugins.txt` `76f4574e…`, `loadorder.txt` `68102619…`) |
| Journal | TX1–4 `committed`, TX5–9 `rolled_back` (fail/rollback), TX10 `pending` (R8, esperado). 0 rastros de `%LOCALAPPDATA%` |
| Host | `C:\Users\<usuario>\AppData\Local\Skyrim Special Edition` y `…\Local\LOOT` con mtimes previos a la sesión |
| Rig canónico (`G:\SkyClaw_R0_Rig_G\skyrim`, `…\mo2`, `…\LOOT`) | inventario de `skyrim` pre/post **idéntico** (22.992 archivos, 0 diferencias); **ningún** archivo de los tres árboles tiene mtime posterior al inicio de la sesión (máximo: 2026-12-03T20:40Z); re-hash SHA-256 completo de control en `_cierre\post` para comparar con los manifiestos certificados (`skyrim b665d754…`, `mo2 f82818a6…`, `LOOT a0ca6c7c…`) |
| Worktree | sólo docs; sin cambios de código de producción |

**Qué NO certifica este informe:** R5 (bloqueado); la paridad GUI de R3–R8 (sólo agente; H-02); el cambio
real del «perfil activo de MO2» en R7 (H-06); telemetría desde el masterlist (dirty/ITM/UDR, Bash Tags),
fuera de alcance del PR-C.

**Estado final: `DONE_WITH_LIMITATIONS`.**
