# Smoke de LOOT desatendido en el rig Windows (R0–R8)

> **Audiencia:** operador del rig (Windows + MO2 + LOOT) y revisor del cierre de LOOT.
>
> **Estado:** **ejecutado** en rig real. R0–R8 en PASS entre
> [r0_loot_2](../audits/2026-12-04_loot_smoke_r0_loot_2.md) (2026-12-04) y
> [r0_loot_2b](../audits/2026-12-05_loot_smoke_r0_loot_2b.md) (2026-12-05, que cerró R5 y H-05).
> La evidencia cruda queda fuera del repositorio. Los tests automatizados la acompañan; **no** la sustituyen.
>
> **Fuentes canónicas:**
> - `sky_claw/local/tools/loot_service.py`: veredicto, lock, journal y rollback.
> - `sky_claw/local/loot/outcome.py`: matriz A–H.
> - `sky_claw/local/loot/debug_log.py`: firmas fatales del log.
> - `sky_claw/local/mo2/brokered_loot.py`: job brokered con `expected_plugins`.
> - [`recovery.md`](recovery.md): cuarentena y recuperación manual.
>
> **Última verificación (por lectura):** 2026-11-24 sobre la rama del cierre de LOOT (base `79c583a`).

## Qué valida y qué no

Valida, contra el binario oficial de LOOT 0.29.x y una instancia MO2 con USVFS, que el sort
desatendido:

- produce el veredicto tipado correcto;
- deja el `plugins.txt`/`loadorder.txt` del perfil como corresponde (aplicado, intacto o restaurado);
- deja el journal en el estado verdadero (`COMMITTED`, `ROLLED_BACK` o `PENDING`).

Desde PR-B, LOOT **no** descarga nada: `updateMasterlist = false` y el daemon provee masterlist y prelude
(`<data root>/games/Skyrim Special Edition/masterlist.yaml` y `<data root>/prelude/prelude.yaml`, rama
`v0.29`) antes de cada sort. Sin red sólo se reutiliza una copia previa de la misma fuente (R5).

## Preparación (una vez)

1. MO2 portable de prueba, con un perfil que tenga al menos 5 mods con plugins, en un orden
   distinto al que LOOT produciría.
2. LOOT **standalone oficial** 0.29.x instalado fuera de MO2. El LOOT interno de MO2 se rechaza (guard F8).
3. Bridge de Sky-Claw instalado (`--mode install-vfs-bridge`) y MO2 abierto.
4. Respaldos, antes de cada escenario:
   - copiar `profiles/<perfil>/plugins.txt`, `loadorder.txt` y `modlist.txt`;
   - anotar el SHA-256 de los archivos respaldados;
   - anotar el estado de `.skyclaw_backups/journal.db`.
5. Data root de LOOT de Sky-Claw: `%USERPROFILE%\.sky_claw\state\loot\<instancia>\<perfil>`.
   Anotar si existe antes de R0.

### Lecciones de r0_loot_1 (2026-11-26, BLOCKED → corregido en el código)

- **F-01:** el fetcher leía un solo chunk del masterlist/prelude; ahora lee hasta EOF y exige
  `plugins:`/`common:`. R0 vuelve a ser ejecutable.
- **F-04:** LOOT ordenaba el Skyrim **del host**: sin entrada `[[games]]` en `settings.toml`,
  `--game-path` no se aplica (loot_state.cpp:336-373). Sky-Claw ahora gestiona la entrada del juego
  (`path` = juego del rig, `local_path` = perfil de MO2) y los archivos snapshoteados son **sólo**
  los del perfil. Además, si el `LOOTDebugLog.txt` muestra otro juego, el resultado es
  `failure_reason = wrong_game` con rollback. **No hace falta tocar el Steam del host.**
- **Arnés (F-02):** lanzar MO2 fuera del Job Object del arnés (p. ej. `Win32_Process.Create`); con
  `Start-Process` MO2 no puede hacer breakaway y el worker no arranca.
- **Perfil (F-03):** MO2 normaliza `plugins.txt`/`loadorder.txt` (`.esm` antes de `.esp`) cuando el
  perfil no lo escribió él; la atestación lo detecta como cambio y falla cerrada. Preparar el orden
  «desordenado» **desde la UI de MO2** (o abrir MO2 una vez y tomar esa salida como baseline).
- **R6 (F-05):** mover el `.esp` con **MO2 cerrado**; con MO2 abierto el mapping USVFS lo sigue
  sirviendo y el escenario no se reproduce.
