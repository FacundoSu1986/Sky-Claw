"""Sync Engine – Producer-Consumer orchestrator for mod synchronisation.

Reads ``modlist.txt`` via :class:`MO2Controller` (producer), fans out
mod-metadata fetches to a pool of async workers (consumers) through an
:class:`asyncio.Queue`, and persists results in micro-batches via
:class:`AsyncModRegistry`.

Includes a fully automated Update Cycle with controlled concurrency and
 robust exception handling to prevent single-mod failures from crashing
entire batches.

FASE 1.5: Integración with RollbackManager for atomic file operations.
"""

from __future__ import annotations

import asyncio
import configparser
import contextlib
import logging
import pathlib
import sys
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any, TypeVar

import aiohttp
from pydantic import BaseModel, ConfigDict, Field
from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

# FASE 1.5: Imports de componentes de rollback
from sky_claw.app.core.metrics import (
    SYNC_DURATION_SECONDS,
    record_circuit_state,
    record_queue_depth,
    record_sync_failure,
    record_sync_success,
)
from sky_claw.app.core.tracing import get_tracer as _get_tracer
from sky_claw.app.db.async_registry import ModDeMO2
from sky_claw.app.scraper.masterlist import (
    SKYRIM_SE_DOMAIN,
    CircuitOpenError,
    MasterlistClient,
    MasterlistFetchError,
    MasterlistHTTPError,
)
from sky_claw.app.security.hitl import Decision, HITLGuard, new_hitl_request_id
from sky_claw.app.security.network_gateway import NetworkGatewayTimeoutError
from sky_claw.app.security.path_validator import (
    PathViolationError,
    assert_safe_component,
)
from sky_claw.local.auto_detect import run_off_loop
from sky_claw.local.mo2.version_de_mod import hay_version_mas_nueva, para_mostrar, se_puede_comparar

_tracer = _get_tracer("sky_claw.sync_engine")

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Coroutine

    from sky_claw.app.db.async_registry import AsyncModRegistry
    from sky_claw.app.db.journal import OperationType
    from sky_claw.app.db.rollback_manager import RollbackManager
    from sky_claw.app.scraper.nexus_downloader import NexusDownloader
    from sky_claw.local.mo2.vfs import MO2Controller

logger = logging.getLogger(__name__)

_POISON = None
# Max seconds to wait for each POISON pill delivery. If the queue is full
# because all workers died without consuming, the put would block forever
# without this bound.
_POISON_DELIVERY_TIMEOUT: float = 5.0

#: Los IDs de Nexus tienen seis dígitos. Un número larguísimo no entra en SQLite y cortaría todo el import.
_MAX_DIGITOS_NEXUS_ID = 10

#: ``gameName`` del ``meta.ini``, sin espacios → página del juego en Nexus. Skyrim VR no tiene una propia: usa la de Special Edition.
_PAGINA_DEL_JUEGO = {
    "": SKYRIM_SE_DOMAIN,
    "skyrimse": SKYRIM_SE_DOMAIN,
    "skyrimvr": SKYRIM_SE_DOMAIN,
    "skyrimspecialedition": SKYRIM_SE_DOMAIN,
    "skyrim": "skyrim",
    "enderal": "enderal",
    "enderalse": "enderalspecialedition",
    "enderalspecialedition": "enderalspecialedition",
}

#: ``nexusFileStatus`` de los archivos opcionales y misceláneos. El autor los numera aparte: un parche en su versión 1.0
#: no está atrasado porque la página del mod diga 5.2. MO2 tampoco los compara con ella.
_ARCHIVOS_NUMERADOS_APARTE = ("3", "5")


def _should_retry_masterlist_fetch(exc: BaseException) -> bool:
    """Decide explícitamente si un fallo de Masterlist se reintenta."""
    if isinstance(exc, (CircuitOpenError, NetworkGatewayTimeoutError)):
        return False
    if isinstance(exc, MasterlistHTTPError):
        return exc.retryable
    return isinstance(
        exc,
        (
            aiohttp.ClientError,
            OSError,
            TimeoutError,
            MasterlistFetchError,
        ),
    )


# FASE 1.5: Constante para directorio de staging de backups
BACKUP_STAGING_DIR = pathlib.Path(".skyclaw_backups/")


class SyncConfig(BaseModel):
    """Tunables for the sync engine.

    Serialize for transport with ``.model_dump(mode="json")``.
    """

    model_config = ConfigDict(strict=True, frozen=True)

    worker_count: int = 4
    batch_size: int = 20
    max_retries: int = 5
    api_semaphore_limit: int = 4
    queue_maxsize: int = 50
    queue_put_timeout: float = 120.0
    enable_rollback: bool = True
    rollback_max_size_mb: int = 1024
    max_pruning_age_days: int = 30


class SyncResult(BaseModel):
    """Aggregated outcome of a sync run.

    Serialize for transport with ``.model_dump(mode="json")``.
    """

    model_config = ConfigDict(strict=True)

    processed: int = 0
    failed: int = 0
    skipped: int = 0
    errors: list[str] = Field(default_factory=list)
    rollback_performed: bool = False
    rollback_success: bool = False
    rollback_transaction_id: int | None = None


class UpdatePayload(BaseModel):
    """Payload generated after a full update cycle for Telegram reporting.

    Serialize for transport with ``.model_dump(mode="json")``.
    """

    model_config = ConfigDict(strict=True)

    total_checked: int = 0
    updated_mods: list[dict[str, Any]] = Field(default_factory=list)
    failed_mods: list[dict[str, Any]] = Field(default_factory=list)
    up_to_date_mods: list[str] = Field(default_factory=list)
    unknown_mods: list[str] = Field(default_factory=list)
    rollback_performed: bool = False
    rollback_transaction_id: int | None = None


class UpdateScanResult(BaseModel):
    """Resultado de un chequeo READ-ONLY de actualizaciones (badge pending_updates).

    A diferencia de :class:`UpdatePayload` (ciclo completo que descarga+aplica),
    esto solo detecta: cuántos mods se consultaron, cuántos se compararon y están al
    día (``up_to_date``), cuáles tienen una versión más nueva en Nexus (``updates``),
    cuáles no se pudieron consultar (``failed``) y cuáles no se pueden comparar
    (``unknown``).
    """

    model_config = ConfigDict(strict=True)

    checked: int = 0
    up_to_date: int = 0
    updates: list[dict[str, Any]] = Field(default_factory=list)
    failed: list[dict[str, Any]] = Field(default_factory=list)
    unknown: list[str] = Field(default_factory=list)


