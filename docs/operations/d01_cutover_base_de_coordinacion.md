# Protocolo de cutover en frío — D-01 (base de coordinación)

**Estado:** procedimiento propuesto para aprobación del propietario. **No autoriza**
despliegue ni merge por sí solo.
**Ámbito:** migración desde `.skyclaw_backups/` (relativo al `cwd`) hacia
`SystemPaths.lock_state_dir()` = `~/.sky_claw/state/locks`.
**Informe de origen:** [`../audits/2026-11-28_d01_r5_base_coordinacion_y_cutover.md`](../audits/2026-11-28_d01_r5_base_coordinacion_y_cutover.md).

---

## 0. Qué garantiza el programa y qué exige el operador

Esta separación es la razón de ser del protocolo. Confundirlas produce una
falsa sensación de seguridad.

| Garantiza el PROGRAMA | Exige el OPERADOR |
|---|---|
| Inventaría las raíces legadas **conocidas** y clasifica cada base | Cerrar toda instancia y **demostrar terminalidad** |
| **Bloquea** si puede leer el estado y encuentra trabajo en vuelo: TX abiertas en `transactions`/`journal_entries`, handoffs activos en `deployment_handoffs`, receipts `unresolved` en `stale_pending_sweep_receipts`, o leases con vencimiento futuro | No relanzar el binario viejo con operaciones inciertas |
| **Bloquea también cuando NO puede leer**: tabla del esquema ausente, error de consulta, dato fuera de contrato (`NULL`/no finito), base que cambió durante la lectura, base ilegible o `-wal` que SQLite no lee hasta el último commit (con un límite: §2.2) ⇒ `ILEGIBLE`; raíz que no se puede examinar ⇒ error de inventario. Ninguno es admisible | — |
| Inventaría en **cada** arranque las raíces declaradas en `d01_cutover/` | **Declarar** toda raíz desde la que se lanzó el binario viejo (§2) |
| Backup consistente **a pedido explícito** (API de SQLite) | Conservar ese backup fuera de la máquina |
| No borra, mueve, renombra, adopta ni fusiona estado legado | Decidir qué hacer con el journal histórico |
| — | **No** puede excluir a un binario viejo no cooperante (§4) |

> **Corrección R6 / REV-07.** Hasta R6 esta tabla afirmaba sin más que el programa
> «bloquea el arranque ante incertidumbre». No era cierto: el inventario consultaba
> `SELECT * FROM operations`, una tabla que **no existe** en el journal productivo
> (`transactions` + `journal_entries`), convertía el error en «cero pendientes» y
> respondía `OK` con una transacción abierta en disco. La garantía dependía de un
> inventario ciego. Desde R6 las dos primeras filas se sostienen con tests que
> construyen las bases con los constructores del producto.
>
> **REV-03 (cerrado):** la retención de snapshots respeta el material de una TX que
> puede estar viva. Ninguna operación real supera `UMBRAL_PENDING_HUERFANA_HORAS` (6 h),
> así que ningún camino que borra (`cleanup_old_snapshots`, `_enforce_size_limit`,
> `cleanup_by_pattern`) toca una carpeta de fecha posterior a `ahora - 6 h`
> (`snapshot_manager.en_ventana_de_tx`). La protección vive dentro del gestor: participa
> todo sitio que lo construya, tenga o no un journal a mano, y cubre la ventana entre
> crear el snapshot y anotarlo en el journal. El límite de tamaño puede quedar excedido
> mientras dure esa ventana: perder espacio es recuperable, perder el rollback no. Anclas:
> `tests/test_snapshot_retencion_ventana_tx.py` (los tres caminos, el borde de medianoche y
> el censo AST de métodos que borran) y el test de dos procesos de
> `test_d01_r5_base_canonica_y_cutover.py`, promovido de `xfail(strict=True)`. El rollback
> cross-CWD restaura byte-exacto porque el journal guarda la ruta ABSOLUTA del snapshot
> (`test_r7_rollback_cross_cwd_restaura_byte_exacto_desde_el_journal_compartido`).

> **Límite duro, medido:** el lock nuevo **no excluye** a un binario viejo. Ambos
> adquieren `load-order` porque abren bases distintas
> (`logs/viejo_nuevo.txt`). El cutover **es en frío** y la exclusión la da el
> procedimiento, no el código.

---

## 1. Precondiciones (verificar, no asumir)

1. **Ninguna instancia de Sky-Claw en ejecución**, ni GUI, ni CLI, ni oneshot, ni
   Telegram, ni workers o procesos hijos vivos.
