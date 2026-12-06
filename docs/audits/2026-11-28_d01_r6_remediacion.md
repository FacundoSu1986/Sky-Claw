# D-01 R6 — Remediación de la auditoría adversarial

**Fecha:** 2026-11-28
**PR:** [#1043](https://github.com/FacundoSu1986/Sky-Claw/pull/1043) — rama
`arena/8dd084fb-sky-claw`, en **Draft**.
**Dictamen de entrada:** `D01_R6_CHANGES_REQUIRED` (head auditado `6c86cb6a`).
**Estado que este informe declara:** `D01_R6_READY_FOR_INDEPENDENT_REVIEW`.
**No** se declara `DONE`: falta revisión independiente y CI.

---

## 0. Nota sobre el head auditado

La auditoría declara haber revisado `6c86cb6a`; la rama estaba en `b80578b4`. El diff
entre ambos es `sky_claw/app/core/legacy_state.py` (+27/−4) — el mismo archivo de REV-01.
Se verificaron **todos** los hallazgos contra HEAD y contra el esquema productivo real, no
contra el snapshot auditado. La diferencia no alteraba el fondo de ningún hallazgo.

Además, entre R5 y R6 `origin/main` avanzó a `105d0722` e **integró #1041** (que R5
registraba como dependencia pendiente). Se hizo merge de `origin/main` antes de remediar
(`c6cdfeba`), sin conflictos, y el ancla pasó 27/27 sobre el árbol mergeado.

---

## 1. Contraste hallazgo por hallazgo

| # | Hallazgo | Veredicto | Evidencia |
|---|---|---|---|
| REV-01 | `SELECT * FROM operations`: tabla inexistente, error contado como cero | **CONFIRMADO y corregido** | Reproducido: TX `pending` real ⇒ inventario decía `OK` / `admisible=True` |
| REV-02 | `resource_locks` contado sin mirar `expires_at` | **CONFIRMADO y corregido** | Lease viva y lease vencida daban el mismo veredicto |
| REV-03 | Aserción tautológica en la prueba de snapshots | **CONFIRMADO**; destapó un defecto nuevo | Ver §2 |
| REV-04 | No hay forma de declarar raíces legadas adicionales | **CONFIRMADO y corregido** | `legacy_staging_roots` sólo derivaba una raíz del `cwd` |
| REV-05 | Dos `.skyclaw_backups` homónimos se pisan al preservar | **CONFIRMADO y corregido** | RED: ambas raíces escribían `preservado/.skyclaw_backups/journal.db` |
| REV-06 | El "censo" de staging no enumera la familia | **CONFIRMADO y corregido** | Censo real: **6 constantes, 49 referencias en 19 archivos**; el ancla cubría 3 |
| REV-07 | El protocolo atribuye al programa garantías que no ejecuta | **CONFIRMADO y corregido en el documento** | Ver §3 |

---

## 2. REV-03: la tautología tapaba un defecto real

La aserción era:

```python
assert any("origen" in v or "snapshot" in v.lower() or v for v in vivos)
```

`... or v` es verdadera para cualquier cadena no vacía: la prueba sólo podía fallar con
lista vacía. Y el guion de A escribía `origen.txt` **dentro** del directorio de snapshots,
así que un `rglob` lo encontraba aunque la copia hubiera sido borrada. Dos fuentes
independientes de falso verde.

Corregida la prueba —se mira `SnapshotInfo.snapshot_path`, la copia concreta, y si el
archivo existe— **falla contra el producto real**:

```
deleted_count: 2
la retención de B borró el snapshot que la TX de A necesita:
copia=.../snapshots_compartidos/2026-11-29/b8aa610f3364468e_origen.txt
```

`cleanup_old_snapshots(days_old=0)` borra por antigüedad pura y **no consulta ninguna TX
abierta**. La garantía que el test afirmaba no está implementada.

**Decisión:** no se corrige en D-01. Exigiría que el gestor de snapshots conozca el estado
de las transacciones: es un cambio de diseño con otro write-set. El test queda
`xfail(strict=True)` —documenta la carencia, no la oculta, y si algún día se implementa
pasa a XPASS y obliga a promoverlo—.

**Consecuencia para la revisión:** la afirmación de R5 «el snapshot requerido por una TX
sobrevive a la retención de otro proceso» **no era cierta y queda retirada**. Lo que sí
está anclado es que los snapshots viven en un dominio propio, separado de la base de
coordinación (`test_el_wiring_productivo_pasa_un_directorio_de_snapshots_propio`).

---

## 3. REV-07: lo que el protocolo prometía de más

`docs/operations/d01_cutover_base_de_coordinacion.md` afirmaba que el programa
«bloquea el arranque mutante ante incertidumbre». Con REV-01, esa frase era falsa: el
programa no podía ver el estado del journal y por lo tanto no bloqueaba nada por esa vía.
El texto se corrige para no atribuir garantías que dependían de un inventario ciego.

---

## 4. Hallazgo propio: rastro en disco

No estaba en la auditoría. Abrir una base WAL con `mode=ro` deja un `-shm` de 32 KiB en el
directorio del operador, contra la promesa «sólo lectura, no deja rastro»:

```
tras crear:      ['journal.db']
tras inventariar: ['journal.db', 'journal.db-shm' (32768), 'journal.db-wal' (0)]
```

Se usa `immutable=1` **cuando no hay `-wal`** (no crea nada) y `mode=ro` **cuando lo hay**,
porque `immutable=1` ignora el WAL por contrato y leería un estado viejo: sería
reintroducir el fail-open de REV-01 por otra puerta. La corrección manda sobre la
prolijidad, y el caso con `-wal` vivo tiene test propio.

---

## 5. Método: TDD con constructores productivos

Regla que faltaba en R5: **las bases de los tests se crean con `OperationJournal` y
`DistributedLockManager`, nunca con DDL escrito a mano**. El helper de R5 ejecutaba
`CREATE TABLE operations`; por eso 27 tests pasaban sobre una tabla que no existe en el
producto: probaban que el código leía lo que el test había inventado.

Por hallazgo: RED funcional (falla observable), GREEN, y mutación.

| Mutante | Resultado |
|---|---|
| Reintroducir el SQL de R5 sobre `operations` con `except: return 0` | 2 failed |
| Contar leases sin mirar `expires_at` | 2 failed |
| Tabla requerida ausente ⇒ `return 0` | 1 failed |
| Quitar el sufijo de raíz homónima | 1 failed |
| Forzar siempre `immutable=1` | 1 failed |
| Agregar una 7.ª constante `.skyclaw_backups` sin clasificar | 1 failed |

---

## 6. Gates

| Gate | Resultado |
|---|---|
| Tests nuevos | **21 passed** (`tests/test_d01_r6_inventario_fiel_al_esquema.py`) |
| Ancla R5 | **25 passed, 2 xfailed** (`strict=True`) |
| `ruff check` (4 archivos) | All checks passed |
| `ruff format --check` (4 archivos) | 4 files already formatted |
| `mypy` | Success: no issues found in 2 source files |
| `bandit -r sky_claw/ scripts/ -ll` | Medium **0**, High **0** |
| Regresión de la suite | 348 fallos **preexistentes del sandbox**; los archivos de journal/bodyslide dan **22 failed / 146 passed idénticos** en baseline y rama |
| CI — verde | Lint (Ruff, ubuntu), Mypy py3.11 y py3.12, Security Scan, POSIX Core, **shards 1–4**, Main en verde |
| CI — rojo | **shards 5 y 6**, y por consecuencia `Tests (Pytest)` y `Tests / windows-latest` |
| Causa de los shards 5 y 6 | **NO IDENTIFICADA** — ver §8 |

> Nota sobre el Lint: en una corrida intermedia apareció rojo por dos `SIM102` en
> `sky_claw/local/frozen_runtime/clones.py`, archivo que esta rama no toca. La causa es de
> entorno: el repo fija `ruff==0.15.11` en `pyproject.toml` precisamente porque releases
> posteriores incorporan `SIM102` para `elif` con `if` anidado y reportan código
> preexistente. Con la versión pineada, `ruff check` y `ruff format --check` pasan sobre
> **todo el árbol** (1230 archivos ya formateados). Un `SIM105` real en mi test se corrigió
> con `contextlib.suppress`.

