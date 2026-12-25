# Evolución Arquitectónica del Supervisor / Orchestrator

> **Audiencia:** arquitectos, maintainers, reviewers y agentes de IA.
>
> **Naturaleza:** documento histórico y de referencia derivada (**no normativo por sí solo**). Para resolver contradicciones entre esta guía y el árbol actual, aplicar [`docs/documentation/source_of_truth.md`](../documentation/source_of_truth.md) y los `AGENTS.md` aplicables.
>
> **Fecha de investigación:** 2026-11-28.
>
> **Baseline de verificación:** `origin/main` @ `b896517af316a5807306b956d327c179335d3d1c` (`2026-11-28 10:19:50 -0300`, `fix(gui): fail closed al desactivar la clave de busqueda (H08-F1 R3) (#1034)`).
>
> **Cobertura y limitaciones:** Censo reproducible por historia Git local en las tres rutas históricas del paquete + `git log --follow` sobre `supervisor.py` + metadatos GitHub (`gh api graphql`) de PRs semilla y PRs transversales relevantes. No certifica la autonomía integral de Sky-Claw, no reemplaza el SOP del DAG ([`sky_claw/local/AGENTS.md`](../../sky_claw/local/AGENTS.md)), no incorpora contenido en cuarentena de [`CLEAN_ROOM.md`](../../CLEAN_ROOM.md) y no ejecuta escenarios de rig Windows/MO2.

---

## 1. Censo Cuantitativo y Método de Deduplicación

### 1.1 Método reproducible

1. **Unión por SHA completo en las tres rutas históricas** sobre `origin/main` (`b896517af316a5807306b956d327c179335d3d1c`):
   - `sky_claw/orchestrator/` (marzo–mayo 2026)
   - `sky_claw/antigravity/orchestrator/` (mayo–julio 2026)
   - `sky_claw/app/orchestrator/` (julio–noviembre 2026)
2. **Seguimiento de renames del archivo núcleo:** `git log --follow -- sky_claw/app/orchestrator/supervisor.py`.
3. **Asociación commit ↔ PR:** extracción de sufijo `(#NNN)` en asuntos de squash/merge y consulta paginada/loteada en GitHub GraphQL (`pullRequest(number: N)`).
4. **Cobertura transversal:** rastreo explícito de PRs fuera de `orchestrator/` que modifican garantías del Supervisor (`AppContext`, `DatabaseLifecycleManager`, `DistributedLockManager`, `OperationJournal`, `RollbackManager`, `HITLGuard`, `AsyncToolRegistry`, `VfsExecutionBroker`, `dyndolod_workspace`, `wrye_bash_asistida`, y anclas AST).

### 1.2 Resultados del censo (recalculados, sin usar conteos preliminares como oráculo)

