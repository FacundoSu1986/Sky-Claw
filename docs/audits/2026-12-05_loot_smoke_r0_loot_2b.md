# Rig corto de LOOT r0_loot_2b — cierre de R5, H-03 y H-05 (#1085)

- **Fecha de corrida:** 2026-12-05 (America/Montevideo, UTC−3)
- **Base:** `7615d517` (`origin/main` del 2026-12-05), con `c7bb4fde` (#1085, diagnóstico por sección en atestación VFS + `masterlist` en `system_tools.run_loot_sort`) como ancestro verificado (`git merge-base --is-ancestor` rc=0).
- **Worktree de build:** `E:\Skyclaw_Main_Sync\.worktrees\rig-r0-loot-2b` (`git status --porcelain` vacío antes y después del build; retirado al cierre).
- **Sesión:** Windows 10 22H2, elevada (`IsInRole(Administrator)=True`, integridad `High`; verificado antes de tocar nada).
- **Binario:** `SkyClawApp.exe` 62.932.630 B, SHA-256 `a12ae5e1a3c070ee88d3e178dd76e880d55114b766fb93434974a2b2c421c39e`; receta `uv run --with pyinstaller pyinstaller sky_claw.spec --clean --noconfirm` (PyInstaller 6.22.3, Python 3.11.9, rc=0), `scripts/smoke_frozen_executable.py` rc=0, sidecar `.sha256.json` sin BOM.
- **Lab aislado:** juego del rig `G:\SkyClaw_R0_Rig_G\skyrim` (solo lectura); copia portable de MO2 2.5.2 en `G:\Tests_Agentes\lead\loot_r0_2b\mo2` (`instance_id=mo2-191680de450f718f`), perfil `R0_Descartable`; LOOT oficial 0.29.2 en `G:\Tools\LOOT\LOOT.exe` (SHA-256 `4487f04a…cec98`); bridge VFS instalado con el binario congelado (`--mode install-vfs-bridge`, rc=0).
- **Aislamiento (regla 7):** `SKYCLAW_ISOLATED=1`, `HOME`/`USERPROFILE` = `…\loot_r0_2b\home`, `APPDATA`/`LOCALAPPDATA`/`TEMP`/`TMP` dentro del lab, sin `PYTHONUTF8` (H-07). El lanzador `scripts\launch_mo2_2b.cmd` fija el entorno aislado **antes** de `ModOrganizer.exe` vía `Win32_Process.Create` (cerrando el hueco donde WMI heredaba el entorno del host).
- **Evidencia cruda:** fuera del repo, en `G:\Tests_Agentes\lead\loot_r0_2b\corrida\` y `…\logs\`.

## 1. Resultado en una línea

**DONE.** Los tres pendientes de `r0_loot_2` quedaron resueltos en el rig real sobre `main` con #1085: **R5(a)** y **R5(b)** **PASS**, **H-03** **PASS** (cerrado en vivo), y **H-05 (×3)** sin reproducción (`3/3` verdes, sin deriva transitoria de formato), por lo que **no hace falta PR-2 de código** (se conserva el diagnóstico por sección de #1085 y la guarda R7 intacta).

## 2. R5 — sin red con regla de firewall acotada (PASS en a y b)

- **Reglas temporales creadas** (perfiles Domain/Private/Public del firewall habilitados):
  - `SkyClaw-R5-2b-Block-SkyClawApp` → `…\loot_r0_2b\exe_current\SkyClawApp.exe` (Outbound Block)
  - `SkyClaw-R5-2b-Block-LOOT` → `G:\Tools\LOOT\LOOT.exe` (Outbound Block)
  - `SkyClaw-R5-2b-Block-HarnessPython` → intérprete `python.exe` **base** del arnés (extensión declarada: `run_loot_sort` corre en el arnés Python; el `python.exe` del venv es un *trampoline* y una regla sobre él no bloquea — el 1.er intento de R5(b) con regla al venv quedó registrado como inválido y se rehízo con el intérprete base).
- **Control negativo (antes de registrar R5):**
  - Sin regla: `SkyClawApp.exe --mode oneshot "ping" --provider deepseek` → **HTTP 401 real** de `api.deepseek.com` (tráfico HTTPS saliente confirmado).
  - Con regla: `PermissionError: [WinError 5] Acceso denegado` → `ClientConnectorError` / `RetryError`, sin respuesta HTTP → **la regla bloquea efectivamente**.

| Escenario | Resultado | Evidencia observada |
|---|---|---|
| **R5(a) con caché** | **PASS** | `success=true`, `outcome=no_change`, `witness=fresh`, `masterlist.acciones={prelude: vigente, masterlist: vigente}`, journal **TX6 `committed`** (`corrida\R5_cierre\R5a_1.json`) |
| **R5(b) sin caché** | **PASS** | `success=false`, `failure_reason=precondition_failed`, mensaje «Masterlist de LOOT no disponible… `raw.githubusercontent.com:443 … [Acceso denegado]`… LOOT no se ejecutó», sin worker/LOOT, hashes del perfil `pre == post`, data root vacío (`corrida\R5_cierre\R5b2_1.json`) |
| **Limpieza de firewall** | **PASS** | Reglas `3 → 0`; verificado por nombre (`SkyClaw-*`) y por programa (`rules=0` en los 3 paths) |

## 3. H-03 — `masterlist` en la tool del agente (PASS, cerrado)

`system_tools.run_loot_sort` devolvió la clave `masterlist` (`acciones = {prelude: vigente, masterlist: vigente}`) en todas las corridas válidas: R0 previo, R5(a) y los 3 ciclos de H-05. Fix de #1085 verificado en rig real.

## 4. H-05 (×3) — drift post-arranque de MO2 (3/3 PASS, sin PR-2)

Protocolo por ciclo: MO2 cerrado → SHA-256 de los 4 archivos raw (`modlist.txt`, `loadorder.txt`, `settings.ini`, `settings.txt`) + `plugins.txt` → abrir MO2 (`Win32_Process.Create`) → probe `vfs-health` de solo lectura (`rc=0`, canary OK) → SHA-256 → `run_loot_sort` inmediato por la tool del agente → SHA-256 + journal.

| Ciclo | `vfs-health` | `run_loot_sort` | Atestación VFS | Journal | `masterlist` |
|---|---|---|---|---|---|
| 1 | `rc=0` | `success=true`, `no_change`, `witness=fresh` | Sin error | TX8 `committed` | `vigente` / `vigente` |
| 2 | `rc=0` | `success=true`, `no_change`, `witness=fresh` | Sin error | TX9 `committed` | `vigente` / `vigente` |
| 3 | `rc=0` | `success=true`, `no_change`, `witness=fresh` | Sin error | TX10 `committed` | `vigente` / `vigente` |

**SHA-256 idénticos en los 3 ciclos (`pre_mo2 == post_mo2 == post_sort`):**
- `modlist.txt`: `ba4b379473a3…`
- `loadorder.txt`: `68102619ad6b…`
- `settings.ini`: `a46c95cbb3da…`
- `settings.txt`: ausente (MO2 no lo crea para SSE)
- `plugins.txt`: `fb0ef25f521d…`

**Formato vs. contenido real:** en los 3 ciclos MO2 reescribió `modlist.txt`, `loadorder.txt` y `plugins.txt` (cambia `mtime`) pero **byte a byte idénticos** (sin cambios de BOM, EOL, comentarios ni orden). La única diferencia real ocurrió **una sola vez**, en el primer arranque de MO2 sobre el perfil recién preparado (antes del ciclo 1): `modlist.txt` pasó de 492 B (`e608cc55…`) a 588 B (`ba4b3794…`) agregando 4 líneas `-NGIO-*` de mods presentes en `mods/` que el perfil no listaba. Al tratarse de normalización inicial de contenido real y no de deriva transitoria de formato, **no se modifica el fingerprint ni se abre PR-2**.

## 5. Hallazgos de entorno (no defectos del producto)

| ID | Semáforo | Hallazgo |
|---|---|---|
| **H-12** | 🟡 | LOOT 0.29.2 aborta (`0xC0000409`, BEX64 en `ucrtbase.dll`) si `USERPROFILE` apunta a un perfil aislado sin esqueleto Windows (`AppData\Local\Temp`, `Roaming`, `LocalLow`, `Documents`, `Desktop`, `Downloads`). Reproducido standalone; resuelto creando ese esqueleto en el lab. |
| **H-13** | 🟡 | MO2 2.5.2 abre el modal «This program requires Steam» al lanzar el worker si Steam no corre (`startApplication_ms=298339` → timeout + cuarentena espuria). Mitigado persistiendo `[DialogChoices] steamQuery\SkyClawApp.exe=65536` en `ModOrganizer.ini`. |

## 6. Cierre

- **Procesos vivos al cierre:** **0** (`ModOrganizer.exe`, `LOOT.exe`, `SkyClawApp.exe`, `usvfs*`).
- **Reglas de firewall propias:** **0**.
- **Rig canónico (`G:\SkyClaw_R0_Rig_G\skyrim`, `…\mo2`, `G:\Tools\LOOT`):** **SHA-256 completos iguales a los manifiestos certificados** (`skyrim` 22.992 `b665d7548ab1…`, `mo2` 9.682 `f82818a647fe…`, `LOOT` 201 `a0ca6c7ccf98…`), 0 diferencias y 0 mtimes posteriores al inicio.
- **Host:** `%LOCALAPPDATA%\Skyrim Special Edition` y `…\LOOT` intactos (mtimes previos de 2026-12-03).
- **Journal:** TX5–TX10 `committed`; TX1 `pending` (abortado por el modal de Steam H-13, cuarentena liberada con evidencia); TX2–TX4 `rolled_back` (crash de LOOT H-12); 0 rastros de `%LOCALAPPDATA%`; `files_touched` solo `plugins.txt` y `loadorder.txt` del perfil del lab.