2. **Terminalidad demostrada**, no supuesta: no queda ningún proceso del árbol con
   la base abierta.
3. El operador conoce **desde qué `cwd`** se lanzaba el binario, porque de eso
   depende dónde quedó `.skyclaw_backups/`. **Que el inventario no encuentre estado
   en las raíces conocidas NO prueba que la instalación sea nueva**: sólo que esas
   raíces están vacías. Esta precondición la verifica el operador, no el programa.
5. **Ninguna raíz legada está bajo un incidente abierto.** El incidente F0 sobre
   `E:\Skyclaw_Main_Sync\.skyclaw_backups` está cerrado (auditoría D-01 §R7.5.14): el propietario
   decidió DESCARTAR esa raíz. Se preserva el sello forense y el original no se toca. Las raíces de
   laboratorio `E:\.skyclaw_backups`, `E:\SkyClaw_R0_Rig\work` y `E:\SkyClaw_R0_Rig\work_noascii`
   quedan **fuera** del cutover productivo, con decisión PRESERVAR: no se declaran como raíces
   legadas en el inventario. Un incidente nuevo vuelve a bloquear.
4. Espacio libre para el backup (≈ tamaño del estado legado).

**Si cualquiera no se puede verificar ⇒ HOLD.** No se muta nada.

---

## 2. Inventario (sólo lectura)

**Primero declarar TODA raíz histórica.** `SystemPaths.legacy_staging_roots()` sólo
deriva la del `cwd` actual: una TX pendiente en `.skyclaw_backups/` de otro directorio
de lanzamiento quedaría fuera y el inventario diría `admisible`. Cada directorio desde
el que se lanzó el binario viejo se declara una vez; la declaración persiste en
`~/.sky_claw/state/d01_cutover/` (un archivo por raíz) y la admisión del arranque la
inventaría siempre:

```python
from pathlib import Path
from sky_claw.app.core.cutover_admission import declarar_raices_legadas

declarar_raices_legadas((
    Path(r"<directorio_de_lanzamiento_1>") / ".skyclaw_backups",
    Path(r"<directorio_de_lanzamiento_2>") / ".skyclaw_backups",
))
```

Cada raíz es un archivo `<huella>.json` con esquema cerrado v1
(`{"version": 1, "raiz": "<ruta absoluta>"}`). Un archivo ilegible, con otra versión,
ruta relativa, claves de más, nombre que no corresponde a su raíz o una entrada ajena en
el directorio **bloquea** el arranque; no se lee como «sin raíces». Declarar nunca
reescribe ni borra lo que otro declaró, así que dos declaraciones simultáneas no pierden
raíces, y repetir una declaración es idempotente.
La huella es el SHA-256 de la ruta **exacta** (con un prefijo de dominio que la separa de
los nombres legados), sin pasar a minúsculas: en un
directorio NTFS sensible a mayúsculas `Foo` y `foo` son raíces distintas y cada una
tiene su archivo (rig D-01, R2c). Dos grafías de la misma raíz dan dos archivos y el
inventario las une por identidad física. Los archivos escritos por la primera versión
(nombre calculado en minúsculas) se siguen aceptando al leer.

```python
from sky_claw.config import SystemPaths
from sky_claw.app.core.cutover_admission import leer_raices_declaradas
from sky_claw.app.core.legacy_state import inventariar_estado_legado

inventario = inventariar_estado_legado(
    SystemPaths.legacy_staging_roots_declaradas(leer_raices_declaradas())
)
for raiz in inventario.raices:
    print(raiz.raiz, "existe" if raiz.existe else "ausente")
    for base in raiz.bases:
        print(f"  {base.ruta.name}: {base.estado} {base.detalle}")
    print(f"  snapshots: {raiz.snapshots} archivos, {raiz.snapshots_bytes} bytes")
print("admisible:", inventario.admisible)
for motivo in inventario.bloqueos:
    print("  BLOQUEO:", motivo)
```

Vocabulario cerrado de estado y qué significa para el cutover:

| Estado | Significado | ¿Admite seguir? |
|---|---|---|
| `AUSENTE` | no hay base en esa raíz | **Sí** |
| `OK` | legible, y el inventario no encontró trabajo en vuelo (límite: §2.2) | **Sí** |
| `PENDIENTE` | hay operación no terminal | **NO → HOLD** |
| `ILEGIBLE` | existe y no se puede leer como SQLite, tiene al lado un `*-wal.corrupted.*` con transacciones (§2.1), o el inventario detectó que SQLite perdería algo de su `-wal` (§2.2) | **NO → HOLD** |
| `SIN_PERMISO` | existe y no se puede abrir | **NO → HOLD** |

