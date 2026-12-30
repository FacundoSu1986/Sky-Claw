# Backlog atómico — Ejecución del plan de TECHNICAL_REVIEW.md

**Fecha del plan original:** 2026-07-06 (histórico — la lista de tareas de abajo
NO refleja qué está cerrado; ver estado vigente más abajo).
**Metodología:** OODA (Observar/Orientar = `TECHNICAL_REVIEW.md`; este documento = Decidir; cada PR = Actuar) + TDD estricto (rojo → verde → refactor).

## Estado vigente — ver `docs/pending_ooda_status.md`

**No confíes en los checkmarks de este archivo para saber qué está cerrado**
(ninguna tarea de este doc se tilda al cerrarse — ver la convención nueva más
abajo, que corrige esto hacia adelante). El snapshot verificado contra el
código actual vive en
[`docs/pending_ooda_status.md`](pending_ooda_status.md); reverificar ahí
(fecha en su encabezado) antes de asumir que una tarea sigue abierta o
cerrada. `ZERO_TRUST_TODO.md` fue fusionado ahí (§2.3) y eliminado como
archivo separado.

**Convención (agregada 2026-07-13):** todo PR que cierre una tarea T-XX de
este backlog debe, en el mismo PR, actualizar `docs/pending_ooda_status.md`
(o dejar constancia explícita si el cierre es parcial) — no basta con que el
título/mensaje del PR lo declare. Motivo: un review de Codex sobre #290
demostró que T-26/T-27/T-28 estaban declarados "cerrados" en el historial de
commits sin que el backend cubriera más de un runner de seis.

**Reglas de atomicidad:** una tarea = una rama = un PR = una preocupación. Cada tarea nombra su test rojo y su criterio de aceptación. Tamaños: **S** (<½ día), **M** (½–1 día), **L** (1–3 días).

## Grafo de dependencias (resumen)

```
Oleada 0 (P0):        T-01 ──> T-02 ──> T-03(ADR) ──> T-04
Oleada 1 (paralela):  T-05 ──> T-06        T-07, T-08, T-09   (independientes entre sí y de T-0x)
Oleada 2 (paralela):  T-10, T-11 (secuencial entre sí)        T-12 (plantilla repetible)
Oleada 3:             T-13, T-14 ──> T-15 ──> T-16
Oleada 4:             T-17 ──> T-18 ──> T-20        T-19a ──> T-19b        T-21 (tras T-15)
Oleada 5 (paralela):  T-22, T-23, T-24
Oleada 6 (final):     T-25 (humano + rig real; requiere Oleadas 0–4)
```

Optimización: dentro de cada oleada las tareas sin flecha entre sí son **paralelizables** (distintos contribuyentes o sesiones de agente, sin conflictos de archivos). Las oleadas 1 y 2 pueden arrancar en paralelo con la 0 salvo T-04.

---

## Oleada 0 — Contención del P0 (leveled list merge)

### T-01 · Deshabilitar la estrategia `CreateMergedPatch` (S)
- **Archivos:** `sky_claw/local/xedit/patch_orchestrator.py` (registro de estrategias).
- **Test rojo:** dado un lote de conflictos LVLI/LVLN/LVSP, el orquestador NO selecciona `CreateMergedPatch` (hoy la selecciona como fallback prioridad 10).
- **Aceptación:** la estrategia queda fuera del registro (o tras un feature-flag apagado por defecto) con comentario apuntando al P0; suite verde; ningún ritual puede invocar `apply_leveled_list_merge.pas`.
- **Dependencias:** ninguna. **Primera tarea a mergear.**

### T-02 · Hotfix del script: forward del ganador (M)
- **Archivos:** `sky_claw/local/xedit/scripts/apply_leveled_list_merge.pas`.
- **Cambio:** en `Process(e)`, saltar todo record que no sea `WinningOverride(e)`; eliminar la lógica de "skip por FormID duplicado" como mecanismo de selección (queda solo como guard de re-proceso).
- **Test rojo:** el runner de scripts no es ejecutable en CI (requiere xEdit) → el test verifica el *contenido generado/estático* del script: presencia de `WinningOverride` en la ruta de copia y ausencia del patrón "primera versión gana". Documentar procedimiento de smoke manual en el docstring.
- **Aceptación:** el script copia únicamente la versión ganadora por load order; smoke manual descrito paso a paso.
- **Dependencias:** T-01 (el script queda inofensivo pero sigue deshabilitado hasta T-04).

