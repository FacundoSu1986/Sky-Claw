"""Admisión durable del único dominio cooperante de load-order por usuario."""

from __future__ import annotations

import asyncio
import contextlib
import enum
import logging
import os
import pathlib
import stat
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Self, TypeVar

from aiosqlite import Error as SQLiteError

from sky_claw.app.core.db_lifecycle import DatabaseLifecycleConfig, DatabaseLifecycleManager
from sky_claw.app.db.locks import (
    DistributedLockManager,
    LockAcquisitionError,
    LockLeaseLostError,
    LockReleaseError,
    SnapshotTransactionLock,
)
from sky_claw.app.security.links import link_kind_and_identity_or_raise
from sky_claw.config import SystemPaths

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine
    from types import TracebackType

    import aiosqlite

    from sky_claw.app.db.locks import LockInfo
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager

logger = logging.getLogger(__name__)

LOAD_ORDER_RESOURCE_ID = "load-order"
_PLAZO_MUTACION_S = 120.0
_PLAZO_ENTRADA_S = 30.0
_PLAZO_CANCELACION_S = 15.0
_EN_VUELO: set[asyncio.Task[Any]] = set()
#: Toda mutación de load-order de ESTE proceso, desde que ``drenar_mutacion`` la crea hasta que termina (venza o no su
#: plazo). La recuperación de la reserva se niega mientras haya una (review #1152).
_MUTACIONES_LOCALES: set[asyncio.Task[Any]] = set()
#: Barrera de la recuperación (review #1152): mientras una recuperación de este proceso va de su primera comprobación
#: al commit del DELETE, ``drenar_mutacion`` no crea mutaciones nuevas.
_RECUPERACION_EN_CURSO: set[object] = set()
_T = TypeVar("_T")
_CORTE_HABILITADO = b"load-order-v1\n"
_RESERVAS_SQL = """
CREATE TABLE IF NOT EXISTS load_order_reservation (
    slot INTEGER PRIMARY KEY CHECK (slot = 1),
    token TEXT NOT NULL,
    agent TEXT NOT NULL
)
"""


class DrenajeLoadOrderIndeterminadoError(LockLeaseLostError):
    """Se agotó la observación. La operación y su reserva pueden seguir activas."""


# ---------------------------------------------------------------------------
# Cutover: habilitar la autoridad durable de load-order (rig MVP 2026-12-07, P11)
# ---------------------------------------------------------------------------
# Un usuario nuevo no tiene `locks.db` ni `cutover-v1`, y sin ellos ninguna operación de load-order se admite. Antes
# sólo el runbook de laboratorio sabía provisionarlos (docs/design/specs/load-order-cutover-laboratorio.md, pasos 5 y
# 6). `provisionar_cutover` es ESA receta, y es la única pieza del producto que escribe la marca: la GUI (botón con
# confirmación) y `--mode load-order-cutover` la llaman. Sólo habilita una autoridad NUEVA: cualquier rastro previo es
# un estado que el runbook manda inspeccionar a mano, y se falla cerrado sin tocar nada.

_NOMBRE_MARCA = "cutover-v1"
RUNBOOK_CUTOVER = "docs/design/specs/load-order-cutover-laboratorio.md"
COMO_HABILITAR_EL_ORDEN = (
    "Falta habilitar el orden de carga en este usuario. Cerrá cualquier otra versión de Sky-Claw y usá "
    "«Habilitar orden de carga» en el resultado de «Ordenar Mods» de la GUI, o `--mode load-order-cutover "
    '--cutover-action provision --cutover-evidence "<qué verificaste>"`.'
)


class EstadoCutover(enum.StrEnum):
    """Estado de la autoridad durable de load-order de este usuario."""

    NO_PROVISIONADO = "no_provisionado"
    PROVISIONADO = "provisionado"
    INDETERMINADO = "indeterminado"


@dataclass(frozen=True, slots=True)
class DiagnosticoCutover:
    estado: EstadoCutover
    detalle: str = ""


class CutoverNoProvisionadoError(LockAcquisitionError):
    """Usuario nuevo: la autoridad no existe y se puede habilitar. Lleva la salida en el mensaje."""

    def __init__(self, agent_id: str) -> None:
        super().__init__(LOAD_ORDER_RESOURCE_ID, agent_id, COMO_HABILITAR_EL_ORDEN)


class CutoverIndeterminadoError(RuntimeError):
    """Hay rastros de una autoridad previa o parcial: no se habilita, se inspecciona con el runbook."""


def _raiz_de_estado(state_root: pathlib.Path | None) -> pathlib.Path:
    return (state_root if state_root is not None else SystemPaths.runtime_state_dir()).resolve()


