"""Admisión durable del único dominio cooperante de load-order por usuario."""

from __future__ import annotations

import asyncio
import logging
import stat
import time
import uuid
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
    import pathlib
    from collections.abc import Callable, Coroutine
    from types import TracebackType

    from sky_claw.app.db.locks import LockInfo
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager

logger = logging.getLogger(__name__)

LOAD_ORDER_RESOURCE_ID = "load-order"
_PLAZO_MUTACION_S = 120.0
_PLAZO_ENTRADA_S = 30.0
_PLAZO_CANCELACION_S = 15.0
_EN_VUELO: set[asyncio.Task[Any]] = set()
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


class LoadOrderCoordination:
    """Una reserva no expirable sostiene la exclusión al caducar el lease."""

    def __init__(self, state_root: pathlib.Path | None = None) -> None:
        raiz = state_root if state_root is not None else SystemPaths.runtime_state_dir()
        self._raiz = raiz.resolve()
        self._directorio = self._raiz / "load_order"
        self.db_path = self._directorio / "locks.db"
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
        for ruta in (
            self._directorio,
            self.db_path,
            self.db_path.with_suffix(".db-wal"),
            self.db_path.with_suffix(".db-shm"),
            self._directorio / "cutover-v1",
        ):
            enlace, identidad = link_kind_and_identity_or_raise(ruta)
            if enlace is not None:
                raise OSError(f"Ruta de coordinación de load-order enlazada: {ruta}")
            if identidad is not None:
                if ruta == self._directorio:
                    if not stat.S_ISDIR(identidad.st_mode):
                        raise OSError(f"Se esperaba un directorio de coordinación: {ruta}")
                elif not stat.S_ISREG(identidad.st_mode) or identidad.st_nlink != 1:
                    raise OSError(f"Archivo de coordinación no regular o compartido: {ruta}")
        if not self.db_path.is_file():
            raise OSError("Falta la DB durable de load-order; cutover no provisionado o estado retirado")
        try:
            with (self._directorio / "cutover-v1").open("rb") as archivo:
                if archivo.read(len(_CORTE_HABILITADO) + 1) != _CORTE_HABILITADO:
                    raise OSError("Marcador de cutover de load-order inválido")
        except FileNotFoundError as exc:
            raise OSError(
                "Falta el cutover de load-order autorizado tras la parada coordinada de versiones legacy"
            ) from exc

        # Los marcadores P1 previos al cutover también ocupan el dominio. El
        # orden se comprueba antes de admitir un titular y nunca se los adopta.
        for ruta_legacy in (self._raiz / "grass_cache", self._raiz / "grass_cache" / "fence"):
            enlace, identidad = link_kind_and_identity_or_raise(ruta_legacy)
            if enlace is not None or (identidad is not None and not stat.S_ISDIR(identidad.st_mode)):
                raise OSError(f"Estado de fences legacy indeterminado: {ruta_legacy}")
        try:
            if any((self._raiz / "grass_cache" / "fence").iterdir()):
                raise OSError("Hay un fence de precache previo al cutover; requiere recuperación manual")
        except FileNotFoundError:
            pass

    async def _reservar(self, agent_id: str, token: str) -> None:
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
                    raise LockAcquisitionError(
                        LOAD_ORDER_RESOURCE_ID, agent_id, "Hay una reserva durable de load-order pendiente"
                    )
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
            await self._manager.close()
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
        self._entrada_confirmada = False
        self.fence_retirado = False
        self.reserva_liberada = False
        self.io_indeterminada = False
        self._fallo_de_cierre: LockReleaseError | None = None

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
        self._cierre_acreditado = False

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
        reloj = asyncio.get_running_loop().time
        limite = reloj() + (_PLAZO_MUTACION_S if plazo is None else plazo)
        operacion = asyncio.create_task(trabajo)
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
        if not self._cierre_acreditado:
            self.rollback_attempted = False
            self.rollback_vetoed_unknown_terminality = True
            return
        try:
            # Acotada: la comprobación espera el lock de escritura de la DB sin
            # plazo propio. Un vencimiento (TimeoutError ⊂ OSError) bloquea el
            # rollback igual que una lease perdida, sin restaurar nada.
            await asyncio.wait_for(self.assert_owned(), timeout=_PLAZO_MUTACION_S)
        except (LockLeaseLostError, LockReleaseError, SQLiteError, RuntimeError, OSError) as exc:
            self.rollback_failures = [str(exc) or "comprobación de titularidad vencida"]
            self._fallo_de_cierre = LockReleaseError(f"Rollback de load-order bloqueado: {exc}")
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
            await restaurar(snap)

        await self.drenar_mutacion(_autorizada())

    async def _safe_release(self, *, acquired_at: float | None = None) -> bool:
        if (
            self._cierre_acreditado
            and not self.lease_lost
            and not self.rollback_failures
            and not self.rollback_vetoed_unknown_terminality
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