**El inventario no modifica el contenido:** abre por URI canónica en sólo lectura
(nunca crea la base), no toca `mtime` ni tamaño de las bases y lee todas las tablas
en una sola transacción de lectura. Sin `-wal` usa `immutable=1` y no deja rastro;
si la firma del archivo cambia durante la lectura, la base se declara `ILEGIBLE`.
**Con `-wal` presente** abre en `mode=ro`, y SQLite **puede crear `-shm`** (y,
con el directorio escribible, `-wal`) en el origen: es un efecto colateral aceptado
para no leer un estado viejo, no una garantía de «cero rastro». Anclado por
`test_el_inventario_no_modifica_el_estado_legado`,
`test_inventario_no_crea_la_base_que_no_existe` y los `test_r7_*` del inventario.

> **Si el inventario no es admisible: HOLD antes de mutar.** No se "repara" el
> estado ilegible, no se convierte `PENDIENTE` en `rolled_back` por antigüedad, no
> se fuerza el permiso. Se escala.

### 2.1 Rescate de un `*-wal.corrupted.*`

Hasta H-1, si el recovery de arranque no podía escribir (disco lleno, error de E/S), renombraba
el `-wal` a `<base>-wal.corrupted.<fecha>` y seguía. Ese archivo puede tener operaciones
confirmadas —incluso una pendiente— que la base no tiene, y la base puede abrir bien igual. Por eso
el inventario la declara `ILEGIBLE`. Uno de hasta 32 bytes no guarda ninguna transacción y no bloquea.
Las versiones nuevas ya no apartan el WAL: fallan con un mensaje y, con la causa corregida, lo recuperan en el
arranque siguiente.

**Nunca le devuelvas el nombre al lado de la base original:** si algo escribió en ella después, ese WAL
viejo la pisa. Se prueba sobre una copia, con Sky-Claw cerrado:

```python
import shutil, sqlite3
from pathlib import Path
from sky_claw.app.core.legacy_state import inventariar_raiz

apartado = Path(r"<raíz>/journal.db-wal.corrupted.1700000000")
copia = Path(r"<carpeta nueva y vacía>")
nombre = apartado.name.split("-wal.corrupted.")[0]
for origen, destino in ((apartado.with_name(nombre), nombre), (apartado, f"{nombre}-wal")):
    shutil.copyfile(origen, copia / destino)
# El inventario va primero: es el que avisa si SQLite descartaría una parte del WAL (§2.2),
# y la conexión de abajo se lo lleva al cerrar.
informe = inventariar_raiz(copia)
conn = sqlite3.connect(copia / nombre)
print("integridad:", conn.execute("PRAGMA integrity_check").fetchone()[0])
conn.close()
print("estado:", {b.ruta.name: (b.estado, b.detalle) for b in informe.bases})
```

- `integridad: ok` y estado `OK`: el inventario no encontró daño ni trabajo en vuelo. No es una prueba
  absoluta: hay un daño que no puede detectar (ver **Límite** en §2.2). Guardá la copia y el archivo apartado
  **fuera** de la raíz, sin borrarlos, y repetí el inventario.
- `integridad: ok` y `PENDIENTE`: esa operación quedó a medias. **HOLD**, igual que cualquier `PENDIENTE`.
- `ILEGIBLE`: el archivo apartado está dañado y SQLite descarta una parte **sin avisar**, así que
  `integridad: ok` no prueba nada. **HOLD**, se escala con los dos archivos sin tocar.
- Otra cosa (`malformed`, un error al correr el guion): **HOLD**, se escala igual.

Con más de un archivo apartado, una carpeta por cada uno.

### 2.2 `ILEGIBLE` por un `-wal` dañado

El motivo nombra el archivo, por ejemplo `journal.db-wal está dañado y puede tener operaciones confirmadas
que la base no tiene`. Significa que SQLite no llega hasta la última operación confirmada en ese `-wal`:
descarta lo dañado **sin avisar** y la base se lee bien, pero incompleta. Lo que falta puede ser una
operación pendiente, así que no se puede afirmar que no hay trabajo en vuelo. La variante
`journal.db está vacía (0 bytes) y abrirla borraría journal.db-wal` es el mismo problema: SQLite descarta el
`-wal` entero.

**HOLD, y se escala con la base y su `-wal` sin tocar.** Hasta entonces:

