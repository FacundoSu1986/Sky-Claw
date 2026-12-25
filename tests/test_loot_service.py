"""Tests for LootSortingService — LOOT lock coverage (audit #190).

Anchors the contract that LOOT load-order sorting runs under the shared
distributed lock (``SnapshotTransactionLock``), serializing it against
concurrent sorts and the dry-run preview chain (which snapshots/reverts the
same load order). Mirrors the fixture style of ``test_synthesis_service.py``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.db.load_order_coordination import LoadOrderCoordination
from sky_claw.app.db.locks import DistributedLockManager, LockAcquisitionError
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.app.orchestrator.preview.action_manifest import build_action_manifest
from sky_claw.app.orchestrator.preview.chain_preview_service import ChainPreviewService
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.loot.cli import LOOTTimeoutError
from sky_claw.local.loot.parser import LOOTResult
from sky_claw.local.mo2.load_order import LoadOrderFileResolver, LoadOrderPaths
from sky_claw.local.tools.loot_service import LOAD_ORDER_RESOURCE_ID, LootSortingService
from tests._loot_witness import TESTIGO_FRESCO

if TYPE_CHECKING:
    import pathlib

# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def tmp_lock_db(tmp_path: pathlib.Path) -> pathlib.Path:
    return tmp_path / "test_locks.db"


@pytest.fixture
async def lock_manager(tmp_lock_db: pathlib.Path) -> DistributedLockManager:
    mgr = DistributedLockManager(
        tmp_lock_db,
        default_ttl=5.0,
        max_retries=2,
        backoff_base=0.05,
        backoff_max=0.2,
    )
    await mgr.initialize()
    yield mgr  # type: ignore[misc]
    await mgr.close()


@pytest.fixture
def snapshot_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    d = tmp_path / "snapshots"
    d.mkdir()
    return d


@pytest.fixture
async def snapshot_manager(snapshot_dir: pathlib.Path) -> FileSnapshotManager:
    mgr = FileSnapshotManager(snapshot_dir=snapshot_dir)
    await mgr.initialize()
    return mgr


def _runner_returning(result: LOOTResult | None = None) -> MagicMock:
    runner = MagicMock()
    runner.sort = AsyncMock(
        return_value=result or LOOTResult(return_code=0, sorted_plugins=["Skyrim.esm", "Update.esm"])
    )
    return runner


def _resolver_vacio() -> MagicMock:
    """Resolver de load order sin candidatos: evita que los tests toquen los
    plugins.txt reales de la máquina (LOCALAPPDATA) vía el resolver por defecto."""
    resolver = MagicMock()
    resolver.resolve.return_value = LoadOrderPaths(files=(), sources=())
    return resolver


def _preflight_verde(loot_version: tuple[int, int, int] | None = None) -> MagicMock:
    """Preflight que no bloquea: estos tests anclan la mecánica del sort, no el
    semáforo (cubierto por test_preflight_service/test_preflight_wiring)."""
    reporte = MagicMock()
    reporte.blocks_mutations = False
    preflight = MagicMock()
    preflight.run = AsyncMock(return_value=reporte)
    preflight.loot_version = loot_version
    return preflight


def _make_service(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    runner: MagicMock,
    load_order_resolver: object | None = None,
) -> LootSortingService:
    return LootSortingService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        path_resolver=MagicMock(),
        loot_runner=runner,
        load_order_resolver=load_order_resolver or _resolver_vacio(),
        preflight=_preflight_verde(),
    )


# =============================================================================
# Tests
# =============================================================================


@pytest.mark.asyncio
async def test_sort_runs_and_returns_success(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    svc = _make_service(lock_manager, snapshot_manager, runner, load_order_resolver=resolver)

    result = await svc.sort_load_order()

    assert result["success"] is True
    assert result["sorted_plugins"] == ["Skyrim.esm"]
    runner.sort.assert_awaited_once()


@pytest.mark.asyncio
async def test_holds_load_order_lock_during_sort(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """While LOOT sorts, the shared load-order lock is held by this service."""
    import contextlib
    import sqlite3

    from sky_claw.app.db.load_order_coordination import LoadOrderCoordination

    vistos: list[tuple[str]] = []
    resolver, plugins = _preparar_load_order(tmp_path)

    async def on_sort(**_kwargs: object) -> LOOTResult:
        ruta_db = LoadOrderCoordination().db_path
        with contextlib.closing(sqlite3.connect(ruta_db)) as conexion:
            vistos.extend(conexion.execute("SELECT agent FROM load_order_reservation").fetchall())
        for archivo in (plugins, plugins.with_name("loadorder.txt")):
            archivo.write_text(_CONTENIDO_ORIGINAL, encoding="utf-8")
        return LOOTResult(return_code=0, sorted_plugins=["Skyrim.esm"])

    runner = MagicMock()
    runner.sort = AsyncMock(side_effect=on_sort)
    svc = _make_service(lock_manager, snapshot_manager, runner, load_order_resolver=resolver)

    await svc.sort_load_order()

    assert vistos == [(LootSortingService.AGENT_ID,)]
    async with (
        LoadOrderCoordination() as coord,
        coord.transaccion(agent_id="siguiente", snapshot_manager=snapshot_manager) as tx,
    ):
        tx.acreditar_cierre()


@pytest.mark.asyncio
async def test_serializes_when_load_order_lock_already_held(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager
) -> None:
    from sky_claw.app.db.load_order_coordination import LoadOrderCoordination

    runner = _runner_returning()
    svc = _make_service(lock_manager, snapshot_manager, runner)
    async with (
        LoadOrderCoordination() as coord,
        coord.transaccion(agent_id="otro-ritual", snapshot_manager=snapshot_manager) as tx,
    ):
        result = await svc.sort_load_order()
        assert result["success"] is False
        assert "reserva" in result["message"].lower()
        runner.sort.assert_not_awaited()
        tx.acreditar_cierre()


@pytest.mark.asyncio
async def test_releases_lock_on_runner_failure(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager
) -> None:
    """If LOOT raises mid-run, the lock is still released (no leak)."""
    runner = MagicMock()
    runner.sort = AsyncMock(side_effect=LOOTTimeoutError(60))
    svc = _make_service(lock_manager, snapshot_manager, runner)

    result = await svc.sort_load_order()

    assert result["success"] is False
    assert await lock_manager.get_lock_info(LOAD_ORDER_RESOURCE_ID) is None


@pytest.mark.asyncio
async def test_forwards_update_masterlist_flag(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    svc = _make_service(lock_manager, snapshot_manager, runner, load_order_resolver=resolver)
    params = MagicMock(update_masterlist=True)

    await svc.sort_load_order(params)

    runner.sort.assert_awaited_once_with(update_masterlist=True)


@pytest.mark.asyncio
async def test_builds_runner_from_resolver_with_preserved_timeout(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """With no injected runner, the service resolves the LOOT exe via the path
    resolver and preserves the prior 120s timeout (not LOOTRunner's 60s default)."""
    loot_exe = tmp_path / "loot.exe"
    loot_exe.touch()
    game_path = tmp_path / "Skyrim"
    game_path.mkdir()

    resolver = MagicMock()
    resolver.get_loot_exe = MagicMock(return_value=loot_exe)
    resolver.get_skyrim_path = MagicMock(return_value=game_path)
    # Sin MO2 configurado: el resolver de load order no debe inventar rutas.
    resolver.get_mo2_path = MagicMock(return_value=None)

    load_order_resolver, plugins = _preparar_load_order(tmp_path)

    captured: dict[str, object] = {}

    class _FakeRunner:
        def __init__(self, config: object, path_validator: object = None) -> None:
            captured["config"] = config

        async def sort(self, *, update_masterlist: bool = False) -> LOOTResult:
            # PR-2: corrida atribuible (testigo fresco) en el camino NO_CHANGE.
            return LOOTResult(return_code=0, sorted_plugins=["Skyrim.esm"], execution_witness=TESTIGO_FRESCO)

    svc = LootSortingService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        path_resolver=resolver,
        load_order_resolver=load_order_resolver,
        preflight=_preflight_verde(),
    )
    with patch("sky_claw.local.tools.loot_service.LOOTRunner", _FakeRunner):
        result = await svc.sort_load_order()

    assert result["success"] is True
    cfg = captured["config"]
    assert cfg.loot_exe == loot_exe  # type: ignore[attr-defined]
    assert cfg.game_path == game_path  # type: ignore[attr-defined]
    assert cfg.timeout == 120  # type: ignore[attr-defined]