Ruff reporta 2 `SIM102` en `sky_claw/local/frozen_runtime/clones.py`, archivo que esta rama
**no toca**: preexistentes.

---

## 7. Lo que sigue sin estar certificado

- **Exclusión del binario viejo:** NO GARANTIZABLE (se mantiene de R5).
- **Retención de snapshots consciente de TX abiertas:** **no implementada** (§2).
- **Windows / rig MO2:** `NOT_EXECUTED`.
- **Suite completa:** `NOT_EXECUTED` en un entorno con dependencias GUI; el sandbox no
  puede colectar 62 módulos.
- **#1038:** riesgo residual, abierto.
- **#1041:** integrada en `main` e incorporada por merge; al integrarse esta rama debe
  re-ejecutarse el ancla sobre el árbol mergeado (R15).

**Ninguna de estas limitaciones se reinterpreta como terminalidad.**

---

## 8. Shards 5 y 6: lo que se sabe y lo que no

**Siguen en rojo, también después de la remediación.** No se presenta esto como resuelto.

Lo que **sí** está establecido:

- El paso que falla es `Run test shard` (`exit code 1`), no la instalación ni el checkout.
  Obtenido por API (`actions/jobs/<id>`); el detalle del log **no es accesible** desde este
  entorno (los intentos de `--log`, `…/logs` y `run download` fallan con
  `SSL_ERROR_SYSCALL`/EOF).
- La matriz de shards corre en **`windows-latest`**, no en Linux. Esto invalida como prueba
  toda reproducción local: los grupos de fallo que aparecen en Linux
  (`bodyslide_*`, `gui_*`, `runtime_vault_quiescence`) dan **conteos idénticos en baseline y
  rama** (16/20 y 9/49), es decir, son de plataforma.
- El shard 5 reproducido en local (`SKYCLAW_SHARD=5/6`) y diferenciado por ID contra
  `origin/main` deja **25 fallos "sólo rama"** que, comprobados uno por uno, son no
  determinismo del reparto: todos reproducen idénticos en baseline al correrlos aislados.

Lo que **no** está establecido:

- **Cuál es el test que falla y por qué.** `NOT_IDENTIFIED`.
- **Que el rojo sea preexistente en el árbol actual.** El diagnóstico por control (PR #1044:
  `commit-tree` sobre el árbol de `e388d328`, cero contenido) demostró que los 6 shards
  pasaban **sin D-01** sobre esa base. Ese control es anterior al merge de `#1041`/`#1042`
  en esta rama; **no se repitió sobre `105d0722`**, porque eso exigiría crear otra rama y
  esta sesión está limitada a una. Por lo tanto: el control es evidencia fuerte de que el
  defecto lo introduce D-01, y **no** es evidencia de que los shards fallen por el merge.

**Lo que no se hace:** re-ejecutar hasta que pase, ni declarar el rojo "flaky" sin medida.
Un shard rojo es un gate en rojo.

## 9. Dictamen

`D01_R6_READY_FOR_INDEPENDENT_REVIEW`

Los cinco bloqueantes verificables están corregidos con RED→GREEN→mutación; REV-03 destapó
un defecto nuevo que se declara y **no** se corrige por estar fuera de alcance; REV-07 está
corregido en el documento. El PR **permanece en Draft** y con un gate de CI en rojo cuya
causa no se identifica desde este entorno. Revisión independiente necesaria.

---

# R7 — Integración local (integrador único)

**Base:** Arena R6 `802aa68bfac09d0f707c664a571d9aa69c9f31f0` + `git merge origin/main --no-ff`
(`d5aac181d55505f60ee864e12eb55c0a5e231794`) ⇒ merge `ddc0e1b`. Merge sin marcadores; la
auditoría semántica del árbol mergeado está en §R7.4. Entorno: Linux, Python 3.11.18, `HOME`
desechable por proceso y `SKYCLAW_ISOLATED=1`; **ninguna base real** se abrió.

## R7.1 Causa del CI rojo de R6 (cerrada con log del SHA exacto)

Logs de los jobs del run `46277420893` sobre `802aa68b`:

| Job (windows-latest) | Resultado | Fallo |
|---|---|---|
| Shard 5/6 | 1 failed / 3714 passed | `test_borrado_recursivo::test_la_enumeracion_cubre_a_todo_el_que_mide_arboles` (`legacy_state.py` mide un árbol sin declarar política de enlaces) |
| Shard 6/6 | 2 failed / 4279 passed | `test_db_connection_invariant::test_conexiones_directas_por_modulo_estan_congeladas` (`legacy_state.py` sin registrar) y `test_estado_ooda::test_toda_guia_de_operaciones_esta_en_el_indice_de_su_carpeta` (guía sin índice) |
| Tests / windows-latest, Tests (Pytest) | agregadores | «Test shards failed» |

A1 reprodujo las tres sobre Arena+main. Se corrigen **por decisión explícita**, sin relajar
ninguna ancla: la medición de `snapshots/` pasa a la primitiva link-aware
(`tamano_de_arbol_propio`) y se declara en el censo; las dos conexiones SQLite de solo lectura
de bases legadas se registran con su justificación; la guía se indexa.

## R7.2 Defectos corregidos (RED → GREEN → mutante)

