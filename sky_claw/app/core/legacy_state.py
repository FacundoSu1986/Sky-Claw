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
import time
from dataclasses import dataclass, field
from typing import Final

from sky_claw.app.db.journal import OperationStatus, TransactionStatus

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

#: Estados CERRADOS de una transacción, derivados de ``TransactionStatus``.
#: Todo lo demás —incluido un valor desconocido— cuenta como ABIERTO: ante un
#: estado que este módulo no sabe interpretar, bloquear es lo correcto.
_TX_CERRADAS: Final[frozenset[str]] = frozenset(
    {TransactionStatus.COMMITTED.value, TransactionStatus.ROLLED_BACK.value}
)

#: Estados CERRADOS de una entrada de journal, derivados de ``OperationStatus``.
#: ``started`` y ``completed`` NO son desenlaces: un ``started`` sobreviviente es
#: una operación que se interrumpió. Un valor desconocido también cuenta abierto.
_ENTRADAS_CERRADAS: Final[frozenset[str]] = frozenset({OperationStatus.FAILED.value, OperationStatus.ROLLED_BACK.value})

#: Tablas del journal productivo y la columna que porta el estado en cada una.
#: ESTA lista es el contrato con ``sky_claw/app/db/journal.py``: si una tabla
#: declarada acá no existe en la base inspeccionada, el inventario NO puede
#: afirmar que no hay trabajo pendiente y la marca ILEGIBLE.
_TABLAS_JOURNAL: Final[tuple[str, ...]] = ("transactions", "journal_entries")

#: Tabla de ``locks.db`` y su columna de vencimiento. ``resource_locks`` es un
#: lease: una fila con ``expires_at`` en el pasado es residuo histórico, no un
#: agente trabajando. Contar filas sin mirar el reloj convertiría cualquier
#: lease vieja en un HOLD perpetuo.
_TABLA_LOCKS: Final[str] = "resource_locks"
_COLUMNA_VENCIMIENTO: Final[str] = "expires_at"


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
    """Abre una base existente para LEER, sin modificar su contenido.

    Hay dos modos, y la elección no es cosmética:

    - **``immutable=1``** cuando NO hay ``-wal`` al lado. No crea ``-shm`` ni
      toca nada: es la única forma de cumplir de verdad "no deja rastro en el
      directorio del operador". Medido: ``mode=ro`` deja un ``-shm`` de 32 KiB.
    - **``mode=ro``** cuando SÍ hay ``-wal``. ``immutable=1`` **ignora el WAL**
      por contrato, así que leería un estado viejo y podría contar menos trabajo
      pendiente del que hay: sería reintroducir el fail-open de REV-01 por otra
      puerta. Acá la corrección manda sobre la prolijidad, y se acepta el
      ``-shm`` que SQLite cree para poder leer el WAL.

    ``mode=ro`` es deliberado en ambos casos: con el modo por defecto, abrir una
    ruta inexistente la CREARÍA, y este módulo no debe crear estado.
    """
    wal = ruta.with_name(ruta.name + "-wal")
    if wal.exists():
        return sqlite3.connect(f"file:{ruta}?mode=ro", uri=True)
    return sqlite3.connect(f"file:{ruta}?mode=ro&immutable=1", uri=True)


class _TablaAusenteError(Exception):
    """La base existe pero no tiene una tabla que el inventario necesita.

    No es un error de lectura: es un **esquema desconocido**. Distinguirlo de
    "cero pendientes" es el punto entero de REV-01.
    """


def _tablas_de(conn: sqlite3.Connection) -> frozenset[str]:
    """Nombres de las tablas presentes en la base."""
    cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    return frozenset(fila[0] for fila in cursor.fetchall())


def _contar_abiertas(conn: sqlite3.Connection, tabla: str, cerradas: frozenset[str]) -> int:
    """Filas cuyo ``status`` no está entre los CERRADOS. SQL literal.

    Un estado que no se reconoce cuenta como abierto: es la lectura
    fail-closed. El nombre de la tabla lo elige este módulo desde
    ``_TABLAS_JOURNAL`` (constantes literales), nunca desde datos externos.
    """
    if tabla == "transactions":
        cursor = conn.execute("SELECT status FROM transactions")
    elif tabla == "journal_entries":
        cursor = conn.execute("SELECT status FROM journal_entries")
    else:  # pragma: no cover - defensa contra un mapa mal editado
        raise _TablaAusenteError(f"tabla no contemplada: {tabla}")
    return sum(1 for (estado,) in cursor.fetchall() if str(estado) not in cerradas)


