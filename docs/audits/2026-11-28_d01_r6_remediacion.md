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
