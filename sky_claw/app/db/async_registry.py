"""Async SQLite mod registry – ``mod_registry.db``.

Wraps the database layer with :mod:`aiosqlite` for non-blocking access
and provides micro-batched writes via :meth:`executemany` to minimize
lock contention and I/O overhead.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import pathlib
import sqlite3
import time
from typing import TYPE_CHECKING, Any, NamedTuple

import aiosqlite
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from sky_claw.app.core.bootstrap_lock import async_bootstrap_lock
from sky_claw.app.core.db_lifecycle import (
    BUSY_TIMEOUT_POR_DEFECTO_MS,
    DatabaseConnectionQuarantinedError,
    DatabaseConnectionReplacedError,
    DatabaseLifecycleManager,
    convertir_a_wal,
)
from sky_claw.config import DB_PATH

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

logger = logging.getLogger(__name__)

#: Presupuesto de adquisición de la exclusión de bootstrap en el camino
#: standalone (mismo valor que los demás consumidores sin lifecycle).
_TIMEOUT_BOOTSTRAP_S: float = 30.0


class DatabaseError(Exception):
    """Raised when a database operation fails and has been rolled back."""


class ModDeMO2(NamedTuple):
    """Un mod de la lista de MO2. ``nexus_id`` y ``version`` quedan vacíos si MO2 no los tiene."""

    nombre: str
    nexus_id: int | None
    activo: bool
    version: str = ""


#: Cada mod es una carpeta de MO2 (``name``, única). El ID de Nexus es un dato más: falta en los mods que no vienen de
#: ahí y se repite cuando dos carpetas son del mismo mod, como un parche.
_COLUMNAS_DE_MODS = """\
(
    mod_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    nexus_id        INTEGER,
    name            TEXT    NOT NULL,
    version         TEXT    NOT NULL DEFAULT '',
    author          TEXT    NOT NULL DEFAULT '',
    category        TEXT    NOT NULL DEFAULT '',
    download_url    TEXT    NOT NULL DEFAULT '',
    installed       INTEGER NOT NULL DEFAULT 0,
    enabled_in_vfs  INTEGER NOT NULL DEFAULT 0,
    install_path    TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
)"""

_SCHEMA_SQL = f"""\
CREATE TABLE IF NOT EXISTS mods {_COLUMNAS_DE_MODS};

CREATE UNIQUE INDEX IF NOT EXISTS idx_mods_name ON mods (name);

CREATE TABLE IF NOT EXISTS dependencies (
    dep_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    mod_id          INTEGER NOT NULL REFERENCES mods(mod_id) ON DELETE CASCADE,
    depends_on_nexus_id INTEGER NOT NULL,
    dep_name        TEXT    NOT NULL DEFAULT '',
    resolved        INTEGER NOT NULL DEFAULT 0,
    UNIQUE(mod_id, depends_on_nexus_id)
);