- **R7 (H-06, `r0_loot_2`):** la atestación VFS (`vfs_attestation.py` + `brokered_loot.py`)
  protege el **perfil de la sesión** entre `prepare_vfs_attestation` y `sort_load_order`: hashea
  `profile`, `plugins.txt` semántico, `modlist.txt`/`loadorder.txt`/`settings.ini`/`settings.txt`
  en crudo y el archivo canario visible en el Data virtual USVFS. El bridge de MO2
  (`skyclaw_bridge/runtime.py`) **no** consulta `organizer.profileName()` en la UI de MO2
  (cambiar el selector visual de perfil en MO2 solo dispara el rechazo si ese otro perfil cambia
  o no proyecta el canario en USVFS). Extender `plugin_bundle/` queda fuera de alcance para no
  invalidar `bundle_digest` ni forzar reinstalación del bridge.
- **R5:** exige una sesión de Windows **con permisos de administrador** y una regla de firewall
  saliente acotada a `SkyClawApp.exe` y `LOOT.exe`, creada y borrada por el operador (si la tool
  del agente corre desde un arnés Python, bloquear también el `python.exe` **base** del sistema,
  ya que el `python.exe` del venv es un *trampoline* y no bloquea el tráfico; **advertir al
  operador antes de crear la regla** que bloquear el `python.exe` del sistema corta el tráfico
  saliente de cualquier otro proceso del host que use ese mismo intérprete mientras dure la prueba,
  o usar un intérprete dedicado para el arnés). Antes de
  registrar R5 (a)/(b), ejecutar un **control negativo** rápido confirmando que el tráfico HTTPS
  saliente del binario acotado queda efectivamente bloqueado (evita falsos verdes si el perfil de
  red activo tiene el firewall deshabilitado o un antivirus de terceros lo reemplaza), y verificar
  la eliminación de la regla al cerrar.
- **Aislamiento en Windows (H-12 / H-13, `r0_loot_2b`):** al redirigir `USERPROFILE` a un perfil
  aislado, crear el esqueleto mínimo (`AppData\Local\Temp`, `Roaming`, `LocalLow`, `Documents`,
  `Desktop`, `Downloads`) para que LOOT 0.29.2 no aborte en `ucrtbase.dll` (`0xC0000409`). Además,
  como `Win32_Process.Create` (WMI) hereda el entorno del proveedor WMI del host y **no** el de la
  shell llamante, lanzar MO2 a través de un wrapper `.cmd` del lab (como `launch_mo2_2b.cmd` en
  `r0_loot_2b`) que fije `SKYCLAW_ISOLATED=1` y las rutas aisladas dentro del proceso antes de
  invocar `ModOrganizer.exe`. Persistir `[DialogChoices] steamQuery\SkyClawApp.exe=65536` en
  `ModOrganizer.ini` si Steam no está abierto y, en perfiles recién copiados, abrir MO2 una vez
  como baseline para que normalice las entradas iniciales de `modlist.txt`.

Criterios nuevos para toda corrida con **testigo fresco** (LOOT realmente arrancó; R3, con el mutex
tomado, queda exenta y conserva su chequeo `sentinel_intact`): en `LOOTDebugLog.txt`, la línea
`Attempting to create a game handle … with game path "…"` nombra el juego del rig; los
`files_touched` del journal no incluyen rutas de `%LOCALAPPDATA%`; `settings.toml` tiene una única
entrada `[[games]]` para `Skyrim Special Edition` con `path` y `local_path` del rig.

Cada escenario se corre por las **dos** superficies, porque las dos comparten el servicio y lo
que se valida es la paridad:

- **GUI:** Ritual LOOT. Pide aprobación HITL; en «Modo local» se auto-aprueba.
- **Agente:** `run_loot_sort` por Telegram o `/api/chat`. Solo toma el lock, sin HITL.

Por cada corrida, registrar:
- la respuesta completa (`success`, `message`, `outcome`, `failure_reason`, `rolled_back`,
  `rollback_vetoed`, `snapshots`, `verification`, `loot_log`, `masterlist`);
- los SHA-256 posteriores de los dos archivos;
- el estado de la última transacción del journal.

## Escenarios