def _contar_leases_vivas(conn: sqlite3.Connection, ahora: float) -> int:
    """Leases con ``expires_at`` en el futuro, medido contra ``ahora``.

    El reloj es el mismo que usa ``DistributedLockManager`` (``time.time()``),
    así que vencimiento acá y vencimiento allá coinciden. Una fila vieja NO
    bloquea: es residuo, no un agente trabajando.
    """
    cursor = conn.execute("SELECT expires_at FROM resource_locks")
    return sum(1 for (vence,) in cursor.fetchall() if float(vence) > ahora)


#: Tablas que CADA base legada debe tener para que el inventario pueda afirmar
#: algo. Si falta alguna, el veredicto es ILEGIBLE (bloquea), no "cero".
_TABLAS_REQUERIDAS: Final[dict[str, tuple[str, ...]]] = {
    _ARCHIVO_JOURNAL: _TABLAS_JOURNAL,
    _ARCHIVO_LOCKS: (_TABLA_LOCKS,),
}


def _pendientes_de_la_base(conn: sqlite3.Connection, nombre: str, ahora: float) -> int:
    """Señales de trabajo en vuelo en UNA base, según su nombre de archivo.

    Lanza ``_TablaAusenteError`` si falta una tabla declarada: la ausencia del
    esquema no es evidencia de que no haya trabajo pendiente. **Nunca** se
    devuelve 0 por no haber podido consultar.
    """
    requeridas = _TABLAS_REQUERIDAS.get(nombre)
    if requeridas is None:
        # Base ajena al contrato: readable es todo lo que se puede afirmar.
        return 0
    presentes = _tablas_de(conn)
    faltantes = [t for t in requeridas if t not in presentes]
    if faltantes:
        raise _TablaAusenteError(f"faltan tablas del esquema conocido: {', '.join(faltantes)}")
    if nombre == _ARCHIVO_JOURNAL:
        return _contar_abiertas(conn, "transactions", _TX_CERRADAS) + _contar_abiertas(
            conn, "journal_entries", _ENTRADAS_CERRADAS
        )
    return _contar_leases_vivas(conn, ahora)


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
        if columna[0] == "status":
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

        try:
            no_terminales = _pendientes_de_la_base(conn, ruta.name, time.time())
        except _TablaAusenteError as exc:
            # Esquema desconocido ⇒ no se puede afirmar que no hay trabajo
            # pendiente. Se declara ILEGIBLE, que NO es admisible: bloquear es
            # la única respuesta honesta ante la incertidumbre (R6: los errores
            # de consulta y los schemas desconocidos DEBEN bloquear).
            return InformeDeBase(ruta=ruta, estado=ESTADO_ILEGIBLE, detalle=str(exc))
        except sqlite3.Error as exc:
            # Un error de consulta es incertidumbre, no un cero.
            return InformeDeBase(ruta=ruta, estado=ESTADO_ILEGIBLE, detalle=str(exc))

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
    # R6/REV-05: ``raiz.raiz.name`` NO identifica una raíz. El caso normal es que
    # dos raíces legadas se llamen igual —``.skyclaw_backups`` de dos CWD
    # distintos— y entonces la segunda copia PISABA a la primera: el operador
    # quedaba con un backup, el de la raíz que no tenía trabajo pendiente, y
    # creía tener dos. El sufijo sale de la ruta ABSOLUTA de la raíz, en orden
    # de aparición, para que el destino sea estable entre corridas.
    nombres_vistos: dict[str, int] = {}
    for raiz in inventario.raices:
        if not raiz.existe:
            continue
        etiqueta = raiz.raiz.name
        if etiqueta in nombres_vistos:
            nombres_vistos[etiqueta] += 1
            etiqueta = f"{etiqueta}__{nombres_vistos[etiqueta]}"
        else:
            nombres_vistos[etiqueta] = 1
        for base in raiz.bases:
            if base.estado in (ESTADO_AUSENTE, ESTADO_ILEGIBLE, ESTADO_SIN_PERMISO):
                continue
            relativa = base.ruta.relative_to(raiz.raiz)
            destino_base = destino / etiqueta / relativa
            _backup_consistente(base.ruta, destino_base)
            copiadas.append(destino_base)
            logger.info(
                "Estado legado preservado",
                extra={"origen": str(base.ruta), "destino": str(destino_base)},
            )
    return tuple(copiadas)