### T-03 · ADR: estrategia definitiva para leveled lists (S)
- **Archivos:** `docs/adr/0001-leveled-lists.md` (nuevo).
- **Contenido:** decidir entre (a) merge real propio con semántica Relev/Delev, (b) delegar a Bashed Patch de Wrye Bash (ya integrado en `wrye_bash_runner.py`), (c) esperar integración de Mator Smash. Registrar la decisión, el porqué y el criterio de reversión.
- **Aceptación:** ADR mergeado; T-04 se especifica según la opción elegida.
- **Dependencias:** T-02 (conocer el costo real del fix informa la decisión).

### T-04 · Implementar la decisión del ADR (L)
- **Opción (a):** merge real de entradas LVLI/LVLN/LVSP (unión de entradas de todos los overrides). Test rojo: fixture con dos overrides del mismo LVLI → el plan/script generado contiene las entradas de ambos.
- **Opción (b):** `CreateMergedPatch` se reemplaza por una delegación explícita a Wrye Bash con explicación al usuario ("leveled lists → Bashed Patch"). Test rojo: conflictos LVLI producen un plan que invoca `wrye_bash_runner`.
- **Aceptación:** re-habilitar la ruta de leveled lists con la nueva semántica; suite verde.
- **Dependencias:** T-03.

---

## Oleada 1 — Seguridad operacional

### T-05 · `LoadOrderSnapshotService`: resolver archivos del profile MO2 (M)
- **Archivos:** nuevo servicio en `sky_claw/local/mo2/` (reutilizar el parsing existente de `modlist.txt` con BOM preservado).
- **Test rojo:** dado un fixture de instalación MO2 (profile con `plugins.txt`/`loadorder.txt`), el servicio devuelve las rutas absolutas correctas; error tipado si el profile no existe.
- **Aceptación:** API `resolve_load_order_files(profile) -> list[Path]` con tests de BOM/encoding.
- **Dependencias:** ninguna.

### T-06 · Snapshot real en `loot_service` (S)
- **Archivos:** `sky_claw/local/tools/loot_service.py:142-147`.
- **Cambio:** pasar los archivos de T-05 como `target_files` del `SnapshotTransactionLock`; borrar el docstring del deferral.
- **Test rojo:** si LOOT (mock) falla a mitad de ejecución tras mutar `plugins.txt`, el contenido se restaura al estado previo.
- **Aceptación:** LOOT queda al mismo nivel de rollback que xEdit/Synthesis/QuickAutoClean.
- **Dependencias:** T-05.

### T-07 · SCPT → SCEN en el orquestador (S)
- **Archivos:** `sky_claw/local/xedit/patch_orchestrator.py:342,471`.
- **Test rojo:** un conflicto con record `SCEN` se clasifica como alto riesgo; `SCPT` ya no aparece en el set (alineado con SCA-001 de `conflict_analyzer.py:34`).
- **Aceptación:** cero referencias a `SCPT` en código Python; suite verde.
- **Dependencias:** ninguna. Paralelizable con T-05/T-08/T-09.

### T-08 · SCPT → SCEN en `list_all_conflicts.pas` (S)
- **Archivos:** `sky_claw/local/xedit/scripts/list_all_conflicts.pas:24`.
- **Test rojo:** mismo patrón que T-02 — verificar el contenido del script (set de firmas sincronizado con `ConflictAnalyzer`); idealmente extraer la lista de firmas críticas a UNA fuente (constante Python que genera/valida el .pas).
- **Aceptación:** una sola fuente de verdad para las firmas críticas.
- **Dependencias:** ninguna (mergear después de T-07 para reusar la constante).

### T-09 · Chequeo de `mteFunctions.pas` en discovery de xEdit (S)
- **Archivos:** `sky_claw/local/discovery/` + `sky_claw/local/xedit/runner.py`.
- **Test rojo:** con una instalación xEdit sin `Edit Scripts/mteFunctions.pas`, el discovery reporta el faltante con mensaje accionable (link de descarga) en vez de fallar al compilar el script.
- **Aceptación:** el error aparece en preflight/discovery, nunca a mitad de un Ritual.
- **Dependencias:** ninguna.

