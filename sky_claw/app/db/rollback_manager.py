# sky_claw/db/rollback_manager.py

from __future__ import annotations

import logging
import pathlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from .journal import JournalSnapshotError, OperationJournal, OperationStatus, OperationType
from .load_order_coordination import LoadOrderCoordination
from .locks import LockError

if TYPE_CHECKING:
    from .journal import JournalEntry
    from .snapshot_manager import CleanupResult, FileSnapshotManager, SnapshotInfo, SnapshotStats

logger = logging.getLogger(__name__)

#: Clave de la metadata de la operación donde queda el motivo de un deshacer que falló.
_DESHACER_FALLIDO = "deshacer_fallido"


class RollbackError(Exception):
    """Error durante operación de rollback."""

    pass


@dataclass(frozen=True)
class RollbackResult:
    """Resultado inmutable de una operación de rollback.

    ``frozen=True`` garantiza que el resultado no pueda ser mutado después
    de la construcción, previniendo bugs por asignación accidental de campos
    (ej. ``result.success = False`` que enmascararía el resultado real del rollback).
    """

    success: bool
    transaction_id: int | None = None
    entries_restored: int = 0
    files_deleted: int = 0
    errors: tuple[str, ...] = ()
    dry_run: bool = False
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))


def _desenlace_previo(entry: JournalEntry) -> RollbackResult | None:
    """Lo que dejó un deshacer anterior de ``entry``; ``None`` si todavía no hubo ninguno.

    En los dos casos el reintento no toca el disco: la copia es vieja y una
    operación posterior pudo cambiar el archivo (T2-02 y review del PR #257).
    """
    if entry.status == OperationStatus.ROLLED_BACK:
        logger.info("La entrada %s ya estaba deshecha", entry.id)
        return RollbackResult(success=True, transaction_id=entry.id)
    motivo = entry.metadata.get(_DESHACER_FALLIDO) if isinstance(entry.metadata, dict) else None
    if motivo is None:
        return None
    return RollbackResult(
        success=False,
        transaction_id=entry.id,
        errors=(
            f"Un intento anterior de deshacer falló ({motivo}) y no se repite para no pisar cambios posteriores. "
            f"La copia previa de {entry.target_path} debería estar en {entry.snapshot_path}",
        ),
    )


def _nunca_llego_a_crearse(entry: JournalEntry) -> bool:
    """``FILE_CREATE`` es el único tipo que afirma que antes no había nada: si tampoco hay nada ahora, está deshecho."""
    if entry.operation_type != OperationType.FILE_CREATE:
        return False
    try:
        pathlib.Path(entry.target_path).lstat()
    except FileNotFoundError:
        return True
    except OSError as exc:
        logger.warning("No se pudo comprobar si existe %s: %s", entry.target_path, exc)
    return False


def _fallo(entry: JournalEntry, log_scope: str, *motivos: str) -> RollbackResult:
    """El motivo va también al log: ``SyncEngine`` no guarda ``errors``."""
    logger.error("Falló el rollback de %s (entry=%s): %s", log_scope, entry.id, "; ".join(motivos))
    return RollbackResult(success=False, transaction_id=entry.id, errors=motivos)


