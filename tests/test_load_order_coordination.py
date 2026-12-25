"""Oráculos de B4 sobre SQLite real y procesos de Windows independientes."""

from __future__ import annotations

import asyncio
import contextlib
import multiprocessing
import os
import sqlite3
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from sky_claw.app.db.load_order_coordination import _RESERVAS_SQL, LoadOrderCoordination
from sky_claw.app.db.locks import LockAcquisitionError, LockLeaseLostError, LockReleaseError
from sky_claw.app.db.snapshot_manager import FileSnapshotManager


def _habilitar(raiz: Path) -> None:
    directorio = raiz / "load_order"
    directorio.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(directorio / "locks.db")) as conexion, conexion:
        conexion.execute(_RESERVAS_SQL)
    (directorio / "cutover-v1").write_bytes(b"load-order-v1\n")


def _expirar(db: Path) -> None:
    with contextlib.closing(sqlite3.connect(db, timeout=5)) as conexion, conexion:
        assert conexion.execute("UPDATE resource_locks SET expires_at=0 WHERE resource_id='load-order'").rowcount == 1


def _contender(raiz: Path, cwd: Path, cola: Any, continuar: Any, expirar: bool, servicio_loot: bool) -> None:
    os.chdir(cwd)

    async def _probar() -> None:
        coordinacion = LoadOrderCoordination(raiz)
        try:
            if expirar:
                _expirar(coordinacion.db_path)
            if servicio_loot:
                await _invocar_loot(raiz, cwd, cola)
                return
            async with coordinacion.transaccion(
                agent_id="loot-contender",
                snapshot_manager=FileSnapshotManager(cwd / "snapshots"),
            ) as tx:
                await tx.assert_owned()
                cola.put(("admitido", os.getpid(), tx.lock_info.acquired_at))
                assert await asyncio.to_thread(continuar.wait, 35)
                tx.acreditar_cierre()
        except LockAcquisitionError as exc:
            cola.put(("bloqueado", os.getpid(), str(exc)))
        finally:
            await coordinacion.close()

    asyncio.run(_probar())


async def _invocar_loot(raiz: Path, cwd: Path, cola: Any) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from sky_claw.config import SystemPaths
    from sky_claw.local.loot.cli import LOOTResult
    from sky_claw.local.mo2.load_order import LoadOrderFileResolver
    from sky_claw.local.tools.loot_service import LootSortingService

    # Una autoridad ficticia válida en el CWD revelaría un fallback inseguro.
    _habilitar(cwd)
    SystemPaths.runtime_state_dir = classmethod(lambda cls: raiz)
    perfil = cwd / "profiles" / "Default"
    perfil.mkdir(parents=True)
    plugins = perfil / "plugins.txt"
    plugins.write_bytes(b"*A.esp")
    runner = SimpleNamespace(sort=AsyncMock(return_value=LOOTResult(return_code=0)))
    servicio = LootSortingService(
        snapshot_manager=FileSnapshotManager(cwd / "snapshots"),
        loot_runner=runner,
        load_order_resolver=LoadOrderFileResolver(mo2_root=cwd, profile="Default"),
    )
    resultado = await servicio.sort_load_order(override_preflight=True, update_masterlist=False)
    cola.put((resultado["message"], runner.sort.await_count, (cwd / "snapshots").exists(), os.getpid()))


@contextlib.contextmanager
def _otro_proceso(raiz: Path, cwd: Path, *, expirar: bool = False, servicio_loot: bool = False) -> Any:
    cwd.mkdir()
    contexto = multiprocessing.get_context("spawn")
    cola = contexto.Queue()
    continuar = contexto.Event()
    hijo = contexto.Process(target=_contender, args=(raiz, cwd, cola, continuar, expirar, servicio_loot))
    hijo.start()
    try:
        yield cola
    finally:
        continuar.set()
        hijo.join(35)
        if hijo.is_alive():
            hijo.terminate()
            hijo.join(5)
        cola.close()
        assert hijo.exitcode == 0


