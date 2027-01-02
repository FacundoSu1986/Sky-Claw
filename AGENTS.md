# AGENTS.md — guía para agentes en este repo

Fuente canónica de instrucciones para cualquier agente (Claude Code, Codex, Copilot…).
`CLAUDE.md` solo importa este archivo. El detalle de invariantes y patrones de código está
en [.github/coding_conventions.md](.github/coding_conventions.md).

Para descubrir documentación por audiencia y conocer qué fuente domina ante
drift, leer [docs/README.md](docs/README.md) y
[docs/documentation/source_of_truth.md](docs/documentation/source_of_truth.md).
Los `AGENTS.md` de subárbol son punteros de alcance y no reemplazan esta guía.

## Dominio

Gestión de mods de Skyrim SE/AE vía Mod Organizer 2 (LOOT, xEdit, DynDOLOD…).

## Operar Sky-Claw en un rig

1. Esperá a que terminen los trabajos y usá solo el botón «Cerrar Sky-Claw».
   Nunca uses `Stop-Process` ni `taskkill`. Un cierre brusco puede dejar un lock huérfano
   y poner la instancia de MO2 en cuarentena al reiniciar.
2. Antes de liberar la cuarentena, comprobá en el Administrador de tareas que no quedan
   Sky-Claw de la sesión anterior, workers (`--vfs-worker`), MO2, LOOT ni otros procesos
   del trabajo. Revisá el perfil y los archivos afectados. Si hay dudas, no liberes.
   Registrá qué verificaste y cómo, sin copiar los marcadores de ejemplo.
   - En la GUI actual, usá «Liberar cuarentena» en la etapa 9 solo si se ofrece
     para un lock huérfano sin trabajo registrado ni trabajos activos.
   - Por CLI, cerrá también la GUI y verificá que no quede ningún Sky-Claw. Usá la
     raíz de la misma instancia y reemplazá ambos valores entre ángulos:
     `.\SkyClawApp.exe --mode vfs-quarantine --vfs-quarantine-action release --mo2-root "<MO2>" --vfs-evidence "<qué verificaste y cómo>"`
3. Si falta `mo2_root` en la configuración, pasá `--mo2-root "<MO2>"` con la carpeta
   de `ModOrganizer.exe`. En Windows el valor por defecto es `C:\MO2Portable`.
   Si no se encuentra el ejecutable, no arranca el broker y la guarda F8 bloquea LOOT.
4. Con `plugin_python` en la lista negra de MO2 o un puente desactualizado, LOOT
   puede quedar bloqueado. Avisá al usuario antes de modificar MO2, el plugin o el puente.
   Si autoriza reinstalar el puente, cerrá MO2, ejecutá
   `.\SkyClawApp.exe --mode install-vfs-bridge --mo2-root "<MO2>"` y volvé a abrir MO2.

## Convenciones

- **Tests y comentarios de código en español** (convención del repo).
- **TDD**: test que falla (rojo) → implementación → verde.
- Entorno: venv del repo vía `uv sync --extra dev`. Correr tests:
  - Windows: `.venv/Scripts/python -m pytest`
  - POSIX: `.venv/bin/python -m pytest`

  (`asyncio_mode=auto`: los tests `async def` no necesitan decorador.)