async def test_el_preview_no_toma_snapshots_mientras_loot_es_titular(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """La reserva del servicio LOOT bloquea el preview antes de que lea un orden a medio escribir."""
    resolver, plugins = _preparar_load_order(tmp_path)
    eventos = AsyncMock()
    preview = ChainPreviewService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        journal=AsyncMock(),
        path_resolver=MagicMock(),
        path_validator=PathValidator(roots=[tmp_path]),
        event_bus=eventos,
        xedit_runner=MagicMock(),
        conflict_analyzer=MagicMock(),
    )

    async def sort(**_kwargs: object) -> LOOTResult:
        with patch.object(snapshot_manager, "create_snapshot", wraps=snapshot_manager.create_snapshot) as snapshot:
            with pytest.raises(LockAcquisitionError, match="reserva durable"):
                await preview.preview_chain(workflow_id="preview-rival", load_order_file=plugins)
            snapshot.assert_not_awaited()
        eventos.publish.assert_not_awaited()
        return LOOTResult(return_code=0, sorted_plugins=["Skyrim.esm"], execution_witness=TESTIGO_FRESCO)

    runner = MagicMock()
    runner.sort = AsyncMock(side_effect=sort)
    svc = _make_service(lock_manager, snapshot_manager, runner, load_order_resolver=resolver)
    assert (await svc.sort_load_order())["success"] is True
    runner.sort.assert_awaited_once()


# =============================================================================
# T-06: snapshot real del load order (rollback si LOOT corrompe el orden)
# =============================================================================

_CONTENIDO_ORIGINAL = "Skyrim.esm\nOriginal.esp\n"


def _preparar_load_order(tmp_path: pathlib.Path) -> tuple[LoadOrderFileResolver, pathlib.Path]:
    """Crea un plugins.txt/loadorder.txt reales y un resolver apuntándoles."""
    load_order_dir = tmp_path / "load_order"
    load_order_dir.mkdir()
    plugins = load_order_dir / "plugins.txt"
    plugins.write_text(_CONTENIDO_ORIGINAL, encoding="utf-8")
    (load_order_dir / "loadorder.txt").write_text(_CONTENIDO_ORIGINAL, encoding="utf-8")
    return LoadOrderFileResolver(explicit_dir=load_order_dir), plugins


def _runner_exitoso_atribuible() -> MagicMock:
    """Runner fiel a LOOT 0.29.1 en el camino NO_CHANGE atribuible (PR-2).

    Corrige la premisa previa ("LOOT siempre reescribe plugins.txt/loadorder.txt
    al aplicar, incluso si el orden no cambia"), falsa para 0.29.1: sin cambio de
    orden no hay apply ni ``SetLoadOrder`` (main_window.cpp:1596-1617,2870-2884),
    así que el mock NO toca los archivos. Lo que prueba que LOOT corrió es el
    testigo de ejecución fresco, no una huella física.
    """

    async def sort_real(**_kwargs: object) -> LOOTResult:
        return LOOTResult(return_code=0, sorted_plugins=["Skyrim.esm"], execution_witness=TESTIGO_FRESCO)

    runner = MagicMock()
    runner.sort = AsyncMock(side_effect=sort_real)
    return runner