@pytest.mark.parametrize("expirar", [False, True])
async def test_un_solo_mutador_en_dos_cwd_y_reinicio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, expirar: bool
) -> None:
    """L01/L04: ni un CWD distinto ni un lease vencido dan entrada mientras haya reserva."""
    raiz = tmp_path / "estado"
    _habilitar(raiz)
    cwd = tmp_path / "cwd-grass"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    coordinacion = LoadOrderCoordination(raiz)
    snapshots = FileSnapshotManager(cwd / "snapshots")
    try:
        salida = pytest.raises(LockReleaseError, match="sin acreditar") if expirar else contextlib.nullcontext()
        with salida:
            async with coordinacion.transaccion(agent_id="grass-titular", snapshot_manager=snapshots) as tx:
                await tx.assert_owned()
                assert tx.lock_info is not None
                with _otro_proceso(raiz, tmp_path / "cwd-loot", expirar=expirar) as cola:
                    clase, pid, motivo = await asyncio.to_thread(cola.get, True, 35)
                    assert (clase, pid != os.getpid()) == ("bloqueado", True)
                    assert "reserva" in motivo.lower()
                if not expirar:
                    tx.acreditar_cierre()
    finally:
        await coordinacion.close()

    with _otro_proceso(raiz, tmp_path / "reinicio") as cola:
        clase, _, _ = await asyncio.to_thread(cola.get, True, 35)
        assert clase == ("bloqueado" if expirar else "admitido")


@pytest.mark.parametrize("falla_unlink", [False, True])
async def test_la_reserva_sobrevive_a_expiracion_durante_cierre(tmp_path: Path, falla_unlink: bool) -> None:
    """L05: el contendiente expira el lease dentro del unlink y sigue bloqueado."""
    raiz = tmp_path / "estado"
    _habilitar(raiz)
    coordinacion = LoadOrderCoordination(raiz)
    # Misma frontera del T27: juego, caché, mods, overwrite y perfil.
    marcadores = [tmp_path / f"{recurso}.json" for recurso in ("juego", "cache", "mods", "overwrite", "perfil")]
    for marcador in marcadores:
        marcador.write_text("de grass", encoding="utf-8")
    entro, continuar = Event(), Event()

    def _retirar() -> None:
        entro.set()
        assert continuar.wait(45)
        if falla_unlink:
            raise PermissionError("unlink fallido")
        for marcador in marcadores:
            marcador.unlink()

    try:
        salida = pytest.raises(LockReleaseError if falla_unlink else LockLeaseLostError)
        with salida:
            async with coordinacion.transaccion(
                agent_id="grass-titular",
                snapshot_manager=FileSnapshotManager(tmp_path / "snapshots"),
            ) as tx:
                cierre = asyncio.create_task(tx.retirar_fence(_retirar))
                try:
                    assert await asyncio.to_thread(entro.wait, 20)
                    with _otro_proceso(raiz, tmp_path / "contender", expirar=True) as cola:
                        assert (await asyncio.to_thread(cola.get, True, 35))[0] == "bloqueado"
                        assert all(marcador.is_file() for marcador in marcadores)
                finally:
                    continuar.set()
                esperada = PermissionError if falla_unlink else LockLeaseLostError
                with pytest.raises(esperada):
                    await cierre
        assert sum(marcador.is_file() for marcador in marcadores) == (5 if falla_unlink else 0)
    finally:
        await coordinacion.close()

    with _otro_proceso(raiz, tmp_path / "reinicio") as cola:
        assert (await asyncio.to_thread(cola.get, True, 35))[0] == "bloqueado"


async def test_cancelar_cierre_drena_y_no_entrega_reserva(tmp_path: Path) -> None:
    raiz = tmp_path / "estado"
    _habilitar(raiz)
    coordinacion = LoadOrderCoordination(raiz)
    entro, continuar = Event(), Event()

    def _retirar() -> None:
        entro.set()
        assert continuar.wait(45)

    try:
        with pytest.raises(LockReleaseError, match="sin acreditar"):
            async with coordinacion.transaccion(
                agent_id="grass",
                snapshot_manager=FileSnapshotManager(tmp_path / "snapshots"),
            ) as tx:
                cierre = asyncio.create_task(tx.retirar_fence(_retirar))
                try:
                    assert await asyncio.to_thread(entro.wait, 20)
                    cierre.cancel()
                    await asyncio.sleep(0)
                    assert not cierre.done()
                    with _otro_proceso(raiz, tmp_path / "durante-cancelacion") as cola:
                        assert (await asyncio.to_thread(cola.get, True, 35))[0] == "bloqueado"
                finally:
                    continuar.set()
                with pytest.raises(asyncio.CancelledError):
                    await cierre
    finally:
        await coordinacion.close()

    with _otro_proceso(raiz, tmp_path / "despues") as cola:
        assert (await asyncio.to_thread(cola.get, True, 35))[0] == "bloqueado"