- Lint/format/types — el gate "Lint" de CI exige **ambos** comandos de ruff
  sobre `sky_claw/`, `scripts/` y `tests/`:
  `ruff check sky_claw/ scripts/ tests/` **y**
  `ruff format --check sky_claw/ scripts/ tests/`.
  `mypy sky_claw/ scripts/` corre bloqueante **pero no cubre todo**: `pyproject.toml`
  tiene un bloque de deuda (`disable_error_code`) por cada módulo que todavía tiene
  errores, con los códigos que calla. Ningún módulo sale entero sin type-check y no hay
  comodines, así que un módulo nuevo nace chequeado, y con los flags estrictos:
  `strict = true` en un override se aplica a todo el proyecto. La deuda solo se
  achica (ancla: `tests/test_mypy_exencion_explicita.py`). Las versiones de
  ruff y mypy están fijadas con `==` y son las mismas en el extra `dev`, `uv.lock` y
  el hook de pre-commit: para subir una se cambian los tres juntos (ancla:
  `tests/test_gates_version_fijada.py`). `BLE001` de ruff,
  en cambio, sigue exento en todo `sky_claw/app/**`. Antes de confiar en que un gate te
  cubre, fijate si tu archivo tiene un bloque de deuda: los códigos que nombra salen a
  producción sin chequear en ese módulo.
- Una rama + un PR por cambio; no commitear directo a `main`. El revisor
  automático (`qodo-merge-adversarial.yml`) corre **solo** en `pull_request`:
  un push directo saltea el único control que empíricamente ataja defectos acá.
- **Antes de abrir o actualizar un PR**, pasá la skill `revision-antes-del-pr`
  (`.claude/skills/revision-antes-del-pr/SKILL.md`): los defectos que CodeRabbit más repite acá y
  cómo evitarlos. Codex y Antigravity la encuentran por `.agents/skills/`; cualquier otro agente lee
  el archivo. Ancla: `tests/test_claude_skill_revision_antes_del_pr.py`, que no verifica que la
  revisión se haya hecho.
- **Al cerrar una tarea del backlog** (`docs/TECHNICAL_REVIEW_TASKS.md`, T-XX):
  actualizar `docs/pending_ooda_status.md` en el mismo PR (o dejar constancia
  explícita si el cierre es parcial/cubre solo un runner). El título del PR
  declarando "cerrado" **no alcanza**.

## La regla que más se viola: arreglar un hermano y no al otro

Es **la** clase de defecto dominante del repo: 13 de 21 follow-ups auditados son
un fix que aterrizó en un camino y dejó intacto a su gemelo. No es descuido de
gente distraída — pasa leyendo este archivo, y el que lo ataja es siempre un bot.

Aplica **a todo cambio**, no solo al cierre de una T-XX.

Las dos formas concretas que toma acá:

