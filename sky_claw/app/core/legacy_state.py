"""Inventario y backup consistente del estado LEGADO de coordinación (D-01 / R-01).

Qué resuelve
------------
Antes de la unificación, ``locks.db``, ``journal.db`` y ``snapshots/`` vivían bajo
``.skyclaw_backups/`` **relativo al ``cwd``** del proceso. Al mover la base a
``SystemPaths.lock_state_dir()``, el estado viejo **no desaparece**: queda en
disco, huérfano, y el operador no tiene forma de verlo ni de consultar su
audit trail. Un journal antiguo intacto pero invisible no cumple el contrato:
se abandona en silencio.

Este módulo es SÓLO LECTURA sobre el estado legado. No adopta, no mueve, no
borra, no renombra y no fusiona nada:

- **inventaría** las raíces conocidas y el estado de cada base;
- si el operador lo pide explícitamente, produce un **backup consistente**
  usando la API de backup de SQLite (``sqlite3.Connection.backup``), que
  serializa a través del mecanismo de la propia base. Nunca copia un archivo
  ``.db`` abierto como bytes planos: eso puede capturar un ``-wal`` a medio
  componer y producir una copia que abre pero miente.
- **bloquea mutaciones** ante incertidumbre: si hay una TX pendiente, un
  receipt sin resolver, la base es ilegible o el inventario falla, el
  resultado lo declara y el llamador debe detener el cutover.

Por qué ``sqlite3.Connection.backup`` y no ``shutil.copy2``
------------------------------------------------------------
Una base en WAL tiene tres archivos (``.db``, ``-wal``, ``-shm``) y el ``.db``
puede no contener las transacciones confirmadas más recientes. Copiar sólo el
``.db`` de una base viva produce un archivo que **abre bien y perdió commits**:
el peor modo de fallo posible para un backup. La API de backup lee a través de
la conexión y compone un destino consistente con una sola transacción de
lectura, sin requerir que el origen esté cerrado.

Contrato de estado (vocabulario cerrado)
----------------------------------------
``AUSENTE``      no hay base en esa raíz (nada que inventariar).
``OK``           base legible y sin señales de trabajo en vuelo.
``PENDIENTE``    hay al menos una operación ``pending``/no terminal.
``ILEGIBLE``     el archivo existe pero no se puede leer como base SQLite.
``SIN_PERMISO``  existe pero el proceso no puede abrirlo.

Sólo ``OK``/``AUSENTE`` permiten avanzar. El resto ⇒ HOLD (no mutar).
"""

from __future__ import annotations

import logging
import pathlib
import sqlite3
from dataclasses import dataclass, field
from typing import Final

logger = logging.getLogger(__name__)

#: Vocabulario cerrado del estado de una base legada.
ESTADO_AUSENTE: Final[str] = "AUSENTE"
ESTADO_OK: Final[str] = "OK"
ESTADO_PENDIENTE: Final[str] = "PENDIENTE"
ESTADO_ILEGIBLE: Final[str] = "ILEGIBLE"
ESTADO_SIN_PERMISO: Final[str] = "SIN_PERMISO"

#: Estados que AUTORIZAN a continuar. Cualquier otro exige HOLD.
ESTADOS_ADMISIBLES: Final[frozenset[str]] = frozenset({ESTADO_AUSENTE, ESTADO_OK})

#: Archivos que componen el estado de coordinación legado.
_ARCHIVO_LOCKS: Final[str] = "locks.db"
_ARCHIVO_JOURNAL: Final[str] = "journal.db"
_SUBDIR_SNAPSHOTS: Final[str] = "snapshots"

#: Estados de operación que NO son terminales. Se leen por nombre de columna,
#: no por valor: el contrato de estados lo define ``OperationStatus`` y este
#: módulo no lo reinterpreta ni lo amplía.
_COLUMNA_ESTADO: Final[str] = "status"
_ESTADOS_TERMINALES: Final[frozenset[str]] = frozenset({"success", "failed", "rolled_back"})


@dataclass(frozen=True)
class InformeDeBase:
    """Estado de UNA base dentro de una raíz legada."""

    ruta: pathlib.Path
    estado: str
    detalle: str = ""
    operaciones_no_terminales: int = 0

    @property
    def admisible(self) -> bool:
        return self.estado in ESTADOS_ADMISIBLES