@pytest.mark.parametrize("motivo", ["sin-corte", "fence-legacy", "db-corrupta"])
async def test_cutover_y_estado_dudoso_bloquean_sin_entrar(tmp_path: Path, motivo: str) -> None:
    raiz = tmp_path / "estado"
    if motivo != "sin-corte":
        _habilitar(raiz)
    coordinacion = LoadOrderCoordination(raiz)
    if motivo == "fence-legacy":
        previo = raiz / "grass_cache" / "fence" / "fence_game_anterior.json"
        previo.parent.mkdir(parents=True)
        previo.write_bytes(b"registro ilegible")
    elif motivo == "db-corrupta":
        coordinacion.db_path.write_bytes(b"SQLite ilegible")
    try:
        with pytest.raises(LockAcquisitionError):
            async with coordinacion.transaccion(
                agent_id="loot",
                snapshot_manager=FileSnapshotManager(tmp_path / "snapshots"),
            ):
                pytest.fail("Se admitió un mutador sin estado confiable")
        if motivo == "db-corrupta":
            assert coordinacion.db_path.read_bytes() == b"SQLite ilegible"
        if motivo == "fence-legacy":
            assert previo.read_bytes() == b"registro ilegible"
    finally:
        await coordinacion.close()


async def test_cierre_revalida_la_identidad_de_la_reserva(tmp_path: Path) -> None:
    raiz = tmp_path / "estado"
    _habilitar(raiz)
    coordinacion = LoadOrderCoordination(raiz)
    try:
        with pytest.raises(LockReleaseError):
            async with coordinacion.transaccion(
                agent_id="grass",
                snapshot_manager=FileSnapshotManager(tmp_path / "snapshots"),
            ) as tx:
                # Doble adversarial SQLite: simula que el token ya no es el del titular.
                with contextlib.closing(sqlite3.connect(coordinacion.db_path)) as conexion, conexion:
                    conexion.execute("UPDATE load_order_reservation SET token='ajeno'")
                tx.acreditar_cierre()
        with contextlib.closing(sqlite3.connect(coordinacion.db_path)) as conexion:
            assert conexion.execute("SELECT token FROM load_order_reservation").fetchone() == ("ajeno",)
    finally:
        await coordinacion.close()


async def test_agente_sin_snapshots_no_lanza_loot():
    """L06: la API del agente sin infraestructura falla antes de llamar al runner.

    Desde el servicio único, la infraestructura (lock, snapshots, journal) viaja
    DENTRO de ``LootSortingService``: el servicio no se construye sin gestor de
    snapshots (parámetro obligatorio) y, sin servicio, la tool falla cerrado sin
    improvisar uno (ancla: ``tests/test_loot_servicio_unico.py``)."""
    import inspect
    import json

    from sky_claw.app.agent.tools.system_tools import run_loot_sort
    from sky_claw.local.tools.loot_service import LootSortingService

    parametro = inspect.signature(LootSortingService.__init__).parameters["snapshot_manager"]
    assert parametro.default is inspect.Parameter.empty
    resultado = json.loads(await run_loot_sort(None, profile="Default"))
    assert resultado["success"] is False
    assert resultado["message"]