# BUG-001 FIX: SyncMetrics refactorizado como dataclass con asyncio.Lock
@dataclass
class SyncMetrics:
    """Métricas asíncronas del SyncEngine."""

    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    _error_count: int = field(default=0, init=False)
    _error_types: dict[str, int] = field(default_factory=lambda: defaultdict(int), init=False)

    async def get_error_count(self) -> int:
        """Retorna el contador de errores."""
        async with self._lock:
            return self._error_count

    async def get_error_types(self) -> dict[str, int]:
        """Retorna una copia del diccionario de tipos de errores."""
        async with self._lock:
            return dict(self._error_types)

    async def record_error(self, error: Exception) -> None:
        """Registra un error de forma asíncrona."""
        async with self._lock:
            self._error_count += 1
            self._error_types[type(error).__name__] += 1

    async def increment_error_type(self, error_type_name: str) -> None:
        """Incrementa un tipo de error específico de forma asíncrona."""
        async with self._lock:
            self._error_count += 1
            self._error_types[error_type_name] += 1


class SyncEngine:
    """Orchestrator for mod synchronisation and automatic updates.

    FASE 1.5: Integración con RollbackManager para operaciones at archivos at resiliencia.

    Parameters
    ----------
    mo2:
        Controller for the MO2 portable instance.
    masterlist:
        Async client for Nexus Mods API metadata.
    registry:
        Async database layer for micro-batched persistence.
    config:
        Engine tunables (worker count, batch size, retry policy).
    downloader:
        Robust Nexus downloader (Required for automatic updates).
    rollback_manager:
        FASE 1.5: Gestor de rollback para operaciones de archivos.
    """

    def __init__(
        self,
        mo2: MO2Controller,
        masterlist: MasterlistClient,
        registry: AsyncModRegistry,
        config: SyncConfig | None = None,
        downloader: NexusDownloader | None = None,
        hitl: HITLGuard | None = None,
        rollback_manager: RollbackManager | None = None,  # FASE 1.5
        fetch_retry_wait: Any = None,
    ) -> None:
        self._mo2 = mo2
        self._candado_importacion = asyncio.Lock()
        self._masterlist = masterlist
        self._registry = registry
        self._cfg = config or SyncConfig()
        self._downloader = downloader
        self._hitl = hitl
        self._rollback_manager = rollback_manager  # FASE 1.5
        self._download_tasks: set[asyncio.Task[Any]] = set()
        # F3 (review Codex #321): referencias fuertes a los rollbacks de
        # operaciones canceladas. El loop solo guarda referencias débiles a las
        # tasks (ver docs de asyncio.shield): sin esto, un cleanup que siguió
        # corriendo tras una segunda cancelación podría ser recolectado por GC,
        # y shutdown() no tendría cómo esperarlo antes de que el caller cierre
        # journal/snapshots.
        self._rollback_cleanup_tasks: set[asyncio.Task[None]] = set()
        # CONCURRENCY: Limit simultaneous downloads to 3 to avoid saturating
        # bandwidth, exhausting file descriptors, and triggering Nexus Mods
        # rate-limiting / IP bans.
        self._download_semaphore = asyncio.Semaphore(3)
        self._cambios_pendientes: set[asyncio.Task[Any]] = set()
        self._shutdown_event = asyncio.Event()
        # Retry wait strategy; override in tests to avoid real sleeps
        self._fetch_retry_wait = (
            fetch_retry_wait if fetch_retry_wait is not None else wait_exponential(multiplier=2, min=2, max=30)
        )
        # H-06: Inicializar métricas
        self.metrics = SyncMetrics()
        # FASE 1.5: ID de agente para journal
        self._agent_id = "sync_engine"

    # ------------------------------------------------------------------
    # Lifecycle & Shutdown
    # ------------------------------------------------------------------

    def cerrar_admision_de_mods(self) -> None:
        """Impide nuevos cambios sin interrumpir los que ya poseen los candados."""
        self._shutdown_event.set()

    @property
    def cambios_cerrados(self) -> bool:
        return self._shutdown_event.is_set()

    async def shutdown(self) -> None:
        """Gracefully shuts down the engine, cancelling pending tasks."""
        logger.info("SyncEngine shutting down...")
        self.cerrar_admision_de_mods()

        demora = await esperar_cambios_de_mods(self, 5.0)
        if self._download_tasks:
            logger.info("Cancelling %d background download tasks...", len(self._download_tasks))
            for task in self._download_tasks:
                task.cancel()

            await asyncio.gather(*self._download_tasks, return_exceptions=True)
            self._download_tasks.clear()

        # F3 (review Codex #321): ESPERAR (no cancelar) los rollbacks de
        # operaciones canceladas todavía en vuelo — el caller cierra journal y
        # snapshots después de shutdown(), y un undo interrumpido por ese cierre
        # dejaría el archivo a medias con el asiento en FAILED.
        if self._rollback_cleanup_tasks:
            logger.info(
                "Esperando %d rollback(s) de operaciones canceladas...",
                len(self._rollback_cleanup_tasks),
            )
            await asyncio.gather(*self._rollback_cleanup_tasks, return_exceptions=True)
        if demora is not None:
            raise demora

        logger.info("SyncEngine shutdown complete.")

    # ------------------------------------------------------------------
    # FASE 1.5: Unit of Work Pattern para File Operations
    # ------------------------------------------------------------------

    async def execute_file_operation(
        self,
        operation_type: OperationType,
        target_path: pathlib.Path,
        operation: Coroutine[Any, Any, Any],
        description: str = "",
    ) -> Any:
        """
        Ejecuta una operación de archivo con patrón Unit of Work.

        Flujo:
        1. Capturar snapshot del archivo original (si existe)
        2. Registrar operación en journal con estado STARTED
        3. Ejecutar la operación
        4. Si éxito: marcar como COMPLETED
        5. Si fallo: marcar como FAILED y ejecutar rollback automático

        Args:
            operation_type: Tipo de operación
            target_path: Path al archivo afectado
            operation: Corutina que ejecuta la operación
            description: Descripción de la operación

        Returns:
            Resultado de la operación
        """
        if self._rollback_manager is None:
            # Sin rollback manager, ejecutar sin transaccional
            return await operation

        rm = self._rollback_manager
        transaction_id: int | None = None
        entry_id: int | None = None
        snapshot_info = None

        try:
            # T2-01 fix: la setup (begin_transaction + create_snapshot +
            # begin_operation) puede fallar parcialmente. Si la transaction se
            # creó pero begin_operation lanzó, debemos cerrar la transaction y
            # limpiar el snapshot huérfano — sin entry_id no hay nada que undo.
            try:
                # 1. Iniciar transacción
                transaction_id = await rm.begin_transaction(
                    description=description or f"file_operation: {operation_type.value}",
                    agent_id=self._agent_id,
                )

                # 2. Capturar snapshot si el archivo existe
                if target_path.exists() and target_path.is_file():
                    snapshot_info = await rm.create_snapshot(target_path)

                # 3. Registrar inicio de operación
                entry_id = await rm.begin_operation(
                    agent_id=self._agent_id,
                    operation_type=operation_type,
                    target_path=str(target_path),
                    transaction_id=transaction_id,
                    snapshot_path=snapshot_info.snapshot_path if snapshot_info else None,
                )
            except Exception as setup_exc:
                # Early failure (pre-entry_id). No hay journal entry para undo —
                # marcamos la transacción como rolled_back manualmente y
                # limpiamos el snapshot huérfano para no acumular basura en disco.
                logger.error(
                    "Setup transaccional falló (pre-entry): %s",
                    setup_exc,
                    exc_info=True,
                )
                if transaction_id is not None:
                    with contextlib.suppress(Exception):
                        await rm.mark_transaction_rolled_back(transaction_id)
                if snapshot_info is not None:
                    with contextlib.suppress(OSError):
                        pathlib.Path(snapshot_info.snapshot_path).unlink(missing_ok=True)
                # P1 review fix (PR #140): el caller pasó ``operation`` como
                # corrutina ya construida; en este path nunca llegamos al
                # ``await operation`` de la línea 320, así que sin cerrarla
                # explícitamente Python emite ``RuntimeWarning: coroutine '...'
                # was never awaited`` en runtime. ``coroutine.close()`` es
                # idempotente y no propaga errores.
                if hasattr(operation, "close"):
                    with contextlib.suppress(Exception):
                        operation.close()
                raise

            # 4. Ejecutar la operación
            try:
                result = await operation

                # 5. Marcar como completada
                await rm.complete_operation(entry_id)
                await rm.commit_transaction(transaction_id)

                return result

            except asyncio.CancelledError:
                # Cancelar una operación no puede dejar su asiento STARTED: el
                # caller puede reintentarla y el rollback debe conservar el
                # estado observable del archivo antes de propagar la señal.
                # F3 (auditoría 2026-07-18): el par fail+undo corre bajo shield
                # — una SEGUNDA cancelación (shutdown + gather del caller, o un
                # wait_for externo) no puede partir el undo a la mitad y dejar
                # el archivo a medias con el journal en FAILED. Si esa segunda
                # señal llega, este await propaga CancelledError igual, pero la
                # task shieldeada completa el rollback en background.
                logger.warning("Operación cancelada; ejecutando rollback automático")
                cleanup = asyncio.ensure_future(self._rollback_operacion_cancelada(rm, entry_id))
                self._rollback_cleanup_tasks.add(cleanup)
                cleanup.add_done_callback(self._rollback_cleanup_tasks.discard)
                await asyncio.shield(cleanup)
                raise

            except Exception as exc:
                # 6. Error: marcar como fallida y ejecutar rollback
                logger.error(
                    "Operación falló, ejecutando rollback automático: %s",
                    str(exc),
                    exc_info=True,
                )
                await rm.fail_operation(entry_id, error=str(exc))

                # H-1: revertir la operación que FALLÓ (por entry_id), no "la
                # última del agente". undo_last_operation(agent_id) revierte el
                # asiento más reciente del agente: bajo dos execute_file_operation
                # concurrentes que comparten agent_id, el undo de B podría revertir
                # la operación ya comprometida de A.
                rollback_result = await rm.undo_operation(entry_id)
                logger.warning(
                    "Rollback automático completado: success=%s, transaction=%s",
                    rollback_result.success,
                    rollback_result.transaction_id,
                )

                raise

        finally:
            # Bound snapshot storage growth: prune on every file operation,
            # success or failure.  Logs and swallows its own errors so it never
            # masks the real outcome of the operation above.
            # F3: NO encolar más awaits (DB/FS) en la ruta de unwind de una
            # cancelación — demoraría la señal y el pruning puede correr en la
            # próxima operación no cancelada. cancelling() > 0 = cancel en vuelo.
            current_task = asyncio.current_task()
            if current_task is None or current_task.cancelling() == 0:
                await self._passive_pruning()

    async def _rollback_operacion_cancelada(self, rm: RollbackManager, entry_id: int) -> None:
        """F3 (auditoría 2026-07-18): marca FAILED y revierte una operación cancelada.

        Corre bajo ``asyncio.shield`` desde ``execute_file_operation``: el
        caller puede recibir una segunda cancelación, pero el undo debe
        completarse igual para conservar el estado observable del archivo.
        Nunca lanza — cada paso degrada a log CRITICAL.
        """
        try:
            await rm.fail_operation(entry_id, error="operation cancelled")
        except Exception as cleanup_exc:
            logger.critical("No se pudo marcar la operación cancelada como fallida: %s", cleanup_exc)
        try:
            rollback_result = await rm.undo_operation(entry_id)
            logger.warning(
                "Rollback tras cancelación completado: success=%s, transaction=%s",
                rollback_result.success,
                rollback_result.transaction_id,
            )
        except Exception as cleanup_exc:
            logger.critical("Rollback tras cancelación falló: %s", cleanup_exc)

    async def _passive_pruning(self) -> None:
        """FASE 1.5: Ejecuta pruning pasivo del directorio de backups.

        Verifica el tamaño del directorio y elimina registros antiguos si excede el límite.
        """
        if self._rollback_manager is None:
            return

        rm = self._rollback_manager
        try:
            stats = await rm.get_snapshot_stats()
            max_size = self._get_max_backup_size_bytes()

            if stats.total_size_bytes > max_size:
                logger.warning(
                    "Límite de backups excedido: %d MB > %d MB. Iniciando pruning...",
                    stats.total_size_bytes // (1024 * 1024),
                    max_size // (1024 * 1024),
                )
                result = await rm.cleanup_old_snapshots(days_old=self._cfg.max_pruning_age_days)

                logger.info(
                    "Pruning completado: %d snapshots eliminados, %d MB liberados",
                    result.deleted_count,
                    result.freed_bytes // (1024 * 1024),
                )
        except (OSError, PermissionError) as e:
            logger.error("Error durante passive pruning: %s", e)

    def _get_max_backup_size_bytes(self) -> int:
        """Obtiene el tamaño máximo de backups desde configuración."""
        if self._cfg is None:
            return 1024 * 1024 * 1024  # 1GB default
        return self._cfg.rollback_max_size_mb * 1024 * 1024

    # ------------------------------------------------------------------
    # Automated Update Cycle
    # ------------------------------------------------------------------

    def set_nexus_api_key(self, api_key: str) -> None:
        """Refresca la Nexus API key del cliente (delega en el MasterlistClient).

        Permite que el botón "Buscar actualizaciones" use una key recién guardada
        en Ajustes sin reiniciar (review Codex #228).
        """
        self._masterlist.set_api_key(api_key)

    async def _instalados_de_nexus(self) -> tuple[list[dict[str, Any]], list[str]]:
        """Los mods de Nexus que están en MO2: los que se pueden comparar con él y los nombres de los que no.

        La versión instalada se lee de MO2 en el momento: la base se pone al día recién en el próximo arranque.
        """
        instalados = [mod for mod in await self._registry.search_mods("") if mod.get("installed")]
        metas = await run_off_loop(partial(_metas_de_mo2, [mod["name"] for mod in instalados], self._mo2.mods_dir))
        comparables: list[dict[str, Any]] = []
        sin_comparar: list[str] = []
        for mod, meta in zip(instalados, metas, strict=True):
            nexus_id = meta.nexus_id or mod.get("nexus_id")
            if not nexus_id:
                continue
            # Lo guardado solo vale si la carpeta sigue siendo del mismo mod.
            version = meta.version or (mod.get("version") if nexus_id == mod.get("nexus_id") else None)
            if meta.pagina is None or meta.numerado_aparte or not se_puede_comparar(version):
                sin_comparar.append(mod["name"])
            else:
                comparables.append({**mod, "nexus_id": nexus_id, "version": version, "game_domain": meta.pagina})
        return comparables, sin_comparar

    async def detect_pending_updates(self, session: aiohttp.ClientSession) -> UpdateScanResult:
        """Chequeo READ-ONLY: cuántos mods trackeados tienen update en Nexus.

        Hermano de :meth:`check_for_updates` pero **solo detecta** — no descarga,
        no toca journal/rollback ni escribe DB. Alimenta el badge
        ``pending_updates`` del Forge (botón "Buscar actualizaciones"). Compara la
        versión instalada contra la de Nexus vía :meth:`_safe_fetch_info` (mismo
        circuit breaker + backoff), aislando fallos por-mod para no abortar el
        escaneo completo.
        """
        tracked, sin_comparar = await self._instalados_de_nexus()
        result = UpdateScanResult(checked=len(tracked), unknown=sin_comparar)
        if not tracked:
            return result

        api_semaphore = asyncio.Semaphore(self._cfg.api_semaphore_limit)
        outcomes: list[Any] = [None] * len(tracked)

        async def _detect(idx: int, mod: dict[str, Any]) -> None:
            try:
                info = await self._safe_fetch_info(mod["nexus_id"], session, api_semaphore, mod["game_domain"])
            except (
                MasterlistFetchError,
                CircuitOpenError,
                RetryError,
                aiohttp.ClientError,
                NetworkGatewayTimeoutError,
                OSError,
            ) as exc:
                outcomes[idx] = exc
                return
            outcomes[idx] = info

        async with asyncio.TaskGroup() as tg:
            for idx, mod in enumerate(tracked):
                tg.create_task(_detect(idx, mod))

        for mod, outcome in zip(tracked, outcomes, strict=True):
            if isinstance(outcome, Exception) or not outcome:
                result.failed.append(
                    {
                        "name": mod["name"],
                        "nexus_id": mod["nexus_id"],
                        "error": str(outcome) if isinstance(outcome, Exception) else "No metadata returned",
                    }
                )
                continue
            # `or ""` normaliza version: null / ausente → sin versión (str(None)
            # sería "None", truthy, y marcaría un falso update — review Copilot #228).
            nexus_version = str(outcome.get("version") or "")
            mas_nueva = hay_version_mas_nueva(mod["version"], nexus_version)
            if mas_nueva is None:
                result.unknown.append(mod["name"])
            elif mas_nueva:
                result.updates.append(
                    {
                        "name": mod["name"],
                        "nexus_id": mod["nexus_id"],
                        "local_version": para_mostrar(mod["version"]),
                        "nexus_version": nexus_version,
                    }
                )
            else:
                result.up_to_date += 1
        logger.info(
            "Chequeo de updates: %d consultados, %d con update, %d fallidos, %d sin comparar.",
            result.checked,
            len(result.updates),
            len(result.failed),
            len(result.unknown),
        )
        return result

    async def check_for_updates(self, session: aiohttp.ClientSession) -> UpdatePayload:
        """Automated update cycle for all tracked mods.

        Uses ``asyncio.TaskGroup`` with a concurrency limiter Semaphore(15) to
        bound simultaneous check-and-update lifecycles.  Exceptions are captured
        per-task so a single mod failure never aborts the entire cycle.
        Returns a structured payload safe for Telegram notifications.
        """
        tracked_mods, sin_comparar = await self._instalados_de_nexus()
        payload = UpdatePayload(total_checked=len(tracked_mods), unknown_mods=sin_comparar)
        if not tracked_mods:
            logger.info("No tracked mods found for updates.")
            return payload

        # Outer concurrency limiter — never more than 15 simultaneous lifecycles
        concurrency_limit = asyncio.Semaphore(15)
        api_semaphore = asyncio.Semaphore(self._cfg.api_semaphore_limit)
        # F7 (auditoría 2026-07-18): serializar SOLO la fase de aprobación HITL.
        # request_approval bloquea hasta HITL_TIMEOUT_SECONDS y la GUI parquea un
        # único prompt pendiente; con 15 lifecycles en paralelo, 14 aprobaciones
        # expiraban sin que el operador las viera. El fetch/descarga siguen
        # concurrentes — solo la decisión humana se hace de a una.
        hitl_semaphore = asyncio.Semaphore(1)

        logger.info(
            "Iniciando verificación de actualizaciones para %d mods...",
            payload.total_checked,
        )

        # Pre-allocate results list to preserve order with indexed assignment
        results: list[Any] = [None] * len(tracked_mods)

        async def _wrapped_worker(idx: int, mod: dict[str, Any]) -> None:
            """Acquires the concurrency semaphore then runs the full lifecycle.

            Only catches expected per-mod failures (network, circuit-open, retry
            exhaustion, bad data).  Unexpected exceptions (bugs, MemoryError,
            asyncio.CancelledError) propagate so TaskGroup can cancel peers and
            surface the real problem.
            """
            async with concurrency_limit:
                try:
                    results[idx] = await self._check_and_update_mod(mod, session, api_semaphore, hitl_semaphore)
                except (
                    MasterlistFetchError,
                    CircuitOpenError,
                    RetryError,
                    aiohttp.ClientError,
                    ValueError,
                    OSError,
                ) as exc:
                    # Expected per-mod failures — isolate so other mods continue
                    results[idx] = exc

        async with asyncio.TaskGroup() as tg:
            for idx, mod in enumerate(tracked_mods):
                tg.create_task(_wrapped_worker(idx, mod))

        for mod, result in zip(tracked_mods, results, strict=False):
            if isinstance(result, Exception):
                logger.error(
                    "Error aislando tarea de actualización para %r: %s",
                    mod["name"],
                    result,
                )
                payload.failed_mods.append(
                    {
                        "name": mod["name"],
                        "nexus_id": mod["nexus_id"],
                        "error": str(result),
                    }
                )
            elif isinstance(result, dict):
                status = result.get("status")
                if status == "updated":
                    payload.updated_mods.append(result)
                elif status == "up_to_date":
                    payload.up_to_date_mods.append(result["name"])
                elif status == "unknown":
                    payload.unknown_mods.append(result["name"])
                elif status == "error":
                    payload.failed_mods.append(result)

        logger.info(
            "Ciclo de actualización completado: %d actualizados, %d al día, %d fallidos, %d sin comparar.",
            len(payload.updated_mods),
            len(payload.up_to_date_mods),
            len(payload.failed_mods),
            len(payload.unknown_mods),
        )
        return payload

    async def _check_and_update_mod(
        self,
        mod: dict[str, Any],
        session: aiohttp.ClientSession,
        semaphore: asyncio.Semaphore,
        hitl_semaphore: asyncio.Semaphore | None = None,
    ) -> dict[str, Any]:
        """Worker for checking and optionally updating a single mod.

        If a ``rollback_manager`` is configured, the update is wrapped in a
        journal transaction.  Expected network failures return an error dict
        (graceful degradation); unexpected exceptions re-raise after rollback
        so the TaskGroup can perform cooperative cancellation.
        """
        nexus_id = mod["nexus_id"]
        local_version = para_mostrar(mod["version"])
        mod_name = mod["name"]
        game_domain = mod.get("game_domain", SKYRIM_SE_DOMAIN)
        rm = self._rollback_manager
        transaction_id: int | None = None
        # M-2: rastrear el archivo descargado para poder limpiarlo si un error
        # posterior (DB) impide completar la operación. El descargador escribe a
        # disco pero no registra la operación en el journal, así que la limpieza
        # journal-only NO borra el archivo.
        download_path: pathlib.Path | None = None
        # T3 (review PR #257): upsert_mod commitea ANTES de log_tasks_batch. Si
        # log_tasks_batch falla después, la DB ya apunta a esta descarga: NO es
        # huérfana y borrarla dejaría al registry apuntando a un archivo ausente.
        registry_committed = False

        try:
            if rm is not None:
                transaction_id = await rm.begin_transaction(
                    description=f"update_{mod_name}",
                    mod_id=mod.get("nexus_id"),
                    agent_id=self._agent_id,
                )

            # 1. Fetch metadata with Semaphore + exponential backoff
            info = await self._safe_fetch_info(nexus_id, session, semaphore, game_domain)
            if not info:
                if rm is not None and transaction_id is not None:
                    await rm.commit_transaction(transaction_id)  # no-op: no file ops recorded
                return {
                    "status": "error",
                    "name": mod_name,
                    "nexus_id": nexus_id,
                    "error": "No metadata returned",
                }

            nexus_version = str(info.get("version") or "")
            # 2. Version comparison. Sin conocer las dos versiones no se puede
            # afirmar que haya update ni que esté al día: no se descarga y se dice.
            mas_nueva = hay_version_mas_nueva(mod["version"], nexus_version)
            if not mas_nueva:
                if rm is not None and transaction_id is not None:
                    await rm.commit_transaction(transaction_id)
                return {"status": "unknown" if mas_nueva is None else "up_to_date", "name": mod_name}

            # El descargador sólo conoce la página de Special Edition: con el ID de otro juego bajaría otro mod.
            if self._downloader is None or game_domain != SKYRIM_SE_DOMAIN:
                if rm is not None and transaction_id is not None:
                    await rm.commit_transaction(transaction_id)  # no-op: no file ops recorded
                return {
                    "status": "error",
                    "name": mod_name,
                    "nexus_id": nexus_id,
                    "error": "Downloader not configured"
                    if self._downloader is None
                    else f"Hay una versión nueva ({nexus_version}), pero es de otro juego: bajala desde MO2",
                }

            logger.info(
                "Actualización disponible para %s: %s -> %s",
                mod_name,
                local_version,
                nexus_version,
            )

            # 3. Robust download (backoff + MD5 validation inside NexusDownloader)
            file_info = await self._downloader.get_file_info(nexus_id, None, session)

            if self._hitl:
                desc = f"Update for {mod_name} ({local_version} -> {nexus_version})"
                request_id = new_hitl_request_id("mod-update")
                # F7: la aprobación humana se serializa (semáforo de a uno) para
                # no solapar prompts contra el único slot de la GUI. Envuelve
                # SOLO request_approval — la descarga posterior sigue concurrente.
                if hitl_semaphore is not None:
                    async with hitl_semaphore:
                        decision = await self._hitl.request_approval(
                            request_id=request_id,
                            reason="Automatic Mod Update",
                            url=file_info.download_url,
                            detail=desc,
                            category="download",
                        )
                else:
                    decision = await self._hitl.request_approval(
                        request_id=request_id,
                        reason="Automatic Mod Update",
                        url=file_info.download_url,
                        detail=desc,
                        category="download",
                    )
                if decision != Decision.APPROVED:
                    logger.warning("Descarga abortada por HITL para %s", mod_name)
                    if rm is not None and transaction_id is not None:
                        await rm.mark_transaction_rolled_back(transaction_id)  # user denied
                    return {
                        "status": "error",
                        "name": mod_name,
                        "nexus_id": nexus_id,
                        "error": "Descarga abortada por HITL",
                    }

            download_path = await self._downloader.download(file_info, session)

            # 4. Atomic DB update
            #    (M-2: si upsert/log falla, el except limpia download_path.)
            await self._registry.upsert_mod(
                nexus_id=nexus_id,
                name=mod_name,
                version=nexus_version,
                author=str(info.get("author", "")),
                category=str(info.get("category_id", "")),
                download_url=file_info.download_url,
            )
            # T3: la DB ya referencia esta descarga; deja de ser huérfana.
            registry_committed = True
            await self._registry.log_tasks_batch(
                [(None, "update_mod", "success", f"{mod_name}: {local_version} -> {nexus_version}")]
            )

            if rm is not None and transaction_id is not None:
                await rm.commit_transaction(transaction_id)

            result: dict[str, Any] = {
                "status": "updated",
                "name": mod_name,
                "nexus_id": nexus_id,
                "old_version": local_version,
                "new_version": nexus_version,
                "file_path": str(download_path),
            }
            # M-3: la transacción se comiteó; NO hubo rollback. Marcar
            # rollback_performed=True aquí era engañoso e inconsistente con el
            # campo agregado (que queda False). Sólo se anota la transacción.
            if rm is not None:
                result["rollback_transaction_id"] = transaction_id
            return result

        except (
            MasterlistFetchError,
            CircuitOpenError,
            RetryError,
            aiohttp.ClientError,
            NetworkGatewayTimeoutError,
        ) as exc:
            # Expected network failure — graceful degradation, no re-raise.
            # No file operations were recorded under this transaction, so
            # mark_transaction_rolled_back (journal-only) is correct here.
            # Calling undo_last_operation would incorrectly undo an *unrelated*
            # previous operation for this agent.
            if rm is not None and transaction_id is not None:
                logger.warning("Network error updating %s; marking transaction rolled back: %s", mod_name, exc)
                try:
                    await rm.mark_transaction_rolled_back(transaction_id)
                except Exception as rb_exc:
                    logger.critical("mark_transaction_rolled_back failed for %s: %s", mod_name, rb_exc)
            self._cleanup_orphan_download(download_path, mod_name, registry_committed)
            return {
                "status": "error",
                "name": mod_name,
                "nexus_id": nexus_id,
                "error": str(exc),
            }

        except Exception as exc:
            # Unexpected bug — mark transaction rolled back, then re-raise (fail-fast).
            # Same reasoning: no file ops recorded, so journal-only cleanup suffices.
            if rm is not None and transaction_id is not None:
                logger.error("Unexpected error updating %s; marking transaction rolled back: %s", mod_name, exc)
                try:
                    await rm.mark_transaction_rolled_back(transaction_id)
                except Exception as rb_exc:
                    logger.critical("mark_transaction_rolled_back also failed for %s: %s", mod_name, rb_exc)
            self._cleanup_orphan_download(download_path, mod_name, registry_committed)
            raise

    @staticmethod
    def _cleanup_orphan_download(download_path: pathlib.Path | None, mod_name: str, registry_committed: bool) -> None:
        """M-2: borra el archivo descargado si un error posterior abortó la
        operación. El descargador escribe el archivo pero no lo registra en el
        journal, así que sin esto queda huérfano en disco indefinidamente.

        T3 (review PR #257): si upsert_mod ya commiteó (registry_committed), la DB
        referencia el archivo — NO es huérfano y borrarlo dejaría al registry
        apuntando a un archivo ausente. En ese caso no se borra."""
        if download_path is None or registry_committed:
            return
        try:
            pathlib.Path(download_path).unlink(missing_ok=True)
            logger.info("Descarga huérfana de %s eliminada: %s", mod_name, download_path)
        except OSError as exc:
            logger.warning("No se pudo eliminar la descarga huérfana %s: %s", download_path, exc)

    async def _safe_fetch_info(
        self,
        nexus_id: int,
        session: aiohttp.ClientSession,
        semaphore: asyncio.Semaphore,
        game_domain: str = SKYRIM_SE_DOMAIN,
    ) -> dict[str, Any] | None:
        """Envuelve la consulta a Nexus API con semáforo y retry explícito."""
        result: dict[str, Any] | None = None
        async for attempt in AsyncRetrying(
            retry=retry_if_exception(_should_retry_masterlist_fetch),
            stop=stop_after_attempt(self._cfg.max_retries),
            wait=self._fetch_retry_wait,
            reraise=True,
        ):
            with attempt:
                async with semaphore:
                    result = await self._masterlist.fetch_mod_info(nexus_id, session, game_domain=game_domain)
        # P1 R-05: explicit None on fall-through honors declared dict|None contract
        # and avoids UnboundLocalError if AsyncRetrying ever yields zero attempts.
        return result

    # ------------------------------------------------------------------
    # Sync Local Load Order (Legacy Logic)
    # ------------------------------------------------------------------

    async def _mods_de_mo2(self, profile: str) -> AsyncIterator[tuple[str, bool]]:
        """Los mods del perfil. Los separadores de MO2 son los títulos con los que se agrupa la lista, no mods."""
        async for mod_name, enabled in self._mo2.read_modlist(profile):
            if not mod_name.endswith("_separator"):
                yield mod_name, enabled

    async def importar_lista(self, profile: str) -> None:
        """Pone la lista de mods de la base al día con la de MO2, sin consultar a Nexus."""
        # El candado SQL por sí solo deja que una lectura vieja termine después de la nueva.
        async with self._candado_importacion:
            mods = [mod async for mod in self._mods_de_mo2(profile)]
            metas = await run_off_loop(partial(_metas_de_mo2, [nombre for nombre, _ in mods], self._mo2.mods_dir))
            await self._registry.sincronizar_con_mo2(
                [
                    ModDeMO2(nombre, meta.nexus_id, activo, para_mostrar(meta.version))
                    for (nombre, activo), meta in zip(mods, metas, strict=True)
                ]
            )

    async def run(
        self,
        session: aiohttp.ClientSession,
        profile: str = "Default",
        *,
        solo: Collection[int] | None = None,
    ) -> SyncResult:
        """Completa con Nexus los datos de los mods del perfil.

        ``solo`` limita la corrida a esos IDs de Nexus; ``None`` los recorre todos.
        """
        queue: asyncio.Queue[list[tuple[str, bool]] | None] = asyncio.Queue(maxsize=self._cfg.queue_maxsize)
        semaphore = asyncio.Semaphore(self._cfg.api_semaphore_limit)
        result = SyncResult()

        async def _produce_then_poison() -> None:
            """Produce batches then send POISON pills — even on producer failure."""
            try:
                await self._produce(queue, profile)
            finally:
                # F8 (auditoría 2026-07-18): si el producer está siendo cancelado
                # (crash de un worker → el TaskGroup cancela al resto), NO bloquear
                # en wait_for ni re-lanzar TimeoutError desde el finally: eso
                # pisaría la CancelledError en vuelo y demoraría el shutdown hasta
                # 5s×worker. Los workers cancelados no necesitan el pill; se entrega
                # best-effort con put_nowait.
                current = asyncio.current_task()
                cancelando = current is not None and current.cancelling() > 0
                for _ in range(self._cfg.worker_count):
                    if cancelando:
                        with contextlib.suppress(asyncio.QueueFull):
                            queue.put_nowait(_POISON)
                        continue
                    try:
                        await asyncio.wait_for(queue.put(_POISON), timeout=_POISON_DELIVERY_TIMEOUT)
                    except TimeoutError:
                        logger.critical(
                            "POISON delivery timed out after %.1fs — cancelling remaining workers",
                            _POISON_DELIVERY_TIMEOUT,
                        )
                        raise

        async with asyncio.TaskGroup() as tg:
            tg.create_task(_produce_then_poison(), name="sync-producer")
            for i in range(self._cfg.worker_count):
                tg.create_task(
                    self._consume(
                        queue,
                        session,
                        semaphore,
                        result,
                        solo=solo,
                    ),
                    name=f"sync-worker-{i}",
                )

        logger.info(
            "Sync complete: processed=%d failed=%d skipped=%d",
            result.processed,
            result.failed,
            result.skipped,
        )
        return result

    def enqueue_download(
        self,
        coro: Coroutine[Any, Any, Any],
        context: str = "unknown",
        al_completar: Callable[[Any], tuple[str, str] | None] | None = None,
    ) -> asyncio.Task[Any]:
        """Corre *coro* en segundo plano. Un fallo queda en ``task_log`` como ``failed``.

        Con *al_completar*, el resultado de *coro* se traduce a ``(status, detalle)`` y también queda en ``task_log``:
        así Descargas muestra dónde quedó el archivo y si se validó (rig MVP 2026-12-07, P9).
        """

        async def _download_wrapper() -> None:
            async with self._download_semaphore:
                try:
                    resultado = await coro
                    fila: tuple[str, str] | None = None
                    if al_completar is not None:
                        try:
                            fila = al_completar(resultado)
                        except Exception as cb_exc:
                            # Review #1136: la descarga ya terminó bien; un fallo al describirla no la vuelve fallida.
                            logger.error("No se pudo describir la descarga completada (%s): %s", context, cb_exc)
                            fila = ("success", f"{context}: descargada (sin detalle: {cb_exc})")
                    if fila is not None:
                        estado, detalle = fila
                        try:
                            await self._registry.log_tasks_batch([(None, "download_mod", estado, detalle)])
                        except Exception as log_exc:
                            # El archivo ya está entregado: un fallo del registro no lo convierte en fallo de descarga.
                            logger.error("No se pudo registrar la descarga completada (%s): %s", detalle, log_exc)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    # H-02: Logging estructurado para debugging
                    logger.error(
                        "worker_download_failed",
                        extra={
                            "context": context,
                            "error_type": type(exc).__name__,
                            "error_message": str(exc),
                            "timestamp": datetime.now(tz=UTC).isoformat(),
                        },
                    )
                    detail = f"{context} failed: {exc}"
                    try:
                        # H-06: Actualizar estado de tarea a "failed" en SQLite
                        await self._registry.log_tasks_batch([(None, "download_mod", "failed", detail)])
                    except Exception as comp_exc:
                        logger.error("Failed to log compensation task: %s", comp_exc)
                    finally:
                        # BUG-001 FIX: Usar método thread-safe para registrar errores
                        await self.metrics.increment_error_type(type(exc).__name__)

        task: asyncio.Task[Any] = asyncio.create_task(_download_wrapper())
        self._download_tasks.add(task)
        task.add_done_callback(self._download_tasks.discard)
        return task

    async def _produce(self, queue: asyncio.Queue[list[tuple[str, bool]] | None], profile: str) -> None:
        """PRF-01: Producer with backpressure via bounded queue.

        ``await queue.put(batch)`` suspends the producer coroutine when the
        queue is full (maxsize reached), allowing workers to drain items before
        more are enqueued.  A timeout detects deadlock if all workers have died.
        """
        batch: list[tuple[str, bool]] = []
        async for mod_name, enabled in self._mods_de_mo2(profile):
            batch.append((mod_name, enabled))
            if len(batch) >= self._cfg.batch_size:
                await asyncio.wait_for(
                    queue.put(batch),
                    timeout=self._cfg.queue_put_timeout,
                )
                batch = []
        if batch:
            await asyncio.wait_for(
                queue.put(batch),
                timeout=self._cfg.queue_put_timeout,
            )

    async def _consume(
        self,
        queue: asyncio.Queue[list[tuple[str, bool]] | None],
        session: aiohttp.ClientSession,
        semaphore: asyncio.Semaphore,
        result: SyncResult,
        *,
        solo: Collection[int] | None = None,
    ) -> None:
        while True:
            batch = await queue.get()
            if batch is _POISON:
                queue.task_done()
                return
            record_queue_depth(queue.qsize())
            record_circuit_state("masterlist", self._masterlist.circuit_state)
            try:
                with SYNC_DURATION_SECONDS.time():
                    await self._process_batch(
                        batch,
                        session,
                        semaphore,
                        result,
                        solo=solo,
                    )
            except asyncio.CancelledError:
                raise
            except (MasterlistFetchError, CircuitOpenError, RetryError, aiohttp.ClientError) as exc:
                # H-02: Logging estructurado para debugging
                logger.error(
                    "batch_processing_failed",
                    extra={
                        "batch_size": len(batch),
                        "error_type": type(exc).__name__,
                        "error_message": str(exc),
                        "timestamp": datetime.now(tz=UTC).isoformat(),
                    },
                )
                result.failed += len(batch)
                record_sync_failure(len(batch))
                # BUG-001 FIX: Usar método loop-safe para registrar errores
                await self.metrics.increment_error_type(type(exc).__name__)
            finally:
                queue.task_done()

    async def _process_batch(
        self,
        batch: list[tuple[str, bool]],
        session: aiohttp.ClientSession,
        semaphore: asyncio.Semaphore,
        result: SyncResult,
        *,
        solo: Collection[int] | None = None,
    ) -> None:
        with _tracer.start_as_current_span("sync.batch", attributes={"batch_size": len(batch)}):
            await self._process_batch_inner(
                batch,
                session,
                semaphore,
                result,
                solo=solo,
            )

    async def _process_batch_inner(
        self,
        batch: list[tuple[str, bool]],
        session: aiohttp.ClientSession,
        semaphore: asyncio.Semaphore,
        result: SyncResult,
        *,
        solo: Collection[int] | None = None,
    ) -> None:
        mod_rows: list[tuple[int, str, str, str, str, str, bool, bool]] = []
        log_rows: list[tuple[int | None, str, str, str]] = []
        batch_success_count = 0

        # Un ``meta.ini`` por mod: fuera del event loop y en un hilo que un disco colgado no puede retener al cerrar.
        metas = await run_off_loop(partial(_metas_de_mo2, [mod_name for mod_name, _ in batch], self._mo2.mods_dir))

        for (mod_name, enabled), meta in zip(batch, metas, strict=True):
            nexus_id = meta.nexus_id
            with _tracer.start_as_current_span("sync.mod", attributes={"mod_name": mod_name}):
                if nexus_id is None or meta.pagina is None or (solo is not None and nexus_id not in solo):
                    result.skipped += 1
                    continue

                try:
                    info = await self._safe_fetch_info(nexus_id, session, semaphore, meta.pagina)
                except (
                    MasterlistFetchError,
                    CircuitOpenError,
                    RetryError,
                    aiohttp.ClientError,
                    NetworkGatewayTimeoutError,
                    OSError,
                    TimeoutError,
                ) as exc:
                    logger.warning("Skipping mod %r: %s", mod_name, exc)
                    result.failed += 1
                    record_sync_failure(1)
                    result.errors.append(f"{mod_name}: {exc}")
                    log_rows.append((None, "sync", "error", f"{mod_name}: {exc}"))
                    continue
                if not info or "mod_id" not in info:
                    result.skipped += 1
                    continue

                mod_rows.append(
                    (
                        int(info["mod_id"]),
                        # El de la carpeta, no el título de Nexus: con él actúan sobre MO2 el panel y el agente.
                        mod_name,
                        # La instalada, no la última de Nexus: con ésa, un mod viejo pasaba por actualizado.
                        para_mostrar(meta.version),
                        str(info.get("author", "")),
                        str(info.get("category_id", "")),
                        str(info.get("download_url", "")),
                        True,
                        bool(enabled),
                    )
                )
                log_rows.append((None, "sync", "ok", mod_name))
                result.processed += 1
                batch_success_count += 1

        await self._registry.upsert_mods_batch(mod_rows)
        await self._registry.log_tasks_batch(log_rows)
        if batch_success_count:
            record_sync_success(batch_success_count)