---

## Oleada 2 — Robustez incremental (plantillas repetibles)

### T-10 · BLE001 en `sky_claw/local/tools/` (M)
- **Cambio:** activar `BLE001` para la carpeta en `pyproject.toml` (per-file-ignores inverso) y convertir cada `except Exception` en excepciones tipadas mapeadas al contrato `success`+`message` (`tool_result.py`).
- **Test rojo:** los tests de contrato existentes (`tests/test_tool_result_contract.py`) siguen verdes + test nuevo por runner: una excepción inesperada del subproceso NO se traga silenciosamente (se propaga o se reporta con `success=False` y mensaje fiel).
- **Aceptación:** `ruff check` verde con BLE001 activo en la carpeta.
- **Dependencias:** ninguna. **Nota:** `pyproject.toml:110` documenta 31 violaciones en runners de `local/` — es el lote más valioso.

### T-11 · BLE001 en `sky_claw/local/xedit/` (M)
- Mismo patrón que T-10. **Dependencias:** T-10 (reusar el patrón de excepciones tipadas).

### T-12 · Plantilla: mypy estricto módulo a módulo (S por módulo, repetible)
- **Cambio:** arreglar los errores de un módulo y borrar esos códigos de su bloque `disable_error_code` en `pyproject.toml` y de `DEUDA_DE_MYPY` (`tests/test_mypy_exencion_explicita.py`).
- **Orden sugerido:** empezar por los módulos que tocan Oleadas 1 y 4 (`loot_service.py`, `mo2/`, `conflict_analyzer.py`) para que el trabajo nuevo ya nazca tipado.
- **Aceptación por iteración:** la deuda congelada en el ancla queda más corta y mypy sigue en verde.
- **Dependencias:** ninguna; repetir hasta agotar (70 módulos al 2026-12-30 — no bloquea GA, es mantenimiento continuo).

---

## Oleada 3 — Preflight de Modlist

### T-13 · `VfsHealthChecker` (M)
- **Archivos:** nuevo módulo en `sky_claw/local/validators/`.
- **Test rojo:** en un árbol temporal con symlink/junction en la ruta simulada de juego/MO2/`mods/`/`profiles/`/`overwrite/`, el checker reporta cada uno con severidad y explicación (libloot <0.29 se sale del VFS). Distinguir del sandboxing de `path_validator.py` (propósito inverso: proteger al usuario, no al proceso).
- **Aceptación:** reporte estructurado `[(ruta, tipo, severidad, remediación)]`.
- **Dependencias:** ninguna.

### T-14 · Detección de versión de LOOT (S)
- **Archivos:** `sky_claw/local/loot/cli.py` o discovery.
- **Test rojo:** dado un output mockeado de `--version`, advierte si <0.29 con la explicación del bug de symlinks.
- **Aceptación:** versión detectada y expuesta al preflight.
- **Dependencias:** ninguna; paralelizable con T-13.

### T-15 · Agregador de preflight (semáforo) (M)
- **Archivos:** nuevo `preflight.py` que compone T-13, T-14, T-09, límites de plugins (`conflict_analyzer`), masters faltantes.
- **Test rojo:** combinaciones de checks → verde/amarillo/rojo; rojo bloquea rituales mutantes (con override HITL explícito).
- **Aceptación:** todo Ritual mutante ejecuta preflight primero; resultado persistido en el journal.
- **Dependencias:** T-13, T-14 (T-09 deseable).

### T-16 · Panel de preflight en GUI (M)
- **Archivos:** `sky_claw/app/gui/views/` (nueva sección).
- **Test rojo:** test de UI (patrón de tests de GUI existente) — el semáforo y la lista de checks se renderizan desde el resultado del agregador.
- **Aceptación:** visible antes de lanzar cualquier Ritual.
- **Dependencias:** T-15.

---

## Oleada 4 — Semántica de modding

### T-17 · `PluginHeaderInspector` (M)
- **Archivos:** nuevo módulo en `sky_claw/local/validators/` o `local/xedit/`.
- **Test rojo:** fixtures binarios sintéticos de header TES4 → detecta ESL-flag real, versión de header 43 vs 44, y form version; error tipado ante archivo truncado.
- **Aceptación:** API pura sin dependencia de xEdit (lectura binaria directa del header).
- **Dependencias:** ninguna (paralelizable con Oleada 3).

