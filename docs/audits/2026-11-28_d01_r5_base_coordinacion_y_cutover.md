# D-01 R5 — Recuperación de garantías y cutover conservador

**Fecha:** 2026-11-28
**Árbol:** `origin/main` = `e388d3287f35e31e3520283312400038afd2e1ee` (#1039)
**Baseline declarado por R4:** `ec8e994e` — **verificado ancestro** de `origin/main`
**Rama:** `arena/8dd084fb-sky-claw` (PR de D-01)
**Estado del candidato al certificarse:** 4 modificados + 3 nuevos, *sin commit*.
**Estado al publicarse:** propuesto como PR — este documento es evidencia histórica
fechada, no fuente viva por sí sola (ver `README.md` de este directorio).

> **Nota de publicación.** Este informe se escribió sobre un candidato congelado en
> un worktree aislado y sin commit. Al abrirse el PR se incorporaron, sin alterar
> una línea del código, este informe y el runbook
> `docs/operations/d01_cutover_base_de_coordinacion.md`, que el contrato de entrega
> de R5 exigía y que hasta entonces sólo existían como artefactos fuera del árbol.
> La huella SHA-256 de los 7 archivos de código y test es la misma que la del
> candidato certificado.

---

## Dictamen

> ## `D01_R5_REMEDIATION_REQUIRED` — estado normativo: `DONE_WITH_LIMITATIONS` en riesgo, **NO** `DONE`
>
> Las garantías de código exigibles están demostradas sobre el candidato real:
> coordinación con base canónica independiente del `cwd`, frontera de dominios
> respetada (snapshots NO trasladados), admisión fail-closed, inventario y backup
> consistente del estado legado, estrés multiproceso y regresión diferencial sin deltas.
>
> **Lo que impide `READY` es un límite demostrado, no un defecto por corregir:**
> el lock nuevo **no puede excluir a un binario viejo no cooperante** (§6). El
> cutover en frío lo garantiza el procedimiento del operador, no el programa.
> Declarar `READY` sería prometer una exclusión que el código no da.
>
> **No es `BLOCKED_BY_EVIDENCE`:** la evidencia se entrega persistente y aplicable.

---

## 1. F0 — Gate de preservación

### 1.1 Entrega previa: PERDIDA (declarada, no reconstruida)

La entrega R4 (`d01_r4_COMPLETO.patch`, SHA-256 `8d856548…aa96feac`) se escribió en
`/home/user/entregas_r4/`, **fuera del workspace root**. El sandbox se reinició y
desapareció. Verificación al abrir R5:

```
ls /home/user/entregas_r4/     -> No such file or directory
git worktree list              -> sólo el worktree principal
git branch -a                  -> sin rama fix-d01-r4
git reflog --all               -> sólo clon, checkout y fetch
git fsck --lost-found          -> cero objetos huérfanos
```

**Modo de fallo identificado y corregido en esta ronda:** toda la evidencia de R5 vive
dentro del workspace root (`.worktrees/evidencia_r5/`), `venv` y arneses incluidos, y se
entrega además como ZIP descargable. No se depende de `/home/user/` ni de `/tmp/`.

### 1.2 `R3_EVIDENCE_LOST`

R3 **no existe** y no se reconstruye. Declarado en `meta/R3_EVIDENCE_LOST.md`. Búsqueda en
fuentes autorizadas (reflog, fsck, ramas, worktrees): sin rastro. Los informes históricos
se conservan como **contexto**, no como prueba. **R5 no hereda ninguna conclusión de R3
ni de R4**: todo se re-ejecutó sobre el candidato.

### 1.3 Revalidación de `main` y radar de colisiones

| Verificación | Resultado |
|---|---|
| `origin/main` real | `e388d328` (**avanzó** desde `ec8e994e`) |
| Delta | **1 commit**: #1039, sólo documentación (5 archivos en `docs/` y `AGENTS.md`) |
| `ec8e994e` ancestro de `origin/main` | **SÍ** → el candidato R4 era un punto del pasado, no una rama divergente |
| #1028 integrado | **SÍ** (`ba6bd3bb` ancestro de HEAD) |
| CI del SHA exacto | **NOT_EXECUTED** — el SHA es de un árbol local sin commit; no hay SHA remoto que consultar (ver §7) |
| PRs abiertos que tocan el write-set | **1: #1041** |

**Colisión #1041 (`feat/synthesis-pr4a-config-appcontext`, DRAFT).** Toca los tres archivos:
`config.py` (+7), `app_context.py` (+40), `supervisor.py` (+11).

Clasificación según R1–R15 (`docs/development/merge_and_conflict_resolution.md`):
**`SEMANTICO`, solapamiento adyacente, no idéntico.** Hunks de #1041: `config.py` `@@ -395`,
`app_context.py` `@@ -79/-507/-889/-962/-2301/-2527`, `supervisor.py` `@@ -104/-231`.
Los hunks de D-01 caen en `config.py` ~`:175` (clase `SystemPaths`), `app_context.py` `:88-153`
(constantes), `:1965` (admisión) y `supervisor.py` `:47-56` (constantes) — **zonas distintas**.
Riesgo residual: ambos añaden métodos a `SystemPaths`/`Config` y ambos tocan imports de
`app_context`. Sin conflicto textual esperado; el merge real deberá re-ejecutar las anclas
(R15). Se registra para el PR, no se resuelve aquí (el PR es draft y está fuera de alcance).

### 1.4 Censo del diff R4 contra baseline

**Resultado: el patch R4 no existe. Censo rehecho desde el código real.**

| Pieza R4 | Estado en `e388d328` | Acción R5 |
|---|---|---|
| `SystemPaths.lock_state_dir()` | ausente (`SystemPaths` sólo tiene 4 métodos) | reimplementada |
| `_LOCK_STAGING_DIR` descriptor | `pathlib.Path(".skyclaw_backups")` relativo | reimplementado |
| `supervisor` → base durable | `BACKUP_STAGING_DIR` relativo | reimplementado |
| test `test_d01_base_de_locks...` (8 tests) | ausente | recubierto por 27 tests nuevos |
| **snapshots movidos a la base de coordinación** | — | **CORREGIDO: era un error de R4** (§3) |

---

## 2. F1 — R-06: base canónica evaluada en tiempo de uso

### 2.1 Defecto reproducido (antes del cambio)

Dos procesos reales, **cwd distinto**, mismo recurso `load-order`, base relativa
(`rig5/logs/direcciones.txt`, control `viejo_viejo`):

```
viejo_viejo  A=True B=True | bases_iguales=False
```

**Ambos entran**: cada proceso abre su propio `.skyclaw_backups/locks.db`. Exclusión
mutua estructuralmente imposible. Es D-01, reproducido sobre `e388d328`.

### 2.2 Corrección

| Archivo:línea | Cambio |
|---|---|
| `sky_claw/config.py:~175` | `SystemPaths.lock_state_dir()` → `runtime_state_dir()/locks`, **método** (se resuelve al operar, no al importar) |
| `sky_claw/config.py:~200` | `SystemPaths.legacy_staging_roots()` → raíces legadas **conocidas**, sin descubrimiento universal |
| `sky_claw/app_context.py:88-144` | `_BaseDeCoordinacionDurable`: descriptor que resuelve al usar; conserva `/`, `mkdir()`, `__fspath__`, `is_absolute()`. Los 4 tests que lo parchean por nombre siguen funcionando sin editarlos |
| `sky_claw/app/orchestrator/supervisor.py:47-56` | `_base_de_coordinacion()` → `lock_state_dir()` |

`lock_state_dir()` es **método y no constante**: una constante de módulo se congelaría al
importar, antes de que una fixture pudiera redirigir `runtime_state_dir()` — el mismo
defecto con otra cara. Anclado por `test_la_resolucion_es_en_tiempo_de_uso_no_de_import`.

### 2.3 Censo de mutadores y superficies

| Superficie | Punto de entrada | Compuerta |
|---|---|---|
| GUI | `AppContext.start()` → `_run_startup` | `evaluar_admision()` (`app_context.py:1965`) |
| CLI interactivo (`cli`) | `sky_claw/__main__.py:950` → `ctx.start()` | ídem |
| Oneshot | ídem | ídem |
| Telegram | ídem | ídem |
| Agente LLM / API | ídem (monta router) | ídem |
| **Supervisor directo** | `SupervisorAgent.__init__` → `_init_rollback_components()` | `evaluar_admision()` (`supervisor.py:347`) |

El Supervisor **no** pasa por `AppContext`: construye sus propios componentes de rollback.
Dejar la compuerta sólo en el ciclo de arranque habría repetido la clase de defecto
dominante del repo (arreglar un hermano y no el otro). Se cubren las dos entradas.

**Identidad física y alias:** `DistributedLockManager` resuelve con
`pathlib.Path(db_path).resolve()`. Con la base absoluta, dos procesos distintos producen la
misma clave canónica aunque el path se escriba con alias (`a/../a`), porque `resolve()`
normaliza. Verificado indirectamente: en `nuevo_nuevo` los dos procesos reportan la MISMA
base y sólo uno entra.

---

## 3. F1 — R-04: frontera de dominios (**corrección de un error de R4**)

### 3.1 Qué hizo mal R4

R4 movió **`snapshots/` junto con `locks.db`/`journal.db`** a la base de coordinación
(`app_context.py:2004`: `FileSnapshotManager(snapshot_dir=_LOCK_STAGING_DIR/"snapshots")`).
Era una regresión, y el motivo es demostrable:

- `FileSnapshotManager.cleanup_old_snapshots(days_old=...)` (`snapshot_manager.py:371-452`)
  **borra todo directorio de fecha anterior al corte** dentro de su `_snapshot_dir`.
- `_enforce_size_limit()` (`snapshot_manager.py:558-600`) hace lo mismo por tamaño, y se
  invoca **automáticamente tras cada snapshot** (`:208`).
- Invocadores reales: `maintenance_daemon.py:140` (cada ciclo), `sync_engine.py:496`
  (`max_pruning_age_days`).

Con una raíz compartida, la retención de **un** dominio puede borrar el material del
rollback de **otro**. Un snapshot que sostiene el rollback de una TX de A no sobrevive a
la purga de B.

### 3.2 Separación implementada

| Dominio | Ubicación | Autoridad |
|---|---|---|
| `locks.db`, `journal.db` | `SystemPaths.lock_state_dir()` | **coordinación** → base canónica |
| `snapshots/` | `.skyclaw_backups/snapshots` (**conservada**) | **artefacto** → ubicación original |
| `patches/` (xedit, record-scan) | `.skyclaw_backups/patches` (**conservada**) | **artefacto** → original |
| `synthesis_pipeline.json` | `.skyclaw_backups/` (**conservada**) | **configuración** → original |

`rollback_factory.create_rollback_components` gana `snapshot_dir` **opcional**: por defecto
se deriva de `backup_dir` (no rompe API ni llamadores), y el wiring productivo pasa una ruta
propia (`supervisor.py`: `_base_de_coordinacion()` + `snapshot_dir=_base_de_snapshots()`).
`PathValidator` cubre ambas raíces.

### 3.3 Los dos consumidores históricos de snapshots en `app_context`

1. `app_context.py:2073` — `mkdir` del directorio de snapshots.
2. `app_context.py:2080` — `FileSnapshotManager(snapshot_dir=...)`.

Ambos pasaron de `_LOCK_STAGING_DIR / "snapshots"` a `_SNAPSHOT_STAGING_DIR`. Las factories
indirectas (`rollback_factory.py:60`) reciben el directorio por parámetro.

### 3.4 Prueba discriminante (F1)

A crea un snapshot del que depende su TX y espera; B ejecuta retención agresiva
(`days_old=0`) sobre el **mismo** directorio. Se corre con **mismo `cwd`** y con **`cwd`
distinto**: si la ubicación dependiera del `cwd`, con `cwd` distinto B operaría sobre otro
directorio y la prueba no verificaría nada.

```
test_el_snapshot_requerido_por_una_tx_sobrevive_a_la_retencion_de_otro_proceso[mismo_cwd]    PASSED
test_el_snapshot_requerido_por_una_tx_sobrevive_a_la_retencion_de_otro_proceso[cwd_distinto] PASSED
test_la_retencion_no_borra_fuera_de_su_directorio                                            PASSED
```

**Resultado: el snapshot requerido sobrevive.** La retención de B no alcanza el material de
la TX de A, y no sale de su propio directorio.

**¿Defecto preexistente o regresión?** Es una **regresión de R4**, corregida acá. No se
abrió write-set nuevo: la corrección vive en los mismos archivos de D-01.

### 3.5 Controles negativos preservados

- `test_mutante_base_relativa_permite_doble_entrada` — reintroduce la base relativa **sin
  cambiar la API** y exige que AMBOS procesos entren. Si dejara de reproducir la doble
  entrada, el ancla positiva estaría pasando por otra razón.
- `test_base_durable_impide_la_doble_entrada` — la positiva correspondiente.
- Control de mutante sobre `lock_state_dir` (§5.3).
- `test_los_snapshots_no_se_trasladan_a_la_base_de_coordinacion` + censo AST que **falla si
  un artefacto aparece en la base de coordinación**.

---

## 4. F2 — Cutover en frío y estado legado (R-01/R-02)

### 4.1 Módulo nuevo: `sky_claw/app/core/legacy_state.py`

Sólo lectura sobre el estado legado. **No adopta, no mueve, no borra, no renombra, no fusiona.**

Vocabulario cerrado de estado: `AUSENTE` / `OK` / `PENDIENTE` / `ILEGIBLE` / `SIN_PERMISO`.
Sólo `AUSENTE` y `OK` admiten continuar.

| Garantía | Cómo se demuestra |
|---|---|
| Inventariar no modifica el origen | `test_el_inventario_no_modifica_el_estado_legado` (tamaño + `mtime_ns` intactos) |
| No crea bases inexistentes | `test_inventario_no_crea_la_base_que_no_existe` — usa `mode=ro`; el modo por defecto las **crearía** |
| Detecta TX pendiente | `test_inventario_detecta_operaciones_pendientes_y_bloquea` |
| Detecta base ilegible | `test_inventario_detecta_base_ilegible` |
| Detecta falta de permisos | `test_inventario_detecta_permisos` |
| Backup **consistente** | `test_backup_consistente_preserva_datos_confirmados_en_wal` |

**Por qué la API de backup de SQLite y no `shutil.copy2`:** una base en WAL tiene `.db`,
`-wal` y `-shm`; el `.db` puede no contener los commits más recientes. Copiar sólo el `.db`
produce un archivo que **abre bien y perdió commits** — el peor modo de fallo para un
backup. El test lo demuestra: precondición `journal.db-wal` existe con un commit dentro, y
la copia recupera esa fila. **No se copian bases `ILEGIBLE`/`SIN_PERMISO`:** un backup de lo
que no se pudo leer parece prueba y no lo es.

### 4.2 Admisión: `sky_claw/app/core/cutover_admission.py`

`evaluar_admision().exigir()` lanza `CutoverNoAdmisibleError` con los motivos concretos.
Fail-closed: ante incertidumbre (pendiente, ilegible, sin permiso, fallo de inventario) no
se construye ninguna superficie mutante.

Anclado por comportamiento, no sólo por AST:
`test_un_estado_legado_pendiente_impide_levantar_una_superficie_mutante` inyecta un journal
con `running` y exige que `_init_rollback_components` lance **y** que la factory no corra.

### 4.3 Idempotencia y revalidación

El inventario se re-evalúa **en cada arranque** (`evaluar_admision()` dentro de
`_run_startup` y de `_init_rollback_components`). No hay marcador persistido ni caché: un
marcador podría ocultar evidencia nueva y convertirse en autorización incondicional, que es
justo lo que el contrato prohíbe. Reinicio, fallo parcial y nuevo journal legado se cubren
por la misma vía: se vuelve a inventariar.

### 4.4 Qué garantiza el programa y qué exige el operador

| El programa garantiza | El operador debe garantizar |
|---|---|
| Inventorya raíces **conocidas** y clasifica cada base | Cerrar instancias y **demostrar terminalidad** antes del cutover |
| Bloquea mutaciones ante incertidumbre | No relanzar la versión anterior con operaciones activas o inciertas |
| Backup consistente **a pedido explícito** | Conservar el backup fuera de la máquina |
| No borra/mueve/adopta el estado legado | Decidir qué hacer con el journal histórico |

### 4.5 Rollback de despliegue

Nunca relanzar la versión anterior con operaciones nuevas activas o inciertas: el binario
viejo escribe en `.skyclaw_backups/` y el nuevo en la base durable — son dominios
**distintos y no reconciliados**. Se conservan ambos. Verificar terminalidad y
reconciliación antes de volver atrás. Ninguna DB se elimina como solución.

---

## 5. F3 / F4 — Bootstrap único y SQLite integrado

### 5.1 Bootstrap

Trazado completo en §2.3. Punto común: `AppContext._run_startup` (GUI, CLI, oneshot,
Telegram, agente) + `SupervisorAgent._init_rollback_components` (directo). Sin tasks
duplicadas y sin bypass: no se creó un segundo ciclo de arranque.

`readiness`/`shutdown` siguen su contrato: la compuerta corre **dentro** del bloque de
propiedad de `_run_startup`, antes de `_active_startup_task`, y no altera la secuencia de
compensación.

### 5.2 Estrés multiproceso sobre el candidato exacto

| Escenario | N × K | Duración | Resultado |
|---|---|---|---|
| Base **nueva**, 4 procesos | **120 ensayos × 4 = 480** | 216,6 s | **120 ok / 360 fallos / 0 doble entrada / 0 cero entradas** |
| Base **existente** (con tabla y fila previas), 4 procesos | **60 × 4 = 240** | 108,3 s | **60 ok / 180 fallos / 0 doble entrada** |
| **Holder persistente** (retiene 20 s) | 6 ensayos | 10,9 s | **6/6 retador rechazado** a los 1,5 s |

**Todas** las fallas son `LockAcquisitionError` con `sqlite_errorcode=None` → contención
legítima, **cero errores de infraestructura**. Ventana de reintentos medida: 1,5 s
(`max_retries=5`, `backoff_base=0.1`). Exclusión perfecta: **0 ensayos con entradas ≠ 1**.

Logs por ensayo y por proceso: `logs/estres_120x4_nueva.json`, `logs/estres_60x4_exist.json`,
`logs/holder_persistente.txt`. **Sin reruns**: no se repitió ningún ensayo hasta obtener verde.

**Distinción exigida y cumplida:** contención legítima (`LockAcquisitionError`, sin código)
≠ error de infraestructura (código SQLite). En R4 un `LockAcquisitionError` se interpretó
como defecto de `commit`; aquí **todas** las fallas se clasificaron por código antes de
contarlas.

### 5.3 `convertir_a_wal` y el DDL — no reabiertos

Se conserva `convertir_a_wal` de #1028 con sus contratos (deadline monotónico, familia
reintentable por `sqlite_errorcode`, `busy_timeout` operativo, cancelación). **No se tocó
`locks.py` ni `db_lifecycle.py`.** El estrés no mostró ningún `SQLITE_BUSY` del DDL en
480 + 240 arranques, coherente con el presupuesto medido en R4. No se añadieron reintentos:
el contrato de F4 es reabrir sólo con reproducción discriminante, y no la hubo.