| ID | Defecto en R6 | Corrección | Test RED (nació rojo) |
|---|---|---|---|
| COMPLETED | `_ENTRADAS_CERRADAS` omitía `completed`: todo journal sano con TX confirmada quedaba en HOLD | cerradas = enum − {`started`} | `test_r7_entrada_completed_de_tx_confirmada_no_bloquea` (TX y entrada por `log_operation` productivo) |
| C6 receipts | `stale_pending_sweep_receipts` no se leía: TX barrida con receipt `unresolved` ⇒ `OK` | contrato `_CONTRATO_JOURNAL` derivado de `SweepReceiptState` | `test_r7_receipt_de_sweep_sin_resolver_bloquea` (receipt producido por el sweep productivo) |
| C6 handoffs | `deployment_handoffs` activos no bloqueaban | cerrados = enum − `HANDOFF_STATES_ACTIVOS` | `test_r7_handoff_activo_bloquea_y_terminal_no` (enumera los 5 estados) |
| Esquema | sin tablas auxiliares ⇒ `OK` | ausencia ⇒ `ILEGIBLE` (el binario previo las crea desde #493) | `test_r7_journal_sin_tablas_auxiliares_no_admite` |
| Datos | `expires_at` `NULL`/texto ⇒ `TypeError`/`ValueError` sin capturar (rompía el arranque); `NaN`/`inf` mal clasificados | `_DatoInvalidoError` ⇒ `ILEGIBLE` | `test_r7_vencimiento_invalido_no_admite_ni_revienta[null,nan,inf,texto]` |
| H3 URI | `file:{ruta}?mode=ro` truncaba en `#`/`?` y decodificaba `%xx` | `_uri_solo_lectura`: `quote(..., safe="/:")`, POSIX/unidad/UNC | `test_r7_uri_canonica_lee_la_base_correcta[#,%,?]` |
| Presencia | `Path.exists()` traga `PermissionError` en 3.14 ⇒ raíz «ausente» admitida | `_presente`: sólo inexistencia es ausencia; el resto propaga y bloquea | `test_r7_raiz_que_no_se_puede_examinar_no_es_ausente`, `test_r7_presencia_con_semantica_314_no_lee_ausencia` |
| TOCTOU | rama `immutable=1` sin detección de escritura concurrente | una transacción de lectura + firma pre/post (tamaño, mtime, inodo, `-wal`) ⇒ `ILEGIBLE` si cambia | `test_r7_base_que_cambia_durante_el_inventario_no_admite` |
| C4 raíces | `[0]` de `legacy_staging_roots()`; dedup por `resolve()` | unión completa; dedup por `(st_dev, st_ino)` | `test_r7_raices_declaradas_no_usan_solo_la_primera`, `test_r7_dedup_por_identidad_fisica` |
| C2 declaración | las raíces extra sólo existían como argumento: el arranque nunca las veía | `d01_cutover.json` (esquema cerrado v1) bajo `runtime_state_dir`, unión atómica sin pérdida; inválido ⇒ bloquea | `test_r7_raiz_declarada_persiste_entre_arranques`, `test_r7_declarar_no_pierde_raices_previas`, `test_r7_declaracion_invalida_bloquea[5 casos]` |
| C5 backup | sufijo por orden (contenido cruzado al invertir la lista) y `sqlite3.connect(destino)` sobrescribía | etiqueta por identidad; reserva `O_CREAT\|O_EXCL`; copia idéntica reconocida; `integrity_check` + huella lógica | `test_r7_etiqueta_de_raiz_no_depende_del_orden`, `test_r7_backup_nunca_sobrescribe_un_destino_ajeno`, `test_r7_backups_concurrentes_tienen_un_solo_ganador` |
| Py 3.13 | `@classmethod` duplicado en `legacy_staging_roots_declaradas` (el encadenamiento se eliminó en 3.13; el proyecto declara `>=3.11`) | decorador único | cubierto por los tests de raíces |

**Mutantes (16/16 muertos, cada uno con su ancla verificada antes de aplicarse):** COMPLETED
abierto; URI cruda; `exists()`; vencimiento sin validar; receipts y handoffs fuera del contrato;
reserva sin `O_EXCL`; etiqueta por nombre; sin firma pre/post; declaración inválida tratada como
vacía; raíces `[0]`; declaración no leída al arrancar; base relativa en el agente
(`_LOCK_STAGING_DIR`); base relativa en el supervisor; dedup sin identidad física; medición con
`rglob` crudo. M3 (`exists()`) sobrevivía en 3.11 —el intérprete de CI propaga el
`PermissionError`— y quedó muerto al agregar el test con la semántica de 3.14.

## R7.3 Pruebas de proceso y wiring productivo

- **Wiring GUI ↔ agente** (`test_wiring_productivo_gui_y_agente_comparten_autoridad_con_cwd_distinto`):
  dos procesos OS con `cwd` distinto; A resuelve la base con `supervisor._base_de_coordinacion()`,
  B con `app_context._LOCK_STAGING_DIR`. Misma base física (`samefile`), sólo A entra, B recibe
  `LockAcquisitionError`. Los mutantes M13/M14 (base relativa en cualquiera de los dos) lo matan.
- **Censo enumerado** (`test_r7_censo_de_constructores_de_coordinacion_congelado`): todo
  constructor productivo de `DistributedLockManager`/`OperationJournal`/factory, por AST e
  igualdad literal. Tras el merge con main (Synthesis #1045, LOOT #1054) no apareció ningún
  constructor nuevo: Synthesis/LOD/BodySlide jobs operan a través del dispatcher del supervisor.
- **Guardrail 1** (`test_r7_primer_arranque_cierre_y_readmision`): admisión → construcción
  productiva de journal y locks → TX y lease → cierre → segunda admisión `admisible`.
- **Subprocesos**: `_esperar_y_cosechar` termina y cosecha a todo hijo sobreviviente (hilo de
  CodeRabbit sobre `test_d01_r5...:253`).

## R7.4 Adjudicaciones

**A5 / REV-03 — preexistente, D-01 no lo amplía.** `test_r7_rollback_cross_cwd_restaura_byte_exacto_desde_el_journal_compartido`:
A (cwd_a) toma snapshot con el wiring productivo, registra la operación en el journal compartido,
muta el archivo y **muere con `os._exit`** (muerte abrupta, no excepción); B (cwd_b, otra raíz
de snapshots) deshace la entrada: restauración byte-exacta y SHA-256 igual, porque el journal
guarda la ruta absoluta del snapshot y `restore_snapshot` no exige contención en su directorio.
La retención productiva usa `days_old=30` (> 24 h del sweep). El `xfail(strict=True)` de
retención **sigue abierto**: documenta la deuda de `cleanup_old_snapshots`/`_enforce_size_limit`,
que no consultan TX abiertas, y no se cuenta como garantía. Sin cambios en `snapshot_manager.py`.

**R-A — sweep por antigüedad sobre el journal compartido: 🟡, fuera de D-01.**
`sweep_stale_pending` (en cada `OperationJournal.open()`) pasa a `rolled_back` toda TX `pending`
de más de 24 h sin verificar que su dueño esté muerto. D-01 amplía su alcance de «mismo `cwd`» a
«todas las instancias». Se verificó la mitad garantizada (una TX reciente de otro proceso no se
toca: `test_r7_el_sweep_de_otro_proceso_no_terminaliza_una_tx_reciente`). El disparador exige
una TX viva de más de 24 h (las aprobaciones HITL tienen timeout). La mitigación —titular/lease
en la TX— cambia el esquema del journal (contratos #140/#1016/#493) y queda fuera del write-set.
Documentado en el protocolo §8 y **agregado como condición del gate NGIO** (misma clase que B4).

**Hilos vigentes de #1043 (8):**

| Hilo | Adjudicación |
|---|---|
| doc §2 inventariar todas las raíces | corregido (declaración persistida, §2 del protocolo) |
| doc §2 `mode=ro` puede crear `-wal`/`-shm` | corregido (se retira la promesa y se describe el efecto) |
| doc §3 el backup no incluye `snapshots/` | corregido (explícito + paso aparte) |
| doc §7 revertir el binario exige reconciliar | corregido |
| `legacy_state.py:280` `exists()` en 3.14 | corregido (`_presente`) |
| `test_d01_r5...:253` cosechar subprocesos | corregido |
| `supervisor.py:361` sweep cross-proceso | **R-A**, diferido y documentado (fuera del write-set) |
| `app_context.py:1473` admisión síncrona en el event loop | corregido con autorización del propietario (extensión del write-set): `run_off_loop` (hilo daemon, no `to_thread`, #337) + revalidación de época al volver. RED→GREEN: `test_r7_la_admision_del_arranque_corre_fuera_del_event_loop`, `test_r7_stop_durante_la_admision_invalida_el_arranque`. Mutante «admisión síncrona» muerto; mutante «sin revalidar la época» **equivalente** (el `_assert_startup_current()` previo a la operación ya cancela): la revalidación es defensa en profundidad |

**Write-set efectivo:** los 10 archivos aprobados + 2 anclas de test
(`test_db_transaction_openers_invariant.py`, `test_dyndolod_handoff_durable.py`, ver §R7.5) +
`sky_claw/app_context.py` (admisión fuera del loop, autorizado por el propietario).
`test_app_context_hitl_notify.py` es inestable en combinación también en `main` (falla un test
distinto en cada corrida, sin D-01): preexistente.
Sin cambios en B4/NGIO, Stage9, `native_parallax` ni `snapshot_manager.py`.

## R7.5 Gates

Todo en Linux, Python 3.11.18, `HOME` desechable por proceso, `SKYCLAW_ISOLATED=1`.

| Gate | Resultado |
|---|---|
| `ruff check sky_claw/ scripts/ tests/` (0.15.11) | All checks passed |
| `ruff format --check sky_claw/ scripts/ tests/` | 1240 files already formatted |
| `mypy --platform win32 sky_claw/ scripts/` | Success: no issues found in 494 source files |
| `mypy sky_claw/ scripts/` en Linux | 694 errores, **todos** en módulos Windows-only (`runtime_vault/*`, `*_windows.py`); ninguno en archivos de D-01 |
| Suites D-01 (`test_d01_r5…`, `test_d01_r6…`) | GREEN; los 2 `xfail(strict=True)` de retención siguen siendo XFAIL (no cuentan como garantía) |
| Anclas del CI rojo de R6 (3) | GREEN |
| Mutantes | 16/16 muertos |

**Suite completa (6 shards con `scripts.ci_particion`, `--continue-on-collection-errors`):**
233 node IDs fallan y 1 módulo no colecta en Linux
(`test_runtime_vault_operator_verifier.py`, `ImportError` Windows-only). **Regresión
diferencial por node ID** —la misma lista corrida en `main` `d5aac181` y en R7, mismo entorno—:
229 fallan igual en `main` (plataforma Linux / rig: rutas bajo `gettempdir()`, frozen runtime,
runtime_vault), 2 pasan aislados en ambos árboles (dependen del contexto del shard, no de R7) y
**2 eran exclusivos de R7**, ambos anclas de censo que detectaron el código nuevo:

- `test_db_transaction_openers_invariant::test_abridores_explicitos_estan_congelados` — el
  `BEGIN` diferido de `inspeccionar_base`. Registrado con su decisión: la conexión es
  `mode=ro`/`immutable` y no puede promoverse a escritura (no existe la ventana BUSY_SNAPSHOT).
- `test_dyndolod_handoff_durable::test_los_escritores_de_la_tabla_deployment_handoffs_estan_congelados`
  — el literal del nombre de la tabla en el contrato de lectura. Registrado como **no escritor**
  (conexión de solo lectura, conexiones congeladas en el otro censo).

Estas dos anclas son tests fuera del write-set de 10: es la **única extensión** (2 archivos de
test, decisión explícita en cada uno; ningún archivo productivo adicional).

Shard 6 terminó con `LIFECYCLE FAIL-FAST` (3 hilos `aiosqlite` sin cerrar). Los tests de D-01
corren en el shard 4, que no lo presentó; la comparación con el shard 6 de `main` está en
§R7.5.1.

**Lo que esta tabla NO es:** CI Windows. Los shards windows-latest del SHA publicado son el gate
que falta.

### R7.5.1 `LIFECYCLE FAIL-FAST` del shard 6

**Preexistente en `main`, no lo introduce R7.** La partición por duración difiere entre los dos
árboles, así que se corrió la MISMA lista de 118 archivos del shard 6 de R7 en `main` `d5aac181`
y en R7, mismo entorno: ambos `10 failed, 3756 passed, 89 skipped` y el mismo
`[LIFECYCLE FAIL-FAST] 3 hilo(s) non-daemon` (`_connection_worker_thread` de aiosqlite),
exit 3. Ninguno de esos archivos es de D-01.

### R7.5.2 Ronda 2 — CI de `1aaa06d2` y revisión de CodeRabbit

**CI Windows de `1aaa06d2`:** shards 1–5 verdes; shard 6/6 rojo por un solo caso
(`test_r7_uri_canonica_lee_la_base_correcta[con?pregunta]`, WinError 123: `?` no es un carácter
de ruta válido en Windows, así que allí la ruta —y el defecto— no pueden existir). Se marca
`skipif(os.name == "nt")` con esa razón; `#`, `%` y espacio pasan en Windows. **Security Scan**
rojo por bandit B608 (consulta compuesta con f-string): las consultas del contrato pasan a ser
literales completos; `bandit -r sky_claw/ scripts/ -ll` exit 0.

**Hallazgos nuevos de CodeRabbit, verificados contra el código y corregidos (RED→GREEN):**

| Hallazgo | Corrección | Test (nació rojo) | Mutante |
|---|---|---|---|
| `_presente` trataba `NotADirectoryError` como ausencia: `.skyclaw_backups` como ARCHIVO ⇒ bases «ausentes» ⇒ admitido | sólo `FileNotFoundError` es ausencia | `test_r7_raiz_que_es_un_archivo_no_se_admite` | M17 muerto |
| `declarar_raices_legadas` era lectura-modificación-escritura: dos declaraciones concurrentes podían perder una raíz | un archivo por raíz (`d01_cutover/<huella>.json`, `os.replace`): sin RMW no hay pérdida posible; nombre ≠ huella o entrada ajena ⇒ bloquea | `test_r7_declaraciones_concurrentes_no_pierden_raices` (+ 7 casos inválidos, idempotencia) | M18 muerto |
| inventario colgado ⇒ `stop()` colgado detrás del `_lifecycle_lock` | la espera de la admisión sondea la época (`_esperar_admision_del_cutover`) y cancela sin construir nada | `test_r7_stop_no_queda_colgado_si_la_admision_no_vuelve` | M19 muerto |
| lanzamiento de subprocesos fuera del `finally` | `_hijos_cosechados()` | — (higiene de test) | — |
| R-A probado intra-proceso | ahora DOS procesos OS con `cwd` distinto y wiring productivo | `test_r7_el_sweep_de_otro_proceso_no_terminaliza_una_tx_reciente` | M20 (sweep sin guarda de antigüedad) muerto |
| retención sin comparar bytes | el oráculo compara SHA-256 de la copia con el origen | (sigue `xfail(strict=True)`) | — |

**CI Windows de `d382ab83` (ronda 3):** shards 1, 2, 5 y 6 verdes y Security Scan verde. Dos rojos:
- shard 3/6: `test_r7_raiz_que_es_un_archivo_no_se_admite` — **defecto real de Windows**: allí el
  stat de `archivo/locks.db` da `FileNotFoundError` (ERROR_PATH_NOT_FOUND), no
  `NotADirectoryError`, así que la raíz-archivo se seguía admitiendo. Corrección independiente de
  la plataforma: `inventariar_raiz` exige que una raíz presente sea directorio. Test que reproduce
  la semántica de Windows en cualquier plataforma:
  `test_r7_raiz_archivo_con_semantica_windows_no_se_admite` (mutante sin la exigencia: muerto).
- shard 4/6: ancla `test_las_esperas_del_ciclo_de_vida_del_appcontext_son_red_de_emergencia` —
  `test_d01_r5…` pasó a envolver el ciclo de vida del `AppContext`; se registra en
  `_CICLO_DE_VIDA_ARCHIVOS` (esperas de 15–35 s, ≥ 5 s). Antes del push se corrieron TODOS los
  tests `*invariant*` del repo: 625 passed.

**Mutantes totales: 21/21 muertos** (más el equivalente declarado de la revalidación de época).

**Preexistente, fuera de alcance:** `tests/test_app_context_arc01_arc03.py` deja 3 conexiones
`aiosqlite` sin cerrar **también en `main` `d5aac181`** corrido solo (`[LIFECYCLE FAIL-FAST] 3
hilo(s)`). Según qué tests corran antes, el GC las destruye dentro de
`test_cold_boot_con_key_cae_a_local_only_si_enriquecimiento_falla_total` y pytest le atribuye los
`ResourceWarning`. Los tests de D-01 corren limpios con `-X dev -W error::ResourceWarning`.

### R7.5.3 Estado final de CI y regresión (head `885db4e5`)

- **CI de GitHub:** shards 1–6 de windows-latest, Security Scan, Lint (Ruff), Type Check (Mypy
  3.11/3.12), POSIX Core y CodeQL **verdes**.
- **Suite completa Linux (6 shards):** el conjunto de node IDs que fallan en Linux es el mismo
  que en `main` (plataforma/rig), salvo un caso que cambia de test en cada partición:
  `test_ci_particion::…total_de_shards_distinto` falló por *unraisable* `ResourceWarning` de 3
  conexiones `aiosqlite` sin cerrar; pasa aislado y con el plugin de partición en ambos árboles.
  Es la fuga **preexistente** de `test_app_context_arc01_arc03.py` (§R7.5.2), que el GC le
  atribuye al test que esté corriendo. Ningún test de esa familia filtra solo; la fuga aparece por
  interacción dentro del archivo también en `main`. 🟡 Fuera del alcance de D-01: arreglarla es
  tocar tests de AppContext que este PR no cambia; queda registrada para un PR propio.

### R7.5.4 Ronda 4 — revisión de Codex al pasar a *ready* (`885db4e5`)

**P1 confirmado (hermano omitido):** la GUI construye `SupervisorAgent` DENTRO de
`async _bootstrap()` (`sky_claw/app/gui/_bootloader.py`), y su `_init_rollback_components`
evaluaba la admisión síncrona: el arreglo de `AppContext` (ronda 1) no cubría a su hermano, y un
inventario lento o colgado congelaba el event loop de NiceGUI.

**Por qué la compuerta NO se movió a `start()`:** `OperationJournal` abre su base de forma
perezosa (`_ensure_connected` → `open()`); con la admisión diferida, un uso anterior a `start()`
(o posterior a un `start()` fallido) escribiría sin ella. Se conserva el invariante «no se
construyen componentes de rollback sin admisión» y se elimina el bloqueo así:

- el llamador async evalúa con `run_off_loop` y entrega `admision_del_cutover` al ctor;
- el ctor sólo acepta una `AdmisionCutover` (otro objeto ⇒ `TypeError`) y llama `exigir()`;
- sin admisión entregada (llamador síncrono) evalúa como antes.

Tests (nacieron rojos): `test_r7_el_supervisor_acepta_una_admision_ya_evaluada_sin_reevaluar`,
`…_rechaza_una_admision_no_admisible_sin_construir`, `…_rechaza_una_admision_que_no_es_tal` y el
censo AST `test_r7_toda_construccion_async_del_supervisor_entrega_la_admision` (hoy sólo
`_bootloader._bootstrap`; uno nuevo lo rompe). Mutantes muertos: bootloader sin entregar la
admisión, ctor que la ignora, ctor sin chequeo de tipo. El ancla
`test_no_pasa_self_como_service_locator` exigió leer el atributo directo (sin `getattr(self, …)`).
Regresión: 65 archivos que tocan `SupervisorAgent`/bootloader + todos los `*invariant*`: sólo el
artefacto conocido de `HOME` bajo `/tmp` (`test_dyndolod_workspace`, también rojo en `main`).

**Write-set:** se suma `sky_claw/app/gui/_bootloader.py` (autorizado: hermano del mismo defecto).
Qodo (Revisor Adversarial y Regression & Test Oracle) terminó `success` sobre `885db4e5`.

### R7.5.5 Ronda 5 — revisión completa de CodeRabbit y Qodo al pasar a *ready*

24 hilos nuevos. Triage contra el código (`CLAIM → EXTRACT → DOUBT → RECONCILE`):

**Corregidos (RED→GREEN, mutante muerto en cada uno):**

| Hallazgo | Corrección | Test |
|---|---|---|
| `journal.db-wal` sin `journal.db` ⇒ `AUSENTE` (puede contener commits) | ⇒ `ILEGIBLE` | `test_r7_wal_sin_base_no_es_ausente` |
| raíz que es un enlace roto (unidad desmontada) ⇒ ausente | `lstat` distingue el enlace roto ⇒ bloquea | `test_r7_raiz_que_es_un_enlace_roto_no_es_ausente` |
| ruta POSIX con bytes no UTF-8 ⇒ `UnicodeEncodeError` sin clasificar | `quote(..., errors="surrogateescape")` (bytes originales) | `test_r7_ruta_con_bytes_no_utf8_se_clasifica_sin_reventar` |
| copia reutilizada validada sólo por huella lógica | además `integrity_check` | `test_r7_copia_reutilizada_se_valida_con_integrity_check` |
| admisión terminada + `stop()` antes de leerla ⇒ el arranque se registraba como dueño | la época se mira también con la admisión ya completa | `test_r7_stop_entre_el_fin_de_la_admision_y_su_lectura_invalida_el_arranque` |

**Oráculos endurecidos:** el XFAIL de retención queda acotado a `_SnapshotDeLaTxBorradoError`
(un hijo que no importa o un timeout ya no cuentan como «el defecto documentado»); el censo de
constructores verifica además el ARGUMENTO de base de cada sitio (mutante: lock del
ToolsInstaller a `.skyclaw_backups/locks.db` ⇒ muerto); el test REV-04 pone lo pendiente en la
raíz HISTÓRICA; guarda de symlink en Windows; el test de backups concurrentes exige un éxito
íntegro y que ambos workers terminen.

**Diferidos 🟡 (decisión del propietario, documentados):**
- *Rollback cruzado entre instalaciones* (**cerrado en §R7.5.11**): con el journal por usuario, dos instalaciones de MO2 del
  mismo usuario comparten `journal.db`; `undo_last_operation(agent_id)` podría elegir una entrada
  de la otra instalación. Mitigación = particionar el journal por instalación (cambio de esquema y
  de contrato de rollback). Misma familia que R-A; condición del gate NGIO.
- `snapshots/` como junction reporta 0 en el inventario (informativo; no decide la admisión).
- Test de retención que registre el snapshot en una TX del journal (se ajusta cuando se corrija
  la retención).

**Descartados 🟢 con evidencia:** interfaz parcial de `_BaseDeCoordinacionDurable` (sus únicos
usos son `mkdir` y `/`); pragmas WAL en el destino del backup (no es base primaria); raíces sólo
del `cwd` (cubierto por `d01_cutover/`); rutas que difieren sólo en mayúsculas (fail-closed: `O_EXCL`
rechaza el destino y un stat fallido bloquea igual); hilo daemon abandonado (lectura, #337);
`PathValidator` (resuelve sus raíces en la construcción, igual que `FileSnapshotManager`).

### R7.5.6 Ronda 6 — hermanos señalados sobre `f9fbc4ff` (CI de ese head: 25/0 verde)

| Hallazgo | Corrección | Test (nació rojo) / mutante |
|---|---|---|
| ancestro de la raíz como enlace roto ⇒ «ausente» | `_presente` recorre los ancestros con `lstat`/`stat` | `test_r7_ancestro_enlace_roto_no_es_ausente` (+ control de ausencia genuina) / muerto |
| `_etiqueta_de_raiz` con bytes no UTF-8 ⇒ `UnicodeEncodeError` | `surrogateescape`, como la URI | `test_r7_preservar_raiz_con_bytes_no_utf8` / muerto |
| `st_ino == 0` (FAT/exFAT, recursos de red en Windows) fusionaba raíces distintas ⇒ una sin inventariar | con inodo 0 la clave es la ruta | `test_r7_dedup_no_fusiona_raices_si_el_fs_no_da_inodo` / muerto |
| clave de respaldo con `normcase` fusionaba `Foo`/`foo` inexaminables | clave sin `normcase` | `test_r7_raices_inexaminables_que_solo_difieren_en_mayusculas_no_se_fusionan` / muerto |
| censo de argumentos sólo en 2 de 5 dominios | cubre los 5 (base y su origen dentro de la función) | un mutante por dominio / muertos |
| XFAIL aceptaba `sobrevivio` ausente o no booleano; test de concurrencia no exigía la misma copia | sólo `False` es el defecto; éxitos idénticos | — |

### R7.5.7 Rig Windows sobre `ffcaafc2` — hermano en la capa de declaración (R2c)

El rig en Windows real (`G:\SkyClaw_R0_Rig_G\d01_lab`, NTFS, CPython 3.11.9) certificó
R1a–e (inventario, backup doble idempotente, caso negativo con TX pendiente y readmisión)
y la suite D-01 (97 passed, 7 skipped, 2 xfailed). R2c **falló**: `_huella` de
`cutover_admission.py` aplicaba `normcase`, así que `Foo` y `foo` compartían
`<huella>.json` y la segunda declaración reemplazaba a la primera. Es el hermano del fix
de `_identidad_fisica` de R7.5.6, que no se aplicó a toda la familia. La propiedad que se
ancla ahora es: *ninguna clave de identidad de raíz del cutover pasa por `normcase`*. La
familia tiene tres miembros: dedup de `config.py` (ya cubierto), huella de la declaración
y etiqueta del backup, que tenía el mismo defecto (dos raíces `Foo`/`foo` compartían
destino; fallaba cerrado con `DestinoDeBackupOcupadoError`, sin pérdida). El test en rojo
destapó un hermano más: declarar una raíz con bytes no UTF-8 lanzaba `UnicodeEncodeError`.

- **Corrección:** huella y etiqueta sobre la ruta exacta con `surrogateescape`. Los nombres
  legados con `normcase` se aceptan sólo al leer (`_huella_legada`), para no bloquear el
  arranque de quien ya declaró con `ffcaafc2`.
- **Tests:** `test_rig_declaraciones_que_solo_difieren_en_mayusculas_persisten_las_dos`,
  `test_rig_etiqueta_de_backup_distingue_mayusculas` y `test_rig_declarar_raiz_con_bytes_no_utf8`
  (rojos antes del fix), y `test_rig_declaracion_con_nombre_legado_normcase_sigue_siendo_valida`
  (mutante «sin aceptación legada» muerto).
- **Sigue sin verificar en el rig:** R2a (`setCaseSensitiveInfo` necesita elevación) y R3
  (concurrencia GUI + agente: hacen falta LOOT standalone, MO2 abierto por el operador y una
  copia autorizada).

### R7.5.8 Rig Windows sobre `bf2ee9f6` — R0, R2 y R3 certificados

Rig en Windows real (`G:\SkyClaw_R0_Rig_G\d01_lab`, NTFS, CPython 3.11.9, Windows 10 19045) sobre
`bf2ee9f6` (#1064), descendiente de `923e9e21` (#1055) y `7bd38313` (#1056). Dos corridas del
2026-12-03; informes y evidencia fuera del repo, en la máquina del operador
(`INFORME_D01_R3.md`, `INFORME_D01_R3b.md`). Suite D-01 en cada corrida: 102 passed, 8 skipped,
2 xfailed (REV-03). Manifiestos de juego, MO2 y LOOT idénticos antes y después.

- **R0 (declaración legada):** el `.json` con nombre `normcase` escrito por `ffcaafc2` se lee y la
  admisión da OK. Verifica en Windows la compatibilidad de lectura de #1055.
- **R2 (NTFS sensible a mayúsculas, `setCaseSensitiveInfo` elevado):** `Foo` y `foo` persisten como
  dos declaraciones; la admisión bloquea sólo por `Foo` (TX pendiente) y retirar `Foo` deja `foo`.
  R2e (opcional): el deny sobre la carpeta no impide atravesarla, así que el bloqueo fue por la TX
  pendiente y no por falta de permiso; el caso sin permiso queda cubierto por los tests.
- **R3 (GUI + agente desde cwd distintos):** el agente se armó con `AsyncToolRegistry` sin LLM.
  GUI primero: el agente espera el lock. Agente primero: la GUI es rechazada por `lock_contention`
  sin lanzar LOOT ni abrir TX. Máximo un `LOOT.exe` vivo, journal 7 `committed` / 0 `PENDING`,
  ningún `locks.db` en los cwd. La base del rig coincide con la de producción
  (`_BaseDeCoordinacionDurable` en `app_context.py`).

Hallazgos del rig, revisados contra el código:

- **H3** (`files_touched` en el `%LOCALAPPDATA%` del host): artefacto del arnés, que usó un
  `LOOTRunner` directo. Producción construye siempre `BrokeredLootRunner` o `VfsRequiredLootRunner`
  y resuelve con `solo_perfil=True`.
- **H1** (preflight de LOOT amarillo en la GUI): preexistente y ajeno a D-01; queda 🟡 en
  `pending_ooda_status.md`.
- **H2** (el worker congelado no arranca desde `E:` y sí desde `G:`): `NO_VERIFICADO`; falta el
  sistema de archivos de `E:`.

### R7.5.9 R-A cerrado — el sweep no terminaliza la TX de un dueño vivo

`transactions` gana `owner_pid` y `owner_create_time` (migración idempotente dentro del boundary
de `open()`, en las dos ramas). Los dos `INSERT` de `begin_transaction` usan un único literal
que registra el dueño. `sweep_stale_pending` elige candidatas por antigüedad y descarta las de
dueño vivo o no verificable, con la regla de `proceso_dueno_sigue_vivo` (movida a
`sky_claw/app/core/vida_de_proceso.py`; el broker la reexporta). Las filas sin dueño (previas a
R-A) se barren como antes.

- **Propiedad:** *una TX `pending` sólo es huérfana si su proceso dueño ya no existe*.
- **Anclas:** `tests/test_journal_sweep_dueno_vivo.py`. Dos procesos OS: B arranca con A vivo
  y no toca su TX de 48 h; C arranca con A muerto y la barre. Censo de `INSERT INTO
  transactions` congelado.
- **Tests existentes:** los que simulaban una «sesión anterior caída» con una TX del propio
  proceso ahora marcan además el dueño como muerto (`owner_create_time = -1`).

### R7.5.10 REV-03 cerrado

La retención de snapshots ya no borra material dentro de la ventana de TX viva (6 h, el mismo
umbral del sweep). Los tres caminos que borran consultan `en_ventana_de_tx`, y un censo AST lo
congela. El test de dos procesos dejó de ser `xfail(strict=True)`. Mutante (ventana desactivada):
8 tests fallan.

### R7.5.11 Selección por agente acotada a la instalación

Con el journal compartido, `get_last_operation(agent_id)` podía devolver la fila de otra
instalación. Se resolvió acotando la selección en vez de particionar el esquema:
`get_last_operation(..., bajo_raiz=...)` sólo cuenta operaciones cuyo `target_path` o algún
`metadata.files_touched` está bajo esa raíz (comparación por componentes, `Default2` no está bajo
`Default`). El único consumidor productivo, el guard Stage 5→8 de grass, la acota al perfil de
origen de su instalación (`data_root/profiles/<source_profile>`) y ahora resuelve las dependencias
antes del guard. `undo_last_operation` y `execute_rollback` no tienen consumidor productivo; el
censo AST de `tests/test_seleccion_por_instalacion.py` congela eso y exige `bajo_raiz` en toda
llamada nueva a `get_last_operation`.

Diferido 🟡 (previo, de LOOT): sin raíz de instancia, `LootSortingService._ensure_load_order_resolver`
usa el perfil `Default` aunque el activo sea otro. En ese entorno, el sort deja evidencia bajo un perfil
distinto del que el guard de grass exige, y el guard bloquea (fail-closed; el escape es `force_stage_guard`).
La corrección corresponde al resolver de LOOT, no a este cambio.

### R7.5.12 Rig Windows R8 sobre `251f35f` — R-A, REV-03 y selección por instalación

Rig en Windows real (`G:\SkyClaw_R0_Rig_G\d01_lab\r8`, NTFS, CPython 3.11.9, Windows 10 19045,
sesión no elevada) sobre `251f35f` (#1073), que tiene como ancestros a #1069 (R-A) y #1072 (REV-03).
Corrida del 2026-12-04. El informe y la evidencia quedan en la máquina del operador
(`INFORME_D01_R8.md`). Los manifiestos de juego, MO2 y LOOT son idénticos antes y después, y
coinciden con los de R7.5.8.

- **P0 (suites):** 271 passed y 2 skipped, sin `xfail`. Los dos skips son del entorno: `chmod 000`
  no niega lectura en Windows, y crear symlinks exige privilegio (WinError 1314).
- **P1 (R-A, tres procesos del sistema operativo):** la TX de 7 h con dueño vivo no se barre
  (0 receipts); muerto el dueño, pasa a `rolled_back` con su receipt. Como control, la TX de 1 h
  con dueño muerto no se toca.
- **P2 (REV-03):** los tres caminos que borran conservan la carpeta de hoy y borran la de hace
  3 días. A las 22:25 UTC la de ayer se borra, como corresponde: la ventana arranca en la fecha de
  (ahora − 6 h). El borde de las 05:00/07:00 UTC se verificó sobre `en_ventana_de_tx`.
- **P3 (#1073):** cada instalación ve su propia operación y sin `bajo_raiz` aparece la más nueva.
  `Default2` no cae bajo `Default`. Una ruta con mayúsculas distintas sí coincide por `normcase`:
  es el caso que CI Linux no cubre.
- **P4 (datos de H2, solo lectura):** `E:` y `G:` son NTFS con clúster de 4 KiB, así que el tipo
  de sistema de archivos no explica H2. `fsutil` (volumeinfo, 8dot3name) necesita elevación:
  `NO_VERIFICADO`.

### R7.5.13 Forense F0 de las raíces legadas (R1–R4) — conciliado contra el código

Con autorización expresa del propietario (2026-12-05), el agente de la PC copió en solo lectura las
cuatro raíces vedadas a `G:\SkyClaw_R0_Rig_G\d01_lab\forense\` y analizó solo la copia. Partió de
`c7bb4fde` (#1085). El informe queda en la máquina del operador (`INFORME_D01_F0.md`, SHA-256
`e8413d73…0546` en `manifiestos\_hashes_manifiestos.txt`).

**Integridad (VERIFICADO_POR_EJECUCIÓN).** Los manifiestos SHA-256 PRE, POST, de la copia sellada
y de un re-hash de cierre tomado después de todo el análisis son idénticos en las cuatro raíces:
contenido, tamaño y mtime, también de los directorios. Sobre los originales no se abrió SQLite,
`DisableLastAccess` está activo, hay 0 reparse points y no había procesos ni handles abiertos.

**Inventario (VERIFICADO_POR_EJECUCIÓN, sobre la copia de trabajo):**

| Raíz | Estado | Contenido |
|---|---|---|
| R1 `E:\Skyclaw_Main_Sync\.skyclaw_backups` | `OK`/`OK` | 3 TX `loot_sort`, todas `rolled_back`; 12 snapshots del `rollback_plan` ausentes (no existe `snapshots\`) |
| R2 `E:\.skyclaw_backups` | `PENDIENTE` (1) | TX DynDOLOD del 2026-11-20 |
| R3 `E:\SkyClaw_R0_Rig\work` | `PENDIENTE` en 2 raíces anidadas (4 y 6) | TX DynDOLOD, handoff `awaiting_deployment`, receipt `unresolved` |
| R4 `E:\SkyClaw_R0_Rig\work_noascii` | `PENDIENTE` (2) | TX DynDOLOD de la serie no-ASCII |

`integrity_check` da `ok` en las 10 bases. Hay 0 leases. Todo `target_path` y `files_touched` de
R2–R4 cae bajo `E:\SkyClaw_R0_Rig`, el rig de laboratorio.

**Conciliación con el código (CLAIM → EXTRACT → DOUBT → RECONCILE):**

1. *«Entries con `rolled_back=0` y TX `rolled_back` es una anomalía»* → **descartado**
   (VERIFICADO_LEYENDO_CÓDIGO). LOOT restaura con `SnapshotTransactionLock` y cierra con
   `mark_transaction_rolled_back` (`journal.py`), que solo actualiza `transactions`. El
   `rolled_back=1` por entry es del camino `undo`/`execute_rollback`, que LOOT no usa. Es el
   estado normal.
2. *«Una TX `loot_sort` en `rolled_back` no prueba nada sobre el perfil real»* → **depende del
   código que corrió**. Desde `7320127` (#1016, 2026-11-24), `_cerrar_journal_tras_fallo` marca
   `rolled_back` solo si `tx.rollback_completed`, es decir, si se restauraron **todos** los
   snapshots. Cada restore usa `verify_checksum=True` contra el sidecar `.meta.json` y, si falla,
   vuelve al backup. Hay una sola excepción, la falla al persistir el manifiesto, y es anterior a
   que LOOT corra. Antes de `7320127` la marca era incondicional. Entonces, si el código del
   29-nov contiene `7320127`, el contenido de `plugins.txt`/`loadorder.txt` del host volvió
   byte a byte al estado previo. Además, `copy2` preserva el mtime: cuadra con las fechas de
   octubre y noviembre del perfil real. **Qué SHA corrió es NO_VERIFICADO.**
3. *Por qué aparece el perfil real del host en `files_touched`* → es la clase F-04
   (`docs/operations/loot_smoke_rig.md`: «LOOT ordenaba el Skyrim del host»). #1054 la cerró el
   2026-11-30 en el camino brokered con `solo_perfil=True`. Las 3 TX del 29-nov, con fixtures
   `dbg_*` creados 1–2 s antes de cada una, son corridas de depuración anteriores a ese fix
   (REPORTADO_SIN_VERIFICAR hasta F0b).
4. *«`locks.db` escrita por SQLite 3.50.4 prueba una escritura ajena y una recuperación WAL»* →
   **rebajado**. La cabecera (offset 96) se midió (VERIFICADO), pero solo registra la biblioteca
   que escribió la página 1 por última vez. La base es de junio (contador 2, 3 páginas) y otro
   intérprete del operador alcanza para explicarlo. Sin frames de WAL ni log, la «recuperación WAL
   ajena» queda **NO_VERIFICADO** y no tiene fuente: el paquete F0 no la menciona.
5. *Quién borró `snapshots\` a las 11:50:43* → **NO_VERIFICADO**. Tiene que ser algo que borre la
   carpeta entera, no una fecha. Las tres rutas del `FileSnapshotManager` borran por fecha, y hoy
   respetan la ventana de REV-03. El teardown del arnés de depuración es compatible.

**🟡 Residual (texto previo a la remediación; superado por §R7.5.14, que agrega la guarda en `FileSnapshotManager`).** El camino no-brokered de LOOT
(`_ensure_load_order_resolver`) sigue incluyendo `%LOCALAPPDATA%` por diseño: con `--game-path`,
LOOT escribe ahí. Bajo `SKYCLAW_ISOLATED=1` esa ruta **no** se redirige, así que un arnés aislado
que no redirija `LOCALAPPDATA` snapshotea y restaura el perfil real. Hoy lo protege solo la
disciplina del rig (F0 sí la redirigió). Según la propiedad de §Perfil aislado (*el aislamiento
solo protege si TODOS los accesos participan*), es un acceso al host fuera del censo de
`tests/test_aislamiento_perfil.py`. Queda para decisión del propietario.

**Adjudicación propuesta (no aplicada; decide el propietario):**

- **R1 → INDETERMINADO, cerrable con F0b.** Pasa a DESCARTAR, con el sello de G: como
  preservación, si se demuestran dos cosas: (a) que el SHA que corrió las TX 1–3 tiene a
  `7320127` como ancestro; (b) que no hay `ROLLBACK FAILED` ni «queda PENDIENTE» para esas TX en la
  evidencia de la corrida. Si (a) falla, el impacto sobre el perfil real sigue desconocido y hace
  falta un respaldo previo del propietario.
- **R2, R3 y R4 → PRESERVAR** (sello en G:) y **excluir del cutover productivo**: sus `PENDIENTE`
  solo nombran artefactos del rig de laboratorio. El protocolo §2 prohíbe convertirlos a
  `rolled_back` por antigüedad, y no se tocan.

Hasta la decisión, el protocolo §1.5 sigue vigente y NGIO sigue en `NGIO_B4_HOLD_PENDING_D01`
(superado: ver §R7.5.15).

### R7.5.14 F0 cerrado — F0b y decisión del propietario

F0b quedó en `INFORME_D01_F0b.md`, con SHA-256 `24e87086…0af9`. Partió de copias forenses y no tocó R1–R4.

- **Qué código corrió (VERIFICADO_POR_ARTEFACTO).** El código ejecutado fue el del worktree
  `.worktrees\d01-f0-diagnosis` en `e388d328`. Lo prueban el reflog, 192 `.pyc` creados entre
  11:41:32 y 11:50:44 UTC y que ningún otro checkout tenga bytecode nuevo en esa ventana. Las
  barreras `entered_A`/`done_A` de `dbg_*` coinciden al milisegundo con las 3 TX.
- **El gate de #1016 estaba (VERIFICADO_POR_EJECUCIÓN).** `git merge-base --is-ancestor 7320127
  e388d328` da exit 0. Leído en `e388d328`: `rolled_back` solo con `recuperacion.probada`,
  `rollback_completed` exige todos los snapshots sin fallas y el restore usa `verify_checksum=True`.
- **Conclusión.** Con ese código, un restore incompleto deja la TX en `PENDIENTE`. Por eso, las 3 TX
  en `rolled_back` prueban que el restore copió completo el snapshot previo sobre el
  `plugins.txt`/`loadorder.txt` real: el impacto neto es nulo. Límite: `verify_checksum=True` solo
  compara SHA-256 si existe el sidecar `.meta.json`. `create_snapshot` siempre lo escribe, pero
  `snapshots\` se borró después y su presencia al restaurar queda **NO_VERIFICADO**.
- **Lo que sigue sin atribuir.** Quién lanzó el arnés (NO_VERIFICADO). Quién borró `snapshots\`
  (NO_VERIFICADO; el producto queda refutado porque solo borra carpetas de más de 30 días).
- **Causa raíz.** El arnés corrió con `HOME` aislado, pero con el `cwd` en la raíz del repo y el
  `LOCALAPPDATA` real. Se corrige en este mismo PR: ver abajo.

**Decisión del propietario (2026-12-05).**

- **R1:** DESCARTAR. Se cierra el incidente F0 y deja de aplicar el protocolo §1.5 para esta raíz.
  El sello forense de G: se preserva y el original no se toca.
- **R2, R3 y R4:** PRESERVAR (sello en G:) y excluir del cutover productivo.

**Remediación de la causa.** Bajo `SKYCLAW_ISOLATED`, `FileSnapshotManager` rechaza snapshotear o
restaurar dentro del `%LOCALAPPDATA%` **real** del operador. La ruta sale del perfil de la cuenta,
leído del token (`GetUserProfileDirectoryW`), más la Known Folder si contesta. Nunca sale de las
variables de entorno: CI Windows mostró que la Known Folder sola no contesta cuando el entorno
redirige el perfil. Antes de contener se resuelven los enlaces. Se exceptúa su `Temp`. Si Windows no
contesta, falla cerrado. Error: `LocalAppDataDelHostEnAislamientoError`, que es un
`JournalSnapshotError`, así que falla antes de mutar. La guarda vive en el sumidero de toda copia,
así que el lock, `RollbackManager` y `sync_engine` participan por construcción. Ancla:
`tests/test_aislamiento_localappdata.py`, donde el AST congela los métodos que llaman a `copy2`
(`create_snapshot`, `create_snapshot_sync`, `restore_snapshot`) y exige la guarda en cada uno. Con
el mutante (guarda quitada de `restore_snapshot`) el ancla falla.

### R7.5.15 NGIO liberado — compatibilidad D-01 + B4 sobre `main`

**Estado: `NGIO_B4_HOLD_PENDING_D01` → `NGIO_REANUDADO`.** La única condición pendiente era la
compatibilidad de B4 con D-01. Se cerró en #1087 (squash `95d2c3ba`) y se revalidó sobre el `main`
posterior (`d780eee8`). Para la liberación no se repitió ninguna auditoría ya cerrada (D-01, R-A,
REV-03, rollback entre instalaciones, F0, H2).

- **Integración (VERIFICADO_POR_EJECUCIÓN).** El candidato B4 `8509057b` y el head de #1027
  (`8aadbd5d`) son ancestros de `2ef263fd`, el head probado de #1087. El squash `95d2c3ba` tiene
  un solo padre y el mismo árbol. La tabla de conflictos por invariante (R1–R15) contra #1063 y
  #1073 quedó en el cuerpo de #1087. El CI de `95d2c3ba` dio 29 checks OK y 5 saltados. El de
  `d780eee8`, 28 OK y 12 saltados.
- **a) Base común.** `LoadOrderCoordination` vive en `SystemPaths.runtime_state_dir()/load_order`
  y no depende de la carpeta de trabajo. Ancla: `test_un_solo_mutador_en_dos_cwd_y_reinicio`.
  Participan LOOT, la reversión del journal, la vista previa y el servicio y la recuperación de
  grass. El AST congela quién lanza LOOT y quién restaura desde el journal
  (`test_todos_los_lanzadores_loot_y_restauradores_del_journal_estan_censados`).
- **b) Lease vencida.** La reserva B4 no expira: si la lease caduca, la exclusión se mantiene y la
  recuperación no retira el marcador
  (`test_servicio_loot_en_otro_proceso_sigue_excluido_con_lease_vencido`,
  `test_recovery_no_retira_flag_de_reserva_con_lease_vencido`). B4 no tiene un barrido propio que
  duplique el de R-A. No hubo cambio de esquema del journal.
- **c) Journal.** Suites de journal, D-01, coordinación de load-order, grass, broker y sesión VFS,
  rollback y BDD sobre `d780eee8`: **1131 pasan y 34 se saltan**.
- **d) Censo de superficies.** Solo LOOT y los restauradores del journal escriben `plugins.txt` y
  `loadorder.txt`. Synthesis, BodySlide, DynDOLOD y Wrye Bash los leen. #1096 y #1097 (posteriores
  a #1087) no tocan B4, el broker ni el journal.
- **Rig Windows + MO2 sobre `d780eee8` (VERIFICADO_POR_ARTEFACTO).** El rig descartable
  `G:\SkyClaw_R0_Rig_G\work\ngio-estabilidad-20261202` corrió con `SKYCLAW_ISOLATED=1`, el home
  redirigido y `force_stage_guard=True` (Stage 8 aislado, igual que en #1087). Evidencia en
  `G:\Tests_Agentes\claude\ngio-liberacion\rig\`. Las 3 corridas son las primeras sobre el
  código final: los 8 fixes de la revisión de #1087 llegaron después de su rig.
  - **NEW** (Sovngarde, caché vacío): `completed_verified` en 37 s, 41 `.cgid`
    (1.356.351 B) y `lanzamiento: atribuido`, con `terminalidad_integral`.
  - **S02** (cancelación a mitad de la generación): se canceló con 16 `.cgid`. El teardown quitó el
    clon y el mod de config. No quedaron flag, fences, reserva B4 ni leases, y el progreso quedó
    archivado.
  - **S03** (RESUME sobre ese caché): 41 `.cgid` más 1 `.fail` en el inventario final (42 archivos): 10 heredados de S02 y
    32 nuevos, contados sobre esos 42 (fuente: `evidencia` del resultado en `s03-summary.json`). El veredicto fue
    `completed_unverified`, fail-closed, por el `.fail` histórico `Sovngardex0015y0020.fail`
    (1 fallo histórico y 0 atribuibles), igual que en el S03 de #1087. El cierre volvió a ser
    completo.
  - **Intento descartado.** Un primer S03 lanzado desde un shell que heredaba un Job Object sin
    breakaway terminó en `spawn_failed` antes de lanzar (el rechazo fail-closed es el esperado). Se
    conserva como `s03-intento1-job.log`. No es un defecto del producto.

**Diferidos 🟡 (no bloquean la liberación):** la carrera de una cancelación justo antes del envío
del launch NGIO (fail-closed), la reserva B4 retenida sin recuperación automática tras un drenaje
vencido, el perfil `Default` del resolver en `system_tools.py` (ya estaba en `main`) y que
Synthesis y DynDOLOD lean el load-order sin entrar a B4.

## R7.6 Lo que sigue sin estar certificado

- **Windows nativo**: certificado sólo en el alcance probado: CI windows-latest y el rig de R7.5.8
  (R0, R2 y R3 sobre NTFS en `G:`) y el rig R8 de §R7.5.12 (R-A, REV-03 y selección por
  instalación). El arranque del worker congelado desde `E:` (H2) sigue `NO_VERIFICADO`: los dos
  volúmenes son NTFS con clúster de 4 KiB, y falta `fsutil` en una consola elevada.
- **Cutover real**: nunca se ejecutó sobre una instalación; el protocolo sigue «propuesto».
- **`E:\Skyclaw_Main_Sync\.skyclaw_backups`**: incidente F0 **cerrado** (§R7.5.14): impacto nulo
  verificado y decisión DESCARTAR del propietario. El original no se toca.
- El rollback entre instalaciones (hilo de #1043 sobre `get_last_operation`) se cerró en
  §R7.5.11; REV-03 se cerró en §R7.5.10.

## R7.7 Dictamen

`D01_R7_LOCAL_READY_FOR_INDEPENDENT_REVIEW` — sujeto a la revisión independiente del SHA exacto,
al CI Windows del head publicado y a la decisión del propietario sobre R-A.