### T-18 · Reemplazar heurística `.esl` por el inspector (S)
- **Archivos:** `sky_claw/local/xedit/conflict_analyzer.py:207` (y límites en :89,:198).
- **Test rojo:** un `.esp` con ESL-flag cuenta como light plugin; un `.esl` corrupto/sin flag se reporta.
- **Aceptación:** límites full/light calculados con flags reales.
- **Dependencias:** T-17.

### T-19a · Export de flags SPEL desde xEdit (M)
- **Archivos:** `sky_claw/local/xedit/scripts/` (extender el export de conflictos) + parser en `conflict_analyzer.py`.
- **Test rojo:** el parser entiende líneas de conflicto SPEL con el estado del flag `Manual Cost Calc` por override.
- **Aceptación:** el reporte de conflictos incluye flags críticos por versión del record.
- **Dependencias:** T-08 (fuente única de firmas), idealmente T-04 cerrada.

### T-19b · Regla `Manual Cost Calc` + alerta explicada (S)
- **Test rojo:** conflicto SPEL donde un override define coste manual y el ganador no lo preserva → alerta crítica con texto explicativo ("sin este flag el motor recalcula por duración → coste astronómico en mods de magia sostenida").
- **Aceptación:** primera regla del motor declarativo de flags; diseño extensible a PERK/MGEF/Relev/Delev.
- **Dependencias:** T-19a.

### T-20 · Asistente de estrategia de parcheo (M)
- **Archivos:** capa de recomendación sobre `patch_orchestrator.py` + GUI.
- **Test rojo:** conflictos LVLI → recomienda Bashed Patch con justificación; patcher conocido → Synthesis; crítico (QUST/SCEN/NPC_) → xEdit manual. Nunca recomienda el merged patch propio salvo T-04(a) completada.
- **Aceptación:** cada recomendación lleva su porqué (trazabilidad).
- **Dependencias:** T-04, T-18.

### T-21 · Post-run validator v1 (M)
- **Archivos:** nuevo validador compuesto, invocado al final de cada Ritual mutante.
- **Test rojo:** tras un run simulado que deja un master faltante / header 43 / overwrite sucio, el validador lo reporta.
- **Aceptación:** resultado persistido en el journal y visible en GUI; reusa T-15/T-17.
- **Dependencias:** T-15, T-17.

---

## Oleada 5 — GUI / accesibilidad (paralelizable entre sí y con todo lo demás)

### T-22 · Transiciones específicas + `prefers-reduced-motion` (S)
- **Archivos:** los 7 usos de `transition: all` en `sky_claw/app/gui/`.
- **Aceptación:** transiciones por propiedad; media query global de reduced motion.

### T-23 · Virtualización de listas de mods (M)
- **Test rojo:** con >200 mods en el fixture, la lista renderiza en modo virtual (NiceGUI soporta scroll virtual vía Quasar `QVirtualScroll`).
- **Aceptación:** sin regresión funcional en selección/filtrado.

### T-24 · Labels reales y focus visible (S)
- **Aceptación:** inputs con label (no placeholder-como-label); anillo de focus en controles interactivos.

---

## Oleada 6 — Validación E2E (bloqueante GA; requiere humano + rig real)

### T-25 · Matriz de smoke real documentada y ejecutada (L, manual)
- **Contenido:** perfiles MO2 descartables — (a) vanilla+USSEP, (b) overhauls de magia (Mysticism/Vokrii/Sustained Magic — valida T-19b en vivo), (c) lista grande con DynDOLOD. Incluye el smoke pendiente de QuickAutoClean (CLAUDE.md).
- **Criterio de aceptación (= criterio de GA):** run completo sin mutaciones no aprobadas; rollback probado en vivo (matar LOOT a mitad de run → T-06 restaura); diff de `plugins.txt`/`modlist.txt`/`overwrite` explicable; resultados registrados en `docs/validation/`.
- **Dependencias:** Oleadas 0, 1, 3 y 4 (mínimo T-04, T-06, T-15, T-19b).

---

## Orden de ejecución recomendado (óptimo con 1–3 ejecutores)