- no borres ni renombres el `-wal`: es la única copia de lo que falta;
- **no abras la base con otro programa** ni relances la versión vieja: al cerrarla, SQLite borra ese `-wal`.
  El inventario no la abre;
- si necesitás mirarla, copiá los dos archivos a otra carpeta y trabajá sobre la copia.

No bloquean por esto un `-wal` vacío o con sólo el encabezado, los restos de antes de un checkpoint ni una
operación que nunca se confirmó. **Límite:** si el daño borró o recortó justo la marca de confirmación de la
última operación, el archivo es igual al de una operación sin confirmar y el inventario no puede distinguirlos.
Tampoco lo distingue si, por casualidad, el daño la dejó igual a la de un resto de antes de un checkpoint.
Al revés, si Sky-Claw se cortó mientras escribía el final de una operación, **sí bloquea** aunque no haya llegado
a confirmarse: el archivo es igual al de una confirmada a la que le faltan bytes, y ante la duda se frena.

---

## 3. Backup consistente (a pedido explícito)

```python
from pathlib import Path
from sky_claw.app.core.legacy_state import preservar_estado_legado

copiadas = preservar_estado_legado(inventario, Path("<destino_fuera_de_la_maquina>"))
for ruta in copiadas:
    print("preservado:", ruta)
```

**Por qué la API de backup de SQLite y no una copia de archivos.** Una base en WAL
tiene tres archivos (`.db`, `-wal`, `-shm`) y el `.db` puede no contener los
commits confirmados más recientes. Copiar sólo el `.db` produce un archivo que
**abre bien y perdió commits**: el peor modo de fallo para un backup, porque
parece válido. `sqlite3.Connection.backup` compone el destino a través de la
conexión, con una lectura consistente, sin exigir que el origen esté cerrado.

Anclado por `test_backup_consistente_preserva_datos_confirmados_en_wal`
(precondición verificada: hay contenido en el `-wal`; el backup recupera la fila).

**Sólo se copian `locks.db` y `journal.db`. `snapshots/` NO entra en el backup.**
Si el operador necesita ese material fuera de la máquina, copia
`.skyclaw_backups/snapshots/` en un paso aparte y comprueba que la cantidad de
archivos y bytes coincide con `snapshots` y `snapshots_bytes` del inventario.

**Nunca sobrescribe.** Cada raíz va a `<destino>/<nombre>__<huella de su ruta>/`
(estable entre corridas y entre órdenes del inventario). El destino se reserva con
`O_CREAT | O_EXCL`; si ya existe con otro contenido, se rechaza
(`DestinoDeBackupOcupadoError`); si existe con el mismo contenido lógico, se
reconoce como la misma copia. Cada backup se valida con `integrity_check` y con la
huella lógica del origen.

**Bases `ILEGIBLE`/`SIN_PERMISO` NO se copian:** un backup de lo que no se pudo
leer parece prueba y no lo es (`test_preservar_no_copia_bases_ilegibles`).

**El origen no se toca:** no se mueve ni se modifica
(`test_preservar_no_borra_ni_mueve_el_origen`).

---

## 4. Por qué el cutover es EN FRÍO (límite medido)

Prueba directa: A corre la versión **nueva** desde `cwdA`; B corre la **vieja**
(resuelve `.skyclaw_backups` relativo a su `cwd`) desde `cwdB`.

```
A (NUEVO, cwdA): entro | base: .../.sky_claw/state/locks
B (VIEJO, cwdB): entro | base: .../cwdB/.skyclaw_backups
¿El lock nuevo excluye al binario viejo? NO -> convivencia confirmada
```

**Consecuencia operativa:** mientras exista un binario viejo capaz de arrancar, la
exclusión mutua **no está garantizada**. El código no puede detectar binarios ni
raíces fuera de su alcance, y no se afirma que pueda.

Por eso:

- no se soporta la convivencia de versiones incompatibles;
- la transición se hace con **todo detenido**;
- si no se puede demostrar terminalidad ⇒ **HOLD**.

---

## 5. Cutover

1. Con el inventario **admisible** y el backup **verificado**, arrancar la versión
   nueva una vez, desde el `cwd` habitual del operador.
2. La admisión (`evaluar_admision().exigir()`) corre en el arranque y vuelve a
   inventariar. Si algo cambió y ya no es admisible, **el arranque aborta** con
   `CutoverNoAdmisibleError` y los motivos concretos.