# El refresco es auxiliar: incluye la espera del candado y la lectura de metadatos.
_PLAZO_RELECTURA = 10.0
_PLAZO_CANCELACION = 2.0


_Resultado = TypeVar("_Resultado")
_cambios_sin_motor: set[asyncio.Task[Any]] = set()


async def esperar_cambios_de_mods(motor: SyncEngine | None, plazo: float) -> TimeoutError | None:
    """Espera sólo los cambios de esta sesión. El cierre debe liberar los demás recursos aun si vence el plazo."""
    if motor is None:
        return None
    tareas = {t for t in getattr(motor, "_cambios_pendientes", ()) if not t.done() and t is not asyncio.current_task()}
    if tareas:
        _, pendientes = await asyncio.wait(tareas, timeout=plazo)
        if pendientes:
            return TimeoutError(f"{len(pendientes)} cambio(s) de mods sin terminar tras {plazo:.3f}s durante el cierre")
    return None


def _recoger_cambio(tarea: asyncio.Task[Any]) -> None:
    if not tarea.cancelled() and (error := tarea.exception()) is not None:
        logger.warning("Falló el cambio de mods tras cancelar la solicitud", exc_info=error)


class CambiosDeModsCerradosError(RuntimeError):
    """La sesión ya no acepta cambios en el perfil."""