| Sprint | Ejecutor A | Ejecutor B | Ejecutor C |
|---|---|---|---|
| 1 | T-01 → T-02 | T-05 → T-06 | T-07 → T-08 → T-09 |
| 2 | T-03 → T-04 | T-10 → T-11 | T-13 ∥ T-14 → T-15 |
| 3 | T-17 → T-18 | T-19a → T-19b | T-16 ∥ T-22/T-23/T-24 |
| 4 | T-20 | T-21 | T-12 (continuo) |
| 5 | T-25 (humano, con acompañamiento) | | |

Con un solo ejecutor: seguir la numeración por oleadas; nunca adelantar Oleada 4 antes de cerrar T-01 (el P0 contenido es prerrequisito de confianza para todo lo demás).

---

## Oleada 7 — Caja negra de vuelo (extensión OODA 2026-07-07 · ADR 0002)

**Origen:** la visión de producto "caja negra de vuelo de la modlist" formalizada en
`docs/adr/0002-norte-caja-negra.md`. Cubre los ítems del review que quedaron sin tarea
(§4.6 pipeline auditable con manifiestos, §5.5 panel por subrecord) y agrega las piezas
genuinamente nuevas de la visión (sandbox de perfil MO2, informe final). **No altera las
Oleadas 0–6 ni el trabajo en vuelo** (T-16, T-11, cableado de preflight en los mutantes
restantes) — lo refuerza. Flujo must-have que esta oleada completa:
`clonar perfil → preflight → analizar → explicar → proponer → aprobar → ejecutar → validar → informe`.

```
Grafo:  T-26 ─┬─> T-28 (junto con T-21)      T-27 (T-05 ya cerrada)
              │
T-29 (tras T-19a)      T-30 (repetible, sobre T-15 ya cerrada)
```

Ordenamiento sugerido: T-26 ∥ T-27 ∥ T-30 pueden arrancar ya (paralelizables con la
Oleada 4); T-28 y T-29 esperan sus dependencias. **T-27 y T-28 se suman al criterio de
GA de T-25**: la matriz de smoke real debe ejercitar el flujo must-have completo.

### T-26 · `ActionManifest` por Ritual mutante (M)
- **Archivos:** `sky_claw/app/orchestrator/preview/manifest.py` (extender los modelos existentes) + `sky_claw/app/db/journal.py` (persistencia).
- **Cambio:** todo Ritual mutante produce, antes de ejecutar, un manifiesto inspeccionable: archivos que tocará, plugins/records que forwardea, herramienta + versión, y **plan de rollback** (qué snapshot restaura qué). Es el §4.6 del review (fases auditables) implementado sobre el contrato de preview existente, no un contrato paralelo.
- **Test rojo:** un Ritual mutante (mock) ejecutado sin manifiesto previo falla; con manifiesto, el objeto persistido en el journal contiene archivos/herramienta/rollback y es recuperable tras reinicio (`model_validate_json` round-trip).
- **Aceptación:** manifiesto persistido y consultable por Ritual; el approval gate muestra el manifiesto, no un resumen libre del LLM.
- **Dependencias:** ninguna dura (reusa `preview/` + journal). Paralelizable con todo.

### T-27 · `ProfileSandbox`: clonado de perfil MO2 + aislamiento del overwrite compartido (L)
- **Archivos:** nuevo servicio en `sky_claw/local/mo2/` (junto a `load_order.py`/`vfs.py`; reusar el parsing con BOM preservado y `LoadOrderSnapshotService` de T-05).
- **Cambio:** clonar el perfil MO2 activo (`plugins.txt`, `modlist.txt`, settings del profile), ejecutar los rituales mutantes contra la copia, producir un **diff explicable** (`plugins.txt`/`modlist.txt`/`overwrite`) y promover al perfil real solo tras aprobación.
- **Aislamiento del overwrite compartido (crítico):** varios rituales mutantes NO escriben dentro del árbol del perfil sino en el **overwrite compartido de MO2** (`mo2_path/overwrite`), fuera del profile — p. ej. Synthesis (`sky_claw/local/tools/synthesis_service.py:127`, `output_path = mo2_path / "overwrite"`) y Pandora (`sky_claw/local/tools/pandora_service.py` docstring: salida "en el overwrite/MO2"). Clonar solo el perfil **no** los aísla. El sandbox debe **redirigir o snapshotear el overwrite compartido** y **cablear al sandbox los runners que apuntan ahí** antes de poder afirmar la garantía de aislamiento. Gancho natural: la infra de snapshot de T-05/T-06 y el patrón `target_files` diferido (`target_files=[]`) que hoy usan `loot_service`/`pandora_service` — resolver el destino real y redirigirlo a la copia.
- **Test rojo:** (1) dado un fixture de instalación MO2, `clone_profile()` crea una copia aislada byte-fiel (BOM/encoding incluidos); un run que muta la copia no toca el perfil original; `diff()` reporta exactamente los cambios; `promote()` los aplica. (2) un run de Synthesis/Pandora contra el sandbox NO toca el `mo2_path/overwrite` real; su salida queda en la copia y aparece en el `diff()`.
- **Aceptación:** ningún Ritual mutante escribe directamente ni en el perfil real ni en el overwrite compartido real cuando el sandbox está activo; el diff (perfil + overwrite) es visible antes de promover.
- **Dependencias:** T-05 (cerrada). Definir en el diseño la interacción con el VFS (los clones viven fuera de `profiles/` activo o con nombre no cargado por MO2) y la redirección del overwrite para los runners que lo targetean.