@dataclass(frozen=True)
class InformeDeRaiz:
    """Inventario de una raíz legada conocida."""

    raiz: pathlib.Path
    existe: bool
    bases: tuple[InformeDeBase, ...] = ()
    snapshots: int = 0
    snapshots_bytes: int = 0

    @property
    def admisible(self) -> bool:
        """True SÓLO si todo lo inventariado es admisible.

        Una raíz inexistente es admisible (no hay nada que preservar); una raíz
        con una base pendiente o ilegible no lo es.
        """
        return all(b.admisible for b in self.bases)

    @property
    def bloqueos(self) -> tuple[str, ...]:
        """Motivos concretos por los que esta raíz no admite el cutover."""
        return tuple(
            f"{b.ruta.name}: {b.estado}" + (f" ({b.detalle})" if b.detalle else "")
            for b in self.bases
            if not b.admisible
        )


@dataclass(frozen=True)
class InventarioLegado:
    """Inventario completo del estado legado conocido."""

    raices: tuple[InformeDeRaiz, ...] = ()
    errores: tuple[str, ...] = field(default_factory=tuple)

    @property
    def admisible(self) -> bool:
        """Autoriza el cutover sólo si no hay bloqueos NI errores de inventario."""
        if self.errores:
            return False
        return all(r.admisible for r in self.raices)

    @property
    def bloqueos(self) -> tuple[str, ...]:
        motivos: list[str] = list(self.errores)
        for raiz in self.raices:
            motivos.extend(f"{raiz.raiz}: {m}" for m in raiz.bloqueos)
        return tuple(motivos)

    @property
    def hay_estado_legado(self) -> bool:
        return any(r.existe for r in self.raices)


def _abrir_solo_lectura(ruta: pathlib.Path) -> sqlite3.Connection:
    """Abre una base existente en modo ``ro`` para no crear ni modificar archivos.

    ``mode=ro`` es deliberado: con el modo por defecto, abrir una ruta
    inexistente la CREARÍA, y este módulo no debe dejar rastro en el estado
    del operador.
    """
    return sqlite3.connect(f"file:{ruta}?mode=ro", uri=True)


def _contar_no_terminales(conn: sqlite3.Connection) -> int:
    """Cuenta filas de ``operations`` cuyo estado no es terminal.

    Si la base no tiene esa tabla (versión vieja o base ajena), devuelve 0: la
    ausencia de la tabla no es evidencia de trabajo pendiente, y afirmar lo
    contrario bloquearía el cutover por una suposición.
    """
    try:
        # SQL LITERAL, sin interpolación. El nombre de la columna es una constante
        # de módulo, pero un f-string impide DEMOSTRARLO por lectura y obliga a
        # confiar en quien lo mantenga; Bandit lo marcaba (B608) y tenía razón.
        # Se selecciona la fila completa y el estado se lee por su posición, así
        # el literal tampoco depende del orden de las columnas.
        cursor = conn.execute("SELECT * FROM operations")
        indice = _indice_de_la_columna(cursor)
        filas = cursor.fetchall() if indice is not None else []
    except sqlite3.OperationalError:
        return 0
    if indice is None:
        return 0
    return sum(1 for fila in filas if str(fila[indice]) not in _ESTADOS_TERMINALES)


def _indice_de_la_columna(cursor: sqlite3.Cursor) -> int | None:
    """Posición de ``status`` en el resultado, o ``None`` si no está.

    Se resuelve por nombre sobre ``cursor.description`` y no se asume un orden
    fijo: una base ajena o una versión vieja del esquema puede tener las columnas
    en otro orden, y leer por posición adivinada convertiría el inventario en una
    fuente de falsos ``PENDIENTE``.
    """
    if cursor.description is None:
        return None
    for posicion, columna in enumerate(cursor.description):
        if columna[0] == _COLUMNA_ESTADO:
            return posicion
    return None


def inspeccionar_base(ruta: pathlib.Path) -> InformeDeBase:
    """Inspecciona UNA base sin modificarla. Nunca lanza: clasifica."""
    if not ruta.exists():
        return InformeDeBase(ruta=ruta, estado=ESTADO_AUSENTE)
    try:
        conn = _abrir_solo_lectura(ruta)
    except PermissionError as exc:
        return InformeDeBase(ruta=ruta, estado=ESTADO_SIN_PERMISO, detalle=str(exc))
    except sqlite3.Error as exc:
        return InformeDeBase(ruta=ruta, estado=ESTADO_ILEGIBLE, detalle=str(exc))
    try:
        try:
            # Consulta trivial que fuerza a SQLite a leer el encabezado y el
            # esquema: un archivo corrupto o que no es SQLite falla acá.
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlite3.DatabaseError as exc:
            return InformeDeBase(ruta=ruta, estado=ESTADO_ILEGIBLE, detalle=str(exc))

        no_terminales = _contar_no_terminales(conn)
        if no_terminales:
            return InformeDeBase(
                ruta=ruta,
                estado=ESTADO_PENDIENTE,
                detalle=f"{no_terminales} operación(es) no terminal(es)",
                operaciones_no_terminales=no_terminales,
            )
        return InformeDeBase(ruta=ruta, estado=ESTADO_OK)
    finally:
        conn.close()