1. **Dos superficies, un recurso.** La misma operación mutante se alcanza desde
   la GUI (`SupervisorAgent` → `tool_dispatcher`) *y* desde el agente LLM
   (`AsyncToolRegistry` → `LLMRouter` → Telegram / `/api/chat`). 9 de los 13
   episodios son exactamente esto: lock, journal, preflight o sandbox cableados
   en un path y ausentes en el otro (#166→#167, #171→#172, #213→#215→#217,
   #243→#247).
2. **Hermano en el mismo archivo.** #373: `run_ritual` recibió el scoping del
   dueño de la aprobación HITL y `run_ritual_install` —90 líneas más abajo,
   misma estructura, y la aprobación *más* sensible porque es egress de red—
   quedó sin él.

**Enunciala como propiedad del mecanismo, no como recordatorio de proceso.** Es
la diferencia medible entre los episodios que fallaron y los que salieron bien de
entrada: *"el lock cross-process solo protege si TODOS los mutadores participan"*
(#316, #324) cubrió ambos paths sin que lo pidiera un revisor. *"verificar el
árbol de callers"* no.

**Y anclala con un test que enumere, no que muestree.** Un caso escrito a mano
para el hermano que te faltó no ataja al tercero. El repo ya tiene el
instrumento y funciona:

- `tests/test_ritual_dispatch.py` → `assert RITUAL_TOOL_MAP == {...}` (igualdad
  literal del dict: agregar un ritual sin cablearlo rompe el test).
- `tests/test_hitl_client_scoping.py` → la familia de lanzadores se detecta por
  introspección y se congela; un lanzador nuevo rompe el ancla hasta que se le
  escribe su receta, y la receta lo mete en los tests de comportamiento.
- `tests/test_db_connection_invariant.py` → el conjunto de módulos que abren
  conexiones SQLite por su cuenta se detecta por AST y se congela.

Escribir el racional de por qué excluís una rama **no cuenta como verificarla**:
en #318 y #373 el autor enumeró, escribió el párrafo justificando el recorte, y
el revisor lo revirtió igual.

> Contexto de por qué esta sección existe y es tan explícita: ~94% de los ítems
> normativos de este corpus no tienen gate que los haga fallar. Las reglas que el
> repo sí cumple (ruff, mypy, contrato `success`/`message`) comparten que nombran
> un comando o rompen un test. Si agregás una regla acá, traé con qué se verifica
> — o va a envejecer como las demás.

## Política de cierre y Semáforo Anti-Mejora Infinita

Antes de implementar y antes de declarar una tarea cerrada, leer
[`docs/agents/completion_policy.md`](docs/agents/completion_policy.md).

- **Principio rector:** Cumplir el contrato de aceptación acordado; no perseguir perfección indefinida ni ampliar el alcance por iniciativa propia.
- **Prioridad:** seguridad > integridad de datos > correctitud (incluidos hermanos del mismo cambio y fail-closed) > tests/anclas AST > mantenibilidad > rendimiento.
- **Semáforo obligatorio en todo cierre y triage de bots:**
  - **🔴 ROJO (Recomendación ALTA — Frenar y corregir):** P0/P1 confirmado con evidencia (seguridad, pérdida/corrupción de datos, falso verde, hermano omitido del mismo alcance, falla en zona exenta de `mypy`, o gate obligatorio roto). Prohibido declarar `DONE`.
  - **🟡 AMARILLO (Recomendación MEDIA — Decisión del propietario / Diferir):** P2 real pero no bloqueante, limitación conocida de rig real Windows/MO2 compatible con el alcance, o mejora útil fuera del `Write-Set`. Documentar sin abrir otro PR ni ampliar el actual sin autorización.
  - **🟢 VERDE (Recomendación BAJA — Cerrar y detenerse):** P3 (estilo, refactor opcional, renombrar tests, «Trivial / Quick win» sin defecto demostrado, hipótesis `NO_VERIFICADO` o fallo transitorio de proveedor en Qodo/PR-Agent). Justificar brevemente el descarte y NO commitear (evita reiniciar ~40 min de CI Windows).
- **Verificación de bots/agentes:** Aplicar `CLAIM → EXTRACT → DOUBT → RECONCILE` contra el código real antes de tocar nada.
- **Presupuesto ordinario:** 1 revisión adversarial acotada al cambio + 1 ronda de corrección y revalidación. Si persisten bloqueantes, detener y escalar.
- **Estados finales únicos:** `DONE`, `DONE_WITH_LIMITATIONS`, `BLOCKED`, `OUT_OF_SCOPE`.
- **Reapertura:** Solo por regresión reproducida, defecto P0/P1 demostrado, incumplimiento del contrato original o nueva orden explícita del propietario.

**Ancla:** `tests/test_completion_policy_invariant.py` congela por igualdad literal los colores,
los estados finales, la prioridad y las condiciones de reapertura. No verifica que un cierre
concreto los cumpla: eso lo revisa el propietario sobre el cuerpo del PR.

## Una sesión, un worktree

Este repo se trabaja desde **varias sesiones a la vez** (Claude Code, Codex, Kilo,
Cline…). Compartir el worktree principal no falla de forma visible: la sesión
siguiente hace `checkout` de otra rama y la anterior commitea sobre la rama que no
tocaba. Ya pasó acá: un `HEAD` movido bajo los pies, con dos commits colocados en
la rama equivocada y un directorio de trabajo untracked borrado de un plumazo.

**La propiedad:** *toda sesión de agente trabaja en su propio worktree registrado;
el worktree principal queda reservado para integración y CI.* Los worktrees
manuales se crean bajo `<repo>/.worktrees/<nombre>`. Codex puede usar su raíz
gestionada `$CODEX_HOME/worktrees/` (por defecto `~/.codex/worktrees/`): crear,
adjuntar y archivar esos checkouts con las herramientas de la app.

```bash
git worktree add .worktrees/mi-sesion -b feat/mi-cambio main
# ... trabajar ...
git worktree remove .worktrees/mi-sesion        # al cerrar la sesión
git worktree move <ruta> .worktrees/<nombre>    # migrar uno que nació fuera
```

`.worktrees/` ya está en `.gitignore`; la raíz gestionada de Codex está fuera del
checkout. No crear nuevos worktrees manuales en `%TEMP%`, raíces de unidad ni
directorios dispersos por herramienta. Un test corrido desde el principal debe
declarar su rol: CI usa `GITHUB_ACTIONS=true`; una integración local explícita
usa `SKYCLAW_WORKTREE_ROLE=integracion`. Sin esa declaración se considera sesión
de agente y el gate rechaza el principal. El gate valida el estado al correr
pytest; no intercepta comandos git ni impide una sesión que no lo ejecute.

**Transición de los existentes (snapshot 2026-10-05).** Se conservan sólo estos
bindings exactos de ruta y rama hasta que termine cada sesión. No mover ni borrar
checkouts ajenos durante otra tarea. Al cerrar una sesión, su responsable migra
el worktree o lo retira conservando su trabajo, y quita el binding de esta tabla y
de `LEGADOS` en el test. Una ruta nueva o una rama distinta no hereda la exención.
El binding publicado como `sha256:<huella>` es una ruta con datos de cuenta: se conserva
exacto por huella canónica (huella + rama), no por el `home` de la máquina que corre el test,
así que ninguna otra cuenta puede heredarlo.

<!-- worktree-legacy:start -->
| Ruta existente | Rama |
|---|---|
| `C:/Worktrees/Sky-Claw-math-a` | `fix-native-parallax-math-foundation` |
| `C:/Worktrees/Sky-Claw-math-b` | `fix-native-parallax-spearman-ties` |
| `C:/Worktrees/Sky-Claw-p0-alpha209-uia` | `research/dyndolod-p0-alpha209-uia` |
| `C:/Worktrees/Sky-Claw-r1-packaging-cancel` | `fix/dyndolod-r1-packaging-cancel` |
| `E:/Skyclaw_Frozen_Runtime_P3` | `feat/frozen-runtime-p3-candidate` |
| `E:/Skyclaw_Steam_Frozen_Runtime` | `feat/steam-frozen-runtime` |
| `sha256:7a80af3873644758202fd3534cc91b01d5696af4d00b7f97ab8e1603612cf788` | `workbuddy/main-d17cd082` |
| `E:/Skyclaw_Main_Sync/.kilo/worktrees/broadleaf-professor` | `DETACHED` |
<!-- worktree-legacy:end -->

**Anclas** (`tests/test_worktree_convention_invariant.py`, enumeran la familia):
- `test_los_worktrees_no_principales_viven_bajo_la_convencion` — lee el registro
  real (`git worktree list --porcelain -z`), verifica ambas raíces, los bindings
  de transición y el rol actual. Errores de git o directorios ausentes fallan
  cerrados; una distribución sin `.git` declara un skip explícito.
- Casos sintéticos enumeran agente/integración/CI, ambas raíces, cada legado y
  rutas/ramos no admitidos; `test_transicion_documentada_coincide_con_bindings`
  congela por igualdad literal la tabla de transición y la receta del gate.
- `test_la_convencion_esta_documentada_en_agents_md` — la regla no se borra en
  silencio: si desaparece el texto, el test falla.
- `test_el_ignorar_cubre_el_directorio_de_worktrees` — ningún worktree de agente
  puede entrar a un PR.

*Historia: la primera auditoría encontró 25 worktrees en `%TEMP%\kilo`,
`C:\Worktrees`, `E:\`, `E:\Sectores\...`, `.claude/worktrees` y `.kilo/worktrees`.
El registro de git era consistente, pero no había forma de auditarlo. Sin ancla,
esto vuelve.*

## Rama protegida — EXP-M6 / PR #675

> **RAMA PROTEGIDA — EXP-M6 / PR #675:**  
> `research/native-parallax-exp-m6-pair-mismatch-decomposition` está preservada como investigación histórica.  
> Prohibido borrarla, forzar su actualización, rebasarla, reciclarla o incluirla en limpiezas automáticas de ramas.  
> El tag `archive/exp-m6-pr675` y su respaldo son artefactos de conservación.  
> Solo el propietario puede autorizar expresamente la eliminación de esta rama.  
> Un PR cerrado **no implica autorización de borrado**.

La regla no depende del estado del PR, de que la rama figure en un manifiesto histórico, de
que exista un bundle, de que no la use un worktree ni de las opciones del script:
[`archive/git-branches/delete-branches.ps1`](archive/git-branches/delete-branches.ps1) la excluye
por identidad exacta (ref local y remota) y emite `OMITE — RAMA PROTEGIDA EXP-M6 PR #675` antes de
evaluar cualquier otra guarda. Los casos de `tests/test_git_archive_scripts.py` fijan la conducta
sobre repositorios temporales: retirar la protección rompe la suite.

El commit preservado es `f1415711c51a2ec483fd37f41a164044649747aa`, con el documento
`docs/design/research/native-parallax/exp-m6-pair-mismatch-decomposition.md` en estado
`RESEARCH_ONLY / NOT_MERGED / NOT_PRODUCTION_APPROVED`. No se fusiona con el generador productivo
ni se usa como fuente de umbrales o constantes (ver [CLEAN_ROOM.md](CLEAN_ROOM.md)).

## Integración: merge, rebase y conflictos

La propiedad, en una frase: **el árbol que se prueba es el que se mergea, y un conflicto se
resuelve nombrando el invariante de cada lado, no eligiendo un lado.**

- Sincronizar con `git merge origin/main --no-ff`. **Nunca `rebase`**: reescribe los SHAs que
  ya revisaron los bots y el PR pierde la trazabilidad de qué árbol se revisó.
- `main` **no** exige estar al día (`strict: false` en la protección). Verificarlo a mano
  antes de mergear: `git merge-base --is-ancestor origin/main HEAD`.
- `main` recibe **squash**. Verificar un solo padre: `git log --format='%P' -1 origin/main`.
- **Un merge limpio no es evidencia de un merge correcto.** El conflicto peligroso es el que
  git no reporta: contrato cambiado de un lado y consumidor nuevo del otro, o el hermano que
  nadie tocó (§3.1 del estándar). Si el otro lado tocó una primitiva que consumís, auditá los
  call sites del árbol **mergeado** aunque no haya un solo marcador.
- `--ours` / `--theirs` sobre un archivo entero está prohibido salvo en diffs de forma: es
  "arreglar un hermano y no al otro" ejecutado con un comando.
- Norma completa, clases de conflicto y tabla de registro por PR:
  [docs/development/merge_and_conflict_resolution.md](docs/development/merge_and_conflict_resolution.md)
  (reglas R1–R15, ancladas en `tests/test_merge_conflict_standard.py`).

## Antes de tocar el pipeline de modding

Leer [`sky_claw/local/AGENTS.md`](sky_claw/local/AGENTS.md) — **SOP del pipeline de
modding de Skyrim** (orden de stages, reglas por tool, failure modes) — antes de
modificar `sky_claw/local/tools/`, `sky_claw/local/xedit/` o
`sky_claw/app/orchestrator/tool_strategies/`.

## Clean-room: generador nativo de parallax

`sky_claw/local/native_parallax/` se desarrolla **clean-room** respecto de ParallaxR y de cualquier
herramienta cerrada de su categoría. La política vigente es [CLEAN_ROOM.md](CLEAN_ROOM.md)
([ADR 0013](docs/adr/0013-clean-room-native-parallax.md)); leela antes de tocar ese paquete o sus docs
de diseño (toda ruta cuyo path contenga `native-parallax` o `native_parallax`). El puntero local es
[`sky_claw/local/native_parallax/AGENTS.md`](sky_claw/local/native_parallax/AGENTS.md).

Tres propiedades, con su ancla (`tests/test_clean_room_invariant.py`, que recorre **todos** los archivos
trackeados sin descartar ninguno por tamaño, codificación ni formato):

- *el contenido en cuarentena no sale de su sección*: las citas de scripts y los strings de binarios de
  herramientas cerradas viven **solo** en las secciones señalizadas del P0 (plan v3 §2.2/§2.4 y evidencia
  §6.2), y ninguna línea de esas secciones puede reaparecer en otro lugar (huellas normalizadas: un script
  copiado sin etiquetas, re-cortado, incrustado o en un tramo de al menos 79 caracteres también rompe el
  test; los contratos de integración se eximen solo del chequeo de tramos, nunca de las líneas completas).
  Un archivo nuevo con ese contenido rompe el test, y agregarlo a la lista no es la salida.
- *la zona limpia no tiene ni una marca*: toda ruta que nombre el generador (por patrón, no por lista) no
  contiene citas, nombres de ejecutables internos ni hashes de artefactos de esas herramientas; sus
  binarios están congelados por enumeración y el repo no versiona ejecutables (se miran por cabecera).
- *la evidencia legal y el contrato coinciden*: el registro de permisos (B1,
  `docs/audits/2026-10-07_b1_permisos_r_suite.md`) tiene un vocabulario cerrado de estados y levanta
  `B6_L` de `MATERIAL_PIPELINE` solo con `AUTORIZADA`; un estado desconocido, un paso con `B6_L` que el
  registro no cubra o levantar uno sin el otro rompe el test.

**Límite:** el ancla no detecta contenido derivado que no esté en el repo (un script reescrito con otras
palabras, salidas de la herramienta convertidas, copias parciales de menos de 79 caracteres): ahí manda el
procedimiento de `CLEAN_ROOM.md`.

**Agentes:** al trabajar en `native_parallax/` **no leas** las secciones en cuarentena; los contratos de
integración que necesites están en `parallaxr_assisted.py`, `material_contract.py` y el registro B1. Usar
la **salida** de una herramienta cerrada como etiqueta de entrenamiento o para ajustar umbrales está
prohibido; compararla a ciegas como evaluación (#676) está permitido.

## Contratos vigentes

Cada contrato queda acá con su propiedad y su test ancla. El detalle (recetas,
interleavings e historia) está en
[docs/agents/contratos_vigentes.md](docs/agents/contratos_vigentes.md): leelo antes de
tocar el área.

- **Resultado de tools.** Todo tool nuevo emite `success: bool` + `message: str` (vacío en
  éxito) además de sus campos. Solo `normalize_tool_result`
  (`sky_claw/local/tools/tool_result.py`) conoce las claves legacy; "error desconocido" sale
  únicamente de su fallback. Anclas: `tests/test_tool_result.py` y
  `tests/test_tool_result_contract.py`.
- **Aviso de historial.** Una corrida exitosa nunca calla que el journal no la registró: el commit
  de cambios ya aplicados pasa por `commitear_o_avisar` y, si falla dos veces, el resultado sigue
  siendo un éxito y lleva `aviso_historial`. Ancla: `tests/test_commit_de_historial.py`.
- **Capa del agente LLM.** Lock-only, **sin middleware HITL general** (#217). `run_loot_sort`,
  `run_pandora`, `run_bodyslide`, `toggle_mod`, `uninstall_mod`, `generate_lods` en modo asistido (en desatendido
  pregunta el pipeline), la activación en `modlist.txt` de `setup_tools` (`ngio`/`community_shaders`, SEC-08) y el build headless de `generate_bashed_patch`
  (no su vía asistida) piden aprobación propia vía `crear_aprobador`; «Modo local» las libera, menos
  a `toggle_mod`, `uninstall_mod` y `setup_tools`, solo en el turno del chat de la GUI que lo trae, y el único que lo arma es
  `/ws/ui`. Desinstalar nunca borra: aparta el mod en la papelera y `restore_mod` lo devuelve.
  Anclas: `tests/test_aprobacion_corridas_agente.py`, `tests/test_etapa9_pide_aprobacion.py`, `tests/test_toggle_mod_aprobacion.py`,
  `tests/test_modo_local_del_pedido.py` y `tests/test_desinstalar_mod_papelera.py`.
- **Persistencia de config.** `Config` (TOML) y `LocalConfig` (JSON legacy) **no** son
  intercambiables. Escribí con `escribir_campo` y persistí con `guardar_config` /
  `persistir_campo` (las variantes `_bloqueante` desde código nuevo); nunca `load`/`save`
  crudos ni `local_cfg.campo = valor`, que se pierde al reiniciar sin error. `Config.save()`
  escribe atómico y hace merge-on-save, así que todo escritor participa por construcción;
  mutar una lista o dict *in-place* no se persiste. Anclas:
  `tests/test_local_config_persistencia.py` (AST e igualdad literal).
- **Secretos en `Config.save()`.** Fail-closed en las **dos** direcciones: no baja plaintext
  al TOML si el keyring falla, ni borra el secreto que no pudo mover. Ancla:
  `tests/test_config_secretos_sin_keyring.py`.
- **Perfil aislado (`SKYCLAW_ISOLATED=1`).** Todo arnés, rig o script que construya
  `AppContext`/`Config` fuera de producción la activa. Propiedad: *el aislamiento solo
  protege si TODOS los accesos participan* (keyring por el backend global que falla, sin
  descubrir la máquina real). La identidad de máquina que exige el journal de BodySlide la
  declara el rig con `SKYCLAW_ISOLATED_MACHINE_ID`, que sin el perfil aislado se ignora.
  Excepción abierta: la lectura de `CurrentInstance` de `mo2_instance.py`. Anclas: `tests/test_aislamiento_perfil.py` y
  `tests/test_aislamiento_localappdata.py`.
- **Propiedad del `external_work_root`** ([ADR 0011](docs/adr/0011-dyndolod-external-work-root.md)).
  `sky_claw/local/tools/dyndolod_workspace.py` contesta **una sola vez** admisión, binding,
  estado y coordinación. El binding es single-winner solo con primitiva no-reemplazante
  (`O_CREAT | O_EXCL`, nunca `os.replace` sobre uno ajeno); el lock del ritual excluye solo
  si TODOS los mutadores lo toman en la misma base (`SystemPaths.runtime_state_dir()`) y
  está abierto (accesor `async`, sin property síncrona); P0 no cambia el `-o:` productivo.
  Anclas: `tests/test_dyndolod_workspace.py` (dos procesos reales y máquina de estados A–H
  enumerada).

## Pendientes conocidos

Ver [`docs/pending_ooda_status.md`](docs/pending_ooda_status.md) para el inventario
completo verificado contra el código (reemplaza mantener la lista acá, que se
desactualiza igual que cualquier otro doc estático). El pendiente de QuickAutoClean
—transversal a toda tarea que toque `local/tools/xedit_service.py`— vive en
[`sky_claw/local/tools/AGENTS.md`](sky_claw/local/tools/AGENTS.md), que carga al
trabajar ahí.