### T-28 · Informe final de vuelo (M)
- **Archivos:** nuevo composer sobre journal + T-26 + T-21; vista en `sky_claw/app/gui/views/`.
- **Cambio:** al terminar cada Ritual, un informe legible: qué cambió, por qué, quién ganó cada conflicto, qué validó el post-run, y cómo revertir (apuntando a los snapshots reales). Es la "caja negra" leída después del vuelo — ensambla datos existentes, no inventa nuevos.
- **Test rojo:** tras un run simulado con manifiesto + resultado de validador, el informe generado contiene las cuatro secciones (cambios/razones/ganadores/rollback) con los datos del journal; un run sin manifiesto produce informe degradado explícito, nunca vacío silencioso.
- **Aceptación:** informe persistido por Ritual y visible en GUI; exportable como Markdown.
- **Dependencias:** T-26, T-21.

### T-29 · Panel de conflictos por subrecord + "abrir en xEdit" (M)
- **Archivos:** `sky_claw/app/gui/views/` (evolución del panel de conflictos) + datos de T-19a.
- **Cambio:** el §5.5 del review: record → subrecord → ganador → perdedores → por qué → qué se preserva/pierde → parche sugerido; botón "abrir en xEdit" (lanzar xEdit ya integrado, posicionado en el plugin del conflicto). Menos "launcher bonito", más "panel de cirugía".
- **Test rojo:** patrón de tests de GUI existente — dado un reporte de conflictos con flags por override (T-19a), el panel renderiza ganador/perdedor por subrecord y la explicación de la regla; el botón invoca el runner de xEdit con los argumentos correctos (mock).
- **Aceptación:** un conflicto SPEL con `Manual Cost Calc` en riesgo se entiende desde el panel sin abrir xEdit.
- **Dependencias:** T-19a (datos por subrecord). Coordinar con T-16 para no duplicar secciones de GUI.

### T-30 · Sensores adicionales de preflight (S cada uno, repetible)
- **Archivos:** `sky_claw/local/validators/` (nuevos sensores) + `preflight.py` (composición — el servicio ya está diseñado para agregar sensores).
- **Sensores, en orden de valor:** (1) masters faltantes; (2) límites full/light con flags reales de header (junto con T-18); (3) overwrite sucio; (4) permisos de escritura en rutas de juego/MO2.
- **Test rojo por sensor:** fixture con la condición → check amarillo/rojo con remediación accionable; sin la condición → verde. La regla de composición del semáforo se extiende con tests propios.
- **Aceptación por iteración:** un sensor por PR, cableado al `PreflightService` y visible en el panel de T-16.
- **Dependencias:** T-15 (cerrada); (2) se apoya en T-17/T-18. No bloquear un sensor por otro.