async def cambiar_y_releer_mods(
    cambio: Callable[[], Awaitable[_Resultado]], sync_engine: SyncEngine | None, profile: str | None
) -> _Resultado:
    """Cancela la operación pendiente, pero deja terminar el reemplazo y la relectura.

    El chat o el panel sólo esperan hasta el plazo de cancelación. La tarea conserva
    los candados durante el reemplazo en hilo y después relee con su propio plazo.
    """
    from sky_claw.local.mo2.vfs import esperar_reemplazo_de_modlist

    # Sin await entre la admisión y el registro: el cierre verá toda tarea admitida.
    if getattr(sync_engine, "cambios_cerrados", False) is True:
        raise CambiosDeModsCerradosError("La sesión se está cerrando. No se modificó el perfil.")
    releyendo = False

    async def _ejecutar() -> _Resultado:
        nonlocal releyendo
        try:
            with esperar_reemplazo_de_modlist():
                return await cambio()
        finally:
            releyendo = True
            if profile:
                await releer_mods_de_mo2(sync_engine, profile)

    tarea = asyncio.create_task(_ejecutar())
    # Registrar antes de ceder el control: stop() puede empezar mientras se propaga la cancelación.
    pendientes = getattr(sync_engine, "_cambios_pendientes", _cambios_sin_motor)
    pendientes.add(tarea)
    tarea.add_done_callback(pendientes.discard)
    try:
        await asyncio.wait({tarea})
    except asyncio.CancelledError:
        # No dejar viva una aprobación pendiente ni cancelar una importación ya iniciada.
        if not releyendo:
            tarea.cancel()
        tarea.add_done_callback(_recoger_cambio)
        await asyncio.wait({tarea}, timeout=_PLAZO_CANCELACION)
        raise
    return tarea.result()


