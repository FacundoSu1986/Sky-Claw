# Auditoría histórica del Supervisor / Orchestrator — 2026-11-28

> **Fecha del evento histórico:** 2026-11-28.
>
> **Fecha de consolidación documental:** 2026-11-28.
>
> **Baseline auditado:** `18bbdbdf2568007c2270bf2ace67d3d986ed1d7d` (`feat(build): build Windows controlado, trazabilidad y suspensión B15 (PR-LIC-03B) (#1033)`). *(Nota: distinto del baseline posterior `b896517af316a5807306b956d327c179335d3d1c` usado en [`orchestrator_evolution.md`](../architecture/orchestrator_evolution.md).)*
>
> **Naturaleza:** snapshot histórico fechado (evidencia histórica; ver [README](README.md)). No certifica el `HEAD` actual, no autoriza remediación ni sustituye `AGENTS.md` o ADRs vigentes.
>
> **Fuentes primarias preservadas (documentos externos aportados por el propietario; no versionados en Git):**
> 1. Informe original del agente (`01_Informe_original_Supervisor_S1-S8.md`, simulacro E2E S1–S8 sobre `18bbdbd`, SHA-256 `830f94c347bce57e06dac7bf1a3e74152d0c5bee1661459f52d745bae254b5c4`).
> 2. Revisión adversarial independiente del Tech Lead (`02_Revision_Tech_Lead_Orchestrator.md`, sobre `18bbdbdf2568007c2270bf2ace67d3d986ed1d7d`, SHA-256 `4350bd7e171681491d245a02b38588b57c6b0943ca4b2dd2afe91c52b06a3635`).

---

## 1. Mandato, Entorno y Frontera de Verificación

El mandato exigió una auditoría 100 % read-only del `SupervisorAgent` y de la orquestación real bajo el método `CLAIM → EXTRACT → DOUBT → RECONCILE`, respetando `AGENTS.md` y `CLEAN_ROOM.md`, usando fakes únicamente en fronteras externas (binarios / MO2 sintético).

Se distinguen cuatro niveles epistémicos de procedencia:
- **`REPORTADO_POR_AGENTE`**: host Linux (`Python 3.11.2`, `SQLite 3.40.1`), instancia MO2 sintética en `/tmp/rig/`, fake en frontera (`RunnerEspia`), `SupervisorAgent`, `OrchestrationToolDispatcher` (18 tools), `LootSortingService`, `SnapshotTransactionLock`, `OperationJournal`, `CoreEventBus` con DLQ e `HITLGuard` reales. Suite focal reportada: `467 passed, 6 failed, 5 skipped` en `22.56s`.
- **`LEÍDO_EN_CÓDIGO`**: revisión estática del Tech Lead vía conector GitHub sobre `18bbdbdf2568007c2270bf2ace67d3d986ed1d7d` (callers, composición, locks, journal, rollback, LOOT, DynDOLOD y middleware).
- **`REPRODUCIDO_INDEPENDIENTEMENTE`**: probes genéricos de Python `asyncio` y `SQLite 3.46.1` en el entorno del Tech Lead (`CancelledError` hereda de `BaseException`; `finally` síncrono libera el flag ante doble cancelación; `json_valid(NULL)` devolvió `None` en SQLite 3.46.1). **No** constituyen ejecución de tests del repositorio ni reproducción de S1–S8.
- **`NO_VERIFICADO`**: no hubo checkout ni ejecución independiente de `pytest` o del arnés original por parte del Tech Lead; no se verificaron el rig real Windows/MO2/USVFS, binarios reales, Win32 Job Objects ni la cadena multi-etapa completa.

---

## 2. Escenarios S1–S8 (Procedencia y Adjudicación)