| Métrica | Conteo verificado | Notas de reconciliación |
|---|---:|---|
| Commits en `sky_claw/orchestrator/` | **88** | El preliminar citaba 87; incluye `80648224` (reestructura 2026-05-01). |
| Commits en `sky_claw/antigravity/orchestrator/` | **65** | Coincide con preliminar. |
| Commits en `sky_claw/app/orchestrator/` | **52** | Coincide con preliminar. |
| **Unión deduplicada de SHAs (3 rutas)** | **203** | 88 + 65 + 52 = 205; existen **2** SHAs de solapamiento por movimiento entre rutas (`80648224f713bf9e87f71044807c4ce534cc53cf` entre `orchestrator/` y `antigravity/orchestrator/`, y `6cb40244a5b28b43c559e83d9d1095453c1d1d96` entre `antigravity/orchestrator/` y `app/orchestrator/`). |
| Merge commits dentro de la unión | **5** | Incluidos en los 203 SHAs únicos. |
| Commits en `supervisor.py --follow` | **107** | El preliminar citaba 105; refleja la cadena completa de renames. |
| Commits de la unión con PR `(#NNN)` | **101** | Corresponden a **98** PRs únicos de directorio (un mismo PR puede tocar más de un commit cuando no hubo squash o hubo merges previos). |
| Commits de la unión sin PR en asunto | **102** | 85 en marzo–abril 2026 (commits directos previos al flujo estricto de PRs) y 17 entre mayo–noviembre 2026 (commits directos de consolidación o ramas fusionadas sin sufijo `(#NNN)`). |
| PRs evaluados vía GitHub GraphQL (directos + semilla + transversales) | **113** | **112 `MERGED`** + **1 `OPEN`** ([#1028](https://github.com/FacundoSu1986/Sky-Claw/pull/1028), transversal sobre WAL standalone, no integrado en el baseline). Incluye [#990](https://github.com/FacundoSu1986/Sky-Claw/pull/990) (transversal fuera del directorio `orchestrator/`, no altera los 203 SHAs de directorio). Nota: `#633` y `#661` son *Issues*, no PRs. |

---

## 2. Cronología por Fases (marzo – noviembre 2026)

### Fase 1 — Origen God Object y desacoplamiento inicial (`sky_claw/orchestrator/`, mar–abr 2026)

- **Contexto inicial:** `SupervisorAgent` nació concentrando despacho de herramientas, lifecycle de base de datos y demonios, validación de rutas, rollback y 6 pipelines externos. El análisis histórico [`docs/SUPERVISOR_DECOUPLING_ANALYSIS.md`](https://github.com/FacundoSu1986/Sky-Claw/blob/4fe3b1f00e51b9cac17710c17aa8098a23ea2e2b/docs/SUPERVISOR_DECOUPLING_ANALYSIS.md) (2026-04-13) documentó **1 634 líneas**, 34 métodos y 28 imports directos; [`docs/CODE_REVIEW_SUPERVISOR.md`](https://github.com/FacundoSu1986/Sky-Claw/blob/4fe3b1f00e51b9cac17710c17aa8098a23ea2e2b/docs/CODE_REVIEW_SUPERVISOR.md) (2026-04-21) analizó 670 líneas tras las primeras extracciones.
- **Hitos clave (commits directos + PR #60):**
  - `09158e9df64d0c14e2fb965e72ed08465f8aae45` (2026-04-13): `CoreEventBus`, `PathResolutionService` y `DistributedLockManager`.
  - `086b9792f7a8aa179d68335324c2d4e884a7caa7` (2026-04-13): extracción de `SynthesisPipelineService`.
  - `4e5e8922968f1bf1d996538f8d0209f4fb58e99f` (2026-04-16): extracción de `DynDOLODPipelineService`.
  - `bebd2a8082aa43280a329daefbe7ed83d582c51d` (2026-04-18): extracción de pipeline xEdit.
  - [**PR #60**](https://github.com/FacundoSu1986/Sky-Claw/pull/60) (merge 2026-04-20, `cae6bac4`): introducción del patrón **Strategy/Registry** (`OrchestrationToolDispatcher`) para desmantelar el bloque `dispatch_tool` de `SupervisorAgent`.

### Fase 2 — Reestructuración a `sky_claw/antigravity/orchestrator/` y hardening transaccional (may–jun 2026)

- **Migración de paquete:** `80648224f713bf9e87f71044807c4ce534cc53cf` (2026-05-01) reestructura la capa de aplicación bajo `sky_claw/antigravity/orchestrator/`, separándola de `sky_claw/local/`.
- **Seguridad, DB lifecycle y concurrencia:**
  - [#95](https://github.com/FacundoSu1986/Sky-Claw/pull/95), [#96](https://github.com/FacundoSu1986/Sky-Claw/pull/96) (2026-05-01): inyección de payload y ghost method en tool strategies.
  - [#108](https://github.com/FacundoSu1986/Sky-Claw/pull/108) (2026-05-09) y [#176](https://github.com/FacundoSu1986/Sky-Claw/pull/176) (2026-06-10): inyección de `DatabaseLifecycleManager` en `OperationJournal`, locks, router y DLQ.
  - [#122](https://github.com/FacundoSu1986/Sky-Claw/pull/122) (2026-05-11), [#125](https://github.com/FacundoSu1986/Sky-Claw/pull/125) (2026-05-12), [#139](https://github.com/FacundoSu1986/Sky-Claw/pull/139) (2026-05-30): tracing OpenTelemetry, mypy waves, path traversal, poison deadlock y fixes de fiabilidad.
  - [#140](https://github.com/FacundoSu1986/Sky-Claw/pull/140) (2026-05-30): rollback en early failure y **undo idempotente** (`T2-02`: marcar `ROLLED_BACK` incluso tras restauración parcial para impedir reintentos destructivos).
  - [#146](https://github.com/FacundoSu1986/Sky-Claw/pull/146) (2026-05-31): `require_dlq` obligatorio en producción en `CoreEventBus`.
  - [#158](https://github.com/FacundoSu1986/Sky-Claw/pull/158), [#162](https://github.com/FacundoSu1986/Sky-Claw/pull/162), [#170](https://github.com/FacundoSu1986/Sky-Claw/pull/170) (junio 2026): Dry-Run / Preview de cadena sin mutación y resolución de `LOOT` vía `PathResolutionService`.
  - [#166](https://github.com/FacundoSu1986/Sky-Claw/pull/166) (2026-06-06): protección de `LOOT` bajo `DistributedLockManager`.
  - [#173](https://github.com/FacundoSu1986/Sky-Claw/pull/173), [#175](https://github.com/FacundoSu1986/Sky-Claw/pull/175) (2026-06-09/10): `HitlGateMiddleware` fail-closed respaldado por `HITLGuard` y validación pre-prompt.
  - [#180](https://github.com/FacundoSu1986/Sky-Claw/pull/180) (2026-06-13): offload de asset scan bloqueante a thread.
- **Superficies y paridad GUI ↔ Agente LLM (fin de junio – julio 2026):**
  - [#213](https://github.com/FacundoSu1986/Sky-Claw/pull/213), [#214](https://github.com/FacundoSu1986/Sky-Claw/pull/214), [#215](https://github.com/FacundoSu1986/Sky-Claw/pull/215): Pandora y xEdit QAC en el dispatcher + cierre de paridad de locks en el agente LLM.
  - [#217](https://github.com/FacundoSu1986/Sky-Claw/pull/217) (2026-06-30): serialización de `run_bodyslide` bajo lock y formalización explícita de la **política lock-only del registro LLM** (sin HITL general).
  - [#226](https://github.com/FacundoSu1986/Sky-Claw/pull/226), [#227](https://github.com/FacundoSu1986/Sky-Claw/pull/227), [#234](https://github.com/FacundoSu1986/Sky-Claw/pull/234) (ciclos oscilantes en loop guardrail), [#236](https://github.com/FacundoSu1986/Sky-Claw/pull/236) (inyección única de `NetworkGateway`), [#257](https://github.com/FacundoSu1986/Sky-Claw/pull/257), [#267](https://github.com/FacundoSu1986/Sky-Claw/pull/267), [#269](https://github.com/FacundoSu1986/Sky-Claw/pull/269) (SOP canónico `sky_claw/local/AGENTS.md`), [#270](https://github.com/FacundoSu1986/Sky-Claw/pull/270).

### Fase 3 — Caja negra de vuelo, resiliencia, retiro de LangGraph y migración a `sky_claw/app/orchestrator/` (jul 2026)

- **Caja negra de vuelo (ADR 0002):** [#243](https://github.com/FacundoSu1986/Sky-Claw/pull/243) (`ActionManifest`, `T-26`) y [#249](https://github.com/FacundoSu1986/Sky-Claw/pull/249) (`FlightReport`, `T-28`), extendidos a Synthesis ([#292](https://github.com/FacundoSu1986/Sky-Claw/pull/292) / ADR 0005 + [#310](https://github.com/FacundoSu1986/Sky-Claw/pull/310)), Pandora ([#318](https://github.com/FacundoSu1986/Sky-Claw/pull/318)), Wrye Bash ([#315](https://github.com/FacundoSu1986/Sky-Claw/pull/315), [#324](https://github.com/FacundoSu1986/Sky-Claw/pull/324)) y Grass Cache ([#291](https://github.com/FacundoSu1986/Sky-Claw/pull/291), [#300](https://github.com/FacundoSu1986/Sky-Claw/pull/300), [#301](https://github.com/FacundoSu1986/Sky-Claw/pull/301)). También [#304](https://github.com/FacundoSu1986/Sky-Claw/pull/304) y [#305](https://github.com/FacundoSu1986/Sky-Claw/pull/305).
- **Auditoría de resiliencia (`2026-07-18_orchestrator_resilience_audit.md`) y remediaciones:**
  - [#320](https://github.com/FacundoSu1986/Sky-Claw/pull/320), [#321](https://github.com/FacundoSu1986/Sky-Claw/pull/321), [#322](https://github.com/FacundoSu1986/Sky-Claw/pull/322): blindaje de `promote` y rollback post-cancelación con `asyncio.shield` y resolución de TX diferida.
  - [#328](https://github.com/FacundoSu1986/Sky-Claw/pull/328) (`F1a`) y [#329](https://github.com/FacundoSu1986/Sky-Claw/pull/329) (`F1b`, [**ADR 0006**](../adr/0006-retiro-stategraph-guardrail-en-dispatcher.md)): traslado del `AgenticLoopGuardrail` a `LoopGuardrailMiddleware` y **retiro completo de `SupervisorStateGraph` + 5 dependencias LangGraph/LangChain**.
  - [#342](https://github.com/FacundoSu1986/Sky-Claw/pull/342) (`F4`): cableado real de `IdempotencyMiddleware` en el dispatcher.
  - [#343](https://github.com/FacundoSu1986/Sky-Claw/pull/343) (`F7+F8`), [#350](https://github.com/FacundoSu1986/Sky-Claw/pull/350) (**ADR 0007**: broker MO2/USVFS para LOOT), [#362](https://github.com/FacundoSu1986/Sky-Claw/pull/362) (checkpoint WAL periódico).
- **Migración definitiva de paquete:** [#370](https://github.com/FacundoSu1986/Sky-Claw/pull/370) (`6cb40244a5b28b43c559e83d9d1095453c1d1d96`, 2026-07-26) renombra `sky_claw.antigravity` → `sky_claw.app`; [#372](https://github.com/FacundoSu1986/Sky-Claw/pull/372) agrega crash logging async-safe.

### Fase 4 — Strangler Fig de dominio y cierre F9 (ago–sep 2026)

- [#493](https://github.com/FacundoSu1986/Sky-Claw/pull/493) (2026-08-23), [#511](https://github.com/FacundoSu1986/Sky-Claw/pull/511), [#512](https://github.com/FacundoSu1986/Sky-Claw/pull/512) (hardening HITL/Telegram fail-closed).
- **Serie Strangler Fig (`F9`):**
  - [#518](https://github.com/FacundoSu1986/Sky-Claw/pull/518) (`OrchestrationDispatcherDependencies`), [#520](https://github.com/FacundoSu1986/Sky-Claw/pull/520) (`orchestration_composition.py`), [#524](https://github.com/FacundoSu1986/Sky-Claw/pull/524), [#526](https://github.com/FacundoSu1986/Sky-Claw/pull/526)/[#527](https://github.com/FacundoSu1986/Sky-Claw/pull/527) (`AssetConflictScanner`), [#540](https://github.com/FacundoSu1986/Sky-Claw/pull/540) (`PluginLimitGuard`), [#545](https://github.com/FacundoSu1986/Sky-Claw/pull/545) (`RecordConflictScanner`), [#552](https://github.com/FacundoSu1986/Sky-Claw/pull/552) (wiring de `mo2_install_dir`) y [**#553**](https://github.com/FacundoSu1986/Sky-Claw/pull/553) (2026-09-08, cierre del Strangler Fig de dominio con ancla AST en `tests/test_supervisor_architecture_boundary.py`).

### Fase 5 — Ownership durable de Etapa 9, contratos de error, modo asistido y brokered (sep–nov 2026)

- **Etapa 9 durable y brokered:** [#573](https://github.com/FacundoSu1986/Sky-Claw/pull/573) y [#580](https://github.com/FacundoSu1986/Sky-Claw/pull/580) (**ADR 0011**: `Stage9Coordination`, `ExternalWorkRoot` en `SystemPaths.runtime_state_dir()`), [#590](https://github.com/FacundoSu1986/Sky-Claw/pull/590), [#595](https://github.com/FacundoSu1986/Sky-Claw/pull/595), [#619](https://github.com/FacundoSu1986/Sky-Claw/pull/619), [#637](https://github.com/FacundoSu1986/Sky-Claw/pull/637), [#649](https://github.com/FacundoSu1986/Sky-Claw/pull/649), [#735](https://github.com/FacundoSu1986/Sky-Claw/pull/735) (contrato de errores en estrategias), [#740](https://github.com/FacundoSu1986/Sky-Claw/pull/740) (etapa 9 desatendida/Telegram).
- **Wrye Bash asistido (ADR 0016):** [#839](https://github.com/FacundoSu1986/Sky-Claw/pull/839) (dos fases sin spawn), [#853](https://github.com/FacundoSu1986/Sky-Claw/pull/853), [#862](https://github.com/FacundoSu1986/Sky-Claw/pull/862) (retiro headless), [#864](https://github.com/FacundoSu1986/Sky-Claw/pull/864) (testigo durable CAS), [#865](https://github.com/FacundoSu1986/Sky-Claw/pull/865) (retiro de HITL redundante).
- **Contención del broker y levantamiento del HOLD:** [#854](https://github.com/FacundoSu1986/Sky-Claw/pull/854) (`7e891805`, 2026-11-14) cableó `brokered` DynDOLOD a producción con `_CONTENCION_DEL_WORKER_VERIFICADA = False` (security hold). Los PRs preparatorios [#856](https://github.com/FacundoSu1986/Sky-Claw/pull/856) (fence `supervised`), [#860](https://github.com/FacundoSu1986/Sky-Claw/pull/860) (identidad Job onefile P2), [#872](https://github.com/FacundoSu1986/Sky-Claw/pull/872), [#877](https://github.com/FacundoSu1986/Sky-Claw/pull/877), [#934](https://github.com/FacundoSu1986/Sky-Claw/pull/934) (chequeo de bundle), [#980](https://github.com/FacundoSu1986/Sky-Claw/pull/980) (cuarentena por pérdida de bridge) y [#987](https://github.com/FacundoSu1986/Sky-Claw/pull/987) (timeouts de teardown) cumplieron las condiciones técnicas; el levantamiento efectivo del HOLD lo ejecutó [**PR #990**](https://github.com/FacundoSu1986/Sky-Claw/pull/990) (`6b1d707e1e2ab05db178912c21d8571134e344df`, 2026-11-22, `brokered_dyndolod.py:924` = `True`, según `sky_claw/local/AGENTS.md:286`).
- **Cierre reciente (nov 2026):** [#906](https://github.com/FacundoSu1986/Sky-Claw/pull/906) (gate asistido de etapas previas en GUI), [#912](https://github.com/FacundoSu1986/Sky-Claw/pull/912)/[#938](https://github.com/FacundoSu1986/Sky-Claw/pull/938)/[#955](https://github.com/FacundoSu1986/Sky-Claw/pull/955) (xEdit Bridge ADR 0018), [#924](https://github.com/FacundoSu1986/Sky-Claw/pull/924) (`IdempotencyMiddleware` respeta resultado de `acquire_idempotency()`), [#950](https://github.com/FacundoSu1986/Sky-Claw/pull/950), [#1007](https://github.com/FacundoSu1986/Sky-Claw/pull/1007), [#1008](https://github.com/FacundoSu1986/Sky-Claw/pull/1008), [#1010](https://github.com/FacundoSu1986/Sky-Claw/pull/1010) (una etapa 9 a la vez), [#1016](https://github.com/FacundoSu1986/Sky-Claw/pull/1016)/[#1019](https://github.com/FacundoSu1986/Sky-Claw/pull/1019) (LOOT honesto + masterlist propia), [#1026](https://github.com/FacundoSu1986/Sky-Claw/pull/1026) (Synthesis brokered sin clon, ADR 0019), [#1031](https://github.com/FacundoSu1986/Sky-Claw/pull/1031) (validación DNS acotada).

---

## 3. Registro de Decisiones Arquitectónicas (`ORC-001` – `ORC-010`)

> Las etiquetas `VIGENTE_VERIFICADA`, `VIGENTE_PARCIAL`, `REEMPLAZADA`, `RETIRADA`, `PROPUESTA` y `NO_VERIFICADA` describen el estado documental observado en `b896517af316a5807306b956d327c179335d3d1c`; no crean nuevos estados de cierre del repositorio.

| ID | Decisión | Precedentes / Fuentes | Alcance y precisión verificada en baseline | Estado documental |
|---|---|---|---|---|
| **ORC-001** | `SupervisorAgent` coordina y compone; no contiene lógica de dominio | [#553](https://github.com/FacundoSu1986/Sky-Claw/pull/553), `supervisor.py` (738 líneas), `tests/test_supervisor_architecture_boundary.py` | F9 cerró el desacoplamiento de dominio vía AST guardrail. **No** certifica lifecycle ni rollback integral. | `VIGENTE_VERIFICADA` |
| **ORC-002** | Strategy/Registry y dependencias tipadas | [#60](https://github.com/FacundoSu1986/Sky-Claw/pull/60), [#518](https://github.com/FacundoSu1986/Sky-Claw/pull/518), [#520](https://github.com/FacundoSu1986/Sky-Claw/pull/520), `tool_dispatcher.py`, `orchestration_composition.py` | `OrchestrationToolDispatcher` (18 estrategias para GUI/rituales) es distinto de `AsyncToolRegistry` (capa LLM). | `VIGENTE_VERIFICADA` |
| **ORC-003** | Retiro deliberado de LangGraph (`SupervisorStateGraph`) | [#328](https://github.com/FacundoSu1986/Sky-Claw/pull/328), [#329](https://github.com/FacundoSu1986/Sky-Claw/pull/329), [ADR 0006](../adr/0006-retiro-stategraph-guardrail-en-dispatcher.md) | Retira un grafo aspiracional desconectado de la ejecución real; **no** implica rechazo a máquinas de estado o workflows reales. | `VIGENTE_VERIFICADA` |
| **ORC-004** | Política HITL diferenciada por superficie | [#173](https://github.com/FacundoSu1986/Sky-Claw/pull/173), [#175](https://github.com/FacundoSu1986/Sky-Claw/pull/175), [#217](https://github.com/FacundoSu1986/Sky-Claw/pull/217), `agent/tools/__init__.py:620-630` | Dispatcher GUI aplica `HitlGateMiddleware` fail-closed en 7 tools destructivas y HITL post-run en Synthesis (ADR 0005). El registro LLM es **lock-only** por decisión deliberada, con gates específicos (`install_mod`, `run_loot_sort`/`run_pandora`/`run_bodyslide` vía `crear_aprobador`, admisión xEdit Bridge #955, etapas previas DynDOLOD #740/#906). | `VIGENTE_VERIFICADA` |
| **ORC-005** | Una autoridad durable por recurso | [#166](https://github.com/FacundoSu1986/Sky-Claw/pull/166), [#573](https://github.com/FacundoSu1986/Sky-Claw/pull/573), [#580](https://github.com/FacundoSu1986/Sky-Claw/pull/580), [ADR 0011](../adr/0011-dyndolod-external-work-root.md) | Cumplida en etapa 9 (`SystemPaths.runtime_state_dir()`). **No universalizada**: `supervisor.py:47`, `orchestration_composition.py:90`, `dispatcher_dependencies.py:112`, `sync_engine.py:98`, `app_context.py:88`, `synthesis_service.py:74` y `xedit_service.py:77` siguen usando `.skyclaw_backups/` relativo al `cwd` (**D-01**). | `VIGENTE_PARCIAL` |
| **ORC-006** | `ActionManifest` y `FlightReport` ("caja negra de vuelo") | [#243](https://github.com/FacundoSu1986/Sky-Claw/pull/243), [#249](https://github.com/FacundoSu1986/Sky-Claw/pull/249), [#310](https://github.com/FacundoSu1986/Sky-Claw/pull/310), [#318](https://github.com/FacundoSu1986/Sky-Claw/pull/318), [ADR 0002](../adr/0002-norte-caja-negra.md) | Cableado en los servicios mutantes con journal (`LOOT`, `DynDOLOD`, `Synthesis`, `Pandora`, etc.). No implica cobertura universal sin censo ni garantiza commit ante fallo post-ejecución (**D-08**). | `VIGENTE_VERIFICADA` |
| **ORC-007** | Terminalidad y rollback honestos | [#140](https://github.com/FacundoSu1986/Sky-Claw/pull/140), [#320](https://github.com/FacundoSu1986/Sky-Claw/pull/320), [#322](https://github.com/FacundoSu1986/Sky-Claw/pull/322), [#1016](https://github.com/FacundoSu1986/Sky-Claw/pull/1016) | `RollbackManager` marca `ROLLED_BACK` sólo si el archivo volvió a como estaba; un deshacer fallido queda `FAILED` con su motivo y el reintento lo informa sin restaurar de nuevo, que era lo que #140 evitaba marcando `ROLLED_BACK` siempre (**D-09**, ancla `tests/test_deshacer_honesto.py`). `LootSortingService` (#1016) exige evidencia para declarar rollback y veta ante terminalidad desconocida (`rollback_veto.py`). | `VIGENTE_VERIFICADA` |
| **ORC-008** | Ownership único del estado vivo de etapa 9 | [#1010](https://github.com/FacundoSu1986/Sky-Claw/pull/1010), `dyndolod_service.py:248-266` | `_corrida_en_curso` serializa GUI y agente LLM en el mismo proceso/loop. No sustituye al lock multiproceso (`Stage9Coordination`). | `VIGENTE_VERIFICADA` |
| **ORC-009** | Wrye Bash asistido en dos fases (sin spawn) | [#839](https://github.com/FacundoSu1986/Sky-Claw/pull/839), [#853](https://github.com/FacundoSu1986/Sky-Claw/pull/853), [#862](https://github.com/FacundoSu1986/Sky-Claw/pull/862), [#864](https://github.com/FacundoSu1986/Sky-Claw/pull/864), [#865](https://github.com/FacundoSu1986/Sky-Claw/pull/865), [ADR 0016](../adr/0016-etapa-6-wrye-bash-asistida.md) | Camino headless retirado; testigo previo persistente con CAS entre sesiones; sin gate HITL redundante. | `VIGENTE_VERIFICADA` |
| **ORC-010** | Broker MO2/USVFS y contención verificable | [#350](https://github.com/FacundoSu1986/Sky-Claw/pull/350), [#619](https://github.com/FacundoSu1986/Sky-Claw/pull/619), [#854](https://github.com/FacundoSu1986/Sky-Claw/pull/854), preparatorios ([#856](https://github.com/FacundoSu1986/Sky-Claw/pull/856), [#860](https://github.com/FacundoSu1986/Sky-Claw/pull/860), [#934](https://github.com/FacundoSu1986/Sky-Claw/pull/934), [#980](https://github.com/FacundoSu1986/Sky-Claw/pull/980), [#987](https://github.com/FacundoSu1986/Sky-Claw/pull/987)), levantamiento [**#990**](https://github.com/FacundoSu1986/Sky-Claw/pull/990) (`6b1d707e1e2ab05db178912c21d8571134e344df`), [ADR 0007](../adr/0007-mo2-broker-usvfs.md) | El security hold histórico de #854 fue **levantado el 2026-11-22 por PR #990** (`6b1d707e1e2ab05db178912c21d8571134e344df`) tras cerrarse las condiciones en PRs preparatorios y evidencia en rig (R0-1/R0-2), fijando `brokered_dyndolod.py:924` (`_CONTENCION_DEL_WORKER_VERIFICADA = True`) y conservando el guard fail-closed sin fallback a `standalone`. | `VIGENTE_VERIFICADA` |

---

## 4. Mapa de Arquitectura Actual vs. Superficies Reales

```mermaid
flowchart TB
    subgraph "Superficie GUI / Rituales"
        COMP["OrchestrationComposition<br/>(ensambla dependencias al construir)"] -.->|"inyecta"| DISP
        GUI["ritual_runner.py"] --> SUP["SupervisorAgent.dispatch_tool()"]
        SUP -->|"delega directo"| DISP["OrchestrationToolDispatcher<br/>(18 estrategias)"]
        DISP --> GMW["Middleware global:<br/>LoopGuardrail + Idempotency<br/>(ProgressMiddleware NO cableado)"]
        GMW --> PMW["Middleware por tool:<br/>ErrorWrapping + DictGuard + HitlGate (7)<br/>Wrapping + DictGuard (7; Synthesis usa SandboxPromotionFlow interno)<br/>sin middleware por tool (4)"]
    end

    subgraph "Superficie Agente LLM / CLI / Telegram"
        CLI["cli_mode.py / Telegram / /api/chat"] --> ROUTER["LLMRouter.chat()"]
        ROUTER --> REG["AsyncToolRegistry.execute()<br/>(allowlist + Pydantic; política lock-only)"]
    end

    PMW --> SVC["Servicios de dominio (sky_claw/local/tools/*)"]
    REG --> SVC
    SVC --> LOCK["DistributedLockManager / Stage9Coordination"]
    SVC --> JRN["OperationJournal + FileSnapshotManager"]
```

- **Distinción de coordinación:** `SupervisorAgent` + `OrchestrationToolDispatcher` coordinan **tools individuales** y su lifecycle; el **DAG completo de las 9 etapas** vive documentado en [`sky_claw/local/AGENTS.md`](../../sky_claw/local/AGENTS.md) con enforcement parcial en preflight de etapa 9 (`etapas_previas_lods.py`), no como un motor de workflow centralizado.
- **Lo que NO debe reintroducirse sin decisión explícita:** God Object en `SupervisorAgent` (anclado por AST), motores muertos desconectados de los callers (`SupervisorStateGraph` / LangGraph), autoridad duplicada o paths relativos al `cwd` en recursos nuevos, bypass silencioso de HITL/broker (`standalone` fallback) ni declaraciones optimistas de rollback sin evidencia.

---

## 5. Invariantes, Anclas Existentes y Reconciliación con Auditoría 28/11

- **Anclas de arquitectura y gobernanza relevantes:**
  - `tests/test_supervisor_architecture_boundary.py` y `tests/test_supervisor_architecture_boundary_review_regressions.py` (frontera de dominio de `SupervisorAgent`).
  - `tests/test_ritual_dispatch.py` (`RITUAL_TOOL_MAP`), `tests/test_hitl_client_scoping.py`, `tests/test_db_connection_invariant.py`.
  - `tests/test_dyndolod_brokered_hold.py` (`_CONTENCION_DEL_WORKER_VERIFICADA`), `tests/test_completion_policy_invariant.py`.
- **Reconciliación con la auditoría histórica del 28/11:** véase [`docs/audits/2026-11-28_orchestrator_audit.md`](../audits/2026-11-28_orchestrator_audit.md) para el snapshot completo de S1–S8 y D-01–D-11 sobre `18bbdbdf2568007c2270bf2ace67d3d986ed1d7d`. En el baseline actual (`b896517af316a5807306b956d327c179335d3d1c`), **D-01** (`.skyclaw_backups/` relativo al `cwd`) y la falta de cableado global de `ProgressMiddleware` (**D-06**) siguen observables en código; **este documento no los remedia ni autoriza cambios de runtime**.
- **Hito propuesto (no autorizado):** cualquier iniciativa futura de `ORCHESTRATOR_CORE_CERTIFICATION` (remediación de D-01, integridad transaccional D-03/D-08/D-09, lifecycle D-10 y coordinación multi-etapa) queda como **propuesta pendiente de decisión explícita del propietario**.
