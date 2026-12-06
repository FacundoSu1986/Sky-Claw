"""DLQManager — Dead Letter Queue respaldada en SQLite para el CoreEventBus.

Persiste eventos fallidos y los reintenta con backoff exponencial (2 s → 32 s, 5 intentos).
El worker corre como asyncio.Task acoplado al ciclo de vida del bus.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

import aiosqlite

from sky_claw.app.core.bootstrap_lock import async_bootstrap_lock
from sky_claw.app.core.db_lifecycle import BUSY_TIMEOUT_POR_DEFECTO_MS, convertir_a_wal
from sky_claw.app.core.event_bus import Event, Subscriber

if TYPE_CHECKING:
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

logger = logging.getLogger("SkyClaw.DLQ")

_T = TypeVar("_T")

#: Presupuesto de la exclusión de bootstrap cross-process del camino standalone.
#: El mismo valor que usa ``journal.open()`` (REV-02/C3) para que dos consumidores
#: de la misma base no esperen presupuestos distintos.
_TIMEOUT_BOOTSTRAP_S: float = 30.0


class _FinalizacionFallidaTrasCancelacion(asyncio.CancelledError):
    """Conserva cancelacion externa y fallo posterior del cleanup."""

    def __init__(
        self,
        cancelacion: asyncio.CancelledError,
        error_operacion: BaseException,
    ) -> None:
        super().__init__(*cancelacion.args)
        self.cancelacion = cancelacion
        self.error_operacion = error_operacion


class _FinalizacionCancelada(asyncio.CancelledError):
    """Distingue cancelacion interna de la operacion observada."""

    def __init__(self, causa: asyncio.CancelledError) -> None:
        super().__init__(*causa.args)
        self.causa = causa


_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS dead_letter_events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    topic         TEXT    NOT NULL,
    payload_json  TEXT    NOT NULL,
    source        TEXT    NOT NULL,
    event_ts_ms   INTEGER NOT NULL,
    handler_name  TEXT    NOT NULL,
    error_type    TEXT    NOT NULL,
    error_message TEXT    NOT NULL,
    attempts      INTEGER NOT NULL DEFAULT 0,
    next_retry_at INTEGER NOT NULL,
    status        TEXT    NOT NULL DEFAULT 'pending',
    enqueued_at   INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL,
    CHECK(status IN ('pending', 'in_progress', 'dead'))
);
"""

_CREATE_INDEX = """
CREATE INDEX IF NOT EXISTS idx_dlq_status_retry
    ON dead_letter_events(status, next_retry_at);
"""


def _default_now_ms() -> int:
    return int(time.time() * 1000)


@dataclass(frozen=True, slots=True)
class DLQRow:
    """Representa una fila de la tabla dead_letter_events."""

    id: int
    topic: str
    payload: dict[str, object]
    source: str
    event_ts_ms: int
    handler_name: str
    error_type: str
    error_message: str
    attempts: int
    next_retry_at: int
    status: str
    enqueued_at: int
    updated_at: int