### 5.4 #1038 (REV-02) — deuda independiente

**No intervenida.** No se amplió la familia reintentable a `SQLITE_READONLY`, no se tocó la
issue. **No se reprodujo en Linux** en esta ronda (0 códigos `READONLY` en 720 arranques
multiproceso). **No se usa ningún resultado Linux como certificación Windows.**

---

## 6. 🔴 Límite demostrado: el lock nuevo NO excluye a un binario viejo

Prueba directa (`logs/viejo_nuevo.txt`): A corre la versión **nueva** desde `cwdA`, B corre
la versión **vieja** (resuelve `.skyclaw_backups` relativo a su `cwd`) desde `cwdB`.

```
A (NUEVO, cwdA): entro | base: .../.sky_claw/state/locks
B (VIEJO, cwdB): entro | base: .../cwdB/.skyclaw_backups
¿El lock nuevo excluye al binario viejo? NO -> convivencia confirmada
Bases distintas: True
```

**Consecuencia, sin adornos:** el cutover **es en frío y lo garantiza el procedimiento del
operador**, no el programa. Un binario antiguo no cooperante abre otra base y **no queda
excluido**. El código no puede detectar cualquier binario ni raíz fuera de su alcance, y no
se afirma que pueda.

**Por eso el dictamen no es `READY`.** Es una limitación del alcance del lock, no un bug que
se arregle en este PR: para excluir al binario viejo habría que cambiar su comportamiento,
lo que excede D-01.

