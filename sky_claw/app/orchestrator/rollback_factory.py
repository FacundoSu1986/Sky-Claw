"""SUP-04: Factory para componentes de rollback.

Extrae la creación de ``OperationJournal``, ``FileSnapshotManager``,
``RollbackManager``, ``DistributedLockManager`` y ``PathValidator``
a un factory method para desacoplar ``SupervisorAgent`` de la
construcción concreta de componentes de resiliencia.

Principio aplicado: Single Responsibility — el supervisor delega
la construcción de dependencias al factory.
"""

from __future__ import annotations

import logging
import pathlib
from dataclasses import dataclass

from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager
from sky_claw.app.db.journal import OperationJournal
from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.db.rollback_manager import RollbackManager
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.app.orchestrator.maintenance_daemon import get_max_backup_size_mb
from sky_claw.app.security.path_validator import PathValidator

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RollbackComponents:
    """Contenedor inmutable para los componentes de resiliencia."""

    journal: OperationJournal
    snapshot_manager: FileSnapshotManager
    rollback_manager: RollbackManager
    lock_manager: DistributedLockManager
    path_validator: PathValidator


def create_rollback_components(
    backup_dir: str | pathlib.Path,
    *,
    lifecycle: DatabaseLifecycleManager | None = None,
    snapshot_dir: str | pathlib.Path | None = None,
) -> RollbackComponents:
    """Factory que crea y retorna todos los componentes de rollback.

    Args:
        backup_dir: Directorio base del ESTADO DE COORDINACIÓN (``journal.db``,
            ``locks.db`` y el ``PathValidator``). D-01: es la base durable, no
            una ruta relativa al cwd.
        lifecycle: ``DatabaseLifecycleManager`` opcional (M-01.1 DI). Cuando se
            provee, journal y lock manager piden su conexión al lifecycle
            (WAL recovery + pragmas hardenizadas + shutdown coordinado).
            Con ``None`` conservan el fallback directo pre-M-01.
        snapshot_dir: Directorio de ``snapshots/``. D-01 / R-04: por defecto se
            DERIVA de ``backup_dir`` (comportamiento previo, para no romper a
            ningún llamador), pero el wiring productivo pasa una ruta PROPIA
            porque los snapshots son artefactos con retención por antigüedad y
            no deben compartir raíz con el estado de coordinación: una purga de
            un dominio podría dejar sin material el rollback de otro.

    Returns:
        ``RollbackComponents`` con todas las instancias inicializadas.
    """
    backup_path = pathlib.Path(backup_dir)
    backup_path.mkdir(parents=True, exist_ok=True)
    snapshots_path = pathlib.Path(snapshot_dir) if snapshot_dir is not None else backup_path / "snapshots"

    journal = OperationJournal(db_path=backup_path / "journal.db", lifecycle=lifecycle)
    snapshot_manager = FileSnapshotManager(
        snapshot_dir=snapshots_path,
        max_size_mb=get_max_backup_size_mb(),
    )
    rollback_manager = RollbackManager(
        journal=journal,
        snapshot_manager=snapshot_manager,
    )
    lock_manager = DistributedLockManager(
        db_path=backup_path / "locks.db",
        lifecycle=lifecycle,
    )
    path_validator = PathValidator(roots=[backup_path, snapshots_path])

    logger.info(
        "Componentes de rollback inicializados (factory): backup_dir=%s, max_size_mb=%d",
        backup_path,
        get_max_backup_size_mb(),
    )

    return RollbackComponents(
        journal=journal,
        snapshot_manager=snapshot_manager,
        rollback_manager=rollback_manager,
        lock_manager=lock_manager,
        path_validator=path_validator,
    )