def rutas_autoridad_load_order(state_root: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """Devuelve las rutas de la DB y la marca sin abrir, provisionar ni resolver enlaces."""
    directorio = state_root / "load_order"
    return directorio / "locks.db", directorio / _NOMBRE_MARCA


def _verificar_autoridad(raiz: pathlib.Path) -> None:
    """Gate de admisión: la autoridad está completa, sin enlaces y sin fences legacy. Lanza ``OSError`` si no."""
    db_path, marca = rutas_autoridad_load_order(raiz)
    directorio = db_path.parent
    for ruta in (
        directorio,
        db_path,
        db_path.with_suffix(".db-wal"),
        db_path.with_suffix(".db-shm"),
        marca,
    ):
        enlace, identidad = link_kind_and_identity_or_raise(ruta)
        if enlace is not None:
            raise OSError(f"Ruta de coordinación de load-order enlazada: {ruta}")
        if identidad is not None:
            if ruta == directorio:
                if not stat.S_ISDIR(identidad.st_mode):
                    raise OSError(f"Se esperaba un directorio de coordinación: {ruta}")
            elif not stat.S_ISREG(identidad.st_mode) or identidad.st_nlink != 1:
                raise OSError(f"Archivo de coordinación no regular o compartido: {ruta}")
    if not db_path.is_file():
        raise OSError("Falta la DB durable de load-order; cutover no provisionado o estado retirado")
    try:
        with marca.open("rb") as archivo:
            if archivo.read(len(_CORTE_HABILITADO) + 1) != _CORTE_HABILITADO:
                raise OSError("Marcador de cutover de load-order inválido")
    except FileNotFoundError as exc:
        raise OSError(
            "Falta el cutover de load-order autorizado tras la parada coordinada de versiones legacy"
        ) from exc

    # Los marcadores P1 previos al cutover también ocupan el dominio. El
    # orden se comprueba antes de admitir un titular y nunca se los adopta.
    for ruta_legacy in (raiz / "grass_cache", raiz / "grass_cache" / "fence"):
        enlace, identidad = link_kind_and_identity_or_raise(ruta_legacy)
        if enlace is not None or (identidad is not None and not stat.S_ISDIR(identidad.st_mode)):
            raise OSError(f"Estado de fences legacy indeterminado: {ruta_legacy}")
    try:
        if any((raiz / "grass_cache" / "fence").iterdir()):
            raise OSError("Hay un fence de precache previo al cutover; requiere recuperación manual")
    except FileNotFoundError:
        pass


def _rastros_de_una_autoridad(raiz: pathlib.Path) -> list[str]:
    """Todo lo que impide tratar al usuario como nuevo: contenido del dominio, enlaces o fences de Grass."""
    rastros: list[str] = []
    db_path, _ = rutas_autoridad_load_order(raiz)
    directorio = db_path.parent
    enlace, identidad = link_kind_and_identity_or_raise(directorio)
    if enlace is not None or (identidad is not None and not stat.S_ISDIR(identidad.st_mode)):
        rastros.append(f"{directorio} no es un directorio propio")
    elif identidad is not None:
        rastros.extend(str(hijo) for hijo in sorted(directorio.iterdir()))
    for ruta_legacy in (raiz / "grass_cache", raiz / "grass_cache" / "fence"):
        enlace, identidad = link_kind_and_identity_or_raise(ruta_legacy)
        if enlace is not None or (identidad is not None and not stat.S_ISDIR(identidad.st_mode)):
            rastros.append(f"{ruta_legacy} no es un directorio propio")
    with contextlib.suppress(FileNotFoundError, NotADirectoryError):
        rastros.extend(str(hijo) for hijo in sorted((raiz / "grass_cache" / "fence").iterdir()))
    return rastros


def estado_cutover(state_root: pathlib.Path | None = None) -> DiagnosticoCutover:
    """Lee el estado de la autoridad sin abrir SQLite ni escribir. Nunca lanza.

    ``NO_PROVISIONADO`` es sólo el usuario nuevo de verdad: ni el directorio de load-order tiene contenido ni hay
    fences de Grass. Una autoridad completa que pasa el gate de admisión es ``PROVISIONADO``. Todo lo demás es
    ``INDETERMINADO`` con el motivo.
    """
    raiz = _raiz_de_estado(state_root)
    try:
        rastros = _rastros_de_una_autoridad(raiz)
        if not rastros:
            return DiagnosticoCutover(EstadoCutover.NO_PROVISIONADO)
        _verificar_autoridad(raiz)
    except OSError as exc:
        return DiagnosticoCutover(EstadoCutover.INDETERMINADO, str(exc))
    return DiagnosticoCutover(EstadoCutover.PROVISIONADO)


def _crear_marca(marca: pathlib.Path) -> None:
    """Crea la marca sin reemplazar nada (``O_EXCL``), con fsync, y verifica los bytes."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    descriptor = os.open(marca, flags, 0o600)
    try:
        os.write(descriptor, _CORTE_HABILITADO)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    if marca.read_bytes() != _CORTE_HABILITADO:
        raise CutoverIndeterminadoError(f"La marca {marca} no quedó con el contenido esperado. Ver {RUNBOOK_CUTOVER}.")


#: Las tablas que deja el paso 5 del runbook y su conteo, como consultas literales (sin armar SQL con texto).
_CONTEO_POR_TABLA = {
    "resource_locks": "SELECT COUNT(*) FROM resource_locks",
    "load_order_reservation": "SELECT COUNT(*) FROM load_order_reservation",
}


async def _primer_valor(conn: aiosqlite.Connection, sql: str) -> object:
    async with conn.execute(sql) as cursor:
        fila = await cursor.fetchone()
    return None if fila is None else fila[0]


async def _comprobar_db_provisionada(conn: aiosqlite.Connection, db_path: pathlib.Path) -> None:
    """Paso 5 del runbook, verificación: ``quick_check``, WAL y las dos tablas vacías. Lanza si algo no cuadra."""
    problemas: list[str] = []
    if await _primer_valor(conn, "PRAGMA quick_check") != "ok":
        problemas.append("quick_check distinto de ok")
    if str(await _primer_valor(conn, "PRAGMA journal_mode")).lower() != "wal":
        problemas.append("journal_mode distinto de wal")
    tablas = {fila[0] for fila in await conn.execute_fetchall("SELECT name FROM sqlite_master WHERE type='table'")}
    for tabla, conteo in _CONTEO_POR_TABLA.items():
        if tabla not in tablas:
            problemas.append(f"falta la tabla {tabla}")
        elif await _primer_valor(conn, conteo) != 0:
            problemas.append(f"la tabla {tabla} no está vacía")
    if problemas:
        raise CutoverIndeterminadoError(
            f"La autoridad recién creada en {db_path} no pasó las comprobaciones ({'; '.join(problemas)}). "
            f"No se creó la marca. Ver {RUNBOOK_CUTOVER}."
        )


async def provisionar_cutover(evidencia: str, *, state_root: pathlib.Path | None = None) -> DiagnosticoCutover:
    """Habilita la autoridad durable de load-order de un usuario nuevo (pasos 5 y 6 del runbook).

    *evidencia* es lo que el operador verificó (que no queda otra versión de Sky-Claw abierta); es obligatoria y queda
    en el log como ``CRITICAL``. Sobre una autoridad ya habilitada no toca nada y devuelve ``PROVISIONADO``. Sobre
    cualquier estado parcial lanza :class:`CutoverIndeterminadoError` sin escribir. La E/S de disco corre fuera del
    event loop; SQLite pasa por el lifecycle del repo, como el gate de admisión.
    """
    if not evidencia or not evidencia.strip():
        raise ValueError("Para habilitar el orden de carga hace falta la evidencia de qué verificaste.")
    raiz = _raiz_de_estado(state_root)
    previo = await asyncio.to_thread(estado_cutover, raiz)
    if previo.estado is EstadoCutover.PROVISIONADO:
        return previo
    if previo.estado is EstadoCutover.INDETERMINADO:
        raise CutoverIndeterminadoError(
            f"No se habilita el orden de carga: hay un estado previo que hay que revisar a mano ({previo.detalle}). "
            f"Seguí el runbook {RUNBOOK_CUTOVER}."
        )
    db_path, marca = rutas_autoridad_load_order(raiz)
    directorio = db_path.parent
    await asyncio.to_thread(directorio.mkdir, parents=True, exist_ok=True)
    logger.critical("Cutover de load-order: se habilita la autoridad durable en %s. Evidencia: %s", db_path, evidencia)
    # El gestor y el lifecycle son los de la coordinación: ningún sitio nuevo arma un DistributedLockManager
    # (censos de `test_m011_lifecycle_migration` y `test_d01_r5_base_canonica_y_cutover`).
    async with LoadOrderCoordination(raiz) as coordinacion:
        await coordinacion._crear_autoridad()
    try:
        await asyncio.to_thread(_crear_marca, marca)
    except FileExistsError:
        # Otra habilitación (otra pestaña u otro proceso) escribió la marca entre la lectura y acá. No se reemplaza:
        # decide el gate de admisión de abajo, igual que si la hubiera escrito esta llamada.
        logger.warning("Cutover de load-order: la marca ya existía al crearla; se verifica la autoridad existente.")
    final = await asyncio.to_thread(estado_cutover, raiz)
    if final.estado is not EstadoCutover.PROVISIONADO:
        raise CutoverIndeterminadoError(
            f"La autoridad quedó en estado {final.estado.value} ({final.detalle}). Ver {RUNBOOK_CUTOVER}."
        )
    logger.critical("Cutover de load-order habilitado en %s.", directorio)
    return final


class ReservaPendienteError(LockAcquisitionError):
    """Otra operación dejó la reserva de load-order pendiente: hay que recuperarla (``recuperar_reserva``)."""


class ReservaNoRecuperableError(RuntimeError):
    """La reserva pendiente no se puede recuperar: falta una prueba o el estado no es el esperado. No se tocó nada."""


@dataclass(frozen=True)
class EstadoReserva:
    """Qué reserva de load-order hay (``token``/``agente`` en ``None`` si no hay) y si un lease sigue vigente."""

    token: str | None
    agente: str | None
    lease_vigente: bool


async def _leer_estado_reserva(conn: aiosqlite.Connection) -> EstadoReserva:
    async with conn.execute("SELECT token, agent FROM load_order_reservation WHERE slot=1") as cursor:
        fila = await cursor.fetchone()
    async with conn.execute(
        "SELECT 1 FROM resource_locks WHERE resource_id=? AND expires_at>?", (LOAD_ORDER_RESOURCE_ID, time.time())
    ) as cursor:
        lease = await cursor.fetchone() is not None
    if fila is None:
        return EstadoReserva(None, None, lease)
    return EstadoReserva(str(fila[0]), str(fila[1]), lease)


async def _exigir_autoridad(raiz: pathlib.Path) -> None:
    diagnostico = await asyncio.to_thread(estado_cutover, raiz)
    if diagnostico.estado is not EstadoCutover.PROVISIONADO:
        raise ReservaNoRecuperableError(
            f"El orden de carga no está habilitado ({diagnostico.estado.value}"
            f"{': ' + diagnostico.detalle if diagnostico.detalle else ''}); no hay reserva que recuperar."
        )


def hay_mutacion_de_load_order_en_vuelo() -> bool:
    """Si este proceso tiene una mutación de load-order sin terminar (la consulta el cierre de la GUI, P21)."""
    return any(not tarea.done() for tarea in (*_EN_VUELO, *_MUTACIONES_LOCALES))


def _exigir_sin_mutaciones_locales() -> None:
    if hay_mutacion_de_load_order_en_vuelo():
        raise ReservaNoRecuperableError(
            "Este Sky-Claw tiene una operación de load-order en vuelo: la reserva puede ser suya. Esperá a que termine "
            "o cerrá Sky-Claw y recuperala desde la línea de comandos."
        )


async def estado_reserva(*, state_root: pathlib.Path | None = None) -> EstadoReserva:
    """Lee la reserva de load-order y si hay un lease vigente, sin escribir."""
    raiz = _raiz_de_estado(state_root)
    await _exigir_autoridad(raiz)
    async with (
        LoadOrderCoordination(raiz) as coordinacion,
        coordinacion._lifecycle.operation(coordinacion.db_path) as conn,
    ):
        return await _leer_estado_reserva(conn)


async def recuperar_reserva(token: str, evidencia: str, *, state_root: pathlib.Path | None = None) -> EstadoReserva:
    """Recuperación supervisada de una reserva de load-order pendiente (rig MVP 10/12, P24).

    La reserva no expira: sólo la retira el operador, reconociendo al titular por *token* y con *evidencia* de que
    ningún proceso puede seguir tocando ``plugins.txt``/``loadorder.txt`` y de cómo quedaron esos archivos (queda en
    el log como ``CRITICAL``). Se niega, sin tocar nada, si el token no es el de la reserva, si un lease de load-order
    sigue vigente o si este proceso tiene una operación de load-order en vuelo. El borrado es una sola sentencia en
    ``BEGIN IMMEDIATE`` que vuelve a exigir token y ausencia de lease: no hay ventana entre comprobar y borrar.
    """
    if not evidencia or not evidencia.strip():
        raise ValueError("Para recuperar la reserva hace falta la evidencia de qué verificaste.")
    if not token or not token.strip():
        raise ReservaNoRecuperableError("Falta el token de la reserva (lo muestra el estado).")
    _exigir_sin_mutaciones_locales()
    # Barrera en el mismo tick que la comprobación: ninguna mutación nueva nace hasta después del commit.
    marca = object()
    _RECUPERACION_EN_CURSO.add(marca)
    try:
        raiz = _raiz_de_estado(state_root)
        await _exigir_autoridad(raiz)
        async with (
            LoadOrderCoordination(raiz) as coordinacion,
            coordinacion._lifecycle.transaction(coordinacion.db_path) as conn,
        ):
            await conn.execute("BEGIN IMMEDIATE")
            previo = await _leer_estado_reserva(conn)
            if previo.token is None:
                raise ReservaNoRecuperableError("No hay ninguna reserva de load-order pendiente.")
            if previo.token != token:
                raise ReservaNoRecuperableError("El token no es el de la reserva pendiente: no se tocó nada.")
            # Se vuelve a mirar tras los ``await`` de arriba: una mutación que nació mientras tanto también frena.
            _exigir_sin_mutaciones_locales()
            if previo.lease_vigente:
                raise ReservaNoRecuperableError(
                    "Hay un lease de load-order vigente: una operación puede seguir viva. Esperá a que venza y reintentá."
                )
            async with conn.execute(
                "DELETE FROM load_order_reservation WHERE slot=1 AND token=? AND NOT EXISTS "
                "(SELECT 1 FROM resource_locks WHERE resource_id=? AND expires_at>?)",
                (token, LOAD_ORDER_RESOURCE_ID, time.time()),
            ) as cursor:
                if cursor.rowcount != 1:
                    raise ReservaNoRecuperableError("La reserva cambió mientras se recuperaba: no se tocó nada.")
    finally:
        _RECUPERACION_EN_CURSO.discard(marca)
    logger.critical(
        "Reserva de load-order recuperada por el operador (token=%s, agente=%s). Evidencia: %s",
        token,
        previo.agente,
        evidencia,
    )
    return previo


class LoadOrderCoordination:
    """Una reserva no expirable sostiene la exclusión al caducar el lease."""

    def __init__(self, state_root: pathlib.Path | None = None) -> None:
        raiz = state_root if state_root is not None else SystemPaths.runtime_state_dir()
        self._raiz = raiz.resolve()
        self.db_path, _ = rutas_autoridad_load_order(self._raiz)
        self._lifecycle = DatabaseLifecycleManager(
            config=DatabaseLifecycleConfig(
                enable_auto_checkpoint=False,
                enable_signal_handlers=False,
                synchronous_mode="FULL",
                recover_orphaned_wal=False,
            ),
        )
        self._manager = DistributedLockManager(db_path=self.db_path, lifecycle=self._lifecycle)
        self._guardia = asyncio.Lock()
        self._inicializado = False

    def _verificar_rutas(self) -> None:
        _verificar_autoridad(self._raiz)

    async def _crear_autoridad(self) -> None:
        """Paso 5 del runbook: ``initialize()`` del gestor, el DDL de reservas y su verificación.

        Sólo la llama :func:`provisionar_cutover`, después de comprobar que el usuario es nuevo. El DDL corre en
        ``transactional_bootstrap``, la ventana cross-process del lifecycle (``tests/test_bootstrap_lock_invariant.py``):
        otro proceso que habilite a la vez no puede dejar el schema a medias.
        """
        async with self._guardia:
            await self._manager.initialize()
            self._inicializado = True
        async with self._lifecycle.transactional_bootstrap(self.db_path) as conn:
            await conn.execute(_RESERVAS_SQL)
        async with self._lifecycle.operation(self.db_path) as conn:
            await _comprobar_db_provisionada(conn, self.db_path)

    async def _reservar(self, agent_id: str, token: str) -> None:
        # Un usuario nuevo recibe la salida escrita, no un «Lock contention» (rig MVP 2026-12-07, P11). Un estado
        # parcial NO entra por acá: sigue siendo el rechazo genérico del gate, que no ofrece habilitar.
        if (await asyncio.to_thread(estado_cutover, self._raiz)).estado is EstadoCutover.NO_PROVISIONADO:
            raise CutoverNoProvisionadoError(agent_id)
        try:
            await asyncio.to_thread(self._verificar_rutas)
            async with self._guardia:
                if not self._inicializado:
                    await self._manager.initialize()
                    self._inicializado = True
            async with (
                self._lifecycle.transaction(self.db_path) as conn,
                conn.execute(
                    "INSERT INTO load_order_reservation(slot, token, agent) VALUES (1, ?, ?) "
                    "ON CONFLICT(slot) DO NOTHING",
                    (token, agent_id),
                ) as cursor,
            ):
                if cursor.rowcount != 1:
                    raise ReservaPendienteError(
                        LOAD_ORDER_RESOURCE_ID, agent_id, "Hay una reserva durable de load-order pendiente"
                    )
        except ReservaPendienteError:
            raise
        except (OSError, SQLiteError, RuntimeError) as exc:
            raise LockAcquisitionError(LOAD_ORDER_RESOURCE_ID, agent_id, str(exc)) from exc

    async def _compensar_entrada(self, token: str) -> None:
        """Una entrada abortada sólo puede compensar lo propio sin lease en vuelo."""
        async with self._lifecycle.transaction(self.db_path) as conn:
            await conn.execute(
                "DELETE FROM load_order_reservation WHERE slot=1 AND token=? AND NOT EXISTS "
                "(SELECT 1 FROM resource_locks WHERE resource_id=? AND expires_at>?)",
                (token, LOAD_ORDER_RESOURCE_ID, time.time()),
            )

    async def _verificar_reserva(self, token: str) -> None:
        async with (
            self._lifecycle.operation(self.db_path) as conn,
            conn.execute("SELECT token FROM load_order_reservation WHERE slot=1 AND token=?", (token,)) as cursor,
        ):
            if await cursor.fetchone() is None:
                raise LockReleaseError("La reserva de load-order ya no pertenece a esta operación")

    async def _cerrar_reserva(self, token: str, lease: LockInfo) -> None:
        """Retira la reserva por identidad conjunta en una sola transacción corta."""
        async with self._lifecycle.transaction(self.db_path) as conn:
            await conn.execute("BEGIN IMMEDIATE")
            async with conn.execute(
                "DELETE FROM load_order_reservation WHERE slot=1 AND token=? AND EXISTS "
                "(SELECT 1 FROM resource_locks WHERE resource_id=? AND agent_id=? "
                "AND acquired_at=? AND expires_at>?)",
                (token, LOAD_ORDER_RESOURCE_ID, lease.agent_id, lease.acquired_at, time.time()),
            ) as cursor:
                if cursor.rowcount != 1:
                    raise LockReleaseError("El token o lease de load-order no autoriza retirar la reserva")

    def transaccion(
        self,
        *,
        agent_id: str,
        snapshot_manager: FileSnapshotManager,
        target_files: list[pathlib.Path] | None = None,
        force_rollback: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> LoadOrderTransaction:
        return LoadOrderTransaction(
            self,
            agent_id=agent_id,
            snapshot_manager=snapshot_manager,
            target_files=target_files,
            force_rollback=force_rollback,
            metadata=metadata,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: TracebackType | None
    ) -> None:
        await self.close()

    async def close(self) -> None:
        async with self._guardia:
            try:
                await self._manager.close()
            finally:
                # El dueño de la conexión es el lifecycle: si el gestor falla o lo
                # cancelan, saltearlo dejaba vivo su hilo y el proceso no terminaba.
                await self._lifecycle.shutdown_all()
            self._inicializado = False


class LoadOrderTransaction(SnapshotTransactionLock):
    """El titular acredita el cierre antes de que vuelva a admitirse otro mutador."""

    def __init__(
        self,
        coordinacion: LoadOrderCoordination,
        *,
        agent_id: str,
        snapshot_manager: FileSnapshotManager,
        target_files: list[pathlib.Path] | None,
        force_rollback: bool,
        metadata: dict[str, Any] | None,
    ) -> None:
        super().__init__(
            lock_manager=coordinacion._manager,
            snapshot_manager=snapshot_manager,
            resource_id=LOAD_ORDER_RESOURCE_ID,
            agent_id=agent_id,
            target_files=target_files,
            force_rollback=force_rollback,
            metadata=metadata,
        )
        self._coordinacion = coordinacion
        self._token: str | None = None
        self._cierre_acreditado = False
        self._mutacion_iniciada = False
        self._entrada_confirmada = False
        self.fence_retirado = False
        self.reserva_liberada = False
        self.io_indeterminada = False
        self._fallo_de_cierre: LockReleaseError | None = None
        self._perfil_para_restaurar: Callable[[frozenset[str]], bool] | None = None
        self._restaurados: set[str] = set()
        self.rollback_vetado_por_deriva = False

    def exigir_perfil_para_restaurar(self, admite: Callable[[frozenset[str]], bool]) -> None:
        """Restringe la restauración si hay un editor externo que no participa del lock."""
        if not self._entrada_confirmada or self._perfil_para_restaurar is not None:
            raise LockReleaseError("La condición de restauración sólo se instala una vez bajo reserva")
        self._perfil_para_restaurar = admite

    def _perfil_admite_restaurar(self) -> bool:
        if self.rollback_vetado_por_deriva:
            return False
        if self._perfil_para_restaurar is None:
            return True
        try:
            if self._perfil_para_restaurar(frozenset(self._restaurados)):
                return True
        except Exception:
            logger.exception("No se pudo probar la identidad del perfil antes de restaurar")
        self.rollback_vetado_por_deriva = True
        return False

    async def __aenter__(self) -> Self:
        if self._token is not None:
            raise LockAcquisitionError(
                LOAD_ORDER_RESOURCE_ID, self._agent_id, "La transacción de load-order es de un uso"
            )
        self._token = uuid.uuid4().hex
        try:
            await self.drenar_mutacion(
                self._coordinacion._reservar(self._agent_id, self._token), plazo=_PLAZO_ENTRADA_S
            )
        except asyncio.CancelledError:
            if not self.io_indeterminada:
                await self._compensar_entrada()
            raise
        try:
            await super().__aenter__()
            self._entrada_confirmada = True
        except BaseException:
            if not self.cleanup_indeterminado:
                await self._compensar_entrada()
            raise
        return self

    async def _compensar_entrada(self) -> None:
        assert self._token is not None
        if not self._coordinacion._inicializado:
            return
        try:
            await self.drenar_mutacion(self._coordinacion._compensar_entrada(self._token), plazo=_PLAZO_ENTRADA_S)
        except (OSError, SQLiteError, RuntimeError):
            logger.exception("No se pudo compensar la entrada a load-order; se conserva la reserva")

    def acreditar_cierre(self) -> None:
        """El consumidor ya comprobó terminalidad y drenó sus mutaciones."""
        if not self._entrada_confirmada:
            raise LockReleaseError("No se puede acreditar el cierre sin admisión")
        if self.io_indeterminada:
            raise DrenajeLoadOrderIndeterminadoError("La operación tiene E/S potencialmente activa")
        self._cierre_acreditado = True

    def iniciar_mutacion(self) -> None:
        """El consumidor va a iniciar trabajo cuya terminalidad debe acreditar."""
        self._mutacion_iniciada = True
        self._cierre_acreditado = False

    @property
    def _nada_que_restaurar(self) -> bool:
        """Con un editor externo vigilado, lo que no mutamos no se repone: se comprueba y se libera."""
        return self._perfil_para_restaurar is not None and not self._mutacion_iniciada and not self._force_rollback

    @property
    def rechazo_previo_cerrado(self) -> bool:
        """La operación frenó antes de mutar y se probó que el perfil sigue como al entrar."""
        return self._nada_que_restaurar and self.reserva_liberada

    async def assert_owned(self, *, verify_db: bool = True) -> None:
        if self.io_indeterminada:
            raise DrenajeLoadOrderIndeterminadoError("La reserva queda inmovilizada por E/S indeterminada")
        if self._token is None:
            raise LockReleaseError("No se adquirió una reserva de load-order")
        await self._coordinacion._verificar_reserva(self._token)
        await super().assert_owned(verify_db=verify_db)

    async def retirar_fence(self, retirar: Callable[[], None]) -> None:
        """Drena el unlink propio bajo reserva. El callback debe propagar todo fallo."""
        self.iniciar_mutacion()
        self.fence_retirado = False
        await self.assert_owned()
        await self.drenar_mutacion(asyncio.to_thread(retirar))
        await self.assert_owned()
        self.fence_retirado = True

    async def drenar_mutacion(self, trabajo: Coroutine[Any, Any, _T], *, plazo: float | None = None) -> _T:
        """Drena lo observable y conserva la reserva si la E/S no retorna."""
        if self.io_indeterminada:
            trabajo.close()
            raise DrenajeLoadOrderIndeterminadoError("La reserva tiene una operación indeterminada")
        if _RECUPERACION_EN_CURSO:
            trabajo.close()
            raise DrenajeLoadOrderIndeterminadoError("Se está recuperando la reserva de load-order; no se muta")
        reloj = asyncio.get_running_loop().time
        limite = reloj() + (_PLAZO_MUTACION_S if plazo is None else plazo)
        operacion = asyncio.create_task(trabajo)
        _MUTACIONES_LOCALES.add(operacion)
        operacion.add_done_callback(_MUTACIONES_LOCALES.discard)
        cancelacion: asyncio.CancelledError | None = None
        while not operacion.done():
            try:
                await asyncio.wait_for(asyncio.shield(operacion), timeout=max(0, limite - reloj()))
            except asyncio.CancelledError as exc:
                if cancelacion is None:
                    limite = min(limite, reloj() + _PLAZO_CANCELACION_S)
                cancelacion = exc
            except TimeoutError:
                break
            except Exception:
                break
        if not operacion.done():
            self.io_indeterminada = True
            self.iniciar_mutacion()
            _EN_VUELO.add(operacion)
            operacion.add_done_callback(self._registrar_desenlace_tardio)
            error = DrenajeLoadOrderIndeterminadoError(
                f"E/S indeterminada de load-order ({self._agent_id}, reserva {self._token}); "
                "se requiere acreditar terminalidad antes de recuperar"
            )
            logger.critical("%s", error)
            if cancelacion is not None:
                raise cancelacion from error
            raise error
        if cancelacion is not None:
            if not operacion.cancelled() and (fallo := operacion.exception()) is not None:
                logger.error("Mutación de load-order fallida durante cancelación", exc_info=fallo)
            raise cancelacion
        return operacion.result()

    @staticmethod
    def _registrar_desenlace_tardio(operacion: asyncio.Task[Any]) -> None:
        _EN_VUELO.discard(operacion)
        if not operacion.cancelled():
            logger.warning(
                "Terminó una operación de load-order indeterminada. La reserva sigue pendiente de recuperación.",
                exc_info=operacion.exception(),
            )

    async def _rollback_snapshots(self, *, exc_val: BaseException | None = None) -> None:
        if not self._cierre_acreditado or self.io_indeterminada:
            self.rollback_attempted = False
            self.rollback_vetoed_unknown_terminality = True
            return
        # Propiedad del cierre, no de cada `raise` del consumidor: sin mutación
        # iniciada no hay nada que reponer. Se decide acá para que un rechazo
        # nuevo no pueda olvidarse de declararlo y dejar la reserva retenida.
        sin_mutacion = self._nada_que_restaurar
        if sin_mutacion:
            # El finally de la clase base intenta liberar aun si se cancela la
            # revalidación. Hasta terminarla no hay prueba de cierre.
            self.rollback_attempted = False
            self._cierre_acreditado = False
        try:
            # Acotada: la comprobación espera el lock de escritura de la DB sin
            # plazo propio. Un vencimiento (TimeoutError ⊂ OSError) bloquea el
            # rollback igual que una lease perdida, sin restaurar nada.
            await asyncio.wait_for(self.assert_owned(), timeout=_PLAZO_MUTACION_S)
        except asyncio.CancelledError:
            self.rollback_attempted = False
            self._cierre_acreditado = False
            raise
        except (LockLeaseLostError, LockReleaseError, SQLiteError, RuntimeError, OSError) as exc:
            self.rollback_failures = [str(exc) or "comprobación de titularidad vencida"]
            self._fallo_de_cierre = LockReleaseError(f"Rollback de load-order bloqueado: {exc}")
            return
        if not self._perfil_admite_restaurar():
            self.rollback_attempted = False
            self.rollback_failures = ["El perfil cambió fuera de la transacción. Se conserva la reserva."]
            return
        if sin_mutacion:
            if hay_mutacion_de_load_order_en_vuelo():
                self.rollback_vetoed_unknown_terminality = True
            else:
                self.acreditar_cierre()
            return
        # Cada restauración se drena POR SEPARADO (ver `_restaurar_snapshot`).
        # Drenar el bucle entero dejaba, al vencer el plazo, el bucle base
        # corriendo en segundo plano: restauraba el siguiente archivo sin lease
        # viva y `rollback_completed` daba True con la restauración en vuelo.
        await super()._rollback_snapshots(exc_val=exc_val)

    async def _restaurar_snapshot(self, snap: Any) -> None:
        """Autoriza y drena UNA restauración; ninguna nueva sin lease ni tras E/S indeterminada.

        Un fallo acá (lease perdida, drenaje vencido o una restauración previa
        indeterminada) lo registra el bucle base en ``rollback_failures``, así
        que ``rollback_completed`` sólo es True si TODAS se observaron completas.
        """
        if self.io_indeterminada:
            raise DrenajeLoadOrderIndeterminadoError("Una restauración previa quedó indeterminada; no se autoriza otra")
        restaurar = super()._restaurar_snapshot

        async def _autorizada() -> None:
            # La comprobación de titularidad espera el lock de escritura de la DB
            # sin plazo propio: corre DENTRO del mismo presupuesto de drenaje que
            # la restauración, así un lock retenido no cuelga el rollback.
            await self.assert_owned()
            # Si el drenaje venció mientras se comprobaba la titularidad, esta
            # tarea sigue viva protegida: no puede empezar a restaurar tarde.
            if self.io_indeterminada:
                raise DrenajeLoadOrderIndeterminadoError(
                    "El drenaje venció durante la comprobación de titularidad; no se restaura"
                )
            if not self._perfil_admite_restaurar():
                raise LockReleaseError("Se detectó otra escritura durante la restauración del perfil")
            await restaurar(snap)
            self._restaurados.add(snap.original_path)

        await self.drenar_mutacion(_autorizada())

    async def _safe_release(self, *, acquired_at: float | None = None) -> bool:
        if (
            self._cierre_acreditado
            and not self.lease_lost
            and not self.rollback_failures
            and not self.rollback_vetoed_unknown_terminality
            and not self.rollback_vetado_por_deriva
            and self._token is not None
            and self.lock_info is not None
        ):
            try:
                await self._coordinacion._cerrar_reserva(self._token, self.lock_info)
                self.reserva_liberada = True
            except (LockReleaseError, OSError, SQLiteError, RuntimeError) as exc:
                self._fallo_de_cierre = LockReleaseError(f"Se conserva la reserva de load-order: {exc}")
                logger.warning("%s", self._fallo_de_cierre)
        return await super()._safe_release(acquired_at=acquired_at)

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: TracebackType | None
    ) -> None:
        await super().__aexit__(exc_type, exc_val, exc_tb)
        if exc_type is None:
            if self._fallo_de_cierre is not None:
                raise self._fallo_de_cierre
            if not self._cierre_acreditado or self.rollback_failures or self.rollback_vetoed_unknown_terminality:
                raise LockReleaseError("Cierre de load-order sin acreditar; se conserva la reserva durable")
