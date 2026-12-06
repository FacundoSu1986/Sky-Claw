"""SQLite mod registry – ``mod_registry.db``.

Provides traceability of mod versions, VFS status, and dependency
correlation.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import aiosqlite

from sky_claw.app.core.bootstrap_lock import async_bootstrap_lock
from sky_claw.app.core.db_lifecycle import BUSY_TIMEOUT_POR_DEFECTO_MS, convertir_a_wal
from sky_claw.config import DB_PATH

if TYPE_CHECKING:
    import pathlib
    from collections.abc import AsyncGenerator

logger = logging.getLogger(__name__)

#: Presupuesto de la exclusión de bootstrap (D2). Mismo valor que la familia
#: (``locks.py``/``db_lifecycle.py``): el bootstrap de un path es corto y un
#: presupuesto amplio sólo se consume cuando OTRO PROCESO inicializa la misma
#: base, y en ese caso esperar es lo correcto.
_TIMEOUT_BOOTSTRAP_S: float = 30.0

_SCHEMA_SQL = """\
CREATE TABLE IF NOT EXISTS mods (
    mod_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    nexus_id        INTEGER UNIQUE NOT NULL,
    name            TEXT    NOT NULL,
    version         TEXT    NOT NULL DEFAULT '',
    author          TEXT    NOT NULL DEFAULT '',
    category        TEXT    NOT NULL DEFAULT '',
    download_url    TEXT    NOT NULL DEFAULT '',
    installed       INTEGER NOT NULL DEFAULT 0,   -- boolean flag
    enabled_in_vfs  INTEGER NOT NULL DEFAULT 0,   -- boolean flag
    install_path    TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_mods_name ON mods (name);

CREATE TABLE IF NOT EXISTS dependencies (
    dep_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    mod_id          INTEGER NOT NULL REFERENCES mods(mod_id) ON DELETE CASCADE,
    depends_on_nexus_id INTEGER NOT NULL,
    dep_name        TEXT    NOT NULL DEFAULT '',
    resolved        INTEGER NOT NULL DEFAULT 0,   -- boolean
    UNIQUE(mod_id, depends_on_nexus_id)
);

CREATE TABLE IF NOT EXISTS task_log (
    log_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    mod_id          INTEGER REFERENCES mods(mod_id) ON DELETE SET NULL,
    action          TEXT    NOT NULL,               -- e.g. 'download', 'install', 'enable'
    status          TEXT    NOT NULL DEFAULT 'pending',
    detail          TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
"""


class ModRegistry:
    """Thin wrapper around the SQLite ``mod_registry.db`` database.

    Parameters
    ----------
    db_path:
        Path to the SQLite file.  Created if it does not exist.
    """

    def __init__(self, db_path: pathlib.Path | str | None = None) -> None:
        self._db_path = str(db_path or DB_PATH)
        self._conn: aiosqlite.Connection | None = None
        self._conexion_en_custodia: aiosqlite.Connection | None = None
        self._conn_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def open(self) -> None:
        """Open (or create) the database and ensure the schema exists.

        D2 — la apertura es una carrera CROSS-PROCESS
        ---------------------------------------------
        ``convertir_a_wal`` cambia el modo de journal del ARCHIVO, no de la
        conexión, y el ``executescript`` del schema no es idempotente bajo
        concurrencia. ``_conn_lock`` es un ``asyncio.Lock``: serializa dentro de
        este intérprete y no dice nada sobre otro proceso. Todo el setup corre
        bajo ``async_bootstrap_lock``, que se libera al terminar: la exclusión
        protege la APERTURA, no la vida de la conexión.
        """
        async with self._conn_lock:
            if self._conexion_en_custodia is not None:
                raise RuntimeError(
                    f"ModRegistry({self._db_path}) conserva una conexión propia sin cierre "
                    "confirmado bajo custodia; ejecutar close() antes de reabrir"
                )
            if self._conn is not None:
                return
            # D-R1-01 / F01: ``conn`` vive en una local hasta que el bloque de
            # exclusión cierra LIMPIO. Si falla dentro del cuerpo, se cierra
            # antes de liberar la exclusión; si falla al salir (``__aexit__``),
            # el manejador exterior cierra la conexión propia. Si el cierre no
            # se confirma, se conserva custodia recuperable y se falla cerrado.
            conn: aiosqlite.Connection | None = None
            cierre_interno_intentado = False
            try:
                async with async_bootstrap_lock(self._db_path, timeout=_TIMEOUT_BOOTSTRAP_S):
                    conn = await aiosqlite.connect(self._db_path)
                    conn.row_factory = aiosqlite.Row
                    try:
                        await convertir_a_wal(conn, busy_timeout_ms=BUSY_TIMEOUT_POR_DEFECTO_MS)
                        await conn.execute("PRAGMA foreign_keys=ON")
                        async with conn.execute("PRAGMA quick_check") as cur:
                            row = await cur.fetchone()
                            if row is None or str(row[0]).lower() != "ok":
                                raise RuntimeError(f"SQLite integrity check failed for {self._db_path}")
                        await conn.executescript(_SCHEMA_SQL)
                    except BaseException as interno:
                        # #474 / F01: ``BaseException`` (no ``Exception``): una
                        # cancelación o fallo interno cierra ANTES de soltar la
                        # exclusión y marca ``cierre_interno_intentado`` para
                        # evitar doble cierre en el manejador exterior.
                        cierre_interno_intentado = True
                        conexion_fallida, conn = conn, None
                        await self._descartar_conexion_propia(conexion_fallida, interno)
                        raise
            except BaseException as exc:
                if conn is not None and not cierre_interno_intentado:
                    conexion_fallida, conn = conn, None
                    await self._descartar_conexion_propia(conexion_fallida, exc)
                raise
            assert conn is not None
            self._conn = conn

    async def _descartar_conexion_propia(
        self,
        conn: aiosqlite.Connection,
        primaria: BaseException,
    ) -> None:
        """Cierra la conexión propia bajo blindaje y retiene custodia si el cierre falla."""
        tarea = asyncio.ensure_future(conn.close())
        cancelacion_externa: asyncio.CancelledError | None = None
        actual = asyncio.current_task()

        while not tarea.done():
            try:
                await asyncio.shield(tarea)
            except asyncio.CancelledError as err:
                if cancelacion_externa is None and actual is not None and actual.cancelling() > 0:
                    cancelacion_externa = err
            except BaseException:
                if tarea.done():
                    break
                raise

        error_cierre = tarea.exception() if not tarea.cancelled() else asyncio.CancelledError()
        if error_cierre is not None:
            self._conexion_en_custodia = conn
            nota = (
                "limpieza incompleta: el cierre de la conexión propia falló con "
                f"{type(error_cierre).__name__}: {error_cierre}"
            )
            logger.error("ModRegistry: %s", nota, exc_info=error_cierre)
            with contextlib.suppress(BaseException):
                primaria.add_note(nota)

        if cancelacion_externa is not None and not isinstance(primaria, asyncio.CancelledError):
            raise cancelacion_externa from primaria

    async def close(self) -> None:
        async with self._conn_lock:
            if self._conn is not None:
                conn = self._conn
                self._conn = None
                try:
                    await conn.close()
                except BaseException:
                    self._conexion_en_custodia = conn
                    raise
            if self._conexion_en_custodia is not None:
                pendiente = self._conexion_en_custodia
                await pendiente.close()
                self._conexion_en_custodia = None

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[aiosqlite.Cursor, None]:
        """Context manager for an atomic transaction."""
        assert self._conn is not None, "Database is not open"
        async with self._conn.cursor() as cur:
            try:
                yield cur
                await self._conn.commit()
            except Exception as exc:
                await self._conn.rollback()
                logger.error("Transaction failed, rolling back: %s", exc)
                raise

    # ------------------------------------------------------------------
    # Mod CRUD
    # ------------------------------------------------------------------

    async def upsert_mod(
        self,
        nexus_id: int,
        name: str,
        version: str = "",
        author: str = "",
        category: str = "",
        download_url: str = "",
    ) -> int:
        """Insert or update a mod record.  Returns the ``mod_id``."""
        async with self.transaction() as cur:
            await cur.execute(
                """
                INSERT INTO mods (nexus_id, name, version, author, category, download_url)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(nexus_id) DO UPDATE SET
                    name         = excluded.name,
                    version      = excluded.version,
                    author       = excluded.author,
                    category     = excluded.category,
                    download_url = excluded.download_url,
                    updated_at   = datetime('now')
                """,
                (nexus_id, name, version, author, category, download_url),
            )
            await cur.execute("SELECT mod_id FROM mods WHERE nexus_id = ?", (nexus_id,))
            row = await cur.fetchone()
            assert row is not None
            return int(row["mod_id"])

    async def get_mod(self, nexus_id: int) -> aiosqlite.Row | None:
        """Return the mod row for *nexus_id*, or ``None``."""
        assert self._conn is not None, "Database is not open"
        async with self._conn.execute("SELECT * FROM mods WHERE nexus_id = ?", (nexus_id,)) as cur:
            return await cur.fetchone()

    async def set_vfs_status(self, nexus_id: int, *, installed: bool, enabled: bool) -> None:
        """Update VFS flags for a mod."""
        async with self.transaction() as cur:
            await cur.execute(
                """
                UPDATE mods
                   SET installed = ?, enabled_in_vfs = ?, updated_at = datetime('now')
                 WHERE nexus_id = ?
                """,
                (int(installed), int(enabled), nexus_id),
            )

    # ------------------------------------------------------------------
    # Dependencies
    # ------------------------------------------------------------------

    async def add_dependency(
        self,
        mod_id: int,
        depends_on_nexus_id: int,
        dep_name: str = "",
    ) -> None:
        """Record that *mod_id* depends on *depends_on_nexus_id*."""
        async with self.transaction() as cur:
            await cur.execute(
                """
                INSERT OR IGNORE INTO dependencies
                    (mod_id, depends_on_nexus_id, dep_name)
                VALUES (?, ?, ?)
                """,
                (mod_id, depends_on_nexus_id, dep_name),
            )

    async def get_dependencies(self, mod_id: int) -> list[aiosqlite.Row]:
        """Return all dependency rows for *mod_id*."""
        assert self._conn is not None, "Database is not open"
        async with self._conn.execute("SELECT * FROM dependencies WHERE mod_id = ?", (mod_id,)) as cur:
            return await cur.fetchall()

    # ------------------------------------------------------------------
    # Task log
    # ------------------------------------------------------------------

    async def log_task(
        self,
        action: str,
        mod_id: int | None = None,
        status: str = "pending",
        detail: str = "",
    ) -> int:
        """Append an entry to the task log.  Returns the ``log_id``."""
        async with self.transaction() as cur:
            await cur.execute(
                """
                INSERT INTO task_log (mod_id, action, status, detail)
                VALUES (?, ?, ?, ?)
                """,
                (mod_id, action, status, detail),
            )
            assert cur.lastrowid is not None
            return cur.lastrowid