### 6.1 Prueba de convivencia

```bash
# El procedimiento exige, antes del cutover:
#  1. Cerrar TODA instancia y demostrar terminalidad (ningún proceso vivo).
#  2. Inventariar el estado legado (evaluar_admision).
#  3. Backup consistente a pedido explícito.
#  4. No relanzar el binario viejo mientras haya operaciones nuevas activas o inciertas.
```

---

## 7. F5 — Prueba, regresión y calidad

### 7.1 Ancla D-01 R5 — 27 tests

`tests/test_d01_r5_base_canonica_y_cutover.py`: **27 passed**.

| Grupo | N | Qué ancla |
|---|---|---|
| Base canónica | 5 | absoluta, estable ante `chdir`, tiempo de uso, censo AST de coordinación vs artefacto |
| Frontera de dominios | 3 | snapshots no trasladados, compatibilidad del factory, wiring con ruta propia |
| Discriminante retención | 3 | TX de A sobrevive a retención de B (mismo `cwd` y `cwd` distinto); no sale de su directorio |
| Control negativo + positivo | 2 | mutante relativo ⇒ doble entrada; base durable ⇒ exclusión |
| Inventario / preservación | 9 | ausente, OK, pendiente, ilegible, permisos, no-modifica, no-crea, backup WAL, no copia ilegibles |
| Admisión fail-closed | 5 | admite sin legado, bloquea con pendiente, bloquea con ilegible, orden en supervisor, comportamiento real |

