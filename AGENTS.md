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
  tiene `ignore_errors = true` para ~30 módulos, incluidos `sky_claw.app.gui.*`,
  `sky_claw.app.web.*` y `sky_claw.local.tools.*`. Lo mismo `BLE001` de ruff,
  exento en todo `sky_claw/app/**`. Antes de confiar en que un gate te cubre,
  verificá que tu archivo no esté en la lista de exentos — si lo está, ese
  código sale a producción sin type-check.
- Una rama + un PR por cambio; no commitear directo a `main`. El revisor
  automático (`qodo-merge-adversarial.yml`) corre **solo** en `pull_request`:
  un push directo saltea el único control que empíricamente ataja defectos acá.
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

**Resultado de tools.** Todo tool nuevo emite `success: bool` + `message: str` (canónico,
vacío en éxito) además de sus campos estructurados. `normalize_tool_result`
(`sky_claw/local/tools/tool_result.py`) es la única pieza que conoce las claves legacy
(`details`/`error`/`logs`/`stderr`/`errors`/`reason`); "error desconocido" solo puede
originarse en su fallback. Tests ancla: `tests/test_tool_result.py` (shapes legacy reales)
y `tests/test_tool_result_contract.py` (retorno de error por servicio). *Historia: cada
servicio reportaba errores bajo claves distintas y el summarizer adivinaba — parcheado dos
veces (#214, #216) antes del fix de raíz.*

**Capa del agente LLM**: política base lock-only, **sin middleware HITL
general** (decisión documentada en #217). Los handlers que reciben un
`HITLGuard` explícito, como `download_mod`, conservan su aprobación específica.
`run_loot_sort`, `run_pandora` y `run_bodyslide` piden aprobación propia vía
`crear_aprobador` (`aprobacion_corridas.py`); el conjunto está congelado por
igualdad en `tests/test_aprobacion_corridas_agente.py`. «Modo local» las deja correr
sin preguntar solo en el turno del chat de la GUI que lo trae prendido (ContextVar de
`sky_claw/app/security/modo_local_del_pedido.py`); el único que lo arma es `/ws/ui`,
congelado por AST en `tests/test_modo_local_del_pedido.py`.

**Persistencia de config.** Hay **dos** clases de config y no son
intercambiables: `Config` (`sky_claw/config.py`, TOML, estado en `_data`, la que
inyecta `AppContext` y a la que apunta `AppContext.config_path`) y `LocalConfig`
(dataclass, JSON, formato legacy). Escribí campos con `escribir_campo` y
persistí con `guardar_config`/`persistir_campo`
(`sky_claw/local/local_config.py`) — nunca con `load`/`save` crudos, que son
JSON-only. `Config.__getattr__` solo lee de `_data`, así que un
`local_cfg.campo = valor` crudo crea un atributo que funciona en la sesión y que
ningún `save` mira: se pierde al reiniciar, sin error. Anclas (todas en
`tests/test_local_config_persistencia.py`, por AST y por igualdad literal):
quién puede importar `load`/`save` crudos —hoy solo `app_context.py`, y solo
`load`, para la migración legacy—, cuántas asignaciones crudas sobre
`local_cfg` hay por módulo —hoy cero—, y la frontera exacta de lo que
serializa la sección de carrera GUI↔agente (ver debajo). *Historia: el mismo
defecto en las dos superficies del PR #442 (la GUI reescribía `config.toml`
con JSON de defaults y el agente escribía un atributo muerto sobre `Config`)
más cuatro hermanos en `app_context.py` que hacían que la autodetección
zero-config nunca persistiera; los tests pasaban porque los fixtures usaban
`LocalConfig` y un `.json` de conveniencia.*

Ambos `save` (TOML y JSON) escriben **atómicamente** (temporal + `os.replace`
en el mismo directorio que el destino): un fallo a mitad de la serialización
ya no puede truncar la config existente a 0 bytes. `persistir_campo_bloqueante`
(GUI) y `guardar_config_bloqueante` (agente) además serializan con un lock
compartido de proceso (`sky_claw/local/local_config.py`,
`_obtener_lock_de_escritura`) — usalos en vez de las variantes sync + `to_thread`
crudo desde cualquier código nuevo que persista sobre el mismo `config.toml`.
El lock evita que dos escrituras concurrentes intercalen sus `os.replace`
(archivo corrupto). Desde **F1**, el contenido tampoco se pierde:
`Config.save()` hace merge-on-save — relee el disco bajo un threading.Lock por
path y aplica solo las generaciones que cambiaron contra su baseline (snapshot
sincronizado al construir / tras cada save), así que un objeto `Config` de vida
larga ya no puede pisar un campo que otro camino escribió con lectura fresca.
Para valores mutables, la intención se expresa reasignando la clave completa
(`cfg._data[campo] = valor` / `escribir_campo`): mutar una lista o dict *in-place*
no avanza su generación y no se persiste. Los dos
locks no son redundantes: el threading.Lock por path dentro de `Config.save()`
es el coordinador del ARCHIVO — toda mutación del TOML pasa por ahí con
lectura fresca, sea `persistir_campo` o un `.save()` directo que se saltea el
lock asyncio — y el lock asyncio además serializa los ciclos de los wrappers
(ambos locks se anclan con el interleaving "GUI lee → agente escribe → GUI
reemplaza" en los tests de carrera). Los borrados
(secretos, secciones legacy) van DESPUÉS del merge para no resucitar. Anclas:
tests de la sección "Carrera GUI ↔ agente LLM" en
`tests/test_local_config_persistencia.py` (cierre paramétrico sobre campos que
SÍ vienen de `_load_defaults()` + ancla AST de serializadores TOML) y
`tests/test_config_secretos_sin_keyring.py`. Todo escritor nuevo de config
participa por construcción porque el merge vive en `Config.save()`, no en un
wrapper — si agregás un serializador que escriba el TOML por fuera, el ancla
AST se rompe a propósito: decidí si participa del merge o es una exención.

**Secretos en `Config.save()`.** Fail-closed en las **dos** direcciones: no baja
plaintext nuevo al TOML si el keyring falla, y tampoco borra el secreto que ya
estaba en el archivo cuando no lo pudo mover (perder la key es tan malo como
filtrarla, y no hay backup ni escritura atómica). Sin una escritura explícita,
el valor vivo del keyring prevalece sobre memoria o plaintext obsoletos; una
escritura rechazada queda pendiente para reintento. Ancla:
`tests/test_config_secretos_sin_keyring.py`.

**Perfil aislado (`SKYCLAW_ISOLATED=1`).** Un `HOME` aislado **no** aísla el keyring de Windows, el
registro ni las bibliotecas de Steam: son del usuario, no del perfil. Todo arnés, rig o script que
construya `AppContext`/`Config` fuera de producción activa la variable (el runbook del rig la exige,
regla 7). Con ella el keyring pasa a un backend que **falla** —nunca el nulo, con el que
`set_password` «funciona» sin guardar y `Config._load_from_keyring` borraría el secreto del TOML— y
`AutoDetector`/`EnvironmentScanner` dejan de descubrir la máquina real (Skyrim, MO2 y las herramientas
de las raíces comunes, Program Files y `PATH`), y el arranque de `AppContext` tampoco escanea LOOT ni
xEdit en rutas comunes (`_scan_tool_paths`, único llamador de `scan_common_paths`, anclado por AST);
las rutas y ejecutables que el perfil fija en su config
siguen valiendo, y `_migrate_legacy_json` conserva el JSON legado si algún secreto no se pudo guardar
(perder la key es tan malo como filtrarla). La propiedad del mecanismo: *el aislamiento solo protege si TODOS los
accesos participan*. Todo acceso al keyring pasa por el backend global (`sky_claw/aislamiento.py`
instala uno solo) y lo anclan los censos por AST de `tests/test_aislamiento_perfil.py`: los módulos
que importan `keyring` o `winreg` están congelados por igualdad, ninguno instancia un backend propio
y toda llamada sobrevive a un backend que falla. Un módulo nuevo que toque keyring o lea el registro
rompe el ancla hasta que se decide su receta. **Excepción abierta:** la lectura de solo lectura de
`HKCU\...\CurrentInstance` de `mo2_instance.py` (la identidad de la instancia de MO2 que el runtime
congelado compara) **no** se aísla: figura como «exento» en el censo y la decisión de aislarla sigue
abierta. **El hook del paquete no importa `keyring`**: solo fija
`PYTHON_KEYRING_BACKEND`, porque `import keyring` llama a `platform.system()` (en Windows lanza
`cmd.exe /c ver`) y el worker VFS importa el paquete antes de probar su Job (H-02); lo ancla
`test_importar_sky_claw_no_importa_keyring_ni_llama_a_platform_system`. Los descubridores de
herramientas se enumeran por el registro (`iter_external_tool_specs`), no por caso. Bajo aislamiento,
`FileSnapshotManager` tampoco snapshotea ni restaura dentro del `%LOCALAPPDATA%` REAL. Lo lee del perfil
de la cuenta (token) y de la Known Folder, nunca de variables que el arnés redirige, y exceptúa su `Temp`. Ancla:
`tests/test_aislamiento_localappdata.py` (incidente F0, auditoría D-01 §R7.5.14). *Historia: en R0 un `AppContext` con `HOME` aislado leyó
el token de Telegram del operador y ejecutó long-polling (más de 700 llamadas, todas 401).*

**Propiedad del `external_work_root` (P0 de [ADR 0011](docs/adr/0011-dyndolod-external-work-root.md)).**
`sky_claw/local/tools/dyndolod_workspace.py` contesta **una sola vez** las cuatro
preguntas del work root externo —admisión, binding, estado y coordinación— porque
repartirlas garantizaba el defecto de arriba: cada superficie que resolviera
"¿puedo usar este root?" por su cuenta contestaría distinto. Cuatro propiedades
del mecanismo, cada una con su receta:

- *la creación del binding es single-winner sólo si la primitiva es
  no-reemplazante*: `os.open` con `O_CREAT | O_EXCL`, nunca `os.replace` (que
  sustituiría el binding de un publicador concurrente). `os.replace` queda
  reservado a reescribir el binding PROPIO. Ancla: `test_single_winner_entre_dos_procesos_reales`
  (DOS PROCESOS reales — dos coroutines verían exclusión aunque la primitiva
  fuera un `threading.Lock`); quitarle el `O_EXCL` al código lo hace fallar.
- *el lock del ritual sólo excluye si TODOS los mutadores lo toman en la MISMA
  base*: la coordinación de etapa 9 vive en `SystemPaths.runtime_state_dir()`, no
  en `.skyclaw_backups/`, que es relativo al cwd. Anclas:
  `test_dos_procesos_con_cwd_distinto_no_entran_al_mismo_ritual` y
  `test_el_reconciliador_rutea_el_ritual_de_etapa9_a_la_base_durable` — el
  servicio y el recovery son hermanos y los dos se verifican.
- *un lock sólo excluye si está ABIERTO y si TODAS las leases de la corrida
  participan*. Las dos mitades de la misma clase, y las dos aparecieron acá: la
  coordinación abría su DB de forma perezosa y entregaba el manager crudo por una
  property SÍNCRONA, que no tiene dónde cumplir esa promesa — el recovery del
  arranque recibía un manager cerrado y su `LockError` abortaba el barrido
  ENTERO, invisible dentro de un boundary best-effort; y el servicio entraba al
  lock cross-process pero descartaba el objeto, así que el veto de rollback y los
  fences de provenance miraban sólo la otra lease. Recetas: el acceso al manager
  es `async` (`Stage9Coordination.manager_del_ritual`) y no hay accesor síncrono,
  así que no se puede sostener sin haberlo abierto; y el veto/los fences se
  verifican por AST contra un conjunto de leases congelado por igualdad literal.
  Anclas: `test_el_barrido_de_arranque_corre_con_una_coordinacion_recien_construida`
  (reproduce el `LockError` real),
  `test_la_coordinacion_no_expone_el_manager_por_una_property_sincrona` y
  `test_todas_las_leases_de_la_corrida_participan_del_veto_y_de_los_fences`.
- *P0 CAPABILITY != PR-2 ACTIVATION*: P0 configura, valida y coordina, pero el
  `-o:` productivo sigue siendo `<game>/Sky-Claw/DynDOLOD`. Anclas:
  `test_p0_no_cambia_el_output_productivo_del_runner` (sobre el argv REAL) y
  `test_ni_output_targets_ni_el_runner_conocen_el_workspace` (cierra la clase por
  import, no sólo el caso de hoy).

La máquina de estados A–H se **enumera** caso por caso con su disco montado
(`test_maquina_de_estados_enumerada`) y la tabla de veredictos se congela por
igualdad literal; el schema v1 del binding es cerrado (cualquier campo de más ⇒
caso E fail-closed) y el censo de constructores del servicio DynDOLOD exige que
todo sitio de producción pase la coordinación. *Historia: el contrato se decidió
en #570 y se implementó en P0; el test de dos procesos encontró la ventana entre
el `O_EXCL` y la escritura del contenido, que ningún test de una sola coroutine
podía ver.*

## Pendientes conocidos

Ver [`docs/pending_ooda_status.md`](docs/pending_ooda_status.md) para el inventario
completo verificado contra el código (reemplaza mantener la lista acá, que se
desactualiza igual que cualquier otro doc estático). El pendiente de QuickAutoClean
—transversal a toda tarea que toque `local/tools/xedit_service.py`— vive en
[`sky_claw/local/tools/AGENTS.md`](sky_claw/local/tools/AGENTS.md), que carga al
trabajar ahí.