async def test_loot_real_rechaza_reserva_antes_de_snapshot_y_runner(tmp_path: Path):
    """L02/L06: la misma admisión cubre el servicio, sin depender del manager del caller."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from sky_claw.config import SystemPaths
    from sky_claw.local.mo2.load_order import LoadOrderFileResolver
    from sky_claw.local.tools.loot_service import LootSortingService

    raiz = SystemPaths.runtime_state_dir()
    _habilitar(raiz)
    perfil = tmp_path / "profiles" / "Default"
    perfil.mkdir(parents=True)
    plugins = perfil / "plugins.txt"
    plugins.write_bytes(b"*A.esp")
    snapshots = FileSnapshotManager(tmp_path / "snapshots")
    runner = SimpleNamespace(sort=AsyncMock())
    servicio = LootSortingService(
        lock_manager=None,
        snapshot_manager=snapshots,
        loot_runner=runner,
        load_order_resolver=LoadOrderFileResolver(mo2_root=tmp_path, profile="Default"),
    )
    async with (
        LoadOrderCoordination() as coord,
        coord.transaccion(agent_id="grass-titular", snapshot_manager=snapshots) as tx,
    ):
        resultado = await servicio.sort_load_order(
            SimpleNamespace(profile_name="Default", update_masterlist=False), override_preflight=True
        )
        assert resultado["success"] is False
        assert "reserva" in resultado["message"].lower()
        assert plugins.read_bytes() == b"*A.esp"
        assert not (tmp_path / "snapshots").exists()
        runner.sort.assert_not_awaited()
        tx.acreditar_cierre()


async def test_servicio_loot_en_otro_proceso_sigue_excluido_con_lease_vencido(tmp_path: Path):
    """L02/L04: el contender entra por el servicio LOOT y no toca snapshots."""
    raiz = tmp_path / "estado"
    _habilitar(raiz)
    async with LoadOrderCoordination(raiz) as coord:
        with pytest.raises(LockReleaseError, match="sin acreditar"):
            async with coord.transaccion(
                agent_id="grass-titular", snapshot_manager=FileSnapshotManager(tmp_path / "snapshots-grass")
            ) as tx:
                assert tx.lock_info is not None
                with _otro_proceso(raiz, tmp_path / "loot-real", expirar=True, servicio_loot=True) as cola:
                    mensaje, lanzamientos, snapshots, pid = await asyncio.to_thread(cola.get, True, 35)
                assert "reserva" in mensaje.lower()
                assert (lanzamientos, snapshots, pid == os.getpid()) == (0, False, False)


async def test_recovery_no_retira_flag_de_reserva_con_lease_vencido(tmp_path: Path):
    """L04/L06: el reconciliador real conserva el flag aun sin lock legacy vivo."""
    from sky_claw.app.db.locks import DistributedLockManager
    from sky_claw.local.tools.grass_cache_service import reconcile_orphan_precache_flag

    flag = tmp_path / "PrecacheGrass.txt"
    flag.write_bytes(b"progreso")
    (tmp_path / "cwd").mkdir()
    legacy = DistributedLockManager(db_path=tmp_path / "cwd" / "locks.db")
    await legacy.initialize()
    try:
        async with LoadOrderCoordination() as coord:
            with pytest.raises(LockReleaseError, match="sin acreditar"):
                async with coord.transaccion(
                    agent_id="grass-titular", snapshot_manager=FileSnapshotManager(tmp_path / "snapshots")
                ):
                    _expirar(coord.db_path)
                    assert not await reconcile_orphan_precache_flag(tmp_path, legacy)
                    assert flag.read_bytes() == b"progreso"
        assert not await reconcile_orphan_precache_flag(tmp_path, legacy)
        assert flag.read_bytes() == b"progreso"
    finally:
        await legacy.close()


async def test_la_recuperacion_normal_entra_y_libera(tmp_path: Path):
    from sky_claw.app.db.locks import DistributedLockManager
    from sky_claw.local.tools.grass_cache_service import reconcile_orphan_precache_flag

    flag = tmp_path / "PrecacheGrass.txt"
    flag.write_bytes(b"progreso")
    (tmp_path / "cwd").mkdir()
    legacy = DistributedLockManager(db_path=tmp_path / "cwd" / "locks.db")
    await legacy.initialize()
    try:
        assert await reconcile_orphan_precache_flag(tmp_path, legacy)
        assert not flag.exists()
        async with (
            LoadOrderCoordination() as coord,
            coord.transaccion(
                agent_id="siguiente-sort", snapshot_manager=FileSnapshotManager(tmp_path / "snapshots")
            ) as tx,
        ):
            tx.acreditar_cierre()
    finally:
        await legacy.close()


async def test_vencimiento_antes_del_unlink_conserva_marcadores(tmp_path: Path):
    raiz = tmp_path / "estado"
    _habilitar(raiz)
    marcador = tmp_path / "fence"
    marcador.write_bytes(b"propio")
    with pytest.raises(LockLeaseLostError):
        async with LoadOrderCoordination(raiz) as coord:
            async with coord.transaccion(
                agent_id="grass", snapshot_manager=FileSnapshotManager(tmp_path / "snapshots")
            ) as tx:
                _expirar(coord.db_path)
                await tx.retirar_fence(marcador.unlink)
    assert marcador.read_bytes() == b"propio"
    with _otro_proceso(raiz, tmp_path / "despues") as cola:
        assert (await asyncio.to_thread(cola.get, True, 35))[0] == "bloqueado"


async def test_loot_titular_excluye_grass_antes_de_clonar(tmp_path: Path):
    """L03: entra por los dos servicios reales y reemplaza sólo el trabajo externo."""
    from types import SimpleNamespace

    from sky_claw.app.db.locks import DistributedLockManager, SnapshotTransactionLock
    from sky_claw.local.loot.cli import LOOTResult
    from sky_claw.local.mo2.load_order import LoadOrderFileResolver
    from sky_claw.local.tools.loot_service import LootSortingService
    from tests.test_grass_cache_service import _PAYLOAD, _journal_con_loot_completado, _servicio

    perfil = tmp_path / "profiles" / "Default"
    perfil.mkdir(parents=True)
    plugins = perfil / "plugins.txt"
    plugins.write_bytes(b"*A.esp")
    arranco, continuar = asyncio.Event(), asyncio.Event()

    async def _sort(**_kwargs: Any):
        arranco.set()
        await asyncio.wait_for(continuar.wait(), 35)
        return LOOTResult(return_code=0)

    loot = LootSortingService(
        snapshot_manager=FileSnapshotManager(tmp_path / "loot-snapshots"),
        loot_runner=SimpleNamespace(sort=_sort),
        load_order_resolver=LoadOrderFileResolver(mo2_root=tmp_path, profile="Default"),
    )
    grass, colaboradores = _servicio(tmp_path, journal=_journal_con_loot_completado())
    (tmp_path / "grass-legacy").mkdir()
    manager_grass = DistributedLockManager(db_path=tmp_path / "grass-legacy" / "locks.db")
    await manager_grass.initialize()
    grass._lock_manager = manager_grass
    grass._lock_factory = SnapshotTransactionLock
    tarea = asyncio.create_task(loot.sort_load_order(override_preflight=True, update_masterlist=False))
    try:
        await asyncio.wait_for(arranco.wait(), 25)
        resultado = await grass.generate(_PAYLOAD)
        assert resultado["success"] is False
        assert "reserva" in resultado["message"].lower()
        colaboradores["profile_manager"].create_clone_profile.assert_not_awaited()
        colaboradores["runner_factory"].assert_not_called()
    finally:
        continuar.set()
        await tarea
        await manager_grass.close()


def test_todos_los_lanzadores_loot_y_restauradores_del_journal_estan_censados():
    """Una entrada nueva al runner o a restore obliga a revisar la admisión."""
    import ast

    raiz = Path(__file__).resolve().parent.parent
    runners = set()
    restauradores = set()
    for directorio in ("sky_claw", "scripts"):
        for ruta in (raiz / directorio).rglob("*.py"):
            codigo = ruta.read_text(encoding="utf-8-sig")
            if ".sort(" not in codigo and ".restore_snapshot(" not in codigo:
                continue
            for nodo in ast.walk(ast.parse(codigo)):
                if not isinstance(nodo, ast.Call) or not isinstance(nodo.func, ast.Attribute):
                    continue
                atrib = nodo.func
                rel = ruta.relative_to(raiz).as_posix()
                if (
                    atrib.attr == "sort"
                    and isinstance(atrib.value, ast.Name)
                    and atrib.value.id in {"runner", "loot_runner"}
                ):
                    runners.add(rel)
                if atrib.attr == "restore_snapshot":
                    restauradores.add(rel)
    # PR-2 (rig MVP 2026-12-07, P10d): la guardia F8 rearmada DELEGA en el runner reconstruido desde su propio
    # ``sort``. No es una entrada nueva: a la guardia sólo se llega por ``LootSortingService``. Que sea sólo esa
    # delegación lo congela ``test_brokered_loot_solo_delega_sort_desde_la_guardia``.
    assert runners == {
        "sky_claw/local/tools/loot_service.py",
        "sky_claw/local/mo2/vfs_worker.py",
        "sky_claw/local/mo2/brokered_loot.py",
    }
    assert restauradores == {"sky_claw/app/db/locks.py", "sky_claw/app/db/rollback_manager.py"}


def test_brokered_loot_solo_delega_sort_desde_la_guardia():
    """La única llamada a ``runner.sort`` de ``brokered_loot`` es la de ``VfsRequiredLootRunner.sort``.

    Una llamada nueva (otro método, otra clase o el nivel de módulo) sería una entrada al runner fuera de la
    admisión de ``LootSortingService`` y rompe el ancla hasta revisarla.
    """
    import ast

    ruta = Path(__file__).resolve().parent.parent / "sky_claw" / "local" / "mo2" / "brokered_loot.py"
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))

    def _es_sort_de_runner(nodo: ast.AST) -> bool:
        return (
            isinstance(nodo, ast.Call)
            and isinstance(nodo.func, ast.Attribute)
            and nodo.func.attr == "sort"
            and isinstance(nodo.func.value, ast.Name)
            and nodo.func.value.id in {"runner", "loot_runner"}
        )

    sitios: list[tuple[str, str]] = []
    for clase in (n for n in ast.walk(arbol) if isinstance(n, ast.ClassDef)):
        for metodo in (n for n in clase.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)):
            sitios.extend((clase.name, metodo.name) for nodo in ast.walk(metodo) if _es_sort_de_runner(nodo))
    total = sum(1 for nodo in ast.walk(arbol) if _es_sort_de_runner(nodo))

    assert sitios == [("VfsRequiredLootRunner", "sort")]
    assert total == len(sitios), "hay llamadas a runner.sort fuera de un método"


async def test_undo_en_conflicto_conserva_el_orden_y_la_entrada_para_reintento(tmp_path: Path):
    """L06/L07: rollback de load-order espera la admisión. Un ESP independiente sigue disponible."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from sky_claw.app.db.journal import OperationStatus, OperationType
    from sky_claw.app.db.rollback_manager import RollbackManager

    plugins = tmp_path / "plugins.txt"
    plugins.write_bytes(b"*orden-nuevo.esp")
    esp = tmp_path / "A.esp"
    esp.write_bytes(b"modificado")
    original = tmp_path / "snapshot"
    original.write_bytes(b"anterior")
    snapshots = FileSnapshotManager(tmp_path / "snapshots")
    journal = AsyncMock()
    entries = {
        index: SimpleNamespace(
            id=index,
            status=OperationStatus.COMPLETED,
            snapshot_path=str(original),
            target_path=str(target),
            operation_type=OperationType.FILE_MODIFY,
            metadata=None,
        )
        for index, target in enumerate((plugins, esp), 1)
    }
    journal.get_operation_by_id.side_effect = entries.get
    gestor = RollbackManager(journal, snapshots)
    async with (
        LoadOrderCoordination() as coord,
        coord.transaccion(agent_id="grass-titular", snapshot_manager=snapshots) as tx,
    ):
        bloqueado = await gestor.undo_operation(1)
        assert not bloqueado.success and "reserva" in bloqueado.errors[0]
        journal.mark_rolled_back.assert_not_awaited()
        assert plugins.read_bytes() == b"*orden-nuevo.esp"
        assert (await gestor.undo_operation(2)).success
        assert esp.read_bytes() == b"anterior"
        tx.acreditar_cierre()
    assert (await gestor.undo_operation(1)).success
    assert plugins.read_bytes() == b"anterior"