def _medir_snapshots(directorio: pathlib.Path) -> tuple[int, int]:
    """Cuenta archivos y bytes bajo ``snapshots/`` sin seguir enlaces externos."""
    if not directorio.is_dir():
        return 0, 0
    archivos = 0
    total = 0
    for entrada in directorio.rglob("*"):
        try:
            if entrada.is_file() and not entrada.is_symlink():
                archivos += 1
                total += entrada.stat().st_size
        except OSError:
            # Un archivo ilegible no invalida el inventario: se cuenta lo que sí
            # se ve. El estado de las BASES es lo que decide el cutover.
            continue
    return archivos, total


def inventariar_raiz(raiz: pathlib.Path) -> InformeDeRaiz:
    """Inventaría una raíz legada conocida. Nunca lanza."""
    if not raiz.exists():
        return InformeDeRaiz(raiz=raiz, existe=False)

    bases = tuple(inspeccionar_base(raiz / nombre) for nombre in (_ARCHIVO_LOCKS, _ARCHIVO_JOURNAL))
    snapshots, snapshots_bytes = _medir_snapshots(raiz / _SUBDIR_SNAPSHOTS)
    return InformeDeRaiz(
        raiz=raiz,
        existe=True,
        bases=bases,
        snapshots=snapshots,
        snapshots_bytes=snapshots_bytes,
    )


def inventariar_estado_legado(raices: tuple[pathlib.Path, ...]) -> InventarioLegado:
    """Inventaría todas las raíces legadas conocidas. Nunca lanza."""
    informes: list[InformeDeRaiz] = []
    errores: list[str] = []
    for raiz in raices:
        try:
            informes.append(inventariar_raiz(raiz))
        except OSError as exc:
            # No se puede afirmar nada sobre una raíz que no se pudo recorrer:
            # se registra como error y el inventario deja de ser admisible.
            errores.append(f"{raiz}: {exc}")
    return InventarioLegado(raices=tuple(informes), errores=tuple(errores))


def _backup_consistente(origen: pathlib.Path, destino: pathlib.Path) -> None:
    """Copia una base con la API de backup de SQLite (consistente, no bytes).

    Mantiene la conexión de origen abierta y deja que SQLite componga el
    destino. No se toca el origen: sólo lectura.
    """
    destino.parent.mkdir(parents=True, exist_ok=True)
    src = _abrir_solo_lectura(origen)
    try:
        dst = sqlite3.connect(destino)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def preservar_estado_legado(
    inventario: InventarioLegado,
    destino: pathlib.Path,
) -> tuple[pathlib.Path, ...]:
    """Preserva el estado legado en ``destino`` sin modificar el origen.

    Devuelve las rutas efectivamente copiadas. Es una operación EXPLÍCITA del
    operador: no corre en el arranque ni se ejecuta sola.

    Reglas duras:

    - una base ``ILEGIBLE``/``SIN_PERMISO`` NO se copia: copiar lo que no se
      pudo leer produciría un backup que parece prueba y no lo es;
    - una base ``PENDIENTE`` SÍ se copia (es justamente la evidencia que hay
      que conservar) pero el llamador debe haber hecho el HOLD antes;
    - nunca se borra ni se mueve el origen.
    """
    copiadas: list[pathlib.Path] = []
    for raiz in inventario.raices:
        if not raiz.existe:
            continue
        for base in raiz.bases:
            if base.estado in (ESTADO_AUSENTE, ESTADO_ILEGIBLE, ESTADO_SIN_PERMISO):
                continue
            relativa = base.ruta.relative_to(raiz.raiz)
            destino_base = destino / raiz.raiz.name / relativa
            _backup_consistente(base.ruta, destino_base)
            copiadas.append(destino_base)
            logger.info(
                "Estado legado preservado",
                extra={"origen": str(base.ruta), "destino": str(destino_base)},
            )
    return tuple(copiadas)