class RollbackManager:
    """Gestiona operaciones de rollback para archivos."""

    def __init__(
        self,
        journal: OperationJournal,
        snapshot_manager: FileSnapshotManager,
    ) -> None:
        self._journal = journal
        self._snapshots = snapshot_manager

    async def __aenter__(self) -> RollbackManager:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        pass

    async def undo_last_operation(self, agent_id: str) -> RollbackResult:
        """
        Revierte la última operación de un agente.

        Flujo:
        1. Consultar Journal para obtener última operación 'COMPLETED' o 'FAILED'
        2. Delegar al FileSnapshotManager para restaurar archivo original
        3. Registrar el desenlace en el Journal (ver :meth:`_restore_and_mark`)

        Si el deshacer falla, la operación sigue siendo la última del agente: un
        reintento informa ese fallo y no pasa a deshacer la anterior.
        """
        # Obtener última operación
        entry = await self._journal.get_last_operation(agent_id, [OperationStatus.COMPLETED, OperationStatus.FAILED])

        if entry is None:
            return RollbackResult(
                success=False,
                transaction_id=None,
                errors=("No completed or failed operation found for agent",),
            )

        return await self._restore_entry(entry, log_scope=agent_id)

    async def undo_operation(self, entry_id: int) -> RollbackResult:
        """
        Revierte una operación puntual identificada por ``entry_id``.

        H-1: a diferencia de :meth:`undo_last_operation` (que resuelve "la última
        del agente" y puede revertir una operación ya comprometida de otro flujo
        concurrente que comparte ``agent_id``), esto deshace exactamente la
        operación que falló. Es idempotente (ver :func:`_desenlace_previo`).
        """
        entry = await self._journal.get_operation_by_id(entry_id)

        if entry is None:
            return RollbackResult(
                success=False,
                transaction_id=entry_id,
                errors=(f"No journal entry found for id={entry_id}",),
            )

        return await self._restore_entry(entry, log_scope=f"entry={entry_id}")

    async def _restore_entry(self, entry: JournalEntry, *, log_scope: str) -> RollbackResult:
        """Deshace una entry del journal, con la reserva de load-order si le corresponde.

        Lógica compartida por ``undo_last_operation`` y ``undo_operation``.
        """
        previo = _desenlace_previo(entry)
        if previo is not None:
            return previo
        target = pathlib.Path(entry.target_path)
        if not target.is_absolute():
            # Contra otra carpeta actual nombra otro archivo: se miraría o se escribiría el equivocado.
            return _fallo(entry, log_scope, f"La ruta {target} es relativa y no se sabe qué archivo es; no se deshizo")
        if entry.snapshot_path:
            resultado: RollbackResult | None = None
            try:
                destino = target.resolve()
                if {target.name.casefold(), destino.name.casefold()} & {"plugins.txt", "loadorder.txt"}:
                    async with (
                        LoadOrderCoordination() as coordinacion,
                        coordinacion.transaccion(
                            agent_id="journal-load-order-rollback", snapshot_manager=self._snapshots
                        ) as tx,
                    ):
                        actual = await self._journal.get_operation_by_id(entry.id)
                        if actual is None:
                            tx.acreditar_cierre()
                            resultado = _fallo(
                                entry, log_scope, f"La entrada {entry.id} ya no está en el historial; no se deshizo"
                            )
                            return resultado
                        resultado = _desenlace_previo(actual)
                        if resultado is not None:
                            tx.acreditar_cierre()
                            return resultado
                        await tx.assert_owned()
                        resultado = await tx.drenar_mutacion(self._restore_and_mark(actual, log_scope=log_scope))
                        if resultado.success:
                            tx.acreditar_cierre()
                        return resultado
            except (LockError, OSError, RuntimeError) as exc:
                # La reserva se queja al salir: la causa, si ya se sabe, va primero.
                return _fallo(entry, log_scope, *(resultado.errors if resultado else ()), str(exc))
        return await self._restore_and_mark(entry, log_scope=log_scope)

    async def _restore_and_mark(self, entry: JournalEntry, *, log_scope: str) -> RollbackResult:
        """Restaura desde la copia y registra el desenlace; nunca re-lanza el fallo.

        D-09: ``ROLLED_BACK`` y ``success=True`` significan que el archivo volvió
        a como estaba. Un fallo queda ``FAILED`` con su motivo, y eso alcanza
        para que el reintento no vuelva a restaurar (T2-02).
        """
        partial_errors: list[str] = []
        restored = 0

        # Restaurar archivo desde snapshot (best-effort, sin re-lanzar).
        # P1: incluir JournalSnapshotError porque el production FileSnapshotManager
        # envuelve OSError + checksum-mismatch en ese tipo.
        if entry.snapshot_path:
            try:
                await self._snapshots.restore_snapshot(
                    pathlib.Path(entry.snapshot_path), pathlib.Path(entry.target_path)
                )
                restored = 1
            except (OSError, JournalSnapshotError) as e:
                logger.critical(
                    "Rollback restore failed for %s (entry=%s): %s",
                    log_scope,
                    entry.id,
                    str(e),
                    exc_info=True,
                )
                partial_errors.append(f"snapshot_restore: {e}")
        elif not _nunca_llego_a_crearse(entry):
            # No tocó el disco, así que no deja marca: el reintento vuelve a mirar.
            # Tampoco borra el archivo creado: sería decidir por el usuario.
            return _fallo(
                entry, log_scope, f"No hay una copia de {entry.target_path} anterior a la operación; no se deshizo"
            )

        try:
            if partial_errors:
                await self._journal.fail_operation(entry.id, metadata={_DESHACER_FALLIDO: partial_errors[0]})
            else:
                await self._journal.mark_rolled_back(entry.id)
        except Exception as mark_exc:
            # Si no se puede marcar, futuros rollbacks van a re-intentar.
            # Es CRÍTICO porque cada retry puede empeorar el estado del archivo.
            logger.critical(
                "CRÍTICO: no se pudo registrar el desenlace del rollback de la entry %s; los futuros lo re-intentarán: %s",
                entry.id,
                mark_exc,
                exc_info=True,
            )
            partial_errors.append(f"mark_rolled_back: {mark_exc}")

        return RollbackResult(
            success=not partial_errors,
            transaction_id=entry.id,
            entries_restored=restored,
            errors=tuple(partial_errors),
        )

    # ------------------------------------------------------------------
    # Public proxy API — avoid direct access to private _journal/_snapshots
    # ------------------------------------------------------------------

    async def begin_transaction(
        self,
        description: str,
        mod_id: int | None = None,
        agent_id: str = "system",
    ) -> int:
        """Begin a new journal transaction; return the transaction ID."""
        return await self._journal.begin_transaction(description=description, mod_id=mod_id, agent_id=agent_id)

    async def commit_transaction(self, transaction_id: int) -> None:
        """Mark a journal transaction as committed."""
        await self._journal.commit_transaction(transaction_id)

    async def mark_transaction_rolled_back(self, transaction_id: int) -> None:
        """Mark a journal transaction as rolled back without undoing file operations.

        Use this when a transaction was started but no file operations were
        recorded (e.g. update cycle aborted early due to network error or HITL
        denial).  Unlike ``undo_last_operation``, this method never touches the
        filesystem — it only updates the journal row.
        """
        await self._journal.mark_transaction_rolled_back(transaction_id)

    async def begin_operation(
        self,
        agent_id: str,
        operation_type: OperationType,
        target_path: str,
        transaction_id: int | None = None,
        snapshot_path: str | None = None,
        checksum: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        """Record the start of a file operation; return the entry ID."""
        return await self._journal.begin_operation(
            agent_id=agent_id,
            operation_type=operation_type,
            target_path=target_path,
            transaction_id=transaction_id,
            snapshot_path=snapshot_path,
            checksum=checksum,
            metadata=metadata,
        )

    async def complete_operation(self, entry_id: int) -> None:
        """Mark a journal entry as completed."""
        await self._journal.complete_operation(entry_id)

    async def fail_operation(self, entry_id: int, error: str = "") -> None:
        """Mark a journal entry as failed."""
        await self._journal.fail_operation(entry_id, error=error)

    async def create_snapshot(self, file_path: pathlib.Path) -> SnapshotInfo:
        """Capture a point-in-time snapshot of *file_path*."""
        return await self._snapshots.create_snapshot(file_path)

    async def get_snapshot_stats(self) -> SnapshotStats:
        """Return current size/count statistics for the snapshot store."""
        return await self._snapshots.get_stats()

    async def cleanup_old_snapshots(self, days_old: int = 30, dry_run: bool = False) -> CleanupResult:
        """Remove snapshots older than *days_old* days."""
        return await self._snapshots.cleanup_old_snapshots(days_old=days_old, dry_run=dry_run)