| Escenario | Resultado reportado (Agente) | Estado epistémico | Adjudicación del Tech Lead |
|---|---|---|---|
| **S1 — Happy path** | `PASS` (TX `committed`, 0 tasks huérfanas, 1 prompt HITL) | `REPORTADO_POR_AGENTE` | Favorable para el camino LOOT simulado; **no prueba** pipeline multi-etapa integral. |
| **S2 — Rechazo HITL** | `PASS` (sin TX, runner=0, `HITLApprovalDenied`) | `REPORTADO_POR_AGENTE` | Rechazo HITL reportado; **no generalizar** a todas las superficies (ver D-02). |
| **S3 — Falso verde (`rc==0` sin testigo)** | `PASS` (`execution_not_attributable`, rollback byte-exacto) | `REPORTADO_POR_AGENTE` | Rechazo de falso verde en LOOT según el agente; **no generalizar** a otros servicios. |
| **S4 — Fallo a mitad + rollback** | `PASS` (TX `rolled_back`, `loadorder.txt`/`plugins.txt` restaurados) | `REPORTADO_POR_AGENTE` | Restauración reportada en LOOT; **no demuestra** transacción multi-etapa ni compensación entre etapas. |
| **S5a — Cancelación en crítico** | `PASS` (`CancelledError` propagado, restore ejecutado, lock liberado) | `REPORTADO_POR_AGENTE` | Cancelación simple reportada; **no prueba** doble cancelación ni crash. |
| **S5b — Terminalidad desconocida** | `PASS (por diseño)` (veto activo, TX queda `pending`, CRITICAL log) | `REPORTADO_POR_AGENTE` | Coherente con `rollback_veto.py`; recuperación posterior no certificada. |
| **S6 / S6b / S6c — Doble disparo (mismo `cwd`)** | `PASS` (idempotencia y contención de lock en mismo proceso/`cwd`) | `REPORTADO_POR_AGENTE` | Contención in-process/mismo `cwd` reportada; **no equivale** a autoridad durable común. |
| **S7 — Doble proceso real, `cwd` distinto** | `FAIL (P0)` (2 `locks.db` distintos, ambos ejecutan en simultáneo, último escritor gana) | `REPORTADO_POR_AGENTE` + `LEÍDO_EN_CÓDIGO` | Mecanismo corroborado estáticamente (**D-01**). |
| **S8 — Propagación de progreso al bus** | `FAIL` (`ops.tool.*` ausente; `global_middleware=[guardrail, dedupe]`) | `REPORTADO_POR_AGENTE` + `LEÍDO_EN_CÓDIGO` | Ausencia de cableado corroborada estáticamente (**D-06**); el original alterna P1/P2. |

---

## 3. Reconciliación de Hallazgos (`D-01` – `D-11`)