async def test_corte_ausente_bloquea_sin_modificar_titular_legacy(tmp_path: Path):
    """L08: una sesión previa en otro staging conserva su token y su DB."""
    from hashlib import sha256

    from sky_claw.app.db.locks import DistributedLockManager

    staging = tmp_path / "legacy"
    staging.mkdir()
    manager = DistributedLockManager(staging / "locks.db")
    await manager.initialize()
    try:
        lease = await manager.acquire_lock("load-order", "sesion-legacy")
        raiz = tmp_path / "estado"
        async with LoadOrderCoordination(raiz) as coord:
            with pytest.raises(LockAcquisitionError):
                async with coord.transaccion(
                    agent_id="nuevo", snapshot_manager=FileSnapshotManager(tmp_path / "snaps")
                ):
                    pytest.fail("Cutover admitido mientras hay un titular incompatible")
            assert not coord.db_path.exists()
        observado = await manager.get_lock_info("load-order")
        assert observado is not None and observado.acquired_at == lease.acquired_at
        # El operador simulado detiene el único participante legacy del fixture.
        await manager.release_lock("load-order", "sesion-legacy", acquired_at=lease.acquired_at)
    finally:
        await manager.close()

    legado = staging / "locks.db"
    huella = sha256(legado.read_bytes()).digest()
    _habilitar(raiz)
    async with (
        LoadOrderCoordination(raiz) as coord,
        coord.transaccion(agent_id="nuevo", snapshot_manager=FileSnapshotManager(tmp_path / "snaps")) as tx,
    ):
        await tx.assert_owned()
        tx.acreditar_cierre()
    assert sha256(legado.read_bytes()).digest() == huella


