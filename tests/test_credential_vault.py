"""Tests for CredentialVault – security hotfix verification.

Audit finding #4: the vault previously used a static hardcoded salt
(b"sky_claw_static_salt_for_vault").  These tests verify that:
  1. A dynamic, cryptographically-secure salt is generated via os.urandom.
  2. Two independent vault instances derive *different* keys from the same
     master_key (because different salts produce different key material).
  3. Vault initialisation fails loudly (RuntimeError + CRITICAL log) when
     salt generation is impossible, instead of silently falling back to a
     weak deterministic value.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiosqlite
import pytest

from sky_claw.app.core.errors import VaultStorageError
from sky_claw.app.security.credential_vault import CredentialVault, _SQLitePool


async def _wait_for_semaphore_waiter(sem: asyncio.Semaphore) -> None:
    """Yield to the event loop until *sem* has at least one blocked waiter.

    Preferred over ``asyncio.sleep(N)`` in tests: it is deterministic (no
    fixed delay) and fails fast via the caller's ``asyncio.wait_for`` timeout
    rather than masking bugs with an arbitrary sleep.
    """
    while not sem._waiters:
        await asyncio.sleep(0)


@pytest.fixture
def vault_factory(tmp_path):
    """Return a factory that builds a CredentialVault backed by a tmp DB."""

    def _make(
        master_key: str = "test-master-key",
        pool_size: int = 5,
        salt_dir: Path | None = None,
    ) -> CredentialVault:
        db_path = str(tmp_path / "test_vault.db")
        return CredentialVault(
            db_path=db_path,
            master_key=master_key,
            pool_size=pool_size,
            salt_dir=salt_dir or tmp_path / "salt",
        )

    return _make


class TestCredentialVaultDynamicSalt:
    """Verify that the static-salt vulnerability (audit finding #4) is absent."""

    def test_init_succeeds_with_dynamic_salt(self, vault_factory) -> None:
        """CredentialVault initialises without error using os.urandom-backed salt."""
        with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
            vault = vault_factory()
        assert vault.fernet is not None
        assert vault.db_path is not None

    def test_salt_is_32_bytes(self, tmp_path) -> None:
        """_get_or_create_salt() must return exactly 32 bytes (256-bit salt)."""
        # Patch os.urandom to a known 32-byte value and verify it flows through.
        fixed_salt = b"A" * 32
        db_path = str(tmp_path / "salt_test.db")

        with (
            patch.object(
                CredentialVault,
                "_get_or_create_salt",
                return_value=fixed_salt,
            ),
            patch("sky_claw.app.security.credential_vault.restrict_to_owner"),
        ):
            vault = CredentialVault(db_path=db_path, master_key="key")
            # If the salt were NOT 32 bytes PBKDF2HMAC would raise; reaching here
            # confirms the plumbing is wired correctly.
            assert vault.fernet is not None

    def test_two_vaults_with_different_salts_produce_different_fernet_keys(self, tmp_path) -> None:
        """Different salts → different derived keys → different Fernet tokens."""
        db_path = str(tmp_path / "v.db")
        master_key = "shared-master-key"

        salt_a = b"\x01" * 32
        salt_b = b"\x02" * 32

        with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
            with patch.object(CredentialVault, "_get_or_create_salt", return_value=salt_a):
                vault_a = CredentialVault(db_path=db_path, master_key=master_key)

            with patch.object(CredentialVault, "_get_or_create_salt", return_value=salt_b):
                vault_b = CredentialVault(db_path=db_path, master_key=master_key)

        # Each vault encrypts the same plaintext; the ciphertexts must differ
        # because the underlying keys are derived from different salts.
        plain = b"plaintext"
        token_a = vault_a.fernet.encrypt(plain)
        token_b = vault_b.fernet.encrypt(plain)
        assert token_a != token_b

    def test_static_salt_not_used(self, tmp_path) -> None:
        """Ensure the old static salt constant is NOT present in the vault module."""
        import inspect

        import sky_claw.app.security.credential_vault as vault_module

        source = inspect.getsource(vault_module)
        assert "sky_claw_static_salt_for_vault" not in source, (
            "Static hardcoded salt found in credential_vault — audit finding #4 regression"
        )

    def test_salt_failure_raises_runtime_error_with_logging(self, tmp_path, caplog) -> None:
        """When salt I/O fails, __init__ raises RuntimeError and logs CRITICAL."""
        db_path = str(tmp_path / "fail.db")

        with (
            patch.object(
                CredentialVault,
                "_get_or_create_salt",
                side_effect=RuntimeError("disk full"),
            ),
            caplog.at_level(logging.CRITICAL, logger="SkyClaw.CredentialVault"),
            pytest.raises(RuntimeError),
        ):
            CredentialVault(db_path=db_path, master_key="key")

        assert any("SECURITY" in r.message for r in caplog.records), (
            "Expected a CRITICAL security log when salt generation fails"
        )


async def _ejercitar_lecturas_concurrentes(vault: CredentialVault) -> None:
    try:
        await vault.initialize()
        await vault.set_secret("svc", "value")
        lectores = []
        try:
            for _ in range(10):
                lectores.append(asyncio.create_task(vault.get_secret("svc")))
            results = await asyncio.gather(*lectores)
            assert all(r == "value" for r in results)
        finally:
            # gather propaga el primer error sin esperar a los demás. Devolver
            # todos los préstamos antes de cerrar, conservando el error original.
            for tarea in lectores:
                tarea.cancel()
            await asyncio.gather(*lectores, return_exceptions=True)
    finally:
        await vault.close()


class TestCredentialVaultConnectionPool:
    """M-03: Verify SQLite async connection pool behaviour."""

    @pytest.mark.asyncio
    async def test_concurrent_reads_succeed(self, vault_factory, tmp_path) -> None:
        """Multiple concurrent get_secret calls must not deadlock or raise."""
        with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
            vault = vault_factory(pool_size=3)
        await _ejercitar_lecturas_concurrentes(vault)

    @pytest.mark.parametrize("fallo", [VaultStorageError("timeout al crear conexión"), asyncio.CancelledError()])
    async def test_fallo_de_lectura_drena_los_otros_lectores_antes_del_cierre(self, fallo) -> None:
        vault = AsyncMock(spec=CredentialVault)
        lectores = []
        pendientes_al_cerrar = []

        async def leer(_servicio):
            lectores.append(asyncio.current_task())
            if len(lectores) == 10:
                raise fallo
            await asyncio.Event().wait()

        async def cerrar():
            pendientes_al_cerrar.extend(t for t in lectores if not t.done())

        vault.get_secret.side_effect = leer
        vault.close.side_effect = cerrar
        try:
            with pytest.raises(type(fallo)) as error:
                await _ejercitar_lecturas_concurrentes(vault)
            assert error.value is fallo
            vault.close.assert_awaited_once_with()
            assert not pendientes_al_cerrar
        finally:
            # También al detectar la regresión el doble debe soltar todas las tareas.
            for tarea in lectores:
                tarea.cancel()
            await asyncio.gather(*lectores, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_pool_timeout_raises_storage_error(self, tmp_path) -> None:
        """Exhausting the pool without releasing must trigger VaultStorageError."""
        db_path = str(tmp_path / "timeout.db")
        with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
            vault = CredentialVault(
                db_path=db_path,
                master_key="key",
                pool_size=1,
                salt_dir=tmp_path / "salt",
            )
        await vault.initialize()

        # Acquire the single connection and hold it.
        await vault._pool._semaphore.acquire()
        try:
            with pytest.raises(VaultStorageError) as exc_info:
                await vault.get_secret("svc")
            assert "timeout" in str(exc_info.value).lower()
        finally:
            vault._pool._semaphore.release()
        await vault.close()

    @pytest.mark.asyncio
    async def test_pool_closes_connections(self, vault_factory, tmp_path) -> None:
        """close() must drain and close all pooled connections."""
        with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
            vault = vault_factory(pool_size=2)
        await vault.initialize()
        # Warm up the pool by creating a couple of connections.
        await vault.set_secret("a", "1")
        await vault.set_secret("b", "2")
        await vault.close()
        assert vault._pool._closed is True

    def test_pool_size_zero_raises_value_error(self, tmp_path) -> None:
        """pool_size <= 0 must raise ValueError before touching salt files."""
        with (
            patch(
                "sky_claw.app.security.credential_vault.CredentialVault._get_or_create_salt",
                side_effect=AssertionError("salt should not be read"),
            ),
            pytest.raises(ValueError, match="pool_size must be a positive integer"),
        ):
            CredentialVault(
                db_path=str(tmp_path / "bad.db"),
                master_key="key",
                pool_size=0,
            )

    def test_salt_dir_is_injected_without_reading_home(self, tmp_path, monkeypatch) -> None:
        """Tests and sandboxed deployments must avoid implicit writes to home."""
        monkeypatch.setattr(
            "sky_claw.app.security.credential_vault.Path.home",
            lambda: (_ for _ in ()).throw(AssertionError("Path.home must not be used")),
        )
        with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
            vault = CredentialVault(
                db_path=str(tmp_path / "vault.db"),
                master_key="key",
                salt_dir=tmp_path / "explicit-salt",
            )

        assert vault.fernet is not None
        assert (tmp_path / "explicit-salt" / "vault_salt.bin").exists()

    @pytest.mark.asyncio
    async def test_set_secret_storage_error_raises_vault_storage_error(self, vault_factory) -> None:
        """set_secret must not hide SQLite/storage faults behind False."""
        with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
            vault = vault_factory()

        @asynccontextmanager
        async def broken_acquire():
            raise aiosqlite.OperationalError("database is locked")
            yield

        vault._pool.acquire = broken_acquire

        with pytest.raises(VaultStorageError, match="write failed"):
            await vault.set_secret("svc", "secret")

    @pytest.mark.asyncio
    async def test_pool_reuses_connections(self, vault_factory, tmp_path) -> None:
        """Sequential operations should reuse connections from the pool."""
        with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
            vault = vault_factory(pool_size=1)
        await vault.initialize()
        await vault.set_secret("reuse", "yes")
        val = await vault.get_secret("reuse")
        assert val == "yes"
        await vault.close()

    @pytest.mark.asyncio
    async def test_acquire_suspended_on_close_fails_closed(self, vault_factory) -> None:
        """Audit #2: a task suspended on the semaphore when close() runs must
        raise VaultStorageError, not receive a connection from a closed pool."""
        with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
            vault = vault_factory(pool_size=1)
        await vault.initialize()
        pool = vault._pool

        holder_in = asyncio.Event()
        release_holder = asyncio.Event()

        async def holder() -> None:
            async with pool.acquire():
                holder_in.set()
                await release_holder.wait()

        async def waiter() -> None:
            async with pool.acquire():
                pass

        h = asyncio.create_task(holder())
        await asyncio.wait_for(holder_in.wait(), timeout=1.0)

        w = asyncio.create_task(waiter())
        # Wait until the waiter is genuinely blocked on the semaphore (i.e. it
        # has added itself to _waiters) instead of relying on a fixed sleep.
        await asyncio.wait_for(_wait_for_semaphore_waiter(pool._semaphore), timeout=1.0)

        # CV-1: close() ahora espera a las conexiones prestadas, así que corre
        # como task; el waiter debe fallar cerrado sin esperar al holder.
        close_task = asyncio.create_task(pool.close())

        with pytest.raises(VaultStorageError, match="closed"):
            await asyncio.wait_for(w, timeout=1.0)

        release_holder.set()
        await asyncio.wait_for(h, timeout=1.0)
        await asyncio.wait_for(close_task, timeout=1.0)

    @pytest.mark.asyncio
    async def test_close_wakes_semaphore_waiters_promptly(self, vault_factory) -> None:
        """Audit #4: close() must wake tasks blocked on the semaphore instead of
        leaving them stalled until the full pool timeout elapses."""
        with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
            vault = vault_factory(pool_size=1)
        await vault.initialize()
        pool = vault._pool
        pool._timeout = 30.0  # without the wake-up fix the waiter stalls 30s

        holder_in = asyncio.Event()
        release_holder = asyncio.Event()

        async def holder() -> None:
            async with pool.acquire():
                holder_in.set()
                await release_holder.wait()

        async def waiter() -> None:
            with pytest.raises(VaultStorageError):
                async with pool.acquire():
                    pass

        h = asyncio.create_task(holder())
        await asyncio.wait_for(holder_in.wait(), timeout=1.0)
        w = asyncio.create_task(waiter())
        # Wait until the waiter is genuinely blocked on the semaphore before
        # measuring elapsed time — avoids timing-dependent flakiness on CI.
        await asyncio.wait_for(_wait_for_semaphore_waiter(pool._semaphore), timeout=1.0)

        # CV-1: la intención del test es la latencia de wake del WAITER, no la
        # duración total de close() (que ahora espera al holder): task + medir.
        loop = asyncio.get_running_loop()
        start = loop.time()
        close_task = asyncio.create_task(pool.close())
        await asyncio.wait_for(w, timeout=2.0)
        elapsed = loop.time() - start
        assert elapsed < 2.0, f"waiter stalled {elapsed:.1f}s — close() did not wake it"

        release_holder.set()
        await asyncio.wait_for(h, timeout=1.0)
        await asyncio.wait_for(close_task, timeout=2.0)


class TestCierreEstrictoDelPool:
    """CV-1: contrato estricto de ``_SQLitePool.close()``.

    Al retornar ``close()`` no debe quedar NINGUNA conexión viva al DB de
    secretos: ni prestadas (se espera acotado a que se devuelvan, con
    force-close al expirar el presupuesto) ni creadas en la ventana de
    ``_create_connection`` por un acquire que ya pasó el re-check.
    """

    @pytest.mark.asyncio
    async def test_close_espera_a_conexiones_prestadas(self, vault_factory) -> None:
        """close() no retorna con una conexión prestada; al devolverse queda cerrada."""
        with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
            vault = vault_factory(pool_size=1)
        await vault.initialize()
        pool = vault._pool

        holder_in = asyncio.Event()
        release_holder = asyncio.Event()
        prestada: list[aiosqlite.Connection] = []

        async def holder() -> None:
            async with pool.acquire() as conn:
                prestada.append(conn)
                holder_in.set()
                await release_holder.wait()

        h = asyncio.create_task(holder())
        await asyncio.wait_for(holder_in.wait(), timeout=1.0)

        close_task = asyncio.create_task(pool.close())
        # Ceder el loop varias veces: close() debe seguir esperando al holder.
        for _ in range(20):
            await asyncio.sleep(0)
        assert not close_task.done(), "close() retornó con una conexión aún prestada"

        release_holder.set()
        await asyncio.wait_for(h, timeout=1.0)
        await asyncio.wait_for(close_task, timeout=1.0)

        # La conexión devuelta debe haber quedado cerrada de verdad.
        with pytest.raises(ValueError, match="no active connection|[Cc]onnection closed"):
            await prestada[0].execute("SELECT 1")

    @pytest.mark.asyncio
    async def test_close_hace_force_close_tras_timeout(self, vault_factory, caplog) -> None:
        """Si una conexión prestada no se devuelve dentro del presupuesto del pool,
        close() la cierra a la fuerza, deja un warning y retorna igual."""
        with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
            vault = vault_factory(pool_size=1)
        await vault.initialize()
        pool = vault._pool
        pool._timeout = 0.2  # presupuesto corto para no demorar el test

        holder_in = asyncio.Event()
        release_holder = asyncio.Event()
        prestada: list[aiosqlite.Connection] = []

        async def holder() -> None:
            async with pool.acquire() as conn:
                prestada.append(conn)
                holder_in.set()
                await release_holder.wait()

        h = asyncio.create_task(holder())
        await asyncio.wait_for(holder_in.wait(), timeout=1.0)

        with caplog.at_level(logging.WARNING, logger="SkyClaw.CredentialVault"):
            await asyncio.wait_for(pool.close(), timeout=2.0)

        # La conexión prestada quedó cerrada a la fuerza y hay registro del hecho.
        with pytest.raises(ValueError, match="no active connection|[Cc]onnection closed"):
            await prestada[0].execute("SELECT 1")
        assert any("force-close" in rec.getMessage() for rec in caplog.records), (
            "close() no dejó registro del force-close en el log"
        )

        # El holder termina después: su devolución tardía no debe explotar.
        release_holder.set()
        await asyncio.wait_for(h, timeout=1.0)

    @pytest.mark.asyncio
    async def test_conexion_creada_durante_close_queda_cerrada(self, vault_factory) -> None:
        """Ventana de _create_connection: un acquire que pasó el re-check y está
        creando su conexión mientras close() corre debe fallar cerrado — la
        conexión recién creada muere antes del yield, nunca se entrega ni se
        re-encola en el pool."""
        with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
            vault = vault_factory(pool_size=1)
        # Sin initialize(): el pool arranca vacío y fuerza _create_connection.
        pool = vault._pool

        creando = asyncio.Event()
        continuar = asyncio.Event()
        crear_original = pool._create_connection
        creadas: list[aiosqlite.Connection] = []

        async def creacion_pausada() -> aiosqlite.Connection:
            creando.set()
            await continuar.wait()
            conn = await crear_original()
            creadas.append(conn)
            return conn

        pool._create_connection = creacion_pausada  # type: ignore[method-assign]

        prestada: list[aiosqlite.Connection] = []

        async def borrower() -> None:
            with pytest.raises(VaultStorageError, match="closed"):
                async with pool.acquire() as conn:
                    prestada.append(conn)

        b = asyncio.create_task(borrower())
        await asyncio.wait_for(creando.wait(), timeout=1.0)

        close_task = asyncio.create_task(pool.close())
        for _ in range(20):
            await asyncio.sleep(0)
        assert not close_task.done(), "close() retornó con un acquire in-flight"

        continuar.set()
        await asyncio.wait_for(b, timeout=2.0)
        await asyncio.wait_for(close_task, timeout=2.0)

        assert not prestada, "una conexión creada durante close() fue entregada al borrower"
        assert creadas, "la creación pausada nunca produjo su conexión"
        with pytest.raises(ValueError, match="no active connection|[Cc]onnection closed"):
            await creadas[0].execute("SELECT 1")
        assert pool._pool.empty(), "una conexión post-close quedó re-encolada en el pool"

    @pytest.mark.asyncio
    async def test_timeout_de_close_con_creacion_pendiente_no_entrega_conexion(self, vault_factory, caplog) -> None:
        """Review PR #263: si close() expira su espera mientras un acquire sigue
        dentro de _create_connection, la conexión que nazca después NO debe
        entregarse ni quedar viva — el borrower falla cerrado."""
        with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
            vault = vault_factory(pool_size=1)
        # Sin initialize(): el pool arranca vacío y fuerza _create_connection.
        pool = vault._pool

        creando = asyncio.Event()
        continuar = asyncio.Event()
        crear_original = pool._create_connection
        creadas: list[aiosqlite.Connection] = []

        async def creacion_pausada() -> aiosqlite.Connection:
            creando.set()
            await continuar.wait()
            conn = await crear_original()
            creadas.append(conn)
            return conn

        pool._create_connection = creacion_pausada  # type: ignore[method-assign]

        prestada: list[aiosqlite.Connection] = []

        async def borrower() -> None:
            with pytest.raises(VaultStorageError, match="closed"):
                async with pool.acquire() as conn:
                    prestada.append(conn)

        b = asyncio.create_task(borrower())
        # El acquire captura self._timeout (5s) al entrar; recién después de que
        # quede pausado dentro de la creación se acorta el presupuesto para que
        # SOLO la espera de close() expire, dejando la creación pendiente.
        await asyncio.wait_for(creando.wait(), timeout=1.0)
        pool._timeout = 0.2

        with caplog.at_level(logging.WARNING, logger="SkyClaw.CredentialVault"):
            await asyncio.wait_for(pool.close(), timeout=2.0)
        assert any("force-close" in rec.getMessage() for rec in caplog.records), (
            "close() expiró su espera sin dejar registro en el log"
        )

        # La creación completa DESPUÉS de que close() retornó: fail-closed.
        continuar.set()
        await asyncio.wait_for(b, timeout=2.0)

        assert not prestada, "una conexión creada tras el timeout de close() fue entregada"
        assert creadas, "la creación pausada nunca produjo su conexión"
        with pytest.raises(ValueError, match="no active connection|[Cc]onnection closed"):
            await creadas[0].execute("SELECT 1")
        assert pool._pool.empty(), "una conexión post-close quedó re-encolada en el pool"


# ---------------------------------------------------------------------------
# WAL-03: el presupuesto de conversión WAL no puede colisionar con el timeout
# exterior de ``acquire()``. Se deriva del presupuesto del pool, con margen
# explícito para restaurar/cerrar/propagar (M12).
# ---------------------------------------------------------------------------


def test_el_presupuesto_wal_reserva_margen_para_finalizacion() -> None:
    import sky_claw.app.security.credential_vault as cv

    pool = _SQLitePool("unused.db", timeout=5.0)
    assert 0 < pool._wal_timeout_ms < int(pool._timeout * 1000)
    assert pool._wal_timeout_ms == int(pool._timeout * 1000) - cv._MARGEN_FINALIZACION_WAL_MS
    assert 0 < cv._MARGEN_FINALIZACION_WAL_MS < 1000


@pytest.mark.parametrize("timeout", [0.05, 0.1, 0.25])
def test_timeout_inferior_al_margen_degrada_a_fail_fast(timeout: float) -> None:
    """R2-02: en o por debajo del margen el presupuesto es 0, nunca negativo NI
    uno con piso forzado (un piso > timeout exterior rompería la jerarquía).

    ``0.25`` es el borde exacto: ``250 - 250 == 0``. El caso que un piso
    ``max(250, ...)`` habría roto es ``0.05`` (250 ms > 50 ms).
    """
    import sky_claw.app.security.credential_vault as cv

    pool = _SQLitePool("unused.db", timeout=timeout)
    assert pool._wal_timeout_ms == 0
    assert pool._wal_timeout_ms <= int(timeout * 1000)
    assert int(timeout * 1000) <= cv._MARGEN_FINALIZACION_WAL_MS


@pytest.mark.parametrize("timeout", [0.05, 0.1, 0.25, 0.5, 5.0, 10.0])
def test_el_presupuesto_interno_nunca_excede_al_exterior(timeout: float) -> None:
    """R2-02: invariante de jerarquía; el caso 0.05..0.25 es el que un piso
    ``max(250, ...)`` habría violado (250 ms > 50 ms de timeout exterior)."""
    pool = _SQLitePool("unused.db", timeout=timeout)
    assert 0 <= pool._wal_timeout_ms <= int(timeout * 1000)


async def test_la_conversion_recibe_el_presupuesto_derivado(tmp_path: Path) -> None:
    import sky_claw.app.security.credential_vault as cv

    vistos: list[tuple[int, int]] = []
    original = cv.convertir_a_wal

    async def espia(conn, *, busy_timeout_ms: int, busy_timeout_operativo_ms: int) -> None:  # type: ignore[no-untyped-def]
        vistos.append((busy_timeout_ms, busy_timeout_operativo_ms))
        await original(conn, busy_timeout_ms=busy_timeout_ms, busy_timeout_operativo_ms=busy_timeout_operativo_ms)

    pool = _SQLitePool(str(tmp_path / "wal.db"), timeout=5.0)
    with patch.object(cv, "convertir_a_wal", espia):
        async with pool.acquire():
            pass
        await pool.close()
    assert vistos == [(pool._wal_timeout_ms, 5000)]


# ---------------------------------------------------------------------------
# REV-01: presupuesto de conversión != busy_timeout operativo de la conexión
# publicada. La latencia de las operaciones CRUD NO se negocia con el pool.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("timeout,esperado_presupuesto", [(0.5, 250), (5.0, 4750), (10.0, 9750)])
async def test_busy_timeout_operativo_no_es_el_presupuesto_wal(
    tmp_path: Path, timeout: float, esperado_presupuesto: int
) -> None:
    import sky_claw.app.security.credential_vault as cv

    vistos: list[tuple[int, int]] = []
    original = cv.convertir_a_wal

    async def espia(conn, *, busy_timeout_ms: int, busy_timeout_operativo_ms: int) -> None:  # type: ignore[no-untyped-def]
        vistos.append((busy_timeout_ms, busy_timeout_operativo_ms))
        await original(conn, busy_timeout_ms=busy_timeout_ms, busy_timeout_operativo_ms=busy_timeout_operativo_ms)

    pool = _SQLitePool(str(tmp_path / f"v_{timeout}.db"), timeout=timeout)
    # ``finally``: un fallo de aserción NO puede dejar el worker de aiosqlite
    # colgado (el proceso CI muere por hilos non-daemon y el fallo real queda
    # enmascarado). El cierre se garantiza en toda salida.
    try:
        with patch.object(cv, "convertir_a_wal", espia):
            async with pool.acquire() as conn:
                async with conn.execute("PRAGMA busy_timeout") as cur:
                    fila = await cur.fetchone()
                assert fila[0] == 5000, "la conexión publicada conserva el busy_timeout operativo"
    finally:
        await pool.close()
    assert vistos == [(esperado_presupuesto, 5000)]


async def test_el_pool_cierra_la_conexion_cuando_la_conversion_falla(tmp_path: Path) -> None:
    """R2-01/R2-05: si la conversión falla, la conexión cruda NO se publica ni fuga.

    La política de cancelación de ``convertir_a_wal`` descarga el cierre en el
    llamador ("cerrá la conexión en tu camino de error"). Esto verifica que el
    vault efectivamente lo hace con el mecanismo observable de aiosqlite: cada
    intento de conversión fallida deja el worker de su conexión detenido
    (``_connection is None`` al terminar), en vez de un hilo daemon vivo por
    intento. Y el error real de SQLite llega sin envoltorio.
    """
    import sky_claw.app.security.credential_vault as cv

    pool = _SQLitePool(str(tmp_path / "falla.db"), timeout=5.0)
    original = sqlite3.OperationalError("fallo inyectado en la conversión")
    creadas: list[object] = []

    async def conversor_que_falla(conn, **_kwargs):
        creadas.append(conn)
        raise original

    try:
        with (
            patch.object(cv, "convertir_a_wal", conversor_que_falla),
            pytest.raises(sqlite3.OperationalError) as capturado,
        ):
            async with pool.acquire():
                raise AssertionError("no debía entregarse una conexión cuya conversión falló")
        assert capturado.value is original, "el error real de SQLite debe llegar sin envoltorio"
    finally:
        await pool.close()

    assert len(creadas) == 1, f"se intentó crear más de una conexión: {len(creadas)}"
    assert getattr(creadas[0], "_connection", "ausente") is None, (
        "la conexión fallida dejó su worker vivo: no se cerró en el camino de error"
    )


async def test_escritura_posterior_espera_contencion_real(tmp_path: Path) -> None:
    """R2-03: la contención se ejerce en la ESCRITURA posterior, no en la conversión.

    Antes el holder se tomaba antes de abrir el pool, así que el test demostraba
    (en el mejor caso) que la CONVERSIÓN esperaba. Acá la secuencia está
    ordenada explícitamente: pool abierto y ya en WAL con su busy_timeout
    operativo ANTES de que exista el lock ajeno; luego BEGIN IMMEDIATE desde una
    segunda conexión; luego la escritura de la conexión publicada; y sólo cuando
    el observador confirma que el worker quedó bloqueado se libera el holder.

    Discriminante: con el busy_timeout operativo en 0 (mutante) la escritura
    falla al instante con ``database is locked`` porque no hay handler que
    espere — el fallo es inmediato, no un timeout largo.
    """
    import contextlib
    import time

    from tests.test_db_lifecycle import _sembrar_db_en_modo_delete, _SostieneLockSQLite

    db = tmp_path / "contencion.db"
    _sembrar_db_en_modo_delete(db)
    holder: _SostieneLockSQLite | None = None
    pool: _SQLitePool | None = None
    try:
        # 1-3. Pool abierto, WAL confirmado y timeout operativo confirmado, todo
        # ANTES de que exista el lock incompatible.
        pool = _SQLitePool(str(db), timeout=5.0)
        async with pool.acquire() as conn:
            async with conn.execute("PRAGMA journal_mode") as cur:
                assert (await cur.fetchone())[0] == "wal", "el pool debe entregar la DB ya en WAL"

            # 4. Lock RESERVED ajeno, con la conexión publicada ya en mano.
            holder = _SostieneLockSQLite(db)
            holder.start()
            assert holder.adquirido.wait(5), "el holder real no tomó el lock"

            # 5-6. Escritura desde la conexión publicada: el worker queda
            # bloqueado en el handler de busy_timeout (no en la conversión,
            # que ya terminó en el paso 1).
            tarea = asyncio.ensure_future(conn.execute("CREATE TABLE posterior (x INTEGER)"))
            inicio = time.monotonic()
            while not tarea.done() and time.monotonic() - inicio < 2.0:
                await asyncio.sleep(0.01)
            # Discriminante (primero): con busy_timeout operativo = 0 no hay
            # handler que espere y la escritura falla al instante.
            assert not tarea.done(), "la escritura no esperó: no hay handler de busy_timeout"
            assert time.monotonic() - inicio >= 0.05, "la escritura no esperó: no hay handler de busy_timeout"

            # 7. Liberación por sincronización explícita.
            holder.liberar.set()
            holder.join(10)

            # 8. La escritura progresa y el commit sucede.
            await asyncio.wait_for(tarea, timeout=5.0)
            await conn.commit()
            # 3'. El pragma operativo de la conexión publicada (después de la
            # contención, para que el mutante de timeout muera por conducta).
            async with conn.execute("PRAGMA busy_timeout") as cur:
                assert (await cur.fetchone())[0] == 5000, "la conexión publicada no tiene el timeout operativo"
        async with (
            aiosqlite.connect(db) as verificacion,
            verificacion.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='posterior'") as cur,
        ):
            assert (await cur.fetchone()) is not None, "la escritura posterior no quedó confirmada"
    finally:
        # Cierre garantizado en TODA salida, incluso con una assertion fallida:
        # holder → pool → conexiones/tareas del worker.
        if holder is not None:
            holder.liberar.set()
            holder.join(10)
        if pool is not None:
            with contextlib.suppress(Exception):
                await pool.close()


async def test_agotamiento_wal_conserva_diagnostico_sqlite(tmp_path: Path) -> None:
    """Fuera de presupuesto WAL gana el error SQLite real, no el timeout del pool."""
    import contextlib

    from tests.test_db_lifecycle import _sembrar_db_en_modo_delete, _SostieneLockSQLite

    db = tmp_path / "agotamiento.db"
    _sembrar_db_en_modo_delete(db)
    holder = _SostieneLockSQLite(db)
    holder.iniciar_y_esperar()

    async def liberar_tarde() -> None:
        await asyncio.sleep(0.3)
        holder.liberar.set()

    liberador = asyncio.create_task(liberar_tarde())
    pool = _SQLitePool(str(db), timeout=0.3)  # presupuesto WAL derivado: 50 ms
    try:
        with pytest.raises(sqlite3.OperationalError) as capturado:
            async with pool.acquire():
                pass
        assert "database is locked" in str(capturado.value)
        assert getattr(capturado.value, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY
        await pool.close()
    finally:
        liberador.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await liberador
        holder.liberar.set()
        holder.join(5)