3. Confirmar que la base nueva se creó donde corresponde:
   `~/.sky_claw/state/locks/locks.db` y `journal.db`.
4. **El estado legado queda intacto** en su ubicación original. No se borra. Esto
   es deliberado: el journal viejo contiene el audit trail histórico y su
   tratamiento es una decisión del propietario, no un efecto colateral del
   arranque.

### Verificación post-cutover

- `locks.db` y `journal.db` existen en la base durable.
- `.skyclaw_backups/` **sigue existiendo** y con el mismo contenido.
- `snapshots/` sigue en `.skyclaw_backups/snapshots` (no se trasladó).
- Un segundo arranque no vuelve a bloquear (idempotencia del inventario).

---

## 6. Rollback de despliegue

**Nunca** relanzar la versión anterior mientras haya operaciones nuevas activas o
inciertas.

1. Verificar terminalidad de las operaciones **nuevas**.
2. Reconciliar antes de volver atrás.
3. Conservar **ambos** dominios: el viejo en `.skyclaw_backups/`, el nuevo en la
   base durable. No se elimina ninguna base como solución.
4. Recién entonces, si corresponde, relanzar la versión anterior.

---

## 7. Rollback del propio cutover

El cambio **no destruye** estado legado: nunca se movió. **Pero revertir el binario
sólo devuelve el sistema a su estado anterior si la versión nueva no completó
trabajo.** Si la versión nueva registró operaciones, su journal durable contiene
registros que el journal legado no recibe, y el binario viejo no los verá: hay que
pasar primero por la reconciliación de §6. Además, ejecutar un binario viejo después
de activar la autoridad nueva **reabre D-01** (vuelve a abrir bases relativas al
`cwd`). Distinguir el rollback de **código** (revert del commit) del rollback
**operacional** (volver a lanzar el binario viejo), que requiere autorización.

---

## 8. Qué NO hace este protocolo

- **No** descubre raíces legadas universales: sólo las **conocidas**
  (`SystemPaths.legacy_staging_roots()`). Si el operador lanzó el binario desde
  un directorio que ya no existe, esa raíz no aparece.
- **No** migra el journal histórico ni fusiona IDs ni copia leases.
- **No** convierte `PENDIENTE` en terminal por antigüedad **en el estado legado**.
- **Journal compartido (R-A, cerrado):** el arranque de cualquier instancia corre
  `sweep_stale_pending` sobre el journal **compartido**. Una TX `pending` sólo pasa a
  `rolled_back` (con receipt `unresolved`) si tiene más de 6 h (`UMBRAL_PENDING_HUERFANA_HORAS`) **y** su proceso dueño
  ya no existe: cada TX registra `owner_pid` + `owner_create_time` y el sweep usa la
  misma regla que el lock de instancia del broker
  (`sky_claw/app/core/vida_de_proceso.py`; ante la duda, vivo). Las filas escritas
  antes de R-A (sin dueño) conservan el barrido por antigüedad; no se soporta correr
  versiones mezcladas sobre la misma base. Anclas en
  `tests/test_journal_sweep_dueno_vivo.py` (incluye dos procesos OS reales).
- **No** verifica permisos de escritura de la base durable (fuera de alcance de
  D-01; un fallo ahí se manifiesta como error de arranque, no como pérdida).
- **No** certifica Windows: no se ejecutó en un rig Windows/MO2 real.

---

## 9. Checklist de una página

```
[ ] 0. Toda raíz histórica declarada (declarar_raices_legadas); ninguna bajo IMPACT_UNKNOWN
[ ] 1. Todas las instancias cerradas; terminalidad DEMOSTRADA
[ ] 2. inventariar_estado_legado() -> admisible == True
        (si PENDIENTE / ILEGIBLE / SIN_PERMISO -> HOLD, escalar)
[ ] 3. preservar_estado_legado() -> backup verificado, conservado fuera de la máquina
        (+ snapshots/ copiados aparte si se necesitan; cantidad y bytes cotejados)
[ ] 4. Un binario VIEJO no puede volver a arrancar mientras corre el nuevo
[ ] 5. Arranque de la versión nueva -> no lanza CutoverNoAdmisibleError
[ ] 6. Base nueva poblada en ~/.sky_claw/state/locks/
[ ] 7. .skyclaw_backups/ intacto; snapshots/ sigue ahí
[ ] 8. Segundo arranque no bloquea (idempotencia)
[ ] 9. Informe al propietario: qué se preservó, dónde, y qué decidió él
```

Cualquier casilla sin marcar ⇒ **no se avanza**.
