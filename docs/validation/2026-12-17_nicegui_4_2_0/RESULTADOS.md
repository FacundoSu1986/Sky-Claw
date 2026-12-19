# Cierre Etapa 1 — Rig real Windows 10 + smoke visual NiceGUI 4.2.0 (#1214)

**Fecha:** 2026-12-17 (America/Montevideo, UTC-3)\
**Host:** Windows 10 Pro 22H2, build 19045.7940, 64 bits\
**Rig de datos:** `G:\SkyClaw_R0_Rig_G`\
**Carpeta de la etapa:** `G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa1_nicegui`\
**Evidencia cruda:** `...\etapa1_nicegui\evidence\`\
**Checkout validado (worktree):** `...\etapa1_nicegui\repo`\
**SHA validado:** `8770219abcfc4e76e7a9ab3e1112ce22f2727550`\
**origin/main al iniciar:** `8770219a` · **origin/main al cerrar:** `e88b186a` (#1215 Pandora, 1 commit posterior)

---

## 1. Veredicto

**PASS con salvedades** para el objetivo de la Etapa 1: validar el cierre de **#1214** (NiceGUI 4.2.0 + meteorjson 3.13.0, sin orjson) en la GUI real de Windows 10.

- **PASS** en: entorno/versiones, arranque, render, navegación, diálogo de cierre, toggle «Modo local», F12 sin errores rojos, cierre limpio del proceso.
- **NO cumple literalmente** dos criterios del pedido:
  1. **«warnings = 0»**: hay **9 WARNING de backend** (entorno/arranque, no de la migración) y **2 advertencias amarillas de consola Firefox** atribuidas a `nicegui.js:2:11`. **0 ERROR / 0 tracebacks / 0 errores rojos JS**.
  2. **«git status limpio en el checkout principal»**: `E:\Skyclaw_Main_Sync` tenía **115 untracked preexistentes** y estaba **47 commits atrás**. No se tocó; se validó en un worktree limpio en `origin/main` (`8770219a`), que sí quedó limpio.

**Semáforo estricto:** AMARILLO. Si el gate de Etapa 2 exige un PASS limpio con **0 warnings totales** y **checkout principal limpio**, entonces corresponde **NO-GO/FAIL hasta aceptar formalmente estas salvedades o limpiar el entorno**. Si el gate es «sin regresiones de #1214 y smoke funcional OK», el resultado es **PASS**.

> FRENO (levantado): el operador aceptó las salvedades el 2026-12-17 y Etapa 1 cierra con **PASS con salvedades aceptadas** (ver §8). No se compiló ni se validó el ejecutable empaquetado.

---

## 2. SHA, commits y git

| Ítem | Valor |
|---|---|
| Worktree HEAD | `8770219abcfc4e76e7a9ab3e1112ce22f2727550` (detached) |
| `git status --porcelain` del worktree | **limpio** (`## HEAD (no branch)`) |
| `origin/main` al iniciar | `8770219abcfc4e76e7a9ab3e1112ce22f2727550` |
| `origin/main` al cerrar | `e88b186a9ead679db8ea72ef06ff7fc3a587a48e` (#1215 Pandora) |
| `#1214` (`b2250ad8`) ancestro de origin/main | **SÍ** |
| `#1218` (`f9115f4e`) ancestro de origin/main | **SÍ** |
| SHA validado ancestro del origin/main actual | **SÍ** |
| Checkout principal `E:\Skyclaw_Main_Sync` | `main` en `8a577fcf`, **behind 47→48**, 115 untracked preexistentes; tracked-only limpio; **no tocado** |

- `git fetch origin` (wildcard) falló con `refs/remotes/origin/arena/3e28f113-sky-claw ... reference already exists` (rama remota ajena a main; reintentado, mismo resultado). `git fetch origin main` explícito: **EXIT=0**. El SHA de `origin/main` se mantuvo en `8770219a` durante la validación.
- `#1214` **no modificó runtime de `sky_claw/`**: solo CI, tests, docs, licencias/SBOM (55 archivos). El commit posterior `#1215` (`e88b186a`) toca Pandora/MO2, no la GUI ni NiceGUI.
- No se hicieron commits, `git push` ni PRs. No se editaron `sky_claw/`, tests, `docs/` ni configuraciones del repo.
- `uv.lock`, `pyproject.toml` y `requirements.lock` conservaron sus SHA256 tras `uv sync`.
- El worktree se creó con `git worktree add --detach <repo> origin/main`. El principal conserva sus 115 untracked preexistentes.

Logs: `01_preflight_git.txt`, `02_fetch_worktree.txt`, `02b_fetch_main.txt`, `07_auditoria_final.txt`.

---

## 3. Versiones confirmadas

| Componente | Valor |
|---|---|
| SO | Windows 10 Pro 22H2, 10.0.19045.7940, x64 |
| uv | 0.12.5 |
| Python (`.venv`) | 3.11.9 |
| **nicegui** | **4.2.0** (import OK) |
| **meteorjson** | **3.13.0** (import OK) |
| **orjson** | **NO instalado** (`PackageNotFoundError`) y **NO importable** (`find_spec → None`, `ModuleNotFoundError`) |
| python-socketio / python-engineio | 5.16.3 / 4.13.3 |
| fastapi / starlette / uvicorn | 0.168.1 / 1.10.0 / 0.44.0 |
| Proyecto | `sky-claw 0.3.1.dev15+g8770219ab` (editable) |

Comando: `uv sync --extra dev` → **EXIT=0** (log limpio en `03c_uv_sync_clean.log`).\
Detalle completo en `entorno.txt`.

---

## 4. Arranque y checklist visual

Perfil de prueba aislado (fuera del repo): `HOME=...\etapa1_nicegui\home`, `first_run=false`, `SKYCLAW_ISOLATED=1`, cwd `...\run` con copias de DB y `ext_root` aislado. Skyrim/MO2 reales del rig. Perfil MO2 real: **`NGIO_Descartable`** (`--profile`).

Comando: `.venv\Scripts\python.exe -m sky_claw --mode gui --profile NGIO_Descartable`

| # | Punto | Resultado | Evidencia |
|---|---|---|---|
| 1 | Arranque limpio, sin pantalla en blanco, sin errores JS/WebSocket en consola | **PASS**: dashboard «PANEL DEL DRACONATO» / «SALVE, DOVAHKIIN», daemon conectado; F12 sin errores rojos; 2 advertencias amarillas Firefox | Capturas `ui_dashboard.png`, `ui_dashboard_fresh.png`, `ui_printwindow.png`; log `final_run\sky_claw.log`; confirmación del operador |
| 2 | Layout, tipografía y estilos (Quasar 2.35 + Tailwind 4.3) sin solapamientos ni controles rotos | **PASS** según operador; capturas muestran shell completo, sidebar, header, hero, KPI, rituales, orden de carga y Asistente Arcano | Capturas citadas |
| 3 | Navegación Panel/Mods/Conflictos/Descargas/Ajustes, Ajustes, diálogo «Cerrar Sky-Claw» y control reactivo | **PASS**: navegación registrada en logs (Mods, Conflicts, Downloads, Settings ×4, Dashboard ×2); operador confirmó toggle «Confirmar» ↔ «Modo local» y diálogo abre / «Cancelar» cierra / reabre | `attempt4_interaccion\sky_claw.log`; confirmación del operador |
| 4 | Cierre limpio sin procesos colgados ni tracebacks | **PASS**: exit code 0; sin procesos Sky-Claw; sin LISTENING en 8080/8765; shutdown completo | `final_run\gui_process_end.txt`, `06_post_close.txt`, `final_run\sky_claw.log` |

**F12 (aclaración del operador):** no apareció texto nuevo en consola al hacer clic; eso es normal (la app no loguea cada interacción en el navegador). No había errores rojos; sí dos advertencias amarillas de Firefox (ver §5).

**Observación del operador (cierre):** en la corrida final no apareció el cartel «Cerrando Sky-Claw… Podés cerrar esta pestaña» que sí vio en una corrida anterior. El cierre fue limpio igualmente (exit 0, sin procesos/puertos, shutdown completo). Queda como observación cosmética/de timing para triage.

No se ejecutaron rituales, instalaciones ni «Preparar juego». No se compiló ni ejecutó el `.exe` congelado (no correspondía en esta etapa).

---

## 5. Errores y warnings

### Backend (corrida final, 145 líneas JSON)

| Nivel | Cantidad |
|---|---|
| INFO | 136 |
| **WARNING** | **9** |
| ERROR | **0** |
| CRITICAL | **0** |
| Registros con traceback (`exc_info`) | **0** |
| stderr | **0 bytes** |
| stdout | 39.278 bytes |

**9 warnings (todos de entorno/arranque, no de la migración):**

1. **AuthToken / Gateway / AgentComm (4 líneas):** token file not found (×2), `AgentComm: Daemon connection lost (AuthError). Reconnecting...`, `Interface: RCA Enlace con Gateway perdido (ws://127.0.0.1:18789)`. Race de arranque; el canal UI conectó y quedó operativo. No hay reintentos posteriores.
2. **LLM provider (1):** sin API key de DeepSeek → fallback a Ollama (perfil aislado sin claves).
3. **DB/Nexus (2):** DB de mods vacía + sin Nexus API key → import local sin enriquecimiento; `Nexus enrichment disabled`.
4. **MO2 bridge (1):** el bridge instalado apunta al descriptor bajo el HOME real `G:\SkyClaw_R0_Rig_G\home\...`; el broker de esta corrida lo publica bajo el HOME aislado. Esperable al aislar `USERPROFILE`.
5. **WAL (1):** `Recovering from orphaned WAL file ... sky_claw_state.db (wal=True, shm=True)`. Son dos `DatabaseAgent` sobre el mismo archivo (GUI + supervisor); el checkpoint TRUNCATE cerró completo y el shutdown terminó limpio.

Ninguno es `add_sass`/`add_scss`, error de `meteorjson`, Quasar/Vue/Tailwind/socket.io, ni traceback. Búsqueda en log final: `add_sass=0`, `add_scss=0`, `Traceback=0`, `Quasar=0`, `Vue 3=0`, `Tailwind=0`, `socket.io=0`, `serializ*=0`. `meteorjson` importó OK y no hubo errores de serialización.

> Nota: la auditoría automática cuenta 3 ocurrencias de la subcadena «error» en textos (`LLM provider config error`, `AuthError`), no niveles ERROR. El conteo por nivel es **0 ERROR**.

### Consola del navegador (Firefox, F12)

- **0 errores rojos** de JS / WebSocket / recursos 404.
- **2 advertencias amarillas** de Firefox, atribuidas a `nicegui.js:2:11`:
  - `MouseEvent.mozPressure está obsoleto. Use PointerEvent.pressure en su lugar.`
  - `MouseEvent.mozInputSource está obsoleto. Use PointerEvent.pointerType en su lugar.`
- No apareció texto nuevo en consola al hacer clic (normal).
- No se pudo determinar si estas 2 advertencias son nuevas de NiceGUI 4.2 o preexistentes; no rompen eventos ni navegación. Evidencia: `ui_printwindow.png` (captura sin oclusión).

---

## 6. Desviaciones y salvedades

1. **Checkout principal sucio y atrasado:** no se limpió ni actualizó (regla de no borrar/mover sin permiso y no editar el repo). Se validó en worktree limpio `8770219a`, que incluye `#1214` y `#1218`.
2. **`origin/main` avanzó durante la sesión** a `e88b186a` (#1215 Pandora). El SHA validado es su ancestro; no se rehizo el smoke sobre `e88b186a` (no toca GUI/NiceGUI).
3. **`git fetch origin` wildcard** falla por un conflicto de ref de una rama remota ajena (`origin/arena/3e28f113-sky-claw`); el fetch explícito de `main` funciona.
4. **Warnings de entorno:** aislamiento de HOME (bridge), sin API keys, DB vacía, doble conexión WAL y race de token. Se documentan para triage; no son de #1214.
5. **2 advertencias de consola Firefox** (`mozPressure`/`mozInputSource`): sin impacto funcional observado; candidatas a limpieza futura.
6. **Cartel de cierre ausente en la corrida final:** cierre limpio igual; posible race de render antes del shutdown.
7. **No se limpiaron** los 115 untracked del principal ni se intentó corregir el fetch wildcard.

---

## 7. Evidencia principal

- `entorno.txt` — entorno, versiones, SHA, perfil y resumen.
- `01_preflight_git.txt` — estado inicial del principal, fetch y ancestros.
- `02_fetch_worktree.txt`, `02b_fetch_main.txt` — worktree y fetch explícito.
- `03c_uv_sync_clean.log` — `uv sync --extra dev` limpio.
- `07_auditoria_final.txt` — auditoría final (git, versiones, niveles, targets, post-cierre).
- `final_run\sky_claw.log` — log JSON de la corrida final (145 líneas).
- `final_run\gui_stdout.log` / `gui_stderr.log` (0 bytes) / `gui_process_end.txt`.
- `final_run\ui_printwindow.png` — consola F12 + página (sin oclusión).
- `ui_dashboard_fresh.png`, `ui_dashboard.png` — dashboard.
- `attempt4_interaccion\sky_claw.log` — navegación y primer cierre por GUI.
- `06_post_close.txt` — sin procesos, puertos ni ventana Sky-Claw.

---

## 8. FRENO

Etapa 1 termina acá. No se avanza a Etapa 2, no se compila ejecutable y no se modifica el repo hasta OK explícito del operador.

**Decisión del operador (2026-12-17):** se aceptan las salvedades (9 warnings de backend + 2 advertencias de consola + observación de timing del cartel de cierre + principal preexistente sucio) y Etapa 1 cierra con **PASS con salvedades aceptadas**. La decisión queda registrada en [README.md](README.md) («Salvedades aceptadas»), en `evidencia.json` (`veredicto` y `salvedades_aceptadas`) y en la fila «GUI sobre NiceGUI 4.2.0 — validación visual en Windows real (P1-D)» de [`docs/pending_ooda_status.md`](../../pending_ooda_status.md). El freno de esta sección queda levantado.