async def releer_mods_de_mo2(sync_engine: SyncEngine | None, profile: str) -> None:
    """Vuelve a leer la lista de MO2 tras un cambio: el panel, el contador y el agente miran la base.

    Si no se puede releer, el cambio que ya se hizo en MO2 sigue valiendo: queda un aviso en el log
    y no se pisa el resultado de quien llama.
    """
    if sync_engine is None:
        return
    try:
        # El finally también corre ante CancelledError explícito, sin Task.cancel().
        plazo = _PLAZO_CANCELACION if isinstance(sys.exception(), asyncio.CancelledError) else _PLAZO_RELECTURA
        async with asyncio.timeout(plazo):
            await sync_engine.importar_lista(profile)
    except Exception:
        logger.warning(
            "No se pudo releer la lista de mods de MO2; el panel puede mostrar datos viejos.",
            exc_info=True,
        )


@dataclass(frozen=True)
class _MetaDeMO2:
    """Lo que dice MO2 de un mod. ``pagina`` es la de su juego en Nexus; ``None`` si no se conoce."""

    nexus_id: int | None = None
    version: str = ""
    pagina: str | None = SKYRIM_SE_DOMAIN
    numerado_aparte: bool = False


def _metas_de_mo2(mod_names: list[str], mods_dir: pathlib.Path) -> list[_MetaDeMO2]:
    return [_meta_de_mo2(mod_name, mods_dir) for mod_name in mod_names]