### 7.2 Mutante

`lock_state_dir` → `pathlib.Path(".skyclaw_backups")` (el defecto exacto):
**2 failed, 25 passed**, con `base relativa al cwd: PosixPath('.skyclaw_backups')`.
Restaurado y re-verificado.

### 7.3 Regresión diferencial por IDs

12 archivos del área afectada, baseline prístino en `e388d328` vs candidato, mismo entorno:

| | Baseline | Candidato |
|---|---|---|
| Resultado | **8 failed, 407 passed, 7 skipped** | **8 failed, 407 passed, 7 skipped** |
| IDs de fallos | idénticos | **idénticos** |

Fallos preexistentes (no corregidos, fuera de alcance): 6 de
`test_journal.py::TestFailOperationEvidencia::test_metadata_argumento_no_finita…`,
1 de `test_app_context_arc01_arc03::test_scan_common_paths_no_bloquea_heartbeat`,
1 de `test_m4_hitl…::TestMatrizOperadorTelegramCR03`. **D-05 y D-03 no se tocaron.**

### 7.4 Lint / format / typing

| Gate | Resultado |
|---|---|
| `ruff check` (7 archivos del write-set) | **All checks passed** |
| `ruff format --check` (5 archivos) | **5 already formatted** |
| `mypy` (`legacy_state.py`, `cutover_admission.py`, `config.py`) | **Success: no issues found** |
| `ruff check sky_claw/` completo | 2 errores **preexistentes** en `local/frozen_runtime/clones.py:1046,1147` (SIM102) — **idénticos en baseline**, fuera de write-set, no tocados |