@pytest.mark.asyncio
async def test_restaura_load_order_si_loot_lanza_a_mitad(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """Si LOOT muere (timeout) después de mutar plugins.txt, se restaura el original."""
    resolver, plugins = _preparar_load_order(tmp_path)

    async def sort_corrupto(**_kwargs: object) -> LOOTResult:
        plugins.write_text("CORRUPTO\n", encoding="utf-8")
        raise LOOTTimeoutError(60)

    runner = MagicMock()
    runner.sort = AsyncMock(side_effect=sort_corrupto)
    svc = _make_service(lock_manager, snapshot_manager, runner, load_order_resolver=resolver)

    result = await svc.sort_load_order()

    assert result["success"] is False
    assert result["rolled_back"] is True
    assert plugins.read_text(encoding="utf-8") == _CONTENIDO_ORIGINAL


@pytest.mark.asyncio
async def test_restaura_load_order_si_loot_sale_con_error(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """Un exit non-zero de LOOT también dispara la restauración del snapshot."""
    resolver, plugins = _preparar_load_order(tmp_path)

    async def sort_fallido(**_kwargs: object) -> LOOTResult:
        plugins.write_text("CORRUPTO\n", encoding="utf-8")
        return LOOTResult(return_code=1, errors=["cyclic interaction detected"])

    runner = MagicMock()
    runner.sort = AsyncMock(side_effect=sort_fallido)
    svc = _make_service(lock_manager, snapshot_manager, runner, load_order_resolver=resolver)

    result = await svc.sort_load_order()

    assert result["success"] is False
    assert result["rolled_back"] is True
    assert "cyclic interaction detected" in result["message"]
    assert plugins.read_text(encoding="utf-8") == _CONTENIDO_ORIGINAL


@pytest.mark.asyncio
async def test_restore_fallido_no_reporta_rollback(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """Si el restore del snapshot falla, rolled_back debe ser False.

    La ruta de excepción del lock loguea el fallo de restore sin re-lanzar
    (para no enmascarar el error original de LOOT); el servicio no puede
    derivar rolled_back de bool(target_files) — review Codex PR #238.
    """
    resolver, plugins = _preparar_load_order(tmp_path)

    async def sort_fallido(**_kwargs: object) -> LOOTResult:
        plugins.write_text("CORRUPTO\n", encoding="utf-8")
        return LOOTResult(return_code=1, errors=["boom"])

    runner = MagicMock()
    runner.sort = AsyncMock(side_effect=sort_fallido)
    svc = _make_service(lock_manager, snapshot_manager, runner, load_order_resolver=resolver)

    with patch.object(
        snapshot_manager,
        "restore_snapshot",
        AsyncMock(side_effect=OSError("archivo bloqueado")),
    ):
        result = await svc.sort_load_order()

    assert result["success"] is False
    assert result["rolled_back"] is False
    # El archivo quedó como LOOT lo dejó — el caller debe saberlo.
    assert plugins.read_text(encoding="utf-8") == "CORRUPTO\n"


@pytest.mark.asyncio
async def test_sort_exitoso_conserva_los_cambios(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """Un sort exitoso NO revierte: el orden nuevo escrito por LOOT se conserva."""
    resolver, plugins = _preparar_load_order(tmp_path)
    orden_nuevo = "Skyrim.esm\nReordenado.esp\n"

    async def sort_exitoso(**_kwargs: object) -> LOOTResult:
        plugins.write_text(orden_nuevo, encoding="utf-8")
        return LOOTResult(
            return_code=0, sorted_plugins=["Skyrim.esm", "Reordenado.esp"], execution_witness=TESTIGO_FRESCO
        )

    runner = MagicMock()
    runner.sort = AsyncMock(side_effect=sort_exitoso)
    svc = _make_service(lock_manager, snapshot_manager, runner, load_order_resolver=resolver)

    result = await svc.sort_load_order()

    assert result["success"] is True
    assert result["outcome"] == "changed"
    assert result["rolled_back"] is False
    assert plugins.read_text(encoding="utf-8") == orden_nuevo


# =============================================================================
# T-26: emisión del ActionManifest ("caja negra de vuelo", ADR 0002)
# =============================================================================


@pytest.fixture
async def journal(tmp_path: pathlib.Path):
    """OperationJournal real sobre una DB temporal."""
    from sky_claw.app.db.journal import OperationJournal

    j = OperationJournal(tmp_path / "journal.db")
    await j.open()
    yield j  # type: ignore[misc]
    await j.close()


def _make_service_con_journal(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    runner: MagicMock,
    journal: object,
    resolver: object,
    loot_version: tuple[int, int, int] | None = None,
) -> LootSortingService:
    return LootSortingService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        path_resolver=MagicMock(),
        loot_runner=runner,
        load_order_resolver=resolver,
        preflight=_preflight_verde(loot_version),
        journal=journal,
    )


async def _ops_de_la_ultima_tx(journal):  # noqa: ANN001, ANN202
    """Operaciones de la transacción más reciente del journal."""
    (ultima,) = await journal.list_recent_transactions(limit=1)
    return await journal.get_operations_by_transaction(ultima.transaction_id)


async def _manifiesto_de_la_ultima_tx(journal):  # noqa: ANN001, ANN202
    """El op del ActionManifest (no el del FlightReport, que también trae
    ritual_id — se discrimina por la clave ``kind`` del informe, T-28)."""
    from sky_claw.app.orchestrator.preview.action_manifest import ActionManifest

    metadatas = [
        e.metadata
        for e in await _ops_de_la_ultima_tx(journal)
        if e.metadata and e.metadata.get("ritual_id") and e.metadata.get("kind") != "flight_report"
    ]
    assert len(metadatas) == 1
    return ActionManifest.model_validate(metadatas[0])


@pytest.mark.asyncio
async def test_sort_emite_manifiesto_antes_de_mutar(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
) -> None:
    """Con journal cableado, el sort persiste un ActionManifest con archivos y
    plan de rollback ANTES de correr LOOT (T-26)."""
    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    svc = _make_service_con_journal(lock_manager, snapshot_manager, runner, journal, resolver)

    result = await svc.sort_load_order()

    assert result["success"] is True
    # Recuperar el manifiesto persistido y validarlo.
    manifest = await _manifiesto_de_la_ultima_tx(journal)
    assert manifest.tool == "LOOT"
    assert str(plugins) in manifest.files_touched
    assert len(manifest.rollback_plan) >= 1
    assert manifest.rollback_plan[0].original_path == str(plugins)


@pytest.mark.asyncio
async def test_sin_manifiesto_el_sort_no_muta(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
) -> None:
    """Si la emisión del manifiesto falla, LOOT no se ejecuta (enforcement T-26)."""
    resolver, _plugins = _preparar_load_order(tmp_path)
    runner = MagicMock()
    runner.sort = AsyncMock(return_value=LOOTResult(return_code=0, sorted_plugins=["Skyrim.esm"]))
    svc = _make_service_con_journal(lock_manager, snapshot_manager, runner, journal, resolver)

    with patch.object(journal, "persist_action_manifest", AsyncMock(side_effect=RuntimeError("boom"))):
        result = await svc.sort_load_order()

    assert result["success"] is False
    assert "manifiesto" in result["message"].lower()
    runner.sort.assert_not_awaited()


@pytest.mark.asyncio
async def test_manifiesto_registra_la_version_de_loot(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
) -> None:
    """La versión que ya detectó el preflight se persiste en el manifiesto —
    no se pierde ni se relanza el binario (review Codex PR #243)."""
    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    svc = _make_service_con_journal(lock_manager, snapshot_manager, runner, journal, resolver, loot_version=(0, 28, 0))

    await svc.sort_load_order()

    manifest = await _manifiesto_de_la_ultima_tx(journal)
    assert manifest.tool_version == "0.28.0"


@pytest.mark.asyncio
async def test_emit_failure_no_deja_transaccion_pending(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
) -> None:
    """Si persist falla tras begin_transaction, la TX se marca rolled-back (no
    queda PENDING) y el sort no muta (review Codex PR #243)."""
    from sky_claw.app.db.journal import TransactionStatus

    resolver, _plugins = _preparar_load_order(tmp_path)
    runner = MagicMock()
    runner.sort = AsyncMock(return_value=LOOTResult(return_code=0, sorted_plugins=["Skyrim.esm"]))
    svc = _make_service_con_journal(lock_manager, snapshot_manager, runner, journal, resolver)

    with patch.object(journal, "persist_action_manifest", AsyncMock(side_effect=RuntimeError("boom"))):
        result = await svc.sort_load_order()

    assert result["success"] is False
    runner.sort.assert_not_awaited()
    # Ninguna transacción quedó PENDING.
    recientes = await journal.list_recent_transactions(limit=10)
    assert all(t.status != TransactionStatus.PENDING for t in recientes)


@pytest.mark.asyncio
async def test_error_inesperado_del_runner_devuelve_dict(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
) -> None:
    """Un error del runner sin prueba de cierre conserva el contrato del resultado y la reserva."""
    from sky_claw.app.db.journal import TransactionStatus

    resolver, _plugins = _preparar_load_order(tmp_path)
    runner = MagicMock()
    runner.sort = AsyncMock(side_effect=RuntimeError("subprocess kaput"))
    svc = _make_service_con_journal(lock_manager, snapshot_manager, runner, journal, resolver)

    result = await svc.sort_load_order()  # no debe propagar

    assert isinstance(result, dict)
    assert result["success"] is False
    assert result["rollback_vetoed"] is True
    recientes = await journal.list_recent_transactions(limit=10)
    assert [t.status for t in recientes] == [TransactionStatus.PENDING]
    async with LoadOrderCoordination() as coord:
        with pytest.raises(LockAcquisitionError, match="reserva durable"):
            async with coord.transaccion(agent_id="siguiente-sort", snapshot_manager=snapshot_manager):
                pytest.fail("Se admitió otro mutador después de un cierre indeterminado")


@pytest.mark.asyncio
async def test_error_del_journal_no_rompe_el_contrato_de_dict(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
) -> None:
    """Un JournalTransactionError en la emisión se convierte en dict serializable,
    no propaga (review Copilot PR #243): sort_load_order siempre devuelve dict."""
    from sky_claw.app.db.journal import JournalTransactionError

    resolver, _plugins = _preparar_load_order(tmp_path)
    runner = MagicMock()
    runner.sort = AsyncMock(return_value=LOOTResult(return_code=0, sorted_plugins=["Skyrim.esm"]))
    svc = _make_service_con_journal(lock_manager, snapshot_manager, runner, journal, resolver)

    with patch.object(journal, "begin_transaction", AsyncMock(side_effect=JournalTransactionError("db down"))):
        result = await svc.sort_load_order()  # no debe propagar

    assert isinstance(result, dict)
    assert result["success"] is False
    runner.sort.assert_not_awaited()


@pytest.mark.asyncio
async def test_fallo_de_commit_del_journal_no_rompe_el_sort(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
) -> None:
    """El sort ya terminó: un fallo de commit del journal se loguea best-effort
    y NO rompe el contrato de dict serializable (review Copilot PR #243)."""
    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    svc = _make_service_con_journal(lock_manager, snapshot_manager, runner, journal, resolver)

    with patch.object(journal, "commit_transaction", AsyncMock(side_effect=OSError("disk full"))):
        result = await svc.sort_load_order()

    assert result["success"] is True  # el sort corrió; el commit-fail no lo tumba
    runner.sort.assert_awaited_once()


@pytest.mark.asyncio
async def test_sin_journal_no_emite_manifiesto_pero_ordena(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """Sin journal cableado (callers legacy), el sort corre igual — el manifiesto
    es opcional a nivel dependencia, no rompe el camino existente."""
    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    svc = _make_service(lock_manager, snapshot_manager, runner, load_order_resolver=resolver)

    result = await svc.sort_load_order()

    assert result["success"] is True
    runner.sort.assert_awaited_once()


# =============================================================================
# T-28: informe final de vuelo (la caja negra leída después del vuelo, ADR 0002)
# =============================================================================


@pytest.mark.asyncio
async def test_sort_exitoso_persiste_informe_de_vuelo(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
) -> None:
    """Tras un sort exitoso con journal cableado queda un FlightReport
    persistido en la misma TX, compuesto desde el manifiesto real (T-28)."""
    from sky_claw.app.orchestrator.preview.flight_report import FlightReport

    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    svc = _make_service_con_journal(lock_manager, snapshot_manager, runner, journal, resolver)

    result = await svc.sort_load_order()

    assert result["success"] is True
    informes = [
        FlightReport.model_validate(e.metadata)
        for e in await _ops_de_la_ultima_tx(journal)
        if e.metadata and e.metadata.get("kind") == "flight_report"
    ]
    assert len(informes) == 1
    report = informes[0]
    assert report.degraded is False
    assert report.tool == "LOOT"
    assert report.transaction_status == "committed"
    assert str(plugins) in report.files_touched
    assert report.rollback_plan[0].original_path == str(plugins)


@pytest.mark.asyncio
async def test_fallo_del_informe_no_rompe_el_contrato_de_dict(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
) -> None:
    """El informe es post-vuelo y best-effort: si su persistencia falla, el
    sort ya exitoso sigue devolviendo dict de éxito (misma disciplina que el
    commit del journal, T-26)."""
    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    svc = _make_service_con_journal(lock_manager, snapshot_manager, runner, journal, resolver)

    with patch.object(journal, "persist_flight_report", AsyncMock(side_effect=OSError("disk full"))):
        result = await svc.sort_load_order()

    assert result["success"] is True
    runner.sort.assert_awaited_once()
    # La caja negra pre-vuelo (manifiesto) quedó persistida igual.
    manifest = await _manifiesto_de_la_ultima_tx(journal)
    assert manifest.tool == "LOOT"


@pytest.mark.asyncio
async def test_cancelacion_durante_el_informe_no_revierte_la_tx_commiteada(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
) -> None:
    """Una cancelación mientras se emite el informe (post-commit) NO debe
    re-marcar la TX ya commiteada como rolled-back: el sort fue exitoso y el
    audit trail no debe mentir (review Codex #249)."""
    from sky_claw.app.db.journal import TransactionStatus

    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    svc = _make_service_con_journal(lock_manager, snapshot_manager, runner, journal, resolver)

    # persist_flight_report se ejecuta DESPUÉS del commit; una CancelledError acá
    # propaga (BaseException, no la traga el best-effort) hasta el handler del sort.
    with (
        patch.object(journal, "persist_flight_report", AsyncMock(side_effect=asyncio.CancelledError())),
        pytest.raises(asyncio.CancelledError),
    ):
        await svc.sort_load_order()

    (ultima,) = await journal.list_recent_transactions(limit=1)
    assert ultima.status == TransactionStatus.COMMITTED


@pytest.mark.asyncio
async def test_informe_registra_el_diff_real_de_orden(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
) -> None:
    """El informe adjunta el diff REAL de orden (archivo antes vs archivo
    después, ambos leídos dentro del lock), aunque el manifiesto pre-vuelo —
    emitido antes de mutar e inmutable — no lo tenga (review Codex #249).
    El "después" sale del archivo que LOOT reescribió, no de
    ``result.sorted_plugins``: con LOOT real esa lista llega vacía (review
    CodeRabbit #495)."""
    from sky_claw.app.orchestrator.preview.flight_report import FlightReport

    resolver, plugins = _preparar_load_order(tmp_path)  # orden previo: Skyrim.esm, Original.esp
    orden_nuevo = "Original.esp\nSkyrim.esm\n"
    runner = MagicMock()

    async def sort_real(**_kwargs: object) -> LOOTResult:
        # CHANGED: LOOT aplica un orden distinto (apply → SetLoadOrder).
        for archivo in (plugins, plugins.with_name("loadorder.txt")):
            archivo.write_text(orden_nuevo, encoding="utf-8")
        # Deliberadamente SIN telemetría: el diff debe salir del archivo
        # físico; una regresión a result.sorted_plugins daría diff vacío y
        # rompería este test (review adversarial #495).
        return LOOTResult(return_code=0, sorted_plugins=[], errors=[], execution_witness=TESTIGO_FRESCO)

    runner.sort = AsyncMock(side_effect=sort_real)
    svc = _make_service_con_journal(lock_manager, snapshot_manager, runner, journal, resolver)

    result = await svc.sort_load_order()

    assert result["success"] is True
    informes = [
        FlightReport.model_validate(e.metadata)
        for e in await _ops_de_la_ultima_tx(journal)
        if e.metadata and e.metadata.get("kind") == "flight_report"
    ]
    assert len(informes) == 1
    diff = informes[0].load_order_diff
    assert diff is not None
    assert diff.before == ["Skyrim.esm", "Original.esp"]
    assert diff.after == ["Original.esp", "Skyrim.esm"]
    assert diff.changed


def test_read_plugin_order_ignora_comentarios_bom_y_marca_de_activo(tmp_path: pathlib.Path) -> None:
    """El lector de orden quita BOM, comentarios y la marca ``*`` de activo."""
    from sky_claw.local.tools.loot_service import _primary_load_order_file, _read_plugin_order

    lo = tmp_path / "loadorder.txt"
    lo.write_text("﻿# encabezado\n*Skyrim.esm\nOriginal.esp\n\n", encoding="utf-8")
    pl = tmp_path / "plugins.txt"
    pl.write_text("*Skyrim.esm\n", encoding="utf-8")

    # loadorder.txt tiene prioridad sobre plugins.txt.
    assert _primary_load_order_file([pl, lo]) == lo
    assert _read_plugin_order(lo) == ["Skyrim.esm", "Original.esp"]
    # Sin candidatos / archivo inexistente → lista vacía, nunca rompe.
    assert _primary_load_order_file([]) is None
    assert _read_plugin_order(None) == []
    assert _read_plugin_order(tmp_path / "no-existe.txt") == []


def test_sources_resolver_relee_los_archivos_por_llamada(tmp_path: pathlib.Path) -> None:
    """Vigencia (review PR #595): `_build_sources_resolver` re-selecciona
    plugins.txt/loadorder.txt en cada resolución, no al construir el preflight
    cacheado: el loadorder.txt que aparece después entra al snapshot."""
    perfil = tmp_path / "profiles" / "Default"
    perfil.mkdir(parents=True)
    (perfil / "plugins.txt").write_text("*A.esp\n", encoding="utf-8")

    svc = LootSortingService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        load_order_resolver=LoadOrderFileResolver(explicit_dir=perfil),
    )
    resolver = svc._build_sources_resolver(raw_mo2=None, mo2_validated=False)

    assert resolver().ordered_plugins == ("A.esp",)  # fallback: orden de plugins.txt
    (perfil / "loadorder.txt").write_text("A.esp\nB.esp\n", encoding="utf-8")
    assert resolver().ordered_plugins == ("A.esp", "B.esp")


# =============================================================================
# T-21: validador post-run (cierra el lazo `validate` del pipeline §4.6)
# =============================================================================


@pytest.mark.asyncio
async def test_sort_exitoso_llena_el_slot_post_run_del_informe(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
) -> None:
    """El FlightReport persistido lleva el resultado del validador post-run en
    el slot que T-28 dejó esperando a T-21 (nunca más "T-21 pendiente")."""
    from sky_claw.app.orchestrator.preview.flight_report import FlightReport
    from sky_claw.local.validators.preflight import PreflightService

    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    # Preflight REAL (no el mock de _preflight_verde): el post-run solo corre
    # sobre un PreflightService de verdad (guard isinstance del servicio).
    checker = MagicMock()
    checker.check.return_value = []
    preflight = PreflightService(vfs_checker=checker, loot_version_detector=AsyncMock(return_value=(0, 29, 0)))
    svc = LootSortingService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        path_resolver=MagicMock(),
        loot_runner=runner,
        load_order_resolver=resolver,
        preflight=preflight,
        journal=journal,
    )

    result = await svc.sort_load_order()

    assert result["success"] is True
    informes = [
        FlightReport.model_validate(e.metadata)
        for e in await _ops_de_la_ultima_tx(journal)
        if e.metadata and e.metadata.get("kind") == "flight_report"
    ]
    assert len(informes) == 1
    post_run = informes[0].post_run_validation
    assert post_run is not None
    assert post_run["kind"] == "post_run_validation"


@pytest.mark.asyncio
async def test_post_run_con_hallazgos_viaja_en_la_respuesta(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """Un post-run no-verde (p. ej. overwrite sucio que dejó el ritual) llega
    al caller en la respuesta exitosa — no solo al journal."""
    from sky_claw.local.validators.overwrite_health import OverwriteScan
    from sky_claw.local.validators.preflight import PreflightService

    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    checker = MagicMock()
    checker.check.return_value = []
    preflight = PreflightService(
        vfs_checker=checker,
        loot_version_detector=AsyncMock(return_value=(0, 29, 0)),
        overwrite_check=lambda: OverwriteScan(files=("residuo.log",), plugins=()),
    )
    svc = LootSortingService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        path_resolver=MagicMock(),
        loot_runner=runner,
        load_order_resolver=resolver,
        preflight=preflight,
    )

    result = await svc.sort_load_order()

    assert result["success"] is True
    assert result["post_run"]["has_findings"] is True
    assert result["post_run"]["preflight"]["status"] == "yellow"


@pytest.mark.asyncio
async def test_fallo_del_post_run_no_rompe_el_sort_exitoso(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """El validador es post-vuelo y best-effort: si explota, el sort exitoso
    sigue devolviendo dict de éxito (misma disciplina que el flight report)."""
    from sky_claw.local.validators import post_run as post_run_module
    from sky_claw.local.validators.preflight import PreflightService

    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    checker = MagicMock()
    checker.check.return_value = []
    preflight = PreflightService(vfs_checker=checker, loot_version_detector=AsyncMock(return_value=(0, 29, 0)))
    svc = LootSortingService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        path_resolver=MagicMock(),
        loot_runner=runner,
        load_order_resolver=resolver,
        preflight=preflight,
    )

    with patch.object(post_run_module.PostRunValidator, "run", AsyncMock(side_effect=OSError("boom"))):
        result = await svc.sort_load_order()

    assert result["success"] is True
    assert "post_run" not in result
    runner.sort.assert_awaited_once()


@pytest.mark.asyncio
async def test_post_run_verde_no_ensucia_la_respuesta(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """Simétrico del surfacing amarillo (#254): sin hallazgos, la clave
    `post_run` no aparece en la respuesta (solo se superficie lo accionable)."""
    from sky_claw.local.validators.preflight import PreflightService

    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    checker = MagicMock()
    checker.check.return_value = []
    preflight = PreflightService(vfs_checker=checker, loot_version_detector=AsyncMock(return_value=(0, 29, 0)))
    svc = LootSortingService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        path_resolver=MagicMock(),
        loot_runner=runner,
        load_order_resolver=resolver,
        preflight=preflight,
    )

    result = await svc.sort_load_order()

    assert result["success"] is True
    assert "post_run" not in result


@pytest.mark.asyncio
async def test_post_run_corre_dentro_del_lock_del_load_order(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """review Copilot #264: con el lock liberado, otro Ritual podría mutar el
    load order antes de la lectura post-run y el reporte quedaría atribuido a
    este sort. El spy intenta tomar el MISMO lock durante la validación: debe
    fallar (el sort todavía lo tiene)."""
    from sky_claw.app.db.load_order_coordination import LoadOrderCoordination
    from sky_claw.app.db.locks import LockAcquisitionError

    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    svc = _make_service(lock_manager, snapshot_manager, runner, load_order_resolver=resolver)

    lock_tomado_durante_post_run: list[bool] = []

    async def _spy(self: LootSortingService) -> None:
        try:
            async with (
                LoadOrderCoordination() as coord,
                coord.transaccion(agent_id="spy-post-run", snapshot_manager=snapshot_manager) as tx,
            ):
                tx.acreditar_cierre()
            lock_tomado_durante_post_run.append(False)
        except LockAcquisitionError:
            lock_tomado_durante_post_run.append(True)  # tomado → validamos ADENTRO
        return None

    with patch.object(LootSortingService, "_run_post_run_validation", _spy):
        result = await svc.sort_load_order()

    assert result["success"] is True
    assert lock_tomado_durante_post_run == [True]


@pytest.mark.asyncio
async def test_before_order_se_lee_dentro_del_lock_del_load_order(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """review adversarial #495: una lectura del "antes" pre-lock podría atribuir
    a este sort un cambio que otro Ritual hizo antes de adquirir. El spy de
    secuencia ancla que TODAS las lecturas de ``_read_plugin_order`` ocurren
    DESPUÉS de la adquisición del lock (la primera observación es el acquire)."""
    from sky_claw.local.tools import loot_service as loot_service_module

    resolver, plugins = _preparar_load_order(tmp_path)
    runner = _runner_exitoso_atribuible()
    svc = _make_service(lock_manager, snapshot_manager, runner, load_order_resolver=resolver)

    secuencia: list[str] = []
    acquire_original = DistributedLockManager.acquire_lock

    async def acquire_spy(
        self: DistributedLockManager, resource_id: str, agent_id: str, ttl: float | None = None
    ) -> object:
        secuencia.append("lock")
        return await acquire_original(self, resource_id, agent_id, ttl=ttl)

    read_original = loot_service_module._read_plugin_order

    def read_spy(path: object) -> list[str]:
        secuencia.append("read")
        return read_original(path)  # type: ignore[arg-type]

    with (
        patch.object(DistributedLockManager, "acquire_lock", acquire_spy),
        patch.object(loot_service_module, "_read_plugin_order", read_spy),
    ):
        result = await svc.sort_load_order()

    assert result["success"] is True
    assert secuencia[0] == "lock"  # ninguna lectura antes de adquirir
    assert secuencia.count("lock") == 1
    assert secuencia.count("read") == 2  # antes + después, ambas dentro


# =============================================================================
# Supresión de informe tardío: solo el ritual más nuevo publica evidencia
# =============================================================================


async def _tx_con_manifiesto_loot(journal, target: pathlib.Path) -> int:  # noqa: ANN001, ANN202
    """Manifiesto de un sort (un ritual) staged directo en el journal real."""
    tx = await journal.begin_transaction(description="loot_sort", agent_id=LootSortingService.AGENT_ID)
    manifest = build_action_manifest(
        ritual_id=f"loot-sort-{tx}",
        tool="LOOT",
        tool_version="test",
        target_files=[str(target)],
        snapshots=[],
        summary="Ordenar orden de carga con LOOT.",
    )
    await journal.persist_action_manifest(manifest, agent_id=LootSortingService.AGENT_ID, transaction_id=tx)
    return tx


async def _kinds_de_tx(journal, tx: int) -> list[str]:  # noqa: ANN001
    """Kinds de metadata de las ops de una TX (manifiesto no trae kind)."""
    ops = await journal.get_operations_by_transaction(tx)
    return [op.metadata["kind"] for op in ops if op.metadata and op.metadata.get("kind")]


@pytest.mark.asyncio
async def test_informe_tardio_no_prevalece_sobre_manifiesto_posterior(
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Si B manifestó después de A, el informe tardío de A se suprime: si no,
    prevalecería como último COMPLETED con B pendiente y liberaría el guard."""
    target = tmp_path / "profiles" / "P" / "plugins.txt"
    svc = LootSortingService(snapshot_manager=MagicMock(), journal=journal)
    tx_a = await _tx_con_manifiesto_loot(journal, target)
    await _tx_con_manifiesto_loot(journal, target)
    await journal.commit_transaction(tx_a)

    with caplog.at_level(logging.WARNING, logger="sky_claw.local.tools.loot_service"):
        await svc._emit_flight_report(tx_a)

    assert "flight_report" not in await _kinds_de_tx(journal, tx_a)
    assert "suprimido por tardío" in caplog.text


@pytest.mark.asyncio
async def test_informe_normal_se_emite_sin_ritual_posterior(
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
) -> None:
    """Control: sin manifiesto posterior, el informe se emite como siempre."""
    target = tmp_path / "profiles" / "P" / "plugins.txt"
    svc = LootSortingService(snapshot_manager=MagicMock(), journal=journal)
    tx_a = await _tx_con_manifiesto_loot(journal, target)
    await journal.commit_transaction(tx_a)

    await svc._emit_flight_report(tx_a)

    assert "flight_report" in await _kinds_de_tx(journal, tx_a)


@pytest.mark.asyncio
async def test_manifiesto_de_otro_perfil_no_suprime_el_informe(
    journal,  # noqa: ANN001
    tmp_path: pathlib.Path,
) -> None:
    """La supresión acota por raíz: un ritual posterior de OTRO perfil no
    suprime el informe de este perfil."""
    svc = LootSortingService(snapshot_manager=MagicMock(), journal=journal)
    tx_a = await _tx_con_manifiesto_loot(journal, tmp_path / "profiles" / "P-A" / "plugins.txt")
    await _tx_con_manifiesto_loot(journal, tmp_path / "profiles" / "P-B" / "plugins.txt")
    await journal.commit_transaction(tx_a)

    await svc._emit_flight_report(tx_a)

    assert "flight_report" in await _kinds_de_tx(journal, tx_a)


@pytest.mark.asyncio
async def test_la_huella_de_frescura_es_la_del_orden_que_loot_verifico(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """CodeRabbit #1183 (Major): la huella del ``FlightReport`` se toma ANTES de
    leer el estado post-sort que usa el veredicto. Si el perfil cambia después
    (MO2 no participa del lock de LOOT), lo guardado es el orden verificado y el
    guard ve la diferencia como ``STALE``. Con la captura al final, el informe
    describía un orden que LOOT nunca verificó y el guard lo daba por fresco."""
    from sky_claw.local.tools.stage_readiness import StageReadinessState, evaluar_frescura_de_informe

    perfil = tmp_path / "mo2" / "profiles" / "P"
    perfil.mkdir(parents=True)
    (perfil / "plugins.txt").write_text(_CONTENIDO_ORIGINAL, encoding="utf-8")
    (perfil / "loadorder.txt").write_text(_CONTENIDO_ORIGINAL, encoding="utf-8")
    (perfil / "modlist.txt").write_text("+Base\n", encoding="utf-8")
    resolver = LoadOrderFileResolver(explicit_dir=perfil)
    svc = _make_service(lock_manager, snapshot_manager, _runner_exitoso_atribuible(), load_order_resolver=resolver)

    capturas: list[dict[str, object] | None] = []
    real = LootSortingService._capturar_evidencia_frescura

    def _espia(
        self: LootSortingService, target_files: list[pathlib.Path], **kwargs: object
    ) -> dict[str, object] | None:
        evidencia = real(self, target_files, **kwargs)  # type: ignore[arg-type]
        capturas.append(evidencia)
        return evidencia

    async def _mo2_reescribe(self: LootSortingService) -> None:
        # Un cambio que LOOT NO verificó, ocurrido después del veredicto.
        (perfil / "plugins.txt").write_text("Skyrim.esm\nOriginal.esp\nAjeno.esp\n", encoding="utf-8")
        (perfil / "loadorder.txt").write_text("Skyrim.esm\nOriginal.esp\nAjeno.esp\n", encoding="utf-8")

    with (
        patch.object(LootSortingService, "_capturar_evidencia_frescura", _espia),
        patch.object(LootSortingService, "_run_post_run_validation", _mo2_reescribe),
    ):
        result = await svc.sort_load_order()

    assert result["success"] is True
    assert len(capturas) == 1 and capturas[0] is not None
    assert evaluar_frescura_de_informe(capturas[0], perfil=perfil) is StageReadinessState.STALE


@pytest.mark.asyncio
async def test_si_mo2_cambia_el_modlist_durante_el_sort_no_se_guarda_evidencia_de_frescura(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """CodeRabbit #1183 (Major): MO2 no participa del lock de LOOT. Si el usuario
    activa o desactiva un mod mientras LOOT ordena, la captura posterior describiría
    un ``modlist.txt`` que LOOT nunca vio y el guard lo daría por fresco. Se compara
    contra el ``modlist.txt`` leído ANTES del sort: si cambió, no hay evidencia
    (informe legado) y los guards 5→6/5→8 piden volver a correr LOOT."""
    from sky_claw.local.tools.stage_readiness import StageReadinessState, evaluar_frescura_de_informe

    perfil = tmp_path / "mo2" / "profiles" / "P"
    perfil.mkdir(parents=True)
    (perfil / "plugins.txt").write_text(_CONTENIDO_ORIGINAL, encoding="utf-8")
    (perfil / "loadorder.txt").write_text(_CONTENIDO_ORIGINAL, encoding="utf-8")
    (perfil / "modlist.txt").write_text("+Base\n", encoding="utf-8")
    resolver = LoadOrderFileResolver(explicit_dir=perfil)

    async def sort_con_mo2_tocando(**_kwargs: object) -> LOOTResult:
        # El usuario habilita un mod de texturas en MO2 mientras LOOT corre.
        (perfil / "modlist.txt").write_text("+Texturas\n+Base\n", encoding="utf-8")
        return LOOTResult(return_code=0, sorted_plugins=["Skyrim.esm"], execution_witness=TESTIGO_FRESCO)

    runner = MagicMock()
    runner.sort = AsyncMock(side_effect=sort_con_mo2_tocando)
    svc = _make_service(lock_manager, snapshot_manager, runner, load_order_resolver=resolver)

    capturas: list[dict[str, object] | None] = []
    real = LootSortingService._capturar_evidencia_frescura

    def _espia(
        self: LootSortingService, target_files: list[pathlib.Path], **kwargs: object
    ) -> dict[str, object] | None:
        evidencia = real(self, target_files, **kwargs)  # type: ignore[arg-type]
        capturas.append(evidencia)
        return evidencia

    with patch.object(LootSortingService, "_capturar_evidencia_frescura", _espia):
        result = await svc.sort_load_order()

    assert result["success"] is True
    assert capturas == [None]
    assert evaluar_frescura_de_informe(None, perfil=perfil) is StageReadinessState.MISSING


@pytest.mark.asyncio
async def test_sin_cambios_de_mo2_durante_el_sort_la_evidencia_sigue_fresca(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """El camino normal no cambia: sin tocar MO2, la evidencia existe y es fresca."""
    from sky_claw.local.tools.stage_readiness import StageReadinessState, evaluar_frescura_de_informe

    perfil = tmp_path / "mo2" / "profiles" / "P"
    perfil.mkdir(parents=True)
    (perfil / "plugins.txt").write_text(_CONTENIDO_ORIGINAL, encoding="utf-8")
    (perfil / "loadorder.txt").write_text(_CONTENIDO_ORIGINAL, encoding="utf-8")
    (perfil / "modlist.txt").write_text("+Base\n", encoding="utf-8")
    resolver = LoadOrderFileResolver(explicit_dir=perfil)
    svc = _make_service(lock_manager, snapshot_manager, _runner_exitoso_atribuible(), load_order_resolver=resolver)

    capturas: list[dict[str, object] | None] = []
    real = LootSortingService._capturar_evidencia_frescura

    def _espia(
        self: LootSortingService, target_files: list[pathlib.Path], **kwargs: object
    ) -> dict[str, object] | None:
        evidencia = real(self, target_files, **kwargs)  # type: ignore[arg-type]
        capturas.append(evidencia)
        return evidencia

    with patch.object(LootSortingService, "_capturar_evidencia_frescura", _espia):
        result = await svc.sort_load_order()

    assert result["success"] is True
    assert len(capturas) == 1 and capturas[0] is not None
    assert evaluar_frescura_de_informe(capturas[0], perfil=perfil) is StageReadinessState.COMMITTED_FRESH