def _meta_de_mo2(mod_name: str, mods_dir: pathlib.Path) -> _MetaDeMO2:
    """Los datos que MO2 guardó en el ``meta.ini`` del mod. Si no tiene el ID, vale el del nombre de la carpeta.

    El del ``meta.ini`` va primero porque un número del nombre puede ser un año o una versión.
    """
    try:
        assert_safe_component(mod_name, field="mod_name")
    except PathViolationError as exc:
        logger.warning("_meta_de_mo2: rejected unsafe mod_name %r — %s", mod_name, exc)
        return _MetaDeMO2()

    meta = _leer_meta_ini(mods_dir / mod_name / "meta.ini")
    if meta.nexus_id is not None:
        return meta

    for part in mod_name.split("-"):
        stripped = part.strip()
        if len(stripped) >= 2:
            nexus_id = _a_nexus_id(stripped)
            if nexus_id is not None:
                return replace(meta, nexus_id=nexus_id)
    return meta


def _leer_meta_ini(meta_path: pathlib.Path) -> _MetaDeMO2:
    config = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        # ``replace``: un comentario en otra codificación no puede tapar el ``modid`` ni cortar el import.
        config.read_string(meta_path.read_text(encoding="utf-8-sig", errors="replace"))
    except FileNotFoundError:
        return _MetaDeMO2()
    except (OSError, configparser.Error) as exc:
        logger.debug("Failed to read %s: %s", meta_path, exc)
        return _MetaDeMO2()

    def valor(clave: str) -> str:
        return config.get("General", clave, fallback="").strip('"')

    return _MetaDeMO2(
        nexus_id=_a_nexus_id(valor("modid")),
        version=valor("version"),
        pagina=_PAGINA_DEL_JUEGO.get(valor("gameName").lower().replace(" ", "")),
        numerado_aparte=valor("nexusFileStatus") in _ARCHIVOS_NUMERADOS_APARTE,
    )


def _a_nexus_id(texto: str) -> int | None:
    """``None`` si no es un ID posible: cero, algo que no es un número o uno que no entra en la base."""
    if not (texto.isascii() and texto.isdigit() and len(texto) <= _MAX_DIGITOS_NEXUS_ID):
        return None
    return int(texto) or None