Exenciones declaradas: `pyproject.toml` mantiene `ignore_errors=true` en ~30 módulos
(defecto de repo preexistente). `app_context.py` y `supervisor.py` están en esa lista; los
módulos nuevos **no**, y pasan mypy.

### 7.5 Validación en checkout limpio

```
git worktree add /tmp/verify_r5 e388d328 --detach
git apply --check d01_r5_COMPLETO.patch   -> APLICA LIMPIO
git apply        d01_r5_COMPLETO.patch
pytest tests/test_d01_r5_base_canonica_y_cutover.py -> 27 passed
```

**Equivalencia de blobs byte a byte** verificada por SHA-256 en los 7 archivos:
`config.py`, `app_context.py`, `supervisor.py`, `rollback_factory.py`, `legacy_state.py`,
`cutover_admission.py`, `test_d01_r5_...py` — **7/7 OK**.

### 7.6 Matriz R-01…R-06

| ID | Escenario | Esperado | Real | Decisión |
|---|---|---|---|---|
| **R-01** | Journal legado invisible tras cambiar la base | Inventariado y visible; bloqueo ante pendiente | **Inventariado; `PENDIENTE` bloquea** | ✅ REMEDIADO |
| **R-02** | Cutover y estado legado | Conservación in situ + backup + no adopción | **Sólo lectura; backup consistente a pedido; no adopta** | ✅ REMEDIADO (procedimiento del operador) |
| **R-03** | Task de reconciliación antes del registry | Punto único, sin bypass | **`_run_startup` + `_init_rollback_components`** | ✅ Cubierto por la compuerta |
| **R-04** | Frontera locks/snapshots/artefactos | Artefactos NO se trasladan | **Separados; regresión de R4 corregida** | ✅ REMEDIADO |
| **R-05** | Conversión WAL e inicialización DDL | Presupuesto y recuperación | **720 arranques, 0 `SQLITE_BUSY`; no reabierto** | ✅ SIN CAMBIOS |
| **R-06** | Base de locks independiente del `cwd` | Canónica, tiempo de uso | **`lock_state_dir()`; doble entrada eliminada** | ✅ REMEDIADO |