### T-31 · Lock cross-process por directorio de instalación en `ToolsInstaller` (M)
- **Archivos:** `sky_claw/local/tools_installer.py`, `sky_claw/app_context.py` (wiring), `sky_claw/app/db/locks.py` (`DistributedLockManager`, ya existe).
- **Origen:** review de CodeRabbit en el PR #418 (marcado 🟠 Mayor, diferido explícitamente ahí por alcance).
- **Problema:** `ToolsInstaller` no tiene lock, journal ni preflight. Es la clase "dos superficies, un recurso" de `AGENTS.md`: el agente LLM alcanza las rutas de instalación y la GUI alcanza LOOT/SSEEdit/Pandora. Dos instalaciones concurrentes sobre el mismo `install_dir`/`mod_dir` intercalan chequeo-de-existencia, extracción, renombrado, verificación de payload, `meta.ini` y `unlink` del archive — con corrupción silenciosa del directorio como resultado.
- **La familia COMPLETA de mutadores** (siete, no seis — la enumeración original de este ítem ya se había dejado uno afuera, que es precisamente el defecto que la tarea existe para cerrar):
  `ensure_loot`, `ensure_xedit`, `ensure_pandora`, `ensure_bodyslide`, `ensure_ngio`, `_ensure_github_mod`, `_ensure_nexus_mod`.
  `ensure_ngio` es pública y de cara al agente LLM, e instala **tres** componentes delegando en `_ensure_github_mod`/`_ensure_nexus_mod`. Necesita receta propia: toma un lock **por cada `mod_dir`** (no uno global — un componente no debe frenar a otro), y las llamadas delegadas no pueden re-adquirir el lock que el caller ya tiene (reentrada → deadlock o doble adquisición).
- **Cambio:** tomar un lock cross-process keyed por `install_dir`/`mod_dir`, sostenido **desde** el chequeo de "ya instalado" **hasta** la validación y limpieza final (no solo alrededor de la extracción, o el TOCTOU sigue vivo).
- **`resource_id` canónico:** `PathValidator.validate()` solo resuelve la ruta, **no** normaliza mayúsculas. Derivar la clave del path validado con `os.path.normcase(...).casefold()`, igual que `vfs_instance_id()` — si no, `C:\Tools\LOOT` y `c:\tools\loot` toman locks distintos sobre el mismo directorio y el lock no protege nada. Cubrir en tests las grafías relativa, absoluta, UNC y con distinta capitalización.
- **Lease y espera:** `DistributedLockManager` expira por TTL y reintenta acotado (`LockAcquisitionError` al agotar). Una descarga + extracción puede tardar hasta `_SEVENZIP_TIMEOUT_SECONDS` (300 s) **más** validación y limpieza: definir TTL mayor al peor caso o renovar el lease, y una espera total que permita al segundo llamador ver `already_existed=True` en vez de fallar. Liberar **siempre** en `finally`, incluido error de instalación y cancelación.
- **Test rojo (contención real, no secuencia accidental):** dos procesos con instancias independientes de `DistributedLockManager` sobre la misma SQLite. El primero adquiere el lock y **espera en una barrera antes de mutar**; el segundo intenta adquirir el mismo recurso y debe quedar **bloqueado hasta la liberación** — recién entonces devuelve `already_existed=True`, sin segunda descarga ni segundo HITL. Sin la barrera el test pasa aunque el segundo proceso simplemente haya arrancado después, que no demuestra nada. (Dos corrutinas en un proceso tampoco prueban nada cross-process.) Sumar cobertura de expiración del lease, renovación y excepción a mitad de instalación.
- **Test de alcance (que el lock cubra TODO el ciclo):** con un fake del lock que registre cada fase, verificar que sigue adquirido durante el chequeo de existencia, la extracción, la validación y la limpieza — la introspección sola no puede demostrarlo, solo enumera.
- **Ancla que enumera (no muestrea):** la familia de mutadores de `ToolsInstaller` se detecta por introspección y se congela, al estilo de `tests/test_hitl_client_scoping.py` — un `ensure_*` nuevo rompe el ancla hasta que se le escribe su receta. La introspección cubre **qué rutas** participan y que no haya adquisiciones duplicadas en las llamadas indirectas; **cuánto dura** el lock lo cubre el test de alcance de arriba. *La propiedad, no el recordatorio: el lock cross-process solo protege si TODOS los mutadores participan.*
- **Aceptación:** las siete rutas participan del mismo lock; ancla por introspección en verde; `docs/pending_ooda_status.md` actualizado en el mismo PR.
- **Dependencias:** ninguna. `DistributedLockManager` ya está en uso en `sky_claw/local/tools/rollback_reconciler.py` (patrón `_bajo_el_lock_del_ritual`) — reusar ese patrón, no inventar uno nuevo.