CREATE TABLE IF NOT EXISTS task_log (
    log_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    mod_id          INTEGER REFERENCES mods(mod_id) ON DELETE SET NULL,
    action          TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'pending',
    detail          TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
"""

# SQLite no permite quitar una restricción: hay que rehacer la tabla. Con las claves foráneas encendidas, el ``DROP``
# borraría las dependencias y soltaría el historial de cada mod. El nombre era el título de Nexus, que puede repetirse.
_MIGRAR_IDENTIDAD_SQL = f"""\
PRAGMA foreign_keys=OFF;
BEGIN IMMEDIATE;
CREATE TABLE mods_nueva {_COLUMNAS_DE_MODS};
INSERT INTO mods_nueva (mod_id, nexus_id, name, version, author, category, download_url, installed, enabled_in_vfs,
                        install_path, created_at, updated_at)
SELECT mod_id, nexus_id,
       CASE WHEN EXISTS (SELECT 1 FROM mods AS otro WHERE otro.name = mods.name AND otro.mod_id < mods.mod_id)
            THEN name || ' (Nexus ' || nexus_id || ')' ELSE name END,
       version, author, category, download_url, installed, enabled_in_vfs, install_path, created_at, updated_at
  FROM mods;
DROP TABLE mods;
ALTER TABLE mods_nueva RENAME TO mods;
CREATE UNIQUE INDEX idx_mods_name ON mods (name);
COMMIT;
PRAGMA foreign_keys=ON;
"""  # nosec B608 — sólo interpola una constante de este módulo

# DB-002: Unified upsert — single and batch now update the same columns
_UPSERT_MOD_SQL = """\
INSERT INTO mods (nexus_id, name, version, author, category, download_url, installed, enabled_in_vfs)
VALUES (?, ?, ?, ?, ?, ?, 0, 0)
ON CONFLICT(name) DO UPDATE SET
    nexus_id       = excluded.nexus_id,
    version        = excluded.version,
    author         = excluded.author,
    category       = excluded.category,
    download_url   = excluded.download_url,
    updated_at     = datetime('now')
RETURNING mod_id
"""

# El lote completa los datos de Nexus. La versión es la instalada, no la de Nexus, y no pisa la que ya se conocía.
# Tampoco pisa si está instalado o activo: eso lo dice MO2 (``sincronizar_con_mo2``), y el lote trae la lista leída
# antes de consultar a Nexus.
_UPSERT_MOD_SQL_BATCH = """\
INSERT INTO mods (nexus_id, name, version, author, category, download_url, installed, enabled_in_vfs)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(name) DO UPDATE SET
    nexus_id     = excluded.nexus_id,
    version      = CASE WHEN mods.version = '' OR mods.nexus_id <> excluded.nexus_id
                        THEN excluded.version ELSE mods.version END,
    author       = excluded.author,
    category     = excluded.category,
    download_url = excluded.download_url,
    updated_at   = datetime('now')
"""

_ALTA_DESDE_MO2_SQL = "INSERT INTO mods (nexus_id, name, version, installed, enabled_in_vfs) VALUES (?, ?, ?, 1, ?)"

# Si la carpeta pasó a ser de otro mod, los datos del anterior no valen. Lo que MO2 no dice (ID, versión) se conserva.
_CAMBIO_DESDE_MO2_SQL = """\
UPDATE mods SET
    version        = CASE WHEN :version <> '' THEN :version WHEN nexus_id <> :nexus_id THEN '' ELSE version END,
    author         = CASE WHEN nexus_id <> :nexus_id THEN '' ELSE author END,
    category       = CASE WHEN nexus_id <> :nexus_id THEN '' ELSE category END,
    download_url   = CASE WHEN nexus_id <> :nexus_id THEN '' ELSE download_url END,
    nexus_id       = COALESCE(:nexus_id, nexus_id),
    name           = :name,
    installed      = 1,
    enabled_in_vfs = :activo,
    updated_at     = datetime('now')
WHERE mod_id = :mod_id
"""

_YA_NO_ESTA_EN_MO2_SQL = """\
UPDATE mods SET installed = 0, enabled_in_vfs = 0, updated_at = datetime('now') WHERE mod_id = ?
"""

_INSERT_DEP_SQL = """\
INSERT OR IGNORE INTO dependencies (mod_id, depends_on_nexus_id, dep_name)
VALUES (?, ?, ?)
"""

_LOG_TASK_SQL = """\
INSERT INTO task_log (mod_id, action, status, detail)
VALUES (?, ?, ?, ?)
"""


class _DatabaseCorruptionError(RuntimeError):
    """DB-004: Specific exception for database integrity failures.

    Prevents unrelated ``RuntimeError`` instances from triggering the
    corrupt-database recovery path (rename + recreate).
    """


async def migrar_identidad_por_carpeta(conn: aiosqlite.Connection) -> None:
    """Convierte una base en la que el ID de Nexus era la identidad del mod. Si falla, queda como estaba.

    Va antes que ``_SCHEMA_SQL`` y dentro de la exclusión de bootstrap de quien abre.
    """
    async with conn.execute(
        "SELECT 1 FROM pragma_table_info('mods') WHERE name = 'nexus_id' AND \"notnull\" = 1"
    ) as cur:
        if await cur.fetchone() is None:
            return
    logger.info("Convirtiendo la base de mods: cada mod pasa a identificarse por su carpeta")
    try:
        await conn.executescript(_MIGRAR_IDENTIDAD_SQL)
    except BaseException:
        # Corre en el hilo de la conexión después del script, también si lo que se canceló fue la espera.
        await conn.rollback()
        await conn.execute("PRAGMA foreign_keys=ON")
        raise


async def _igualar_a_mo2(conn: aiosqlite.Connection, mods: Iterable[ModDeMO2]) -> None:
    lista: dict[str, ModDeMO2] = {}
    for mod in mods:
        lista.setdefault(mod.nombre, mod)

    por_nombre: dict[str, tuple[int, int | None, bool, bool, str]] = {}
    # Las que MO2 no lista con ese nombre, por ID: una puede ser la misma carpeta con otro nombre. Si hay varias, gana la
    # que estaba instalada.
    sin_carpeta: dict[int | None, tuple[int, int | None, bool, bool, str]] = {}
    async with conn.execute(
        "SELECT name, mod_id, nexus_id, installed, enabled_in_vfs, version FROM mods ORDER BY installed, mod_id"
    ) as cur:
        async for nombre, mod_id, nexus_id, instalado, activo, version in cur:
            guardada = (mod_id, nexus_id, bool(instalado), bool(activo), version)
            por_nombre[nombre] = guardada
            if nombre not in lista and nexus_id is not None:
                sin_carpeta[nexus_id] = guardada

    altas: list[tuple[int | None, str, str, bool]] = []
    cambios: list[dict[str, object]] = []
    en_mo2: set[int] = set()
    for nombre, nexus_id, activo, version in lista.values():
        fila = por_nombre.get(nombre) or sin_carpeta.pop(nexus_id, None)
        if fila is None:
            altas.append((nexus_id, nombre, version, activo))
            continue
        mod_id, id_anterior, *estado, version_anterior = fila
        en_mo2.add(mod_id)
        if (
            nombre not in por_nombre
            or estado != [True, activo]
            or nexus_id not in (None, id_anterior)
            or version not in ("", version_anterior)
        ):
            cambios.append(
                {"mod_id": mod_id, "nexus_id": nexus_id, "name": nombre, "activo": activo, "version": version}
            )
    quitados = [(fila[0],) for fila in por_nombre.values() if fila[0] not in en_mo2 and fila[2]]

    await conn.executemany(_CAMBIO_DESDE_MO2_SQL, cambios)
    await conn.executemany(_ALTA_DESDE_MO2_SQL, altas)
    await conn.executemany(_YA_NO_ESTA_EN_MO2_SQL, quitados)
    logger.info(
        "Lista de mods al día con MO2: %d mods, %d nuevos, %d con cambios, %d que ya no están",
        len(lista),
        len(altas),
        len(cambios),
        len(quitados),
    )


class AsyncModRegistry:
    """Async wrapper around the SQLite ``mod_registry.db`` database.

    Parameters
    ----------
    db_path:
        Path to the SQLite file.  Created if it does not exist.
    """

    def __init__(
        self,
        db_path: pathlib.Path | str | None = None,
        *,
        lifecycle: DatabaseLifecycleManager | None = None,
    ) -> None:
        raw_path = str(db_path or DB_PATH)
        from sky_claw.app.core.validators.path import PathTraversalValidator

        validator = PathTraversalValidator(allow_absolute=True)
        result = validator.validate(raw_path)
        if not result.is_valid:
            raise ValueError(f"Path traversal detected in database path '{raw_path}': {result.error_message}")

        self._db_path = raw_path
        self._lifecycle = lifecycle
        self._owns_conn: bool = False  # True when we opened the connection directly (no lifecycle)
        self._conn: aiosqlite.Connection | None = None
        self._conn_lock = asyncio.Lock()
        # P1: all coroutines share ONE aiosqlite connection, so execute+commit
        # (and executemany+rollback) must be serialized — otherwise one writer's
        # commit/rollback lands mid-transaction of another, committing partial
        # state or discarding uncommitted rows (silent data loss).
        self._write_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def open(self) -> None:
        """Abre la DB (ver ``_abrir``) con una guarda única ante apertura fallida.

        #474: serializa la apertura bajo ``_conn_lock`` para evitar carreras
        concurrentes de inicialización y asegura que ante cualquier ``BaseException``
        (incluida la cancelación) se cierre la conexión propia y se despeje el
        sentinel, permitiendo un reintento limpio.
        """
        async with self._conn_lock:
            if self._conn is not None:
                return
            await self._abrir()

    async def _abrir(self) -> None:
        """Open (or create) the database and ensure the schema exists.

        M-01: If a DatabaseLifecycleManager was injected, the connection is
        requested from it (WAL recovery + hardened pragmas already applied).
        Otherwise falls back to a direct ``aiosqlite.connect`` with manual
        pragmas (pre-M-01 behaviour), which avoids spawning a lifecycle that
        creates non-daemon aiosqlite worker threads — those block process exit
        on CPython 3.11 when callers omit ``close()`` (CI 20-minute timeout).

        Runs a quick integrity check on open.  If the database is corrupt,
        it automatically renames the corrupt file as a backup and creates a
        fresh database to prevent agent fatal loops.
        """
        if self._conn is not None:
            return

        conn: aiosqlite.Connection | None = None
        try:
            if self._lifecycle is not None:
                # ----------------------------------------------------------
                # M-01 DI path — lifecycle owns and manages the connection
                # ----------------------------------------------------------
                self._owns_conn = False
                try:
                    # Bind the per-connection write lock (shared across wrappers that
                    # reuse this managed connection), not the per-instance default —
                    # otherwise concurrent wrappers on the same connection would not
                    # serialize and the transaction-interleaving race would remain.
                    self._write_lock = self._lifecycle.get_write_lock(self._db_path)

                    # PR-1b2b: el SQL lifecycle-backed corre dentro del boundary del
                    # path. El quick_check es lectura: operation() sostiene el lock
                    # compartido mientras corre, y lo libera antes de cualquier
                    # recovery (close/evict/rename corren fuera del boundary).
                    async with self._lifecycle.operation(self._db_path) as op_conn:
                        conn = op_conn
                        op_conn.row_factory = aiosqlite.Row
                        async with op_conn.execute("PRAGMA quick_check") as cur:
                            row = await cur.fetchone()
                            if row is None or str(row[0]).lower() != "ok":
                                # DB-004: Use specific exception to avoid catching unrelated RuntimeErrors
                                raise _DatabaseCorruptionError(f"SQLite integrity check failed for {self._db_path}")

                except _DatabaseCorruptionError as corruption_error:
                    # PR-2: la invalidación de la conexión corrupta ya NO se hace a
                    # mano (close + evict_connection). Ese par dejaba dos agujeros:
                    # el cierre no confirmado perdía el ownership, y entre el evict y
                    # el rename un operation() hermano podía abrir una conexión
                    # "fresh" sobre el archivo que estaba por moverse — el rename se
                    # llevaba el inodo y la recovery terminaba escribiendo el schema
                    # dentro del backup corrupto. La ventana del lifecycle cubre las
                    # dos cosas: mantiene el path fail-closed mientras dura, sin
                    # sostener L_path durante el rename/backoff.
                    corrupt_conn = conn
                    conn = None
                    if corrupt_conn is None:
                        raise

                    db_file = pathlib.Path(self._db_path)
                    try:
                        async with self._lifecycle.recover_connection(
                            self._db_path,
                            corrupt_conn,
                        ) as reabrir:
                            if db_file.exists():
                                backup_path = db_file.with_name(
                                    f"{db_file.stem}.corrupt.{int(time.time())}{db_file.suffix}"
                                )

                                @retry(
                                    retry=retry_if_exception_type(OSError),
                                    stop=stop_after_attempt(5),
                                    wait=wait_exponential(multiplier=1, min=1, max=10),
                                    reraise=True,
                                )
                                async def _do_backup_lifecycle() -> None:
                                    await asyncio.to_thread(db_file.rename, backup_path)

                                try:
                                    await _do_backup_lifecycle()
                                    logger.warning("Corrupt database moved to %s. Rebuilding...", backup_path)
                                except OSError as e:
                                    logger.error("Failed to backup corrupt database: %s", e)
                                    raise

                            # Conexión fresh Y schema DENTRO de la ventana: la
                            # cuarentena se levanta al salir, así que el path nunca
                            # se presenta como usable a medio reconstruir.
                            async with reabrir() as recovered_conn:
                                recovered_conn.row_factory = aiosqlite.Row
                                await recovered_conn.executescript(_SCHEMA_SQL)
                                conn = recovered_conn
                    except DatabaseConnectionReplacedError as error:
                        logger.error(
                            "Corrupt database connection was replaced before invalidation; replacement ownership retained"
                        )
                        raise corruption_error from error
                    except DatabaseConnectionQuarantinedError as error:
                        logger.error(
                            "Failed to close corrupt database; lifecycle ownership retained: %s",
                            error,
                            exc_info=(type(error), error, error.__traceback__),
                        )
                        raise corruption_error from (error.__cause__ or error)
                    except BaseException:
                        # Recovery abortada a mitad (rename agotado, schema fallido,
                        # cancelación). El lifecycle dejó el path fail-closed.
                        raise

                except Exception as exc:
                    # El lifecycle sigue siendo propietario de cualquier conexion
                    # obtenida antes del fallo y la cerrara durante shutdown_all().
                    logger.error("Failed to open async registry: %s", exc)
                    raise

            else:
                # ----------------------------------------------------------
                # Backwards-compat path — direct aiosqlite.connect (pre-M-01)
                # ----------------------------------------------------------
                # Does NOT create a DatabaseLifecycleManager internally.
                # Lifecycle managers spawn non-daemon aiosqlite worker threads;
                # on CPython 3.11 those threads block process exit when callers
                # omit close(), causing observed CI 20-minute timeouts.
                # D-R1-03 — el camino standalone también coordina su CREACIÓN
                # ------------------------------------------------------------
                # Este camino no tiene lifecycle, así que ``bootstrap_operation``
                # no existe: la exclusión se toma DIRECTA con
                # ``async_bootstrap_lock`` y cubre todo lo que CREA o REEMPLAZA
                # el archivo:
                #
                #   1. ``connect`` + ``convertir_a_wal`` (el perdedor de dos
                #      conversiones queda en SQLITE_READONLY);
                #   2. ``PRAGMA quick_check`` (leer mientras otro proceso escribe
                #      el schema da un falso corrupto);
                #   3. la rama de RECUPERACIÓN: rename del archivo corrupto +
                #      ``connect`` + WAL del reconstruido. Sin exclusión, dos
                #      procesos pueden renombrar y reconstruir a la vez y dejar
                #      dos bases o un rename sobre un archivo ya movido;
                #   4. el ``CREATE`` del schema (se hace más abajo, con el
                #      boundary ya tomado).
                #
                # Se toma UNA sola vez para las cuatro: volver a pedirla en el
                # mismo recurso cuelga el ``threading.Lock`` intraproceso, que no
                # es reentrante. Por eso la rama de recuperación queda ANIDADA
                # dentro de esta misma ventana y no abre otra.
                self._owns_conn = True
                async with async_bootstrap_lock(self._db_path, timeout=_TIMEOUT_BOOTSTRAP_S):
                    try:
                        direct_conn = await aiosqlite.connect(self._db_path)
                        conn = direct_conn
                        direct_conn.row_factory = aiosqlite.Row
                        await convertir_a_wal(direct_conn, busy_timeout_ms=BUSY_TIMEOUT_POR_DEFECTO_MS)
                        await direct_conn.execute("PRAGMA foreign_keys=ON")
                        await direct_conn.execute("PRAGMA synchronous=NORMAL")

                        async with direct_conn.execute("PRAGMA quick_check") as cur:
                            row = await cur.fetchone()
                            if row is None or str(row[0]).lower() != "ok":
                                raise _DatabaseCorruptionError(f"SQLite integrity check failed for {self._db_path}")

                    except _DatabaseCorruptionError:
                        if "direct_conn" in locals():
                            with contextlib.suppress(Exception):
                                await direct_conn.close()
                        conn = None

                        db_file = pathlib.Path(self._db_path)
                        if db_file.exists():
                            backup_path = db_file.with_name(
                                f"{db_file.stem}.corrupt.{int(time.time())}{db_file.suffix}"
                            )

                            @retry(
                                retry=retry_if_exception_type(OSError),
                                stop=stop_after_attempt(5),
                                wait=wait_exponential(multiplier=1, min=1, max=10),
                                reraise=True,
                            )
                            async def _do_backup_direct() -> None:
                                await asyncio.to_thread(db_file.rename, backup_path)

                            try:
                                await _do_backup_direct()
                                logger.warning("Corrupt database moved to %s. Rebuilding...", backup_path)
                            except OSError as e:
                                logger.error("Failed to backup corrupt database: %s", e)
                                raise

                        recovered_conn = await aiosqlite.connect(self._db_path)
                        conn = recovered_conn
                        recovered_conn.row_factory = aiosqlite.Row
                        await convertir_a_wal(recovered_conn, busy_timeout_ms=BUSY_TIMEOUT_POR_DEFECTO_MS)
                        await recovered_conn.execute("PRAGMA foreign_keys=ON")
                        await recovered_conn.execute("PRAGMA synchronous=NORMAL")

                    except Exception as exc:
                        if "direct_conn" in locals() and direct_conn is not None:
                            with contextlib.suppress(Exception):
                                await direct_conn.close()
                        logger.error("Failed to open async registry: %s", exc)
                        raise

                    # D-R1-03: el schema corre DENTRO de la misma ventana de
                    # exclusión que creó la conexión. Pedirla otra vez acá
                    # colgaría el ``threading.Lock`` intraproceso del mecanismo,
                    # que no es reentrante.
                    assert conn is not None
                    await migrar_identidad_por_carpeta(conn)
                    await conn.executescript(_SCHEMA_SQL)

            # El schema es DDL: executescript emite un COMMIT implícito de cualquier
            # transacción pendiente en la conexión compartida, así que en el camino
            # lifecycle debe correr bajo el boundary del path (nunca con SQL ajeno
            # en vuelo).
            if self._lifecycle is not None:
                # D2: DDL ⇒ además de la exclusión intraproceso del path hace falta
                # la CROSS-PROCESS de bootstrap. ``operation()`` sólo da la primera;
                # dos procesos ejecutando el schema a la vez lo dejan a medias o al
                # perdedor en SQLITE_READONLY. ``bootstrap_operation`` las compone
                # con el orden ya declarado (path → bootstrap), sin anidar.
                async with self._lifecycle.bootstrap_operation(self._db_path) as schema_conn:
                    await migrar_identidad_por_carpeta(schema_conn)
                    await schema_conn.executescript(_SCHEMA_SQL)
                    conn = schema_conn

            # Publicar la conexión recién al final de todo el setup exitoso.
            self._conn = conn

        except BaseException:
            if conn is not None and self._owns_conn:
                with contextlib.suppress(Exception):
                    await conn.close()
            self._conn = None
            self._owns_conn = False
            raise

    async def close(self) -> None:
        async with self._conn_lock:
            if self._conn is not None:
                if self._owns_conn:
                    # Backwards-compat: we opened the connection directly, we close it.
                    with contextlib.suppress(Exception):
                        await self._conn.close()
                    self._owns_conn = False
                # Si el lifecycle es externo, no cerramos la conexión aquí;
                # el propietario (LifecycleContext) la cierra en shutdown_all().
                self._conn = None

    # ------------------------------------------------------------------
    # Single-row helpers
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
        if self._conn is None:
            raise RuntimeError("Database is not open")
        params = (nexus_id, name, version, author, category, download_url)
        if self._lifecycle is not None:
            # PR-1b2b: transaction() es el único dueño de commit/rollback sobre
            # la conexión compartida; el retorno sale después del commit.
            async with (
                self._lifecycle.transaction(self._db_path) as conn,
                conn.execute(_UPSERT_MOD_SQL, params) as cur,
            ):
                row = await cur.fetchone()
                if row is None:
                    raise RuntimeError(f"Failed to retrieve mod_id for nexus_id={nexus_id}")
                return int(row[0])
        async with (
            self._write_lock,
            self._conn.execute(_UPSERT_MOD_SQL, params) as cur,
        ):
            row = await cur.fetchone()
            if row is None:
                raise RuntimeError(f"Failed to retrieve mod_id for nexus_id={nexus_id}")
            await self._conn.commit()
            return int(row[0])

    async def set_vfs_status(self, nexus_id: int, *, installed: bool, enabled: bool) -> None:
        """Update the VFS installation and activation status for a mod."""
        if self._conn is None:
            raise RuntimeError("Database is not open")
        params = (int(installed), int(enabled), nexus_id)
        sql = "UPDATE mods SET installed = ?, enabled_in_vfs = ?, updated_at = datetime('now') WHERE nexus_id = ?"
        if self._lifecycle is not None:
            async with self._lifecycle.transaction(self._db_path) as conn:
                await conn.execute(sql, params)
            return
        async with self._write_lock, self._conn.execute(sql, params):
            await self._conn.commit()

    async def get_mod(self, nexus_id: int) -> aiosqlite.Row | None:
        """Return the mod row for *nexus_id*, or ``None``. If several folders share it, an installed one."""
        if self._conn is None:
            raise RuntimeError("Database is not open")
        sql = "SELECT * FROM mods WHERE nexus_id = ? ORDER BY installed DESC, mod_id LIMIT 1"
        if self._lifecycle is not None:
            async with (
                self._lifecycle.operation(self._db_path) as conn,
                conn.execute(sql, (nexus_id,)) as cur,
            ):
                return await cur.fetchone()
        async with self._conn.execute(sql, (nexus_id,)) as cur:
            return await cur.fetchone()

    # ------------------------------------------------------------------
    # Public query helpers
    # ------------------------------------------------------------------

    async def search_mods(self, pattern: str) -> list[dict[str, Any]]:
        """Search mods by name with LIKE, escaping wildcards in *pattern*.

        Args:
            pattern: User-supplied search term (``%`` and ``_`` are escaped).

        Returns:
            List of dicts with mod metadata.
        """
        if self._conn is None:
            raise RuntimeError("Database is not open")
        escaped = pattern.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        sql = (
            "SELECT mod_id, nexus_id, name, version, installed, enabled_in_vfs FROM mods WHERE name LIKE ? ESCAPE '\\'"
        )
        params = (f"%{escaped}%",)
        if self._lifecycle is not None:
            async with (
                self._lifecycle.operation(self._db_path) as conn,
                conn.execute(sql, params) as cur,
            ):
                rows = await cur.fetchall()
        else:
            async with self._conn.execute(sql, params) as cur:
                rows = await cur.fetchall()
        return [
            {
                "mod_id": row[0],
                "nexus_id": row[1],
                "name": row[2],
                "version": row[3],
                "installed": bool(row[4]),
                "enabled_in_vfs": bool(row[5]),
            }
            for row in rows
        ]

    async def get_all_nexus_ids(self) -> set[int]:
        """Return all registered nexus_id values."""
        if self._conn is None:
            raise RuntimeError("Database is not open")
        if self._lifecycle is not None:
            async with (
                self._lifecycle.operation(self._db_path) as conn,
                conn.execute("SELECT nexus_id FROM mods WHERE nexus_id IS NOT NULL") as cur,
            ):
                return {int(row[0]) for row in await cur.fetchall()}
        async with self._conn.execute("SELECT nexus_id FROM mods WHERE nexus_id IS NOT NULL") as cur:
            return {int(row[0]) for row in await cur.fetchall()}

    async def ids_sin_datos_de_nexus(self) -> set[int]:
        """IDs de los mods instalados que Nexus todavía no completó.

        La categoría es la señal porque Nexus siempre la manda. La versión no sirve: es la instalada y sale de MO2.
        """
        if self._conn is None:
            raise RuntimeError("Database is not open")
        sql = "SELECT nexus_id FROM mods WHERE installed = 1 AND nexus_id IS NOT NULL AND category = ''"
        if self._lifecycle is not None:
            async with self._lifecycle.operation(self._db_path) as conn, conn.execute(sql) as cur:
                return {int(row[0]) for row in await cur.fetchall()}
        async with self._conn.execute(sql) as cur:
            return {int(row[0]) for row in await cur.fetchall()}

    async def get_dependencies(self, mod_id: int) -> list[tuple[int, str]]:
        """Return ``(depends_on_nexus_id, dep_name)`` for *mod_id*."""
        if self._conn is None:
            raise RuntimeError("Database is not open")
        sql = "SELECT depends_on_nexus_id, dep_name FROM dependencies WHERE mod_id = ?"
        if self._lifecycle is not None:
            async with (
                self._lifecycle.operation(self._db_path) as conn,
                conn.execute(sql, (mod_id,)) as cur,
            ):
                return [(int(row[0]), str(row[1])) for row in await cur.fetchall()]
        async with self._conn.execute(sql, (mod_id,)) as cur:
            return [(int(row[0]), str(row[1])) for row in await cur.fetchall()]

    async def find_missing_masters_for_mods(
        self,
        mod_names: list[str],
    ) -> list[dict[str, Any]]:
        """Find dependencies whose nexus_id is not among the installed mods.

        Uses a single LEFT JOIN query instead of loading all IDs in memory.

        Args:
            mod_names: Exact mod names to check.

        Returns:
            List of dicts with mod_name, missing nexus_id, and dep_name.
        """
        if self._conn is None:
            raise RuntimeError("Database is not open")
        if not mod_names:
            return []
        placeholders = ",".join("?" for _ in mod_names)
        sql = (
            "SELECT src.name, d.depends_on_nexus_id, d.dep_name "
            "FROM dependencies d "
            "JOIN mods src ON d.mod_id = src.mod_id "
            "LEFT JOIN mods m ON d.depends_on_nexus_id = m.nexus_id AND m.installed = 1 "
            "WHERE m.nexus_id IS NULL AND src.name IN (" + placeholders + ")"  # nosec
        )
        if self._lifecycle is not None:
            async with (
                self._lifecycle.operation(self._db_path) as conn,
                conn.execute(sql, tuple(mod_names)) as cur,
            ):
                rows = await cur.fetchall()
        else:
            async with self._conn.execute(sql, tuple(mod_names)) as cur:
                rows = await cur.fetchall()
        return [
            {
                "mod": str(row[0]),
                "missing_master_nexus_id": int(row[1]),
                "missing_master_name": str(row[2]),
            }
            for row in rows
        ]

    # ------------------------------------------------------------------
    # Micro-batched writes
    # ------------------------------------------------------------------

    async def upsert_mods_batch(
        self,
        rows: Sequence[tuple[int, str, str, str, str, str, bool, bool]],
    ) -> None:
        """Batch-upsert mod rows using ``executemany``.

        Each element of *rows* is
        ``(nexus_id, name, version, author, category, download_url)``.
        """
        if not rows:
            return
        if self._conn is None:
            raise RuntimeError("Database is not open")
        if self._lifecycle is not None:
            # El try envuelve el boundary COMPLETO: el commit corre en
            # __aexit__ de transaction() y debe quedar bajo la misma política
            # de error (traducción a DatabaseError) que el executemany.
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    await conn.executemany(_UPSERT_MOD_SQL_BATCH, rows)
            except sqlite3.Error as exc:
                logger.error("Batch upsert failed, rolled back: %s", exc)
                raise DatabaseError(f"upsert_mods_batch failed: {exc}") from exc
        else:
            async with self._write_lock:
                try:
                    await self._conn.executemany(_UPSERT_MOD_SQL_BATCH, rows)
                    await self._conn.commit()
                except sqlite3.Error as exc:
                    await self._conn.rollback()
                    logger.error("Batch upsert failed, rolled back: %s", exc)
                    raise DatabaseError(f"upsert_mods_batch failed: {exc}") from exc
        logger.debug("Batch-upserted %d mod rows", len(rows))

    async def sincronizar_con_mo2(self, mods: Iterable[ModDeMO2]) -> None:
        """Iguala la base a la lista de MO2.

        Los que ya no están quedan como no instalados: si vuelven, conservan sus datos y su historial.
        """
        if self._conn is None:
            raise RuntimeError("Database is not open")
        if self._lifecycle is not None:
            async with self._lifecycle.transaction(self._db_path) as conn:
                await _igualar_a_mo2(conn, mods)
            return
        async with self._write_lock:
            try:
                await _igualar_a_mo2(self._conn, mods)
                await self._conn.commit()
            except BaseException:
                await self._conn.rollback()
                raise

    async def insert_deps_batch(
        self,
        rows: Sequence[tuple[int, int, str]],
    ) -> None:
        """Batch-insert dependency rows using ``executemany``.

        Each element of *rows* is ``(mod_id, depends_on_nexus_id, dep_name)``.
        """
        if not rows:
            return
        if self._conn is None:
            raise RuntimeError("Database is not open")
        if self._lifecycle is not None:
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    await conn.executemany(_INSERT_DEP_SQL, rows)
            except sqlite3.Error as exc:
                logger.error("Batch insert deps failed, rolled back: %s", exc)
                raise DatabaseError(f"insert_deps_batch failed: {exc}") from exc
        else:
            async with self._write_lock:
                try:
                    await self._conn.executemany(_INSERT_DEP_SQL, rows)
                    await self._conn.commit()
                except sqlite3.Error as exc:
                    await self._conn.rollback()
                    logger.error("Batch insert deps failed, rolled back: %s", exc)
                    raise DatabaseError(f"insert_deps_batch failed: {exc}") from exc
        logger.debug("Batch-inserted %d dependency rows", len(rows))

    async def log_tasks_batch(
        self,
        rows: Sequence[tuple[int | None, str, str, str]],
    ) -> None:
        """Batch-insert task log rows using ``executemany``.

        Each element of *rows* is ``(mod_id, action, status, detail)``.
        """
        if not rows:
            return
        if self._conn is None:
            raise RuntimeError("Database is not open")
        if self._lifecycle is not None:
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    await conn.executemany(_LOG_TASK_SQL, rows)
            except sqlite3.Error as exc:
                logger.error("Batch log tasks failed, rolled back: %s", exc)
                raise DatabaseError(f"log_tasks_batch failed: {exc}") from exc
        else:
            async with self._write_lock:
                try:
                    await self._conn.executemany(_LOG_TASK_SQL, rows)
                    await self._conn.commit()
                except sqlite3.Error as exc:
                    await self._conn.rollback()
                    logger.error("Batch log tasks failed, rolled back: %s", exc)
                    raise DatabaseError(f"log_tasks_batch failed: {exc}") from exc
        logger.debug("Batch-logged %d task rows", len(rows))

    async def get_task_log(self, limit: int = 50) -> list[dict[str, object]]:
        """Lee el registro de actividad (``task_log``), lo más reciente primero.

        Hasta ahora la tabla era write-only (la escriben sync_engine, el tool
        install_mod y las descargas fallidas); esta lectura alimenta el
        "Registro de la Puerta" de la sección Descargas del Forge. El nombre
        del mod se resuelve con LEFT JOIN (``mod_name`` es ``None`` para
        eventos sin mod asociado, p. ej. syncs).
        """
        if self._conn is None:
            raise RuntimeError("Database is not open")
        # En SQLite un LIMIT negativo significa "sin límite": un -1 accidental
        # volcaría el historial completo. Clampear a >= 0 (0 → lista vacía).
        limit = max(int(limit), 0)
        sql = """
            SELECT t.action, t.status, t.detail, t.created_at, m.name AS mod_name
            FROM task_log t
            LEFT JOIN mods m ON m.mod_id = t.mod_id
            ORDER BY t.log_id DESC
            LIMIT ?
            """
        if self._lifecycle is not None:
            async with (
                self._lifecycle.operation(self._db_path) as conn,
                conn.execute(sql, (limit,)) as cur,
            ):
                rows = await cur.fetchall()
                columns = [d[0] for d in cur.description]
        else:
            async with self._conn.execute(sql, (limit,)) as cur:
                rows = await cur.fetchall()
                columns = [d[0] for d in cur.description]
        return [dict(zip(columns, row, strict=True)) for row in rows]