| ID | Hallazgo | Procedencia / Estado | Reconciliación y límites históricos |
|---|---|---|---|
| **D-01** | `locks.db` / `journal.db` relativos al `cwd` (`.skyclaw_backups/`) rompen exclusión mutua cross-proceso | `REPORTADO_POR_AGENTE` (S7) + `LEÍDO_EN_CÓDIGO` (**P0 confirmado**) | `supervisor.py:47,310`, `rollback_factory.py:56-72`, `app_context.py:88,1859-1864,1996-2005,2035-2038`, `orchestration_composition.py:90`, `sync_engine.py:98`, `synthesis_service.py:74`, `xedit_service.py:77`. `SystemPaths.runtime_state_dir()` (`config.py:158-175`) ya resuelve estado durable por usuario para etapa 9 (#573). No remediar sin censo semántico ni migración fail-closed. |
| **D-02** | Registro del agente LLM sin HITL general | `LEÍDO_EN_CÓDIGO` (**Diferencia de política**, no bug general) | `agent/tools/__init__.py:620-630` documenta la política lock-only deliberada (#217), con gates específicos (`install_mod`, admisión nativa, etc.). `cli_mode.py:33-76` usa `ctx.router.chat` (no equivale al dispatcher directo). |
| **D-03** | Cancelación puede dejar TX `pending` con sweep por antigüedad (24 h) | `LEÍDO_EN_CÓDIGO` (**Parcial**, doble cancelación `NO_VERIFICADO`) | `loot_service.py:1281-1289` sí captura `CancelledError` y `_cerrar_journal_tras_fallo` marca rollback solo si está probado (#1016). No acortar TTL ni marcar `ROLLED_BACK` sin evidencia. |
| **D-04** | Supuesta fuga de `_corrida_en_curso` en `dyndolod_service.py` ante doble cancelación | **Refutado** para el mecanismo alegado (`LEÍDO_EN_CÓDIGO` + probe `asyncio`) | `dyndolod_service.py:252-266` libera el flag con asignaciones síncronas en `finally` (sin `await`). Diseño deliberado (#1010); no implica certificación general de DynDOLOD. |
| **D-05** | 6 fallos en `tests/test_journal.py` por `json_valid(NULL)` | `REPORTADO_POR_AGENTE` (SQLite 3.40.1 → `0`) vs. probe Tech Lead (SQLite 3.46.1 → `None`) | Acoplamiento del test a la versión de SQLite, no defecto del producto. |
| **D-06** | `ProgressMiddleware` implementado y testeado sin cableado global | `REPORTADO_POR_AGENTE` (S8) + `LEÍDO_EN_CÓDIGO` | `tool_dispatcher.py:230` registra `[guardrail, dedupe]`. Verificar necesidad contractual antes de cablear (coordinar con D-11). |
| **D-07** | Supuesta supresión de `CancelledError` por `except Exception` en `rollback_manager.py` | **Refutado** para `except Exception` (probe `asyncio`); resto `NO_VERIFICADO` | En Python ≥ 3.8 `CancelledError` hereda de `BaseException`. No extrapolar la refutación a todo `suppress`/`BaseException`. |
| **D-08** | Fallo de `commit_transaction` tras éxito físico en LOOT | `LEÍDO_EN_CÓDIGO` (Tech Lead, **Candidato P1**, `NO_VERIFICADO` en ejecución) | `loot_service.py:1193-1216` puede dejar TX `pending` con resultado exitoso. Precedentes #243, #249, #1016. |
| **D-09** | `RollbackManager` marca `ROLLED_BACK` tras restauración parcial | `LEÍDO_EN_CÓDIGO` (Tech Lead, **Candidato P1 / Tensión semántica**) | `rollback_manager.py:147-184` aplica #140 (`T2-02`) para evitar retries destructivos; tensiona con #1016 (no afirmar rollback inexistente). |
| **D-10** | Bootstrap parcial y cierre secuencial en `supervisor.py` | `LEÍDO_EN_CÓDIGO` (Tech Lead, **Candidato P1**, `NO_VERIFICADO` en ejecución) | `supervisor.py:320-369`: `await`s previos al `try/finally` y cierres secuenciales; contrastar con `DatabaseLifecycleManager` (#176, #362). |
| **D-11** | Semántica de eventos terminales en `ProgressMiddleware` | `LEÍDO_EN_CÓDIGO` (Tech Lead, **Candidato P2**) | `middleware.py:556-580`: puede publicar `completed` ante dict de error y omitir terminal ante cancelación. |

---

## 4. Dictámenes Históricos Preservados (sin mezclar autorías)

- **Dictamen del agente original (`01_Informe_original_Supervisor_S1-S8.md`):** `FUNCIONAL CON LIMITACIONES` (núcleo transaccional S1–S6 favorable en simulación; degradado por **D-01** en S7).
- **Dictamen del Tech Lead (`02_Revision_Tech_Lead_Orchestrator.md`):** **`DEFECTUOSO / NO-GO para certificación integral autónoma`**, señalando que S1–S6 son evidencia reportada (no acreditación independiente), que **D-01** rompe una garantía fundamental y que la cadena multi-etapa integral no quedó demostrada.

> **Estado posterior:** La evolución arquitectónica hasta `origin/main` `b896517af316a5807306b956d327c179335d3d1c` se documenta en [`docs/architecture/orchestrator_evolution.md`](../architecture/orchestrator_evolution.md).
