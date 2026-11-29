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
| **Bloquea** si puede leer el estado y encuentra trabajo en vuelo: TX abiertas en `transactions`/`journal_entries`, o leases con vencimiento futuro | No relanzar el binario viejo con operaciones inciertas |
| **Bloquea también cuando NO puede leer**: tabla del esquema ausente, error de consulta o base ilegible ⇒ `ILEGIBLE`, que no es admisible | — |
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
> **Lo que sigue sin garantizarse:** que la retención de snapshots respete el
> material de una TX abierta. `cleanup_old_snapshots` borra por antigüedad y no
> consulta el journal; con `days_old=0` elimina la copia de la que depende un
> rollback (medido: `deleted_count=2`). El test correspondiente está en
> `xfail(strict=True)`. Mientras siga así, la conservación del material de rollback
> es responsabilidad del **operador**.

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
   depende dónde quedó `.skyclaw_backups/`.
4. Espacio libre para el backup (≈ tamaño del estado legado).

**Si cualquiera no se puede verificar ⇒ HOLD.** No se muta nada.

---

## 2. Inventario (sólo lectura)

```python
from sky_claw.config import SystemPaths
from sky_claw.app.core.legacy_state import inventariar_estado_legado

inventario = inventariar_estado_legado(SystemPaths.legacy_staging_roots())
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
| `OK` | legible, sin trabajo en vuelo | **Sí** |
| `PENDIENTE` | hay operación no terminal | **NO → HOLD** |
| `ILEGIBLE` | existe y no se puede leer como SQLite | **NO → HOLD** |
| `SIN_PERMISO` | existe y no se puede abrir | **NO → HOLD** |

**El inventario no modifica nada:** abre en `mode=ro` (no crea archivos), no toca
`mtime` ni tamaño, y no genera `-wal`/`-shm` en el origen. Está anclado por
`test_el_inventario_no_modifica_el_estado_legado` y
`test_inventario_no_crea_la_base_que_no_existe`.

> **Si el inventario no es admisible: HOLD antes de mutar.** No se "repara" el
> estado ilegible, no se convierte `PENDIENTE` en `rolled_back` por antigüedad, no
> se fuerza el permiso. Se escala.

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

El cambio **no destruye** nada, así que revertir el binario devuelve el sistema a
su estado anterior sin pérdida: el estado legado nunca se movió. Lo que queda es
un `locks.db`/`journal.db` nuevos en la base durable, sin operaciones activas.

---

## 8. Qué NO hace este protocolo

- **No** descubre raíces legadas universales: sólo las **conocidas**
  (`SystemPaths.legacy_staging_roots()`). Si el operador lanzó el binario desde
  un directorio que ya no existe, esa raíz no aparece.
- **No** migra el journal histórico ni fusiona IDs ni copia leases.
- **No** convierte `PENDIENTE` en terminal por antigüedad.
- **No** verifica permisos de escritura de la base durable (fuera de alcance de
  D-01; un fallo ahí se manifiesta como error de arranque, no como pérdida).
- **No** certifica Windows: no se ejecutó en un rig Windows/MO2 real.

---

## 9. Checklist de una página

```
[ ] 1. Todas las instancias cerradas; terminalidad DEMOSTRADA
[ ] 2. inventariar_estado_legado() -> admisible == True
        (si PENDIENTE / ILEGIBLE / SIN_PERMISO -> HOLD, escalar)
[ ] 3. preservar_estado_legado() -> backup verificado, conservado fuera de la máquina
[ ] 4. Un binario VIEJO no puede volver a arrancar mientras corre el nuevo
[ ] 5. Arranque de la versión nueva -> no lanza CutoverNoAdmisibleError
[ ] 6. Base nueva poblada en ~/.sky_claw/state/locks/
[ ] 7. .skyclaw_backups/ intacto; snapshots/ sigue ahí
[ ] 8. Segundo arranque no bloquea (idempotencia)
[ ] 9. Informe al propietario: qué se preservó, dónde, y qué decidió él
```

Cualquier casilla sin marcar ⇒ **no se avanza**.