class DLQManager:
    """Gestiona la Dead Letter Queue: persiste eventos fallidos y los reintenta.

    Args:
        db_path: Ruta al archivo SQLite de la DLQ.
        handler_resolver: Callable que dado un handler_name retorna el Subscriber o None.
        max_attempts: Número máximo de intentos antes de marcar como 'dead'.
        base_backoff_s: Base del backoff exponencial (delay = base^attempt segundos).
        poll_interval_s: Segundos entre polls cuando la DLQ está vacía.
        batch_size: Máximo de filas procesadas por tick.
        clock: Función que retorna epoch en ms (inyectable para tests).
        lifecycle: ``DatabaseLifecycleManager`` opcional (M-01.1 DI). Si se
            provee, las operaciones usan su conexión compartida administrada
            (pragmas + WAL recovery + shutdown coordinado); con ``None`` se
            conserva la conexión-por-operación pre-M-01.
    """

    def __init__(
        self,
        db_path: Path,
        handler_resolver: Callable[[str], Subscriber | None],
        *,
        max_attempts: int = 5,
        base_backoff_s: int = 2,
        poll_interval_s: float = 1.0,
        batch_size: int = 50,
        clock: Callable[[], int] = _default_now_ms,
        lifecycle: DatabaseLifecycleManager | None = None,  # M-01.1 DI (import solo TYPE_CHECKING)
    ) -> None:
        self._db_path = db_path
        self._handler_resolver = handler_resolver
        self._max_attempts = max_attempts
        self._base_backoff_s = base_backoff_s
        self._poll_interval_s = poll_interval_s
        self._batch_size = batch_size
        self._clock = clock
        self._lifecycle = lifecycle  # DatabaseLifecycleManager | None (M-01.1 DI)
        self._retry_task: asyncio.Task[None] | None = None
        self._schema_ensured: bool = False
        # F03: True mientras corre la ventana de bootstrap standalone, que ya
        # tiene TOMADO ``async_bootstrap_lock``. ``_connect`` lo consulta para no
        # re-adquirir el mismo lock (no es reentrante: sería un deadlock de 30 s)
        # y para no re-aplicar el WAL, que la ventana ya aplicó.
        self._bootstrap_lock_held: bool = False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Inicia el worker de reintento como asyncio.Task de fondo."""
        if self._retry_task is not None:
            logger.warning("DLQManager ya está corriendo, ignorando start() duplicado")
            return
        # Ensure schema exists BEFORE the retry task is created so that any
        # enqueue() calls that arrive immediately after bus.start() see
        # _schema_ensured=True and skip the schema setup — eliminating the
        # race where both enqueue() and _retry_loop() call _ensure_schema()
        # concurrently and compete on PRAGMA journal_mode=WAL.
        await self._ensure_schema()
        self._retry_task = asyncio.create_task(self._retry_loop(), name="dlq-retry-worker")
        logger.info("DLQManager iniciado (db=%s)", self._db_path)

    async def stop(self) -> None:
        """Detiene el worker de reintento de forma grácil."""
        if self._retry_task is None:
            return
        self._retry_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._retry_task
        self._retry_task = None
        logger.info("DLQManager detenido")

    async def enqueue(self, event: Event, handler: Subscriber, exc: BaseException) -> None:
        """Persiste un evento fallido en la DLQ.

        Args:
            event: El evento que causó el fallo.
            handler: El callback que lanzó la excepción.
            exc: La excepción capturada.
        """
        await self._ensure_schema()
        now = self._clock()
        name = self._handler_name(handler)
        next_retry = self._compute_next_retry_at(now, 1, self._base_backoff_s)
        payload_json = json.dumps(event.payload, sort_keys=True, default=str)

        async with self._write_transaction() as db:
            await db.execute(
                """
                INSERT INTO dead_letter_events
                    (topic, payload_json, source, event_ts_ms, handler_name,
                     error_type, error_message, attempts, next_retry_at,
                     status, enqueued_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, 'pending', ?, ?)
                """,
                (
                    event.topic,
                    payload_json,
                    event.source,
                    event.timestamp_ms,
                    name,
                    type(exc).__name__,
                    str(exc),
                    next_retry,
                    now,
                    now,
                ),
            )

        logger.debug(
            "DLQ: encolado evento '%s' desde handler '%s' (error: %s)",
            event.topic,
            name,
            type(exc).__name__,
        )

    async def list_pending(self) -> list[DLQRow]:
        """Retorna todas las filas con status='pending'."""
        await self._ensure_schema()
        return await self._select_by_status("pending")

    async def list_dead(self) -> list[DLQRow]:
        """Retorna todas las filas con status='dead'."""
        await self._ensure_schema()
        return await self._select_by_status("dead")

    # ------------------------------------------------------------------
    # Internal — schema / connection
    # ------------------------------------------------------------------

    async def _ensure_schema(self) -> None:
        """Crea el directorio y la tabla si no existen (idempotente por instancia).

        F03 (D R2). El camino STANDALONE no tenía exclusión cross-process en
        NINGUNO de sus dos pasos:

        - ``_connect`` abre con ``aiosqlite.connect`` y aplica
          ``convertir_a_wal``. Ese PRAGMA cambia el modo de journal del ARCHIVO,
          no de la conexión: dos procesos convirtiendo a la vez una base
          inexistente dejan al perdedor con ``SQLITE_READONLY`` permanente.
        - ``_ensure_schema`` emitía el ``CREATE TABLE`` bajo
          ``_write_transaction`` ⇒ ``self._lock``, que es un ``asyncio.Lock``:
          serializa dentro de ESTE intérprete y nada más.

        La ventana protegida es el BOOTSTRAP COMPLETO — connect + WAL + PRAGMAs
        + DDL + commit— y se toma ``async_bootstrap_lock`` UNA sola vez, acá
        arriba. ``_connect`` NO lo adquiere: recibe ``_bootstrap_lock_held`` en
        True y omite el WAL porque ya se aplicó dentro de esta misma ventana.
        Anidar el mismo lock de path es un deadlock: el ``threading.Lock``
        intraproceso de ``async_bootstrap_lock`` no es reentrante y quemaría el
        presupuesto de 30 s.

        El lock se suelta al salir del ``async with``, ANTES de que la instancia
        haga su primera escritura normal. Una escritura por operación NO toma
        esta exclusión: sostenerla durante toda la vida del manager convertiría
        la DLQ en un cuello de botella global.

        F02 (D R2). La rama con lifecycle tenía la finalización transaccional
        escrita a mano y estaba MAL: el ``commit()`` quedaba FUERA del ``try``
        que protegía el rollback, así que un fallo de commit dejaba la
        transacción abierta sobre la conexión COMPARTIDA; y el rollback iba
        envuelto en ``contextlib.suppress(Exception)``, con lo que uno fallido
        desaparecía en silencio. Ahora la rama compone
        ``lifecycle.transactional_bootstrap()``, que aporta BEGIN/commit/rollback
        con la MISMA finalización que ya usaba ``transaction()``
        (``_rollback_after_failure``: matriz de cancelación + cuarentena si el
        rollback no se confirma). No se duplica esa lógica ni se re-adquiere el
        path ni el bootstrap.

        ``BEGIN IMMEDIATE`` sigue siendo necesario en las DOS ramas: ni
        ``transactional_bootstrap`` por afuera del contrato ni
        ``_write_transaction`` abren transacción por sí solos para el consumidor
        —el primero la abre y la finaliza; el segundo sólo aporta lock y
        finalización—. Sin ``BEGIN`` el ``CREATE`` correría en autocommit y el
        rollback no revertiría nada.

        Mismo criterio que ``journal.py::open`` (#655): una decisión, dos ramas,
        dos abridores. El ancla de abridores lo registra como 2, no como 1.
        """
        if self._schema_ensured:
            return
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        if self._lifecycle is not None:
            # La finalización (commit DENTRO del alcance protegido + rollback con
            # cuarentena si falla) es del boundary, no del consumidor.
            async with self._lifecycle.transactional_bootstrap(self._db_path) as conn:
                await conn.execute(_CREATE_TABLE)
                await conn.execute(_CREATE_INDEX)
        else:
            # F03: UNA exclusión para la ventana entera (connect + WAL + DDL +
            # commit). ``_bootstrap_lock_held`` es lo que impide que ``_connect``
            # vuelva a tomarla —deadlock garantizado— y lo que le dice que el
            # WAL ya está aplicado.
            async with async_bootstrap_lock(self._db_path, timeout=_TIMEOUT_BOOTSTRAP_S):
                self._bootstrap_lock_held = True
                try:
                    async with self._write_transaction() as db:
                        await db.execute("BEGIN IMMEDIATE")
                        await db.execute(_CREATE_TABLE)
                        await db.execute(_CREATE_INDEX)
                finally:
                    self._bootstrap_lock_held = False
        self._schema_ensured = True

    async def _recover_stale_rows(self) -> None:
        """Recupera filas in_progress estancadas de un crash/cancelación previos.

        H-05: se llama al inicio de _retry_loop() (una vez por ciclo start/stop),
        NO en _ensure_schema() para evitar efectos secundarios en paths no-worker
        (enqueue, list_pending, etc.) ni interferencias con workers activos en
        otros procesos que posean filas legítimamente en progreso.
        """
        now = self._clock()
        async with self._write_transaction() as db:
            await db.execute(
                "UPDATE dead_letter_events SET status='pending', updated_at=?"
                " WHERE status='in_progress' AND updated_at + 60000 < ?",
                (now, now),
            )

    @contextlib.asynccontextmanager
    async def _connect(self) -> AsyncGenerator[aiosqlite.Connection, None]:
        """Yield a connection with production pragmas.

        M-01.1: with an injected DatabaseLifecycleManager, the SHARED managed
        connection is yielded (hardened pragmas + WAL recovery already applied)
        and NOT closed on exit — the lifecycle owns it until ``shutdown_all()``.
        Without one, falls back to the pre-M-01 per-operation connection.
        """
        if self._lifecycle is not None:
            # PR-1b1: el yield va DENTRO de operation() para que el caller
            # conserve la admisión mientras usa la conexión — sin esto, el
            # boundary moría al retornar get_connection() y shutdown_all()
            # podía cerrar la conexión debajo del SQL del caller.
            async with self._lifecycle.operation(self._db_path) as conn:
                conn.row_factory = aiosqlite.Row
                yield conn
            return
        try:
            db, cancelacion_adquisicion = await self._observar_resultado(aiosqlite.connect(self._db_path))
        except _FinalizacionFallidaTrasCancelacion as error:
            raise error.cancelacion from error.error_operacion
        except _FinalizacionCancelada as error:
            raise error.causa from None
        if cancelacion_adquisicion is not None:
            error_close: BaseException | None = None
            try:
                await self._observar_finalizacion(db.close())
            except _FinalizacionFallidaTrasCancelacion as error:
                error_close = error.error_operacion
            except _FinalizacionCancelada as error:
                error_close = error.causa
            except asyncio.CancelledError:
                pass
            except BaseException as error:
                error_close = error
            self._propagar_finalizacion(
                cancelacion_adquisicion,
                cancelacion_adquisicion,
                None,
                error_close,
            )

        error_primario: BaseException | None = None
        cancelacion: asyncio.CancelledError | None = None
        error_close = None
        try:
            # F03: ``convertir_a_wal`` muta el modo de journal del ARCHIVO, no de
            # la conexión. Dos procesos convirtiendo a la vez una base
            # inexistente dejan al perdedor con ``SQLITE_READONLY`` permanente.
            #
            # La condición es ``_bootstrap_lock_held``: DENTRO de la ventana de
            # bootstrap el lock ya está tomado y es AQUÍ donde el WAL tiene que
            # correr —es el único punto donde la conversión queda bajo la
            # exclusión cross-process—. Fuera de la ventana el archivo ya está en
            # WAL desde el bootstrap y volver a mutar el modo no aporta; el
            # ``busy_timeout`` sí se fija siempre, porque una conexión nueva no lo
            # hereda de ninguna otra.
            await db.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_POR_DEFECTO_MS}")
            if self._bootstrap_lock_held:
                await convertir_a_wal(db, busy_timeout_ms=BUSY_TIMEOUT_POR_DEFECTO_MS)
            await db.execute("PRAGMA foreign_keys=ON")
            await db.execute("PRAGMA synchronous=NORMAL")
            db.row_factory = aiosqlite.Row
            yield db
        except BaseException as error:
            error_primario = error
            if isinstance(error, asyncio.CancelledError):
                cancelacion = error
        finally:
            try:
                await self._observar_finalizacion(db.close())
            except _FinalizacionFallidaTrasCancelacion as error:
                error_close = error.error_operacion
                cancelacion = cancelacion or error.cancelacion
            except _FinalizacionCancelada as error:
                error_close = error.causa
                cancelacion = cancelacion or error.causa
            except asyncio.CancelledError as error:
                cancelacion = cancelacion or error
            except BaseException as error:
                error_close = error

        self._propagar_finalizacion(
            error_primario,
            cancelacion,
            None,
            error_close,
        )

    @contextlib.asynccontextmanager
    async def _write_transaction(self) -> AsyncGenerator[aiosqlite.Connection, None]:
        """Abre una unidad de escritura con commit o rollback propios."""
        if self._lifecycle is not None:
            async with self._lifecycle.transaction(self._db_path) as db:
                yield db
            return

        contexto = self._connect()
        db = await contexto.__aenter__()
        error_primario: BaseException | None = None
        cancelacion: asyncio.CancelledError | None = None
        error_rollback: BaseException | None = None
        error_close: BaseException | None = None
        requiere_rollback = False

        try:
            try:
                yield db
            except BaseException as error:
                error_primario = error
                requiere_rollback = True
                if isinstance(error, asyncio.CancelledError):
                    cancelacion = error
            else:
                try:
                    await self._observar_finalizacion(db.commit())
                except _FinalizacionFallidaTrasCancelacion as error:
                    error_primario = error.error_operacion
                    cancelacion = error.cancelacion
                    requiere_rollback = True
                except _FinalizacionCancelada as error:
                    error_primario = error.causa
                    cancelacion = error.causa
                    requiere_rollback = True
                except asyncio.CancelledError as error:
                    # El commit termino; solo resta restaurar la cancelacion.
                    error_primario = error
                    cancelacion = error
                except BaseException as error:
                    error_primario = error
                    requiere_rollback = True

            if requiere_rollback:
                try:
                    await self._observar_finalizacion(db.rollback())
                except _FinalizacionFallidaTrasCancelacion as error:
                    error_rollback = error.error_operacion
                    cancelacion = cancelacion or error.cancelacion
                except _FinalizacionCancelada as error:
                    error_rollback = error.causa
                    cancelacion = cancelacion or error.causa
                except asyncio.CancelledError as error:
                    cancelacion = cancelacion or error
                except BaseException as error:
                    error_rollback = error
        finally:
            try:
                await self._observar_finalizacion(contexto.__aexit__(None, None, None))
            except _FinalizacionFallidaTrasCancelacion as error:
                error_close = error.error_operacion
                cancelacion = cancelacion or error.cancelacion
            except _FinalizacionCancelada as error:
                error_close = error.causa
                cancelacion = cancelacion or error.causa
            except asyncio.CancelledError as error:
                cancelacion = cancelacion or error
            except BaseException as error:
                error_close = error

        self._propagar_finalizacion(
            error_primario,
            cancelacion,
            error_rollback,
            error_close,
        )

    @staticmethod
    async def _observar_resultado(
        awaitable: Awaitable[_T],
    ) -> tuple[_T, asyncio.CancelledError | None]:
        """Espera un resultado terminal y conserva la primera cancelacion externa."""
        task = asyncio.ensure_future(awaitable)
        cancelacion: asyncio.CancelledError | None = None
        current_task = asyncio.current_task()

        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError as error:
                cancelacion_externa = not task.cancelled() or (
                    current_task is not None and current_task.cancelling() > 0
                )
                if cancelacion_externa and cancelacion is None:
                    cancelacion = error
            except BaseException:
                if task.done():
                    break
                raise

        try:
            resultado = task.result()
        except asyncio.CancelledError as error:
            if cancelacion is not None:
                raise _FinalizacionFallidaTrasCancelacion(cancelacion, error) from error
            raise _FinalizacionCancelada(error) from error
        except BaseException as error:
            if cancelacion is not None:
                raise _FinalizacionFallidaTrasCancelacion(cancelacion, error) from error
            raise

        return resultado, cancelacion

    @staticmethod
    async def _observar_finalizacion(awaitable: Awaitable[object]) -> None:
        """Completa commit, rollback o close pese a cancelaciones repetidas."""
        _, cancelacion = await DLQManager._observar_resultado(awaitable)
        if cancelacion is not None:
            raise cancelacion

    @staticmethod
    def _encadenar(error: BaseException, causa: BaseException | None) -> BaseException:
        if causa is None or error is causa:
            return error
        try:
            raise error from causa
        except BaseException as error_encadenado:
            return error_encadenado

    @classmethod
    def _propagar_finalizacion(
        cls,
        error_primario: BaseException | None,
        cancelacion: asyncio.CancelledError | None,
        error_rollback: BaseException | None,
        error_close: BaseException | None,
    ) -> None:
        """Decide precedencia una vez observadas todas las finalizaciones."""
        if cancelacion is not None:
            diagnostico = None if error_primario is cancelacion else error_primario
            if error_rollback is not None and error_rollback is not cancelacion:
                diagnostico = cls._encadenar(error_rollback, diagnostico)
            if error_close is not None and error_close is not cancelacion:
                diagnostico = cls._encadenar(error_close, diagnostico)
            if diagnostico is not None:
                raise cancelacion from diagnostico
            raise cancelacion

        cleanup = error_rollback
        if error_close is not None:
            cleanup = cls._encadenar(error_close, cleanup)
        if error_primario is not None:
            if cleanup is not None:
                raise error_primario from cleanup
            raise error_primario
        if cleanup is not None:
            raise cleanup

    # ------------------------------------------------------------------
    # Internal — retry loop
    # ------------------------------------------------------------------

    async def _retry_loop(self) -> None:
        """Loop de reintento que corre como tarea de fondo."""
        await self._ensure_schema()
        await self._recover_stale_rows()  # H-05: one-shot per worker start
        try:
            while True:
                try:
                    rows = await self._fetch_due_batch(limit=self._batch_size)
                    if not rows:
                        # Yield to event loop even when poll_interval_s==0 to avoid
                        # a busy-spin and allow aiosqlite callbacks to progress.
                        await asyncio.sleep(self._poll_interval_s)
                        continue
                    for row in rows:
                        await self._process_row(row)
                    # After processing a batch: if poll_interval_s==0 still yield so
                    # other coroutines (e.g. test assertions) get a chance to run.
                    if self._poll_interval_s == 0:
                        await asyncio.sleep(0)
                except Exception as exc:
                    logger.error(
                        "DLQ worker error (continuando): %s",
                        exc,
                        exc_info=True,
                    )
                    await asyncio.sleep(self._poll_interval_s)
        except asyncio.CancelledError:
            raise

    async def _process_row(self, row: DLQRow) -> None:
        """Procesa una sola fila: resuelve handler, reintenta, actualiza estado.

        H-05 — Atomic claim: el UPDATE incluye AND status='pending' para que sólo
        un worker (o tick) pueda reclamar la fila. Si changes()==0, otro worker ya la
        tomó → retornamos sin ejecutar el handler (evita double-dispatch).
        """
        now = self._clock()
        async with self._write_transaction() as db:
            await db.execute(
                "UPDATE dead_letter_events SET status='in_progress', updated_at=? WHERE id=? AND status='pending'",
                (now, row.id),
            )
            async with db.execute("SELECT changes()") as cursor:
                changes = await cursor.fetchone()
            if changes is None or changes[0] == 0:
                logger.debug(
                    "DLQ: fila id=%d ya fue tomada por otro worker — omitiendo",
                    row.id,
                )
                return

        handler = self._handler_resolver(row.handler_name)
        if handler is None:
            # Handler no registrado aún: tratar como transient, reintent en 60s
            now2 = self._clock()
            next_retry = now2 + 60_000  # Retry en 1 minuto
            async with self._write_transaction() as db:
                await db.execute(
                    "UPDATE dead_letter_events SET status='pending', next_retry_at=?, updated_at=? WHERE id=?",
                    (next_retry, now2, row.id),
                )
            logger.debug(
                "DLQ: handler '%s' no registrado aún, reintentando en 60s",
                row.handler_name,
            )
            return

        event = Event(
            topic=row.topic,
            payload=row.payload,
            timestamp_ms=row.event_ts_ms,
            source=row.source,
        )
        try:
            await handler(event)
        except Exception as exc:
            # T1-05 (review PR #142): incremento atomico via RETURNING para que
            # la decision dead-vs-retry Y `next_retry_at` se computen desde el
            # valor REAL post-incremento, no desde `row.attempts` (stale Python
            # snapshot tomado antes del claim).
            #
            # Antes: `tentative_attempts = row.attempts + 1` -> decision +
            # backoff. Si la DB ya tenia attempts=7 con max=5 y row.attempts=2,
            # esto iba al retry-branch (3 < 5) en lugar de dead-branch.
            #
            # Ahora: UPDATE attempts+1 RETURNING attempts da el contador real
            # post-incremento; toda la logica se basa en ese valor.
            now2 = self._clock()
            async with self._write_transaction() as db:
                cur = await db.execute(
                    """
                    UPDATE dead_letter_events
                    SET attempts = attempts + 1,
                        error_type = ?,
                        error_message = ?,
                        updated_at = ?
                    WHERE id = ? AND status = 'in_progress'
                    RETURNING attempts
                    """,
                    (type(exc).__name__, str(exc), now2, row.id),
                )
                returned = await cur.fetchone()
                if returned is None:
                    # Recovery race: la fila fue reseteada a 'pending' por el
                    # startup recovery o tomada por otro worker. No corromper.
                    logger.warning(
                        "DLQ: fila id=%d ya no esta in_progress — recovery race",
                        row.id,
                    )
                    return

                current_attempts = returned[0]

                if current_attempts >= self._max_attempts:
                    await db.execute(
                        "UPDATE dead_letter_events SET status='dead', updated_at=? WHERE id=?",
                        (now2, row.id),
                    )
                    logger.warning(
                        "DLQ: evento '%s' handler '%s' agoto %d intentos -> dead",
                        row.topic,
                        row.handler_name,
                        current_attempts,
                    )
                else:
                    # next_retry_at se computa del contador real, no del stale.
                    next_retry = self._compute_next_retry_at(now2, current_attempts, self._base_backoff_s)
                    await db.execute(
                        "UPDATE dead_letter_events SET status='pending', next_retry_at=? WHERE id=?",
                        (next_retry, row.id),
                    )
        else:
            async with self._write_transaction() as db:
                await db.execute("DELETE FROM dead_letter_events WHERE id=?", (row.id,))
            logger.info(
                "DLQ: evento '%s' handler '%s' reintentado con éxito (intentos=%d)",
                row.topic,
                row.handler_name,
                row.attempts + 1,
            )

    async def _mark_dead(self, row: DLQRow, reason: str, *, attempts: int | None = None) -> None:
        """Marca una fila como 'dead' con el motivo dado."""
        now = self._clock()
        final_attempts = attempts if attempts is not None else row.attempts
        async with self._write_transaction() as db:
            await db.execute(
                """
                UPDATE dead_letter_events
                SET status='dead', error_message=?, updated_at=?, attempts=?
                WHERE id=?
                """,
                (reason, now, final_attempts, row.id),
            )

    async def _fetch_due_batch(self, limit: int) -> list[DLQRow]:
        """Retorna filas pendientes cuyo next_retry_at ya venció.

        H-05: la recovery de filas in_progress estancadas se ejecuta desde
        _retry_loop() como one-shot por arranque de worker para evitar efectos
        secundarios en _ensure_schema() y resets durante cada poll.
        """
        now = self._clock()
        await self._ensure_schema()

        async with (
            self._connect() as db,
            db.execute(
                """
                SELECT id, topic, payload_json, source, event_ts_ms, handler_name,
                       error_type, error_message, attempts, next_retry_at,
                       status, enqueued_at, updated_at
                FROM dead_letter_events
                WHERE status = 'pending' AND next_retry_at <= ?
                ORDER BY next_retry_at ASC
                LIMIT ?
                """,
                (now, limit),
            ) as cur,
        ):
            rows = await cur.fetchall()
        return [self._row_from_sqlite(r) for r in rows]

    # ------------------------------------------------------------------
    # Internal — helpers
    # ------------------------------------------------------------------

    async def _select_by_status(self, status: str) -> list[DLQRow]:
        async with (
            self._connect() as db,
            db.execute(
                """
                SELECT id, topic, payload_json, source, event_ts_ms, handler_name,
                       error_type, error_message, attempts, next_retry_at,
                       status, enqueued_at, updated_at
                FROM dead_letter_events
                WHERE status = ?
                ORDER BY id ASC
                """,
                (status,),
            ) as cur,
        ):
            rows = await cur.fetchall()
        return [self._row_from_sqlite(r) for r in rows]

    @staticmethod
    def _row_from_sqlite(row: aiosqlite.Row) -> DLQRow:
        return DLQRow(
            id=row["id"],
            topic=row["topic"],
            payload=json.loads(row["payload_json"]),
            source=row["source"],
            event_ts_ms=row["event_ts_ms"],
            handler_name=row["handler_name"],
            error_type=row["error_type"],
            error_message=row["error_message"],
            attempts=row["attempts"],
            next_retry_at=row["next_retry_at"],
            status=row["status"],
            enqueued_at=row["enqueued_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _compute_next_retry_at(now_ms: int, attempt: int, base_backoff_s: int = 2) -> int:
        """Calcula el epoch ms para el próximo intento: now + base^attempt * 1000 ms."""
        return now_ms + int(base_backoff_s**attempt) * 1000

    @staticmethod
    def _handler_name(cb: Subscriber) -> str:
        """Genera un identificador estable para un callable."""
        mod = getattr(cb, "__module__", "unknown")
        qn = getattr(cb, "__qualname__", None)
        return f"{mod}.{qn}" if qn else repr(cb)