---

## 8. Manifiesto y entrega persistente

Artefactos en `.worktrees/evidencia_r5/` (**dentro del workspace root**) y en el ZIP adjunto.
SHA-256 externo al propio ZIP en `SHA256_EXTERNO.txt`.

```
patch/  d01_r5_COMPLETO.patch (1358 líneas), d01_r5_codigo.patch,
        nuevo_legacy_state.patch, nuevo_cutover_admission.patch, nuevo_test_r5.patch
meta/   baseline.txt (HEAD, origin/main, status, worktrees), R3_EVIDENCE_LOST.md
arneses/estres.py, holder.py
logs/   estres_120x4_nueva.json, estres_60x4_exist.json, holder_persistente.txt,
        direcciones.txt, viejo_nuevo.txt, reg_base.txt, reg_cand.txt
informes/d01_r5_informe.md
```

---
## 9. Limitaciones declaradas

| Limitación | Estado |
|---|---|
| **Windows / rig MO2 real** | **NOT_EXECUTED** — sin rig. #1038 no certificado |
| **CI del SHA exacto** | **NOT_EXECUTED** — árbol local sin commit; no hay SHA remoto |
| **Exclusión de binario viejo** | **NO GARANTIZABLE** — demostrado en §6 |
| **Descubrimiento de raíces legadas** | Sólo **conocidas** (`legacy_staging_roots`); no universal |
| **Suite completa del repo** | **NOT_EXECUTED** — deps de GUI no instalables; se corrió el área afectada + diferencial |
| **Colisión con #1041** | Detectada y clasificada; el merge deberá re-ejecutar anclas (R15) |

---

## 10. Qué falta para `READY_FOR_INDEPENDENT_REVIEW`

1. **Aceptar o rechazar el límite de §6** como decisión de producto: el cutover depende del
   procedimiento del operador. Si se exige exclusión programática contra el binario viejo,
   es otro write-set y otro PR.
2. **Validación Windows** de #1038.
3. **Rebase/merge sobre #1041** cuando salga de draft, re-ejecutando las anclas (R15).

El código de D-01 no requiere cambios adicionales para los gates que sí dependen de él.

---

**Firmado:** Agente de auditoría — Senior Systems Engineer / QA adversarial
**Método:** CLAIM → EXTRACT → DOUBT → RECONCILE. Cada afirmación es **Ejecutado** (con N y
salida), **Leído** (con `archivo:línea`) o **No verificable** (declarado). El error de R4
sobre los snapshots se corrige y se documenta como tal; R3 y R4 no se reconstruyen.