@pytest.mark.parametrize("identidad", ["muerto", "reciclado"])
async def test_reinicio_respeta_fence_p1_aunque_el_pid_no_coincida(tmp_path: Path, identidad: str) -> None:
    """T22: el diagnóstico del PID no concede permiso para borrar un fence legado."""
    import sys

    import psutil

    from sky_claw.config import SystemPaths
    from sky_claw.local.tools.grass_cache_fence import (
        FenceScope,
        adquirir_fence,
        bloqueo_por_fence_scope,
    )

    if identidad == "muerto":
        padre = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass")
        pid = padre.pid
        assert await asyncio.wait_for(padre.wait(), 15) == 0
        assert not psutil.pid_exists(pid)
        creado = 1.0
    else:
        pid = os.getpid()
        creado = psutil.Process(pid).create_time() - 60.0

    estado = SystemPaths.runtime_state_dir() / "grass_cache"
    scope = FenceScope(game_path=tmp_path.resolve(), overwrite_grass_dir=None)
    reserva = adquirir_fence(
        estado,
        scope,
        run_id="anterior",
        intento=1,
        lanzamiento="atribuido",
        pid=pid,
        create_time=creado,
        modo="new",
        creado="2026-11-28T12:00:00+00:00",
    )
    assert reserva.ok
    antes = {ruta: ruta.read_bytes() for ruta in reserva.rutas}
    assert bloqueo_por_fence_scope(estado, scope)
    async with LoadOrderCoordination() as coord:
        with pytest.raises(LockAcquisitionError, match="recuperación manual"):
            async with coord.transaccion(
                agent_id="otro-proceso", snapshot_manager=FileSnapshotManager(tmp_path / "snap")
            ):
                pytest.fail("El estado del PID reemplazó la prueba de cierre")
    assert {ruta: ruta.read_bytes() for ruta in reserva.rutas} == antes


@pytest.mark.parametrize("interrupcion", [RuntimeError("cierre roto"), asyncio.CancelledError()])
async def test_close_suelta_la_conexion_aunque_se_interrumpa_el_gestor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interrupcion: BaseException
) -> None:
    """Hermano de H-2: una conexión viva es un hilo no-daemon y el proceso no termina."""
    coordinacion = LoadOrderCoordination(tmp_path)
    coordinacion.db_path.parent.mkdir(parents=True)
    await coordinacion._crear_autoridad()
    lifecycle = coordinacion._lifecycle
    assert lifecycle._connections

    async def _interrumpido() -> None:
        raise interrupcion

    monkeypatch.setattr(coordinacion._manager, "close", _interrumpido)
    try:
        with pytest.raises(type(interrupcion)):
            await coordinacion.close()
        assert not lifecycle._connections
    finally:
        await lifecycle.shutdown_all()