| # | Preparación | Resultado esperado | Verificación física |
|---|---|---|---|
| R0 | Borrar el data root de LOOT de Sky-Claw (con red) | `changed` o `no_change`, sin el diálogo «First-Time Tips»; `masterlist.acciones` = `descargado` | En `settings.toml` del data root: `lastVersion` = versión del `LOOT.exe` instalado, `useNoSortingChangesDialog = false`, `enableLootUpdateCheck = false`, `updateMasterlist = false`; existen `games/Skyrim Special Edition/masterlist.yaml` y `prelude/prelude.yaml`. En `LOOTDebugLog.txt` no hay descarga de masterlist |
| R1 | Orden desordenado | `outcome = changed`, `verification.execution_witness = fresh`, `active_plugins_preserved = true` | El orden cambió; la activación canónica es idéntica (la misma semántica de `read_active_plugins_state`: un master base o de Creation Club puede perder su `*` sin cambiar de estado); journal `COMMITTED` |
| R2 | Repetir R1 de inmediato | `outcome = no_change`, `success = true`, `message = ""` | SHA-256 idénticos al final de R1; journal `COMMITTED` |
| R3 | GUI de LOOT abierta (mutex `LOOT.Shell.Instance`) | `failure_reason = execution_not_attributable`, testigo `sentinel_intact` | SHA-256 idénticos a la preparación |
| R4 | Fallo deliberado de sort (regla cíclica en el userlist del data root) | `fail`: `process_error` con `loot_log.fatales` citando `Failed to sort plugins`, o `timeout` con esa línea en `outcome_detail` | Archivos restaurados byte a byte; journal `ROLLED_BACK`. Anotar cuál de las dos salidas ocurrió |
| R5 | Sin red: sesión elevada con regla de firewall acotada a `SkyClawApp.exe`/`LOOT.exe` (creada y verificada con control negativo por el operador; borrada al cerrar). (a) tras R0 (con caché); (b) con el data root borrado (sin caché) | (a) éxito con `masterlist.acciones` = `vigente` o `copia_anterior` (+ aviso), sin modal ni timeout. (b) `failure_reason = precondition_failed` («Masterlist de LOOT no disponible»), LOOT no se lanzó | (a) journal `COMMITTED`. (b) SHA-256 idénticos a la preparación; no hay `LOOTDebugLog.txt` nuevo; regla de firewall eliminada al cierre |
| R6 | Un mod habilitado cuyo plugin **no** se proyecta en el Data virtual (por ejemplo, el `.esp` movido fuera de la carpeta del mod) | `failure_reason = precondition_failed`, con el nombre del plugin en `message`; **LOOT no se lanzó** (no hay `LOOTDebugLog.txt` nuevo) | SHA-256 idénticos a la preparación. Si se llegara a lanzar: `active_plugins_changed` y archivos restaurados |
| R7 | Mutar el perfil **de la sesión** entre la aprobación (`prepare_vfs_attestation`) y el sort (p. ej. editar `loadorder.txt` o `modlist.txt`, o cambiar el estado semántico de `plugins.txt` activando/desactivando un plugin no-primario con `*` — comentarios, líneas en blanco, BOM y fin de línea en `plugins.txt` no alteran su hash semántico) y anotar el SHA-256 **post-mutación** antes de invocar el sort | Rechazo de la atestación VFS con diagnóstico por sección (`fingerprint del perfil cambió después del preview: <sección>`), sin lanzar LOOT (`LOOTDebugLog.txt` sin cambios) | SHA-256 idénticos a la línea base **post-mutación** (el rollback restaura el snapshot tomado al iniciar `sort_load_order`); journal `ROLLED_BACK`; restaurar los archivos originales de la preparación desde los respaldos del paso 4 como limpieza del operador. Límite declarado (H-06): el guard cubre el perfil de la sesión y el canario USVFS, no el selector visual de perfil activo en la UI de MO2 |
| R8 | Cerrar MO2 a mitad de un sort largo | `failure_reason = timeout` o de protocolo, `rollback_vetoed = true`, `snapshots` no vacío | Archivos **sin** restaurar (el veto es intencional), journal `PENDING`, instancia en cuarentena. Recuperación con [`recovery.md`](recovery.md) y restauración manual desde los `snapshots` informados |
| H-05 (×3) | Diagnóstico de drift post-arranque: anotar SHA-256 de `modlist.txt`, `loadorder.txt`, `settings.ini` y `settings.txt` → cerrar MO2 → reabrir MO2 → correr probe `health` de solo lectura (sin lock de rollback) y `run_loot_sort` inmediato por la tool del agente (verifica también H-03 `masterlist`), repetir 3 veces | Si falla la atestación VFS, el error nombra la sección exacta (`fingerprint del perfil cambió después del preview: <sección>`) sin contenido de archivos; si pasa, registrar `masterlist` en el JSON del agente | Comparar SHA-256 pre/post del probe `health` (sin rollback) y del sort para los 4 archivos raw; conservar copia de la sección nombrada si difiere (formato vs. contenido real) para decidir PR-2 |

## Cierre

- Toda fila sin evidencia queda como «no ejecutada». No se infiere de otra fila ni de los tests.
- Lo esperado se deriva del código y de la evidencia upstream citada en los módulos. Una discrepancia
  en el rig es un hallazgo: se registra con su evidencia y **no** se corrige el contrato a ojo.
- La evidencia cruda del rig vive fuera del repositorio (informe del operador); los informes de
  cada corrida están en [`docs/audits/`](../audits/). El inventario
  ([`pending_ooda_status.md`](../pending_ooda_status.md), fila «Contrato de veredicto de éxito»)
  remite a esta guía.