## Oleada 8 — Producto: que lo certificado se pueda usar sin runbook

### T-32 · Botón «Guardar en el cofre»: proteger la versión de Skyrim desde la GUI (L)
- **Estado:** implementado y cubierto con dobles y pruebas de integración. Pendiente el recorrido
  completo en un rig real, admitir un MO2 que todavía arranca desde Steam y aprobar desde la misma
  tarjeta (hoy se aprueba por Telegram). Ver [uso en la GUI](user/gui.md#guardar-skyrim-en-el-cofre) e
  [inventario OODA](pending_ooda_status.md#estado-consolidado).
- **Origen:** pedido del propietario (2026-12-19). El *Frozen Runtime* / Golden Master está
  certificado (`GOLDEN_MASTER_CERTIFIED`, 2026-11-28,
  [certificado P7](validation/golden_master_final_certification.md)), pero para usarlo hoy hay que
  seguir el [runbook P7](operations/p7_golden_master_runbook.md) y aprobar la transición por
  Telegram. Para el usuario final no existe.
- **Cambio:** una tarjeta en la GUI con lenguaje del juego —*«Guardar en el cofre»*: «Steam puede
  actualizar Skyrim. Con el cofre sellado, MO2 sigue usando la versión guardada»— que encadena las operaciones que ya existen
  en `sky_claw/local/frozen_runtime/` (adoptar Stock → publicar Generation → crear Runtime Clone →
  transición del binding de MO2) y muestra el estado con el mismo vocabulario: qué versión está en
  el cofre, desde qué ruta arranca MO2 y si Steam ya actualizó la suya. Nombres de las acciones en
  clave inmersiva (cofre, sellar, volver a abrir), nunca *Generation* / *Clone* / *binding* en la UI.
- **Dos superficies, un recurso:** la GUI y Telegram (`golden_master_hitl`) mutan el mismo binding
  de MO2. *La aprobación del propietario solo protege si TODAS las superficies pasan por el mismo
  coordinador HITL y el mismo journal*: el botón no puede abrir un camino propio ni saltear la
  aprobación por ser local.
- **Aprobaciones (una por mutación, como el §4 del runbook):** la tarjeta guía los pasos, pero no
  los fusiona en una sola autorización. Preparar el cofre pide una aprobación por mutación y en el
  orden del runbook: primero la fuente candidata con sus archivos de setup (A3), después la
  referencia construida desde esa fuente (A1), el storage (A2) y por último publicar la Generation
  y crear el Clone (A4); recién con el Clone
  `PROVISIONED` y su setup verificado, `derivar_evidencia_transicion` puede armar la propuesta de
  transición del binding (A5), que se aprueba aparte. La UI los presenta como pasos de un mismo
  ritual («preparar el cofre» → «sellar»), sin saltear ni agrupar aprobaciones ni relajar las
  verificaciones de evidencia existentes.
- **Test rojo:** con dobles de `frozen_runtime`, cada mutación de preparación (A1–A4) sin su
  aprobación propia no muta nada, y la aprobación de un paso no habilita el siguiente; la referencia
  no se puede construir antes de que exista la fuente candidata con su setup; la transición
  no se puede proponer mientras el Clone no esté `PROVISIONED` con setup verificado; con todas las
  aprobaciones recorre las fases en orden y la UI refleja cada estado del journal (incluido
  `PENDING` tras un corte y su recuperación). Ancla que enumere las superficies que llaman a la
  transición, al estilo de `tests/test_hitl_client_scoping.py`: una superficie nueva rompe el ancla
  hasta que pase por el coordinador.
- **Aceptación:** un usuario sin leer el runbook protege su versión desde la GUI, aprobando cada
  paso desde la misma tarjeta (una aprobación explícita por mutación, en lenguaje del juego), y ve en la tarjeta que la copia sigue intacta después de un
  update de Steam;
  fila propia en `docs/pending_ooda_status.md` y en la tabla «Estado real» del README.
- **Fuera de alcance:** garantía ante corte de energía y continuidad de partidas guardadas (el
  certificado no cubre una partida cargada, §7), y la elección de
  versiones que el usuario no tenga en disco.
- **Dependencias:** ninguna de código; coordinar con la fila «Golden Master P7 — adaptador HITL
  Telegram» del inventario.
