"""Tests del Follow-up A — PandoraPipelineService (cobertura de lock).

Ancla el contrato de que la generación de animaciones de Pandora corre bajo el lock
distribuido compartido (``SnapshotTransactionLock``), serializándola contra otras
corridas concurrentes. Espeja el estilo de fixtures de ``test_loot_service.py``.
El snapshot se difiere (``target_files=[]``) y la protección que aplica hoy es la
serialización, igual que en ``LootSortingService``. **El motivo ya no es que la
salida sea "dependiente del entorno"** — U-01 parte 2 desmontó esa premisa: Pandora
se spawnea directo, no hereda la USVFS y escribe físicamente en
``game.resolve() / Pandora_Output``. Ese único árbol administrado se usa para el
manifiesto y el rollback; el preflight sondea el árbol o su padre si aún no existe.
"""

from __future__ import annotations

import asyncio
import os
import pathlib
from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.db.locks import DistributedLockManager, LockLeaseLostError
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.app.gui.controllers.ritual_runner import summarize_ritual_result
from sky_claw.local.tools.pandora_runner import PandoraConfig, PandoraExecutionError, PandoraResult
from sky_claw.local.tools.pandora_service import (
    BEHAVIOR_GRAPHS_RESOURCE_ID,
    PandoraPipelineService,
)
from tests._symlink_guard import crear_junction, junction_guard, puede_crear_symlinks, symlink_guard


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
async def snapshot_manager(tmp_path: pathlib.Path) -> FileSnapshotManager:
    d = tmp_path / "snapshots"
    d.mkdir()
    mgr = FileSnapshotManager(snapshot_dir=d)
    await mgr.initialize()
    return mgr


def _crear_game(tmp_path: pathlib.Path) -> pathlib.Path:
    game = tmp_path / "Skyrim"
    game.mkdir()
    return game


def _runner_returning(game_path: pathlib.Path, result: PandoraResult | None = None) -> MagicMock:
    runner = MagicMock()
    runner.config = PandoraConfig(pandora_exe=game_path.parent / "Pandora.exe", game_path=game_path)
    resultado = result or PandoraResult(
        success=True,
        return_code=0,
        stdout="ok",
        stderr="",
        duration_seconds=1.0,
    )

    async def _run() -> PandoraResult:
        if resultado.success:
            _escribir_output(game_path.resolve() / "Pandora_Output", "generado")
        return resultado

    runner.run_pandora = AsyncMock(side_effect=_run)
    return runner


def _make_service(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    runner: MagicMock,
    game_path: pathlib.Path,
) -> PandoraPipelineService:
    runner.config = PandoraConfig(pandora_exe=game_path.parent / "Pandora.exe", game_path=game_path)
    return PandoraPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        pandora_runner=runner,
    )


@pytest.mark.asyncio
async def test_run_returns_success(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    game = _crear_game(tmp_path)
    runner = _runner_returning(game)
    svc = _make_service(lock_manager, snapshot_manager, runner, game)

    result = await svc.generate_animations()

    assert result["success"] is True
    assert result["return_code"] == 0
    runner.run_pandora.assert_awaited_once()


@pytest.mark.asyncio
async def test_holds_lock_during_run(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Mientras Pandora corre, el lock de behavior-graphs lo tiene este servicio."""
    seen: dict[str, object] = {}

    async def on_run() -> PandoraResult:
        seen["info"] = await lock_manager.get_lock_info(BEHAVIOR_GRAPHS_RESOURCE_ID)
        return PandoraResult(success=True, return_code=0, stdout="", stderr="", duration_seconds=0.1)

    runner = MagicMock()
    runner.run_pandora = AsyncMock(side_effect=on_run)
    game = _crear_game(tmp_path)
    svc = _make_service(lock_manager, snapshot_manager, runner, game)

    await svc.generate_animations()

    info = seen["info"]
    assert info is not None
    assert info.agent_id == PandoraPipelineService.AGENT_ID  # type: ignore[attr-defined]
    # Lock liberado al salir del context transaccional.
    assert await lock_manager.get_lock_info(BEHAVIOR_GRAPHS_RESOURCE_ID) is None


@pytest.mark.asyncio
async def test_serializes_when_lock_already_held(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Un holder en competencia del lock bloquea la corrida (serialización)."""
    await lock_manager.acquire_lock(BEHAVIOR_GRAPHS_RESOURCE_ID, "other-runner", ttl=30.0)
    game = _crear_game(tmp_path)
    runner = _runner_returning(game)
    svc = _make_service(lock_manager, snapshot_manager, runner, game)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert "lock" in result["logs"].lower()
    runner.run_pandora.assert_not_awaited()  # nunca corrió — no se pudo tomar el lock


@pytest.mark.asyncio
async def test_releases_lock_on_runner_failure(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Si Pandora lanza a mitad de corrida, el lock igual se libera (sin leak)."""
    runner = MagicMock()
    runner.run_pandora = AsyncMock(side_effect=PandoraExecutionError("boom"))
    game = _crear_game(tmp_path)
    svc = _make_service(lock_manager, snapshot_manager, runner, game)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert await lock_manager.get_lock_info(BEHAVIOR_GRAPHS_RESOURCE_ID) is None


@pytest.mark.asyncio
async def test_unsuccessful_result_maps_to_error_status(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Un PandoraResult con success=False (p.ej. timeout) → status error."""
    game = _crear_game(tmp_path)
    runner = _runner_returning(
        game, PandoraResult(success=False, return_code=-1, stdout="", stderr="timeout", duration_seconds=2.0)
    )
    svc = _make_service(lock_manager, snapshot_manager, runner, game)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert result["status"] == "error"


@pytest.mark.asyncio
async def test_builds_runner_from_resolver(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """Sin runner inyectado, el servicio resuelve el Pandora exe + game path."""
    pandora_exe = tmp_path / "Pandora.exe"
    pandora_exe.touch()
    game_path = tmp_path / "Skyrim"
    game_path.mkdir()

    resolver = MagicMock()
    resolver.get_pandora_exe = MagicMock(return_value=pandora_exe)
    resolver.get_skyrim_path = MagicMock(return_value=game_path)

    captured: dict[str, object] = {}

    class _FakeRunner:
        def __init__(self, config: object) -> None:
            captured["config"] = config

        async def run_pandora(self) -> PandoraResult:
            _escribir_output(game_path.resolve() / "Pandora_Output", "generado")
            return PandoraResult(success=True, return_code=0, stdout="", stderr="", duration_seconds=0.1)

    svc = PandoraPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        path_resolver=resolver,
    )
    with patch("sky_claw.local.tools.pandora_service.PandoraRunner", _FakeRunner):
        result = await svc.generate_animations()

    assert result["success"] is True
    cfg = captured["config"]
    assert cfg.pandora_exe == pandora_exe  # type: ignore[attr-defined]
    assert cfg.game_path == game_path  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_missing_paths_returns_error_without_locking(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager
) -> None:
    """Sin Pandora exe / game path resueltos → error dict, sin tomar el lock."""
    resolver = MagicMock()
    resolver.get_pandora_exe = MagicMock(return_value=None)
    resolver.get_skyrim_path = MagicMock(return_value=None)
    svc = PandoraPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        path_resolver=resolver,
    )

    result = await svc.generate_animations()

    assert result["success"] is False
    assert await lock_manager.get_lock_info(BEHAVIOR_GRAPHS_RESOURCE_ID) is None


# =============================================================================
# T-16c·4: gate de preflight en Pandora (antes de regenerar los behavior graphs)
# =============================================================================

from sky_claw.local.validators.preflight import (  # noqa: E402
    PreflightCheck,
    PreflightReport,
    PreflightStatus,
)


class _FakePreflight:
    """Preflight inyectable: ``run()`` devuelve un reporte fijo."""

    def __init__(self, report: PreflightReport) -> None:
        self._report = report

    async def run(self) -> PreflightReport:
        return self._report


def _perm_report(status: PreflightStatus, summary: str) -> PreflightReport:
    """Reporte con un solo check de permisos (el failure mode típico de Pandora:
    el dir de salida de behaviors sin permisos) en el estado pedido."""
    return PreflightReport(
        status=status,
        checks=(PreflightCheck(name="write_permissions", status=status, summary=summary, details=()),),
    )


def _svc_with_preflight(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    runner: MagicMock,
    preflight: object,
    game_path: pathlib.Path,
) -> PandoraPipelineService:
    runner.config = PandoraConfig(pandora_exe=game_path.parent / "Pandora.exe", game_path=game_path)
    return PandoraPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        pandora_runner=runner,
        preflight=preflight,  # type: ignore[arg-type]  # fake duck-typed en tests
    )


@pytest.mark.asyncio
async def test_preflight_red_blocks_pandora_without_running(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Un preflight ROJO (p. ej. el dir de salida sin permisos) frena Pandora ANTES
    de tocar nada: no corre el subproceso, no toma el lock."""
    game = _crear_game(tmp_path)
    runner = _runner_returning(game)
    red = _perm_report(PreflightStatus.RED, "Pandora_Output sin permisos de escritura.")
    svc = _svc_with_preflight(lock_manager, snapshot_manager, runner, _FakePreflight(red), game)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert result["reason"] == "PreflightBlocked"
    assert result["preflight"]["status"] == "red"
    runner.run_pandora.assert_not_awaited()
    assert await lock_manager.get_lock_info(BEHAVIOR_GRAPHS_RESOURCE_ID) is None


@pytest.mark.asyncio
async def test_preflight_yellow_no_bloquea_y_surface(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Un preflight AMARILLO no bloquea, pero se adjunta al result para el panel."""
    game = _crear_game(tmp_path)
    runner = _runner_returning(game)
    yellow = _perm_report(PreflightStatus.YELLOW, "Overwrite con residuos.")
    svc = _svc_with_preflight(lock_manager, snapshot_manager, runner, _FakePreflight(yellow), game)

    result = await svc.generate_animations()

    assert result["success"] is True
    assert result["preflight"]["status"] == "yellow"
    runner.run_pandora.assert_awaited_once()


@pytest.mark.asyncio
async def test_preflight_green_no_ensucia_el_result(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Un preflight VERDE no agrega la clave ``preflight`` (comportamiento actual intacto)."""
    game = _crear_game(tmp_path)
    runner = _runner_returning(game)
    green = _perm_report(PreflightStatus.GREEN, "Escritura verificada.")
    svc = _svc_with_preflight(lock_manager, snapshot_manager, runner, _FakePreflight(green), game)

    result = await svc.generate_animations()

    assert result["success"] is True
    assert "preflight" not in result


@pytest.mark.asyncio
async def test_ensure_preflight_construye_sensores_con_paths_resolubles(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Con game/MO2/exe resolubles, ``_ensure_preflight`` arma un PreflightService
    real (no None) y sondea el padre del output administrado mientras no existe.

    El ``overwrite`` de MO2 salió del sondeo en U-01 parte 2: llegar ahí exige la
    redirección USVFS y Pandora se spawnea directo, así que sondearlo modelaba un
    modo de lanzamiento que no existe. Se afirma su AUSENCIA para que reponerlo
    tenga que pasar por este test.
    """
    game = tmp_path / "Skyrim"
    (game / "Data").mkdir(parents=True)
    mo2 = tmp_path / "MO2"
    (mo2 / "overwrite").mkdir(parents=True)
    exe = tmp_path / "Pandora" / "Pandora.exe"
    exe.parent.mkdir(parents=True)

    resolver = MagicMock()
    resolver.get_skyrim_path = MagicMock(return_value=game)
    resolver.get_mo2_instance_data_root = MagicMock(return_value=mo2)
    resolver.get_pandora_exe = MagicMock(return_value=exe)
    resolver.get_skyrim_path_raw = MagicMock(return_value=game)

    svc = PandoraPipelineService(lock_manager=lock_manager, snapshot_manager=snapshot_manager, path_resolver=resolver)

    assert svc._ensure_preflight() is not None
    targets = svc._permission_targets()
    assert targets == [game.resolve()]
    assert mo2 / "overwrite" not in targets


def test_preflight_real_usa_el_game_del_runner_inyectado(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Los sensores reciben el game/cwd real del runner, no el resolver divergente."""
    game_resolver = tmp_path / "SkyrimResolver"
    game_runner = tmp_path / "SkyrimRunner"
    (game_resolver / "Data").mkdir(parents=True)
    (game_runner / "Data").mkdir(parents=True)
    mo2 = tmp_path / "MO2"
    (mo2 / "overwrite").mkdir(parents=True)
    exe_resolver = tmp_path / "PandoraResolver" / "Pandora.exe"
    exe_runner = tmp_path / "PandoraRunner" / "Pandora.exe"
    exe_resolver.parent.mkdir()
    exe_runner.parent.mkdir()

    resolver = MagicMock()
    resolver.get_skyrim_path = MagicMock(return_value=game_resolver)
    resolver.get_mo2_instance_data_root = MagicMock(return_value=mo2)
    # sin mod_directory declarado: el scan degrada al <datos>/mods histórico.
    resolver.get_mo2_mods_path_best_effort = MagicMock(return_value=None)
    resolver.get_pandora_exe = MagicMock(return_value=exe_resolver)
    resolver.get_skyrim_path_raw = MagicMock(return_value=game_resolver)
    resolver.get_active_profile = MagicMock(return_value="Default")

    runner = _runner_returning(game_runner)
    runner.config = PandoraConfig(pandora_exe=exe_runner, game_path=game_runner)
    svc = PandoraPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        path_resolver=resolver,
        pandora_runner=runner,
    )

    with (
        patch(
            "sky_claw.local.validators.preflight_sensors.build_vfs_sensor",
            return_value=MagicMock(),
        ) as build_vfs,
        patch(
            "sky_claw.local.validators.preflight_sensors.build_vfs_visibility_sensor",
            return_value=MagicMock(),
        ) as build_visibility,
        patch(
            "sky_claw.local.validators.preflight_sensors.build_mo2_profile_sources_resolver",
            return_value=MagicMock(),
        ),
    ):
        assert svc._ensure_preflight() is not None

    build_vfs.assert_called_once_with(raw_game=game_runner, raw_mo2=mo2, scan_mods_dir=True, mods_dir=None)
    assert build_visibility.call_args.kwargs["game"] == game_runner
    assert svc._resolve_pandora_paths()[2] == exe_runner
    assert svc._managed_output() == game_runner.resolve() / "Pandora_Output"


def test_preflight_sondea_output_existente_o_su_padre(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """El preflight sondea una ruta existente sin perder el target administrado."""
    game = _crear_game(tmp_path)
    runner = _runner_returning(game)
    svc = _make_service(lock_manager, snapshot_manager, runner, game)
    managed = game.resolve() / "Pandora_Output"

    assert svc._permission_targets() == [game.resolve()]
    assert svc._rollback_output_dirs() == [managed]

    managed.mkdir()

    assert svc._permission_targets() == [managed]
    assert svc._rollback_output_dirs() == [managed]


def test_preflight_con_runner_inyectado_sin_resolver(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """F1 (review #314): el agent tool construye el servicio con un PandoraRunner
    pero SIN resolver — el gate NO debe desactivarse; se deriva del config del runner."""
    from sky_claw.local.tools.pandora_runner import PandoraRunner

    game = tmp_path / "Skyrim"
    (game / "Data").mkdir(parents=True)
    exe = tmp_path / "Pandora" / "Pandora.exe"
    exe.parent.mkdir(parents=True)
    runner = PandoraRunner(PandoraConfig(pandora_exe=exe, game_path=game))

    svc = PandoraPipelineService(lock_manager=lock_manager, snapshot_manager=snapshot_manager, pandora_runner=runner)

    assert svc._ensure_preflight() is not None  # gate activo pese a no haber resolver
    targets = svc._permission_targets()
    assert targets == [game.resolve()]


def test_preflight_standalone_sin_mo2(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """F3 (review #314): standalone con SKYRIM_PATH/PANDORA_EXE pero sin MO2_PATH —
    el gate igual protege el output administrado; solo se omite el sensor de overwrite."""
    game = tmp_path / "Skyrim"
    (game / "Data").mkdir(parents=True)
    exe = tmp_path / "Pandora" / "Pandora.exe"
    exe.parent.mkdir(parents=True)
    resolver = MagicMock()
    resolver.get_skyrim_path = MagicMock(return_value=game)
    resolver.get_mo2_instance_data_root = MagicMock(return_value=None)  # sin MO2
    resolver.get_pandora_exe = MagicMock(return_value=exe)
    resolver.get_skyrim_path_raw = MagicMock(return_value=game)

    svc = PandoraPipelineService(lock_manager=lock_manager, snapshot_manager=snapshot_manager, path_resolver=resolver)

    assert svc._ensure_preflight() is not None  # no exige MO2
    targets = svc._permission_targets()
    assert targets == [game.resolve()]
    assert not any("overwrite" in str(t) for t in targets)  # sin MO2 → sin overwrite


# =============================================================================
# T-26/T-28 (ADR 0002): caja negra de vuelo — ActionManifest + FlightReport.
# Espeja la disciplina de loot_service (journal OPCIONAL: el path del agente
# construye el servicio sin journal y NO emite; el path GUI/dispatcher lo cablea).
# =============================================================================


@pytest.fixture
def mock_journal() -> AsyncMock:
    """Journal mockeado: begin_transaction devuelve un tx id fijo (77)."""
    journal = AsyncMock()
    journal.begin_transaction = AsyncMock(return_value=77)
    journal.commit_transaction = AsyncMock()
    journal.mark_transaction_rolled_back = AsyncMock()
    journal.persist_action_manifest = AsyncMock()
    journal.persist_flight_report = AsyncMock()
    return journal


def _svc_with_journal(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    runner: MagicMock,
    journal: AsyncMock,
    game_path: pathlib.Path,
) -> PandoraPipelineService:
    runner.config = PandoraConfig(pandora_exe=game_path.parent / "Pandora.exe", game_path=game_path)
    return PandoraPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        pandora_runner=runner,
        journal=journal,
    )


@pytest.mark.asyncio
async def test_emite_manifest_antes_de_correr_y_flight_report_tras_commit(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """T-26/T-28: con journal cableado, el manifiesto se persiste ANTES de correr
    Pandora y el informe de vuelo tras el commit (éxito)."""
    orden: list[str] = []

    async def _persist_manifest(*_a: object, **_k: object) -> None:
        orden.append("manifest")

    async def on_run() -> PandoraResult:
        orden.append("run")
        _escribir_output(game.resolve() / "Pandora_Output", "generado")
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=0.1)

    mock_journal.persist_action_manifest = AsyncMock(side_effect=_persist_manifest)
    runner = MagicMock()
    runner.run_pandora = AsyncMock(side_effect=on_run)
    game = _crear_game(tmp_path)
    svc = _svc_with_journal(lock_manager, snapshot_manager, runner, mock_journal, game)

    with patch(
        "sky_claw.app.orchestrator.preview.flight_report.compose_flight_report_from_journal",
        AsyncMock(return_value=MagicMock()),
    ):
        result = await svc.generate_animations()

    assert result["success"] is True
    assert orden == ["manifest", "run"]  # caja negra ANTES de mutar
    manifest = mock_journal.persist_action_manifest.await_args.args[0]
    assert manifest.files_touched == [str(game.resolve() / "Pandora_Output")]
    mock_journal.begin_transaction.assert_awaited_once()
    mock_journal.commit_transaction.assert_awaited_once_with(77)
    mock_journal.persist_flight_report.assert_awaited_once()
    mock_journal.mark_transaction_rolled_back.assert_not_called()


@pytest.mark.asyncio
async def test_runner_inyectado_define_output_aunque_el_resolver_apunte_a_otro_game(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """El config del runner manda sobre un resolver divergente para todo safeguard."""
    game_resolver = tmp_path / "SkyrimResolver"
    game_runner = tmp_path / "SkyrimRunner"
    (game_resolver / "Data").mkdir(parents=True)
    (game_runner / "Data").mkdir(parents=True)
    exe = tmp_path / "Pandora" / "Pandora.exe"
    exe.parent.mkdir()
    output_resolver = game_resolver.resolve() / "Pandora_Output"
    output_runner = game_runner.resolve() / "Pandora_Output"
    _escribir_output(output_resolver, "resolver-intacto")
    _escribir_output(output_runner, "bueno")

    resolver = MagicMock()
    resolver.get_skyrim_path = MagicMock(return_value=game_resolver)
    resolver.get_mo2_instance_data_root = MagicMock(return_value=None)
    resolver.get_pandora_exe = MagicMock(return_value=exe)
    resolver.get_skyrim_path_raw = MagicMock(return_value=game_resolver)

    async def _corre_y_falla() -> PandoraResult:
        _escribir_output(output_runner, "corrupto")
        return PandoraResult(success=False, return_code=1, stdout="", stderr="boom", duration_seconds=1.0)

    runner = MagicMock()
    runner.config = PandoraConfig(pandora_exe=exe, game_path=game_runner)
    runner.run_pandora = AsyncMock(side_effect=_corre_y_falla)
    svc = PandoraPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        path_resolver=resolver,
        pandora_runner=runner,
        preflight=_FakePreflight(_perm_report(PreflightStatus.GREEN, "Escritura verificada.")),  # type: ignore[arg-type]
        journal=mock_journal,
    )

    result = await svc.generate_animations()

    manifest = mock_journal.persist_action_manifest.await_args.args[0]
    assert svc._managed_output() == output_runner
    assert svc._permission_targets() == [output_runner]
    assert svc._rollback_output_dirs() == [output_runner]
    assert manifest.files_touched == [str(output_runner)]
    assert result["success"] is False
    assert _leer_output(output_runner) == "bueno"
    assert _leer_output(output_resolver) == "resolver-intacto"


@pytest.mark.asyncio
async def test_manifest_fail_closed_aborta_sin_correr_pandora(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """T-26 fail-closed: si el manifiesto no se puede persistir, Pandora NO corre —
    la caja negra no es opcional cuando el journal está cableado."""
    mock_journal.persist_action_manifest = AsyncMock(side_effect=RuntimeError("journal DB locked"))
    game = _crear_game(tmp_path)
    runner = _runner_returning(game)
    svc = _svc_with_journal(lock_manager, snapshot_manager, runner, mock_journal, game)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert result["reason"] == "ActionManifestFailed"
    runner.run_pandora.assert_not_awaited()  # no mutó
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(77)  # TX no queda PENDING
    mock_journal.commit_transaction.assert_not_called()
    # El lock se liberó pese al abort.
    assert await lock_manager.get_lock_info(BEHAVIOR_GRAPHS_RESOURCE_ID) is None


@pytest.mark.asyncio
async def test_sin_journal_no_emite_manifest_pero_corre(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Sin journal (callers legacy / tests), Pandora corre normal sin emitir la caja
    negra — el gating es por presencia del journal, no por path. En producción AMBOS
    paths (GUI y agente) lo cablean vía app_context (review Codex #318)."""
    game = _crear_game(tmp_path)
    runner = _runner_returning(game)
    svc = _make_service(lock_manager, snapshot_manager, runner, game)  # sin journal

    result = await svc.generate_animations()

    assert result["success"] is True
    runner.run_pandora.assert_awaited_once()


@pytest.mark.asyncio
async def test_flight_report_best_effort_no_rompe_el_exito(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """T-28 best-effort: un fallo al persistir el informe NO tumba un run exitoso."""
    mock_journal.persist_flight_report = AsyncMock(side_effect=RuntimeError("journal caído"))
    game = _crear_game(tmp_path)
    runner = _runner_returning(game)
    svc = _svc_with_journal(lock_manager, snapshot_manager, runner, mock_journal, game)

    with patch(
        "sky_claw.app.orchestrator.preview.flight_report.compose_flight_report_from_journal",
        AsyncMock(return_value=MagicMock()),
    ):
        result = await svc.generate_animations()

    assert result["success"] is True  # el informe no rompe el contrato
    mock_journal.commit_transaction.assert_awaited_once_with(77)


@pytest.mark.asyncio
async def test_fallo_de_ejecucion_marca_la_tx_rolled_back(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Un PandoraExecutionError tras emitir el manifiesto marca la TX rolled-back
    (no queda PENDING) y no commitea."""
    runner = MagicMock()
    runner.run_pandora = AsyncMock(side_effect=PandoraExecutionError("boom"))
    game = _crear_game(tmp_path)
    svc = _svc_with_journal(lock_manager, snapshot_manager, runner, mock_journal, game)

    result = await svc.generate_animations()

    assert result["success"] is False
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(77)
    mock_journal.commit_transaction.assert_not_called()


@pytest.mark.asyncio
async def test_cleanup_limpio_incierto_no_commitea_y_conserva_backup(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """El éxito del runner no tapa un descarte de backup no confirmado."""
    from sky_claw.local.tools._dir_rollback import DirectoryRollback

    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "previo")

    async def _corre_ok() -> PandoraResult:
        _escribir_output(salida, "nuevo")
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    async def _rechaza_discard(self: object, *, permitir_restore: bool) -> bool:
        del self, permitir_restore
        return False

    monkeypatch.setattr(DirectoryRollback, "_discard_backup", _rechaza_discard)
    svc = _svc_con_salida_real(
        lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_ok, journal=mock_journal
    )

    result = await svc.generate_animations()

    assert result["success"] is False
    assert list(salida.parent.glob(f"{salida.name}.rollback-*"))
    mock_journal.commit_transaction.assert_not_called()
    mock_journal.mark_transaction_rolled_back.assert_not_called()
    assert "sin restore confirmado; TX pendiente" in caplog.text
    assert "desenlace de la salida" in caplog.text
    assert "rollback de la salida" not in caplog.text
    assert "salida parcial sigue en disco" not in caplog.text


@pytest.mark.asyncio
async def test_resultado_non_zero_marca_la_tx_rolled_back(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Un PandoraResult con success=False (timeout/exit non-zero) también cierra
    la TX como rolled-back en vez de dejarla PENDING."""
    game = _crear_game(tmp_path)
    runner = _runner_returning(
        game, PandoraResult(success=False, return_code=-1, stdout="", stderr="timeout", duration_seconds=2.0)
    )
    svc = _svc_with_journal(lock_manager, snapshot_manager, runner, mock_journal, game)

    result = await svc.generate_animations()

    assert result["success"] is False
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(77)
    mock_journal.commit_transaction.assert_not_called()


@pytest.mark.asyncio
async def test_lock_contention_no_abre_transaccion(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """La emisión del manifiesto ocurre DENTRO del lock: si no se pudo tomar,
    el journal ni se toca."""
    await lock_manager.acquire_lock(BEHAVIOR_GRAPHS_RESOURCE_ID, "other-runner", ttl=30.0)
    game = _crear_game(tmp_path)
    runner = _runner_returning(game)
    svc = _svc_with_journal(lock_manager, snapshot_manager, runner, mock_journal, game)

    result = await svc.generate_animations()

    assert result["success"] is False
    mock_journal.begin_transaction.assert_not_called()
    mock_journal.mark_transaction_rolled_back.assert_not_called()


@pytest.mark.asyncio
async def test_manifest_rollback_falla_igual_devuelve_dict(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Si marcar la TX rolled-back falla tras el fallo del manifiesto, el servicio
    igual devuelve un dict serializable (no propaga — contrato T11)."""
    mock_journal.persist_action_manifest = AsyncMock(side_effect=RuntimeError("persist falló"))
    mock_journal.mark_transaction_rolled_back = AsyncMock(side_effect=OSError("journal DB locked"))
    game = _crear_game(tmp_path)
    runner = _runner_returning(game)
    svc = _svc_with_journal(lock_manager, snapshot_manager, runner, mock_journal, game)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert result["reason"] == "ActionManifestFailed"
    runner.run_pandora.assert_not_awaited()


class _LeaseLostLock:
    """Lock de frontera: en un clean-exit (el body no lanzó) ``__aexit__`` se comporta
    como una lease perdida — mismo contrato que ``SnapshotTransactionLock`` real (review
    Codex #318: el heartbeat pudo perder el lease DURANTE el run aunque el body haya
    terminado con éxito). ``snapshots=[]`` porque Pandora corre con snapshot diferido."""

    snapshots: list[object] = []

    def __init__(self, **_kwargs: object) -> None:
        pass

    async def __aenter__(self) -> _LeaseLostLock:
        return self

    async def assert_owned(self, **_kwargs: object) -> None:
        """La lease se pierde DURANTE el run: el chequeo previo a lanzar pasa."""

    async def __aexit__(self, exc_type: type[BaseException] | None, exc: object, tb: object) -> bool:
        if exc_type is None:
            raise LockLeaseLostError("lease perdida durante el run (simulado)")
        return False


@pytest.mark.asyncio
async def test_lease_perdida_devuelve_dict_y_deja_tx_pendiente(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Si el heartbeat pierde el lease en un clean-exit, devuelve un dict de
    error y deja la TX PENDING porque no hubo restore confirmado."""
    game = _crear_game(tmp_path)
    runner = _runner_returning(game)  # el run "termina con éxito" antes del __aexit__
    svc = _svc_with_journal(lock_manager, snapshot_manager, runner, mock_journal, game)

    with patch("sky_claw.local.tools.pandora_service.SnapshotTransactionLock", _LeaseLostLock):
        result = await svc.generate_animations()

    assert result["success"] is False
    assert "lease" in result["message"].lower()
    mock_journal.mark_transaction_rolled_back.assert_not_called()
    mock_journal.commit_transaction.assert_not_called()


@pytest.mark.asyncio
async def test_cancelacion_marca_rolled_back_y_propaga(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """La cancelación restaura bytes, cierra journal/lock y se propaga."""
    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "bueno")
    esperado = (salida / "meshes" / "actors" / "defaultmale.hkx").read_bytes()

    async def _corre_y_se_cancela() -> PandoraResult:
        _escribir_output(salida, "corrupto")
        raise asyncio.CancelledError

    svc = _svc_con_salida_real(
        lock_manager,
        snapshot_manager,
        game=game,
        exe=exe,
        corrida=_corre_y_se_cancela,
        journal=mock_journal,
    )

    with pytest.raises(asyncio.CancelledError):
        await svc.generate_animations()

    assert (salida / "meshes" / "actors" / "defaultmale.hkx").read_bytes() == esperado
    assert not list(salida.parent.glob(f"{salida.name}.rollback-*"))
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(77)
    mock_journal.commit_transaction.assert_not_called()
    assert await lock_manager.get_lock_info(BEHAVIOR_GRAPHS_RESOURCE_ID) is None


@pytest.mark.asyncio
async def test_cancelacion_en_primer_run_elimina_parcial_y_libera_recursos(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Sin output previo, cancelar elimina el parcial y no deja backup residual."""
    game, exe, salida = _rutas_de_salida(tmp_path)

    async def _corre_y_se_cancela() -> PandoraResult:
        _escribir_output(salida, "parcial")
        raise asyncio.CancelledError

    svc = _svc_con_salida_real(
        lock_manager,
        snapshot_manager,
        game=game,
        exe=exe,
        corrida=_corre_y_se_cancela,
        journal=mock_journal,
    )

    with pytest.raises(asyncio.CancelledError):
        await svc.generate_animations()

    assert not salida.exists()
    assert not list(salida.parent.glob(f"{salida.name}.rollback-*"))
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(77)
    mock_journal.commit_transaction.assert_not_called()
    assert await lock_manager.get_lock_info(BEHAVIOR_GRAPHS_RESOURCE_ID) is None


# =============================================================================
# U-04 — rollback REAL de la salida de Pandora (move-aside de ``Pandora_Output``).
#
# Cierra la mitad que #397 dejó abierta a propósito. La causa raíz es la MISMA que
# en Wrye Bash —los dos mecanismos de rollback del repo restauran sólo en la rama
# de excepción, y un ``PandoraResult(success=False)`` sale limpio del ``async
# with``—, pero la primitiva es distinta: Wrye Bash produce un archivo único
# (``target_files`` del lock) y Pandora un ÁRBOL de behavior graphs, así que acá va
# ``DirectoryRollback`` (move-aside O(1)), igual que DynDOLOD.
#
# Los tests usan archivos REALES en disco: contar llamadas a un mock probaría que
# se invocó el rollback, no que la salida volvió.
# =============================================================================


def _escribir_output(destino: pathlib.Path, contenido: str) -> None:
    """Materializa un árbol de salida de Pandora con contenido reconocible."""
    (destino / "meshes" / "actors").mkdir(parents=True, exist_ok=True)
    (destino / "meshes" / "actors" / "defaultmale.hkx").write_text(contenido, encoding="utf-8")


def _leer_output(destino: pathlib.Path) -> str:
    return (destino / "meshes" / "actors" / "defaultmale.hkx").read_text(encoding="utf-8")


def _svc_con_salida_real(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    *,
    game: pathlib.Path,
    exe: pathlib.Path,
    corrida: object,
    journal: AsyncMock | None = None,
) -> PandoraPipelineService:
    """Servicio con rutas REALES en disco y preflight verde inyectado.

    El runner es un mock cuyo ``run_pandora`` **escribe de verdad** en el árbol de
    salida antes de devolver/lanzar: es la única forma de afirmar que el rollback
    restauró byte a byte en vez de que simplemente se llamó.
    """
    from sky_claw.local.tools.pandora_runner import PandoraConfig

    runner = MagicMock()
    runner.config = PandoraConfig(pandora_exe=exe, game_path=game)
    runner.run_pandora = AsyncMock(side_effect=corrida)
    return PandoraPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        pandora_runner=runner,
        preflight=_FakePreflight(_perm_report(PreflightStatus.GREEN, "Escritura verificada.")),  # type: ignore[arg-type]
        journal=journal,
    )


def _rutas_de_salida(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    """``(game, exe, Pandora_Output administrado)`` con padres ya creados."""
    from sky_claw.local.tools.output_targets import PANDORA_OUTPUT_DIR

    game = tmp_path / "Skyrim"
    (game / "Data").mkdir(parents=True)
    exe = tmp_path / "Pandora" / "Pandora Behaviour Engine+.exe"
    exe.parent.mkdir(parents=True)
    return game, exe, game.resolve() / PANDORA_OUTPUT_DIR


@pytest.mark.asyncio
async def test_exit_cero_sin_output_en_primer_run_falla_y_no_commitea(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
) -> None:
    """Exit 0 sin artefacto no puede convertir el primer run en falso verde."""
    game, exe, salida = _rutas_de_salida(tmp_path)

    async def _corre_sin_output() -> PandoraResult:
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    svc = _svc_con_salida_real(
        lock_manager,
        snapshot_manager,
        game=game,
        exe=exe,
        corrida=_corre_sin_output,
        journal=mock_journal,
    )

    result = await svc.generate_animations()

    assert result["success"] is False
    assert "Pandora_Output" in result["message"]
    assert not salida.exists()
    mock_journal.commit_transaction.assert_not_called()
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(77)


@pytest.mark.asyncio
async def test_exit_cero_sin_output_restaurado_conserva_el_arbol_previo(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
) -> None:
    """Si Pandora no regenera, el move-aside previo vuelve byte a byte."""
    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "irremplazable")
    esperado = (salida / "meshes" / "actors" / "defaultmale.hkx").read_bytes()

    async def _corre_sin_output() -> PandoraResult:
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    svc = _svc_con_salida_real(
        lock_manager,
        snapshot_manager,
        game=game,
        exe=exe,
        corrida=_corre_sin_output,
        journal=mock_journal,
    )

    result = await svc.generate_animations()

    assert result["success"] is False
    assert (salida / "meshes" / "actors" / "defaultmale.hkx").read_bytes() == esperado
    mock_journal.commit_transaction.assert_not_called()
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(77)


@pytest.mark.asyncio
@pytest.mark.parametrize("forma", ["solo_directorios", "archivo_cero"])
async def test_exit_cero_rechaza_arbol_sin_archivo_regular_positivo_y_restaura(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
    forma: str,
) -> None:
    """Directorios vacíos y placeholders de 0 bytes no prueban generación."""
    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "irremplazable")
    esperado = (salida / "meshes" / "actors" / "defaultmale.hkx").read_bytes()

    async def _corre_output_invalido() -> PandoraResult:
        (salida / "nivel" / "profundo").mkdir(parents=True)
        if forma == "archivo_cero":
            (salida / "nivel" / "profundo" / "placeholder").write_bytes(b"")
        else:
            (salida / "otro_directorio").mkdir()
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    svc = _svc_con_salida_real(
        lock_manager,
        snapshot_manager,
        game=game,
        exe=exe,
        corrida=_corre_output_invalido,
        journal=mock_journal,
    )

    result = await svc.generate_animations()

    assert result["success"] is False
    assert (salida / "meshes" / "actors" / "defaultmale.hkx").read_bytes() == esperado
    mock_journal.commit_transaction.assert_not_called()
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(77)


@pytest.mark.asyncio
async def test_exit_cero_rechaza_pandora_output_que_es_archivo(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
) -> None:
    """El artefacto raíz sigue siendo un árbol, no un archivo suelto."""
    game, exe, salida = _rutas_de_salida(tmp_path)

    async def _corre_con_archivo_raiz() -> PandoraResult:
        salida.write_bytes(b"contenido")
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    svc = _svc_con_salida_real(
        lock_manager,
        snapshot_manager,
        game=game,
        exe=exe,
        corrida=_corre_con_archivo_raiz,
        journal=mock_journal,
    )

    result = await svc.generate_animations()

    assert result["success"] is False
    assert not salida.exists()
    mock_journal.commit_transaction.assert_not_called()
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(77)


@pytest.mark.asyncio
async def test_pandora_output_archivo_preexistente_falla_sin_moverlo_ni_ejecutar(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
) -> None:
    game, exe, salida = _rutas_de_salida(tmp_path)
    salida.write_bytes(b"irremplazable")
    corrida = AsyncMock(
        return_value=PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)
    )
    svc = _svc_con_salida_real(
        lock_manager, snapshot_manager, game=game, exe=exe, corrida=corrida, journal=mock_journal
    )

    result = await svc.generate_animations()

    assert result["success"] is False
    assert salida.read_bytes() == b"irremplazable"
    assert not list(salida.parent.glob(f"{salida.name}.rollback-*"))
    corrida.assert_not_awaited()
    mock_journal.commit_transaction.assert_not_called()


@pytest.mark.asyncio
@junction_guard
async def test_exit_cero_rechaza_junction_anidado_sin_atravesarlo_y_restaura(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
) -> None:
    """Un enlace en cualquier nivel invalida todo el árbol y no se recorre."""
    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "irremplazable")
    esperado = (salida / "meshes" / "actors" / "defaultmale.hkx").read_bytes()
    ajeno = tmp_path / "arbol_ajeno_anidado"
    _escribir_output(ajeno, "no tocar")

    async def _corre_con_junction_anidado() -> PandoraResult:
        salida.mkdir()
        (salida / "archivo_fisico").write_bytes(b"contenido")
        motivo = crear_junction(salida / "enlace_anidado", ajeno)
        assert motivo is None, motivo
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    svc = _svc_con_salida_real(
        lock_manager,
        snapshot_manager,
        game=game,
        exe=exe,
        corrida=_corre_con_junction_anidado,
        journal=mock_journal,
    )

    result = await svc.generate_animations()

    assert result["success"] is False
    assert (salida / "meshes" / "actors" / "defaultmale.hkx").read_bytes() == esperado
    assert _leer_output(ajeno) == "no tocar"
    mock_journal.commit_transaction.assert_not_called()
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(77)


@pytest.mark.asyncio
@junction_guard
async def test_primer_run_swap_tras_validacion_deja_tx_pendiente_y_no_toca_ajeno(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
) -> None:
    """El primer run también exige confirmar la identidad al cerrar el rollback."""
    from sky_claw.local.tools import pandora_service

    game, exe, salida = _rutas_de_salida(tmp_path)
    ajeno = tmp_path / "ajeno_final"
    _escribir_output(ajeno, "no tocar")
    desplazado = tmp_path / "output_generado_recovery"
    validacion_terminada = False
    intercambio_hecho = False

    async def _corre_ok() -> PandoraResult:
        _escribir_output(salida, "generado")
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    svc = _svc_con_salida_real(
        lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_ok, journal=mock_journal
    )
    validar_real = svc._validar_output_generado
    inspector_real = pandora_service.link_kind_and_identity_or_raise_with_retry

    def _validar_y_marcar(output: pathlib.Path) -> os.stat_result:
        nonlocal validacion_terminada
        identidad = validar_real(output)
        validacion_terminada = True
        return identidad

    def _swap_en_revalidacion_final(ruta: pathlib.Path) -> tuple[str | None, os.stat_result | None]:
        nonlocal intercambio_hecho
        if validacion_terminada and ruta == salida and not intercambio_hecho:
            intercambio_hecho = True
            salida.rename(desplazado)
            motivo = crear_junction(salida, ajeno)
            assert motivo is None, motivo
        return inspector_real(ruta)

    with (
        patch.object(svc, "_validar_output_generado", side_effect=_validar_y_marcar),
        patch(
            "sky_claw.local.tools.pandora_service.link_kind_and_identity_or_raise_with_retry",
            side_effect=_swap_en_revalidacion_final,
        ),
    ):
        result = await svc.generate_animations()

    assert intercambio_hecho is True
    assert result["success"] is False
    assert _leer_output(ajeno) == "no tocar"
    assert _leer_output(desplazado) == "generado"
    assert not list(salida.parent.glob(f"{salida.name}.rollback-*"))
    mock_journal.commit_transaction.assert_not_called()
    mock_journal.mark_transaction_rolled_back.assert_not_called()


@pytest.mark.asyncio
async def test_output_con_archivo_regular_positivo_commitea(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
) -> None:
    """No se congela una extensión: cualquier archivo físico positivo alcanza."""
    game, exe, salida = _rutas_de_salida(tmp_path)

    async def _corre_con_archivo() -> PandoraResult:
        (salida / "nivel" / "profundo").mkdir(parents=True)
        (salida / "nivel" / "profundo" / "artefacto_sin_extension").write_bytes(b"x")
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    svc = _svc_con_salida_real(
        lock_manager,
        snapshot_manager,
        game=game,
        exe=exe,
        corrida=_corre_con_archivo,
        journal=mock_journal,
    )

    with patch(
        "sky_claw.app.orchestrator.preview.flight_report.compose_flight_report_from_journal",
        AsyncMock(return_value=MagicMock()),
    ):
        result = await svc.generate_animations()

    assert result["success"] is True
    mock_journal.commit_transaction.assert_awaited_once_with(77)
    mock_journal.mark_transaction_rolled_back.assert_not_called()


@pytest.mark.asyncio
@symlink_guard
async def test_exit_cero_rechaza_output_enlazado_sin_atravesar_el_destino(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """Un enlace no es el árbol físico administrado y su destino queda intacto."""
    game, exe, salida = _rutas_de_salida(tmp_path)
    ajeno = tmp_path / "output_ajeno"
    _escribir_output(ajeno, "no tocar")

    async def _corre_con_enlace() -> PandoraResult:
        salida.symlink_to(ajeno, target_is_directory=True)
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    svc = _svc_con_salida_real(lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_con_enlace)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert not salida.exists() and not salida.is_symlink()
    assert _leer_output(ajeno) == "no tocar"


@pytest.mark.asyncio
@junction_guard
async def test_exit_cero_rechaza_output_junction_sin_atravesar_el_destino(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """El reparse point peligroso de Windows tampoco valida un output ajeno."""
    game, exe, salida = _rutas_de_salida(tmp_path)
    ajeno = tmp_path / "output_ajeno_junction"
    _escribir_output(ajeno, "no tocar junction")

    async def _corre_con_junction() -> PandoraResult:
        motivo = crear_junction(salida, ajeno)
        assert motivo is None, motivo
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    svc = _svc_con_salida_real(lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_con_junction)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert not salida.exists()
    assert _leer_output(ajeno) == "no tocar junction"


@pytest.mark.asyncio
async def test_fallo_restaura_bytes_y_no_toca_data_ni_el_directorio_del_exe(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Un fallo restaura el output exacto sin afectar Data ni el ejecutable."""
    game, exe, salida = _rutas_de_salida(tmp_path)
    data_canary = game / "Data" / "Skyrim.esm"
    data_canary.write_bytes(b"data-intocable\x00")
    exe.write_bytes(b"exe-intocable\x00")
    _escribir_output(salida, "bueno")
    esperado = (salida / "meshes" / "actors" / "defaultmale.hkx").read_bytes()

    async def _corre_y_falla() -> PandoraResult:
        _escribir_output(salida, "corrupto")  # parcial a medio escribir
        return PandoraResult(success=False, return_code=1, stdout="", stderr="boom", duration_seconds=1.0)

    svc = _svc_con_salida_real(lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_y_falla)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert result["return_code"] == 1  # el contrato del dict no cambia
    assert result["stderr"] == "boom"
    assert (salida / "meshes" / "actors" / "defaultmale.hkx").read_bytes() == esperado
    assert data_canary.read_bytes() == b"data-intocable\x00"
    assert exe.read_bytes() == b"exe-intocable\x00"


@pytest.mark.asyncio
async def test_timeout_restaura_la_salida_previa(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """El otro modo de fallo del ítem: ``PandoraTimeoutError`` (U-10) ya elevaba,
    así que con el move-aside cableado restaura sin código dedicado."""
    from sky_claw.local.tools.pandora_runner import PandoraTimeoutError

    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "bueno")

    async def _corre_y_cuelga() -> PandoraResult:
        _escribir_output(salida, "corrupto")
        raise PandoraTimeoutError(300.0)

    svc = _svc_con_salida_real(lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_y_cuelga)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert _leer_output(salida) == "bueno"


@pytest.mark.asyncio
async def test_exito_conserva_la_salida_nueva_y_descarta_el_backup(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """El camino feliz no debe revertir nada ni dejar backups huérfanos ocupando
    disco (los behavior graphs pesan)."""
    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "viejo")

    async def _corre_ok() -> PandoraResult:
        _escribir_output(salida, "nuevo")
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    svc = _svc_con_salida_real(lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_ok)

    result = await svc.generate_animations()

    assert result["success"] is True
    assert _leer_output(salida) == "nuevo"
    assert not list(salida.parent.glob(f"{salida.name}.rollback-*")), "quedó un backup huérfano"


@pytest.mark.asyncio
async def test_primer_run_fallido_elimina_la_salida_parcial(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Sin salida previa, el move-aside igual revierte: borra el parcial.

    Es donde ``DirectoryRollback`` es ESTRICTAMENTE mejor que el snapshot del lock
    —la limitación aceptada de Wrye Bash en #397 (``file_path.exists()`` gatea el
    snapshot, así que un primer run fallido deja el parcial)— porque "volver al
    estado previo" cuando el estado previo era "no existía" es borrarlo, y eso no
    necesita backup.
    """
    game, exe, salida = _rutas_de_salida(tmp_path)  # sin Pandora_Output previo

    async def _corre_y_falla() -> PandoraResult:
        _escribir_output(salida, "parcial")
        return PandoraResult(success=False, return_code=2, stdout="", stderr="crash", duration_seconds=1.0)

    svc = _svc_con_salida_real(lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_y_falla)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert not salida.exists(), f"el parcial de {salida} quedó en disco"


@pytest.mark.asyncio
async def test_el_rollback_no_toca_el_data_del_juego_ni_el_dir_del_exe(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """La restricción de seguridad del mecanismo, afirmada end-to-end.

    ``DirectoryRollback`` RENOMBRA el directorio entero aparte. Eso sólo es correcto
    sobre un dir que la herramienta regenera por completo. El ``Data`` del juego
    contiene TODO el setup de mods del usuario y ``exe.parent`` contiene el
    ejecutable que está por correr: un move-aside ahí destruiría estado que Pandora
    no produjo, y sería un remedio peor que la enfermedad que U-04 describe.

    **Se observa DURANTE el run, no después.** Un move-aside indebido va y vuelve
    —renombra al entrar, restaura al fallar—, así que mirar el disco al final lo
    taparía por completo: verificado simulando la regresión (devolver Data y el dir
    del exe como revertibles) contra la versión que sólo miraba el estado final,
    y pasaba igual. El único instante en que el daño es visible es mientras Pandora
    corre, que además es exactamente cuando importa: si el ``Data`` está renombrado
    ahí, la herramienta lee un juego sin mods.
    """
    game, exe, salida = _rutas_de_salida(tmp_path)
    (game / "Data" / "Skyrim.esm").write_text("master intocable", encoding="utf-8")
    exe.write_text("exe intocable", encoding="utf-8")
    durante: dict[str, bool] = {}

    async def _corre_y_falla() -> PandoraResult:
        durante["data_en_su_lugar"] = (game / "Data" / "Skyrim.esm").exists()
        durante["exe_en_su_lugar"] = exe.exists()
        _escribir_output(salida, "corrupto")
        return PandoraResult(success=False, return_code=1, stdout="", stderr="boom", duration_seconds=1.0)

    svc = _svc_con_salida_real(lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_y_falla)

    await svc.generate_animations()

    assert durante["data_en_su_lugar"], "el Data del juego fue movido aparte mientras Pandora corría"
    assert durante["exe_en_su_lugar"], "el dir del exe fue movido aparte mientras Pandora corría"
    assert (game / "Data" / "Skyrim.esm").read_text(encoding="utf-8") == "master intocable"
    assert exe.read_text(encoding="utf-8") == "exe intocable"
    # Secundario: un restore fallido dejaría el backup huérfano a la vista.
    assert not list(tmp_path.rglob("Data.rollback-*"))
    assert not list(tmp_path.rglob("Pandora.rollback-*"))


@pytest.mark.asyncio
async def test_restore_fallido_deja_la_tx_pendiente(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
) -> None:
    """Si el restore falla (disco lleno), la TX NO puede cerrarse como revertida.

    ``DirectoryRollback`` se traga el ``OSError`` del restore para no enmascarar la
    excepción del body y lo expone vía ``rollback_completed=False``. Marcar la TX
    ``rolled_back`` igual escondería del recovery manual una salida parcial que
    sigue en disco — el mismo P1 que Codex encontró en #397.
    """
    from sky_claw.local.tools._dir_rollback import DirectoryRollback

    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "bueno")

    async def _corre_y_falla() -> PandoraResult:
        return PandoraResult(success=False, return_code=1, stdout="", stderr="boom", duration_seconds=1.0)

    svc = _svc_con_salida_real(
        lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_y_falla, journal=mock_journal
    )

    with patch.object(DirectoryRollback, "_restore_backup", AsyncMock(side_effect=OSError("No space left on device"))):
        result = await svc.generate_animations()

    assert result["success"] is False
    mock_journal.commit_transaction.assert_not_called()
    mock_journal.mark_transaction_rolled_back.assert_not_called()  # queda PENDING, a la vista


@pytest.mark.asyncio
async def test_fallo_con_journal_cierra_la_tx_tras_un_rollback_honesto(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
) -> None:
    """El hermano del test anterior: con el rollback COMPLETADO, la TX sí se cierra."""
    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "bueno")

    async def _corre_y_falla() -> PandoraResult:
        _escribir_output(salida, "corrupto")
        return PandoraResult(success=False, return_code=1, stdout="", stderr="boom", duration_seconds=1.0)

    svc = _svc_con_salida_real(
        lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_y_falla, journal=mock_journal
    )

    result = await svc.generate_animations()

    assert result["success"] is False
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(77)
    mock_journal.commit_transaction.assert_not_called()
    assert _leer_output(salida) == "bueno"


@pytest.mark.asyncio
async def test_exito_no_toca_el_directorio_del_exe(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Un run exitoso reemplaza sólo el output explícito bajo el juego."""
    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "viejo")
    exe.write_bytes(b"exe-intocable")

    async def _corre_ok() -> PandoraResult:
        _escribir_output(salida, "nuevo")
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    svc = _svc_con_salida_real(lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_ok)

    result = await svc.generate_animations()

    assert result["success"] is True
    assert _leer_output(salida) == "nuevo"
    assert exe.read_bytes() == b"exe-intocable"


@pytest.mark.asyncio
async def test_lease_perdida_tras_run_exitoso_deja_la_tx_pendiente(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
) -> None:
    """Un teardown fallido tras un run exitoso deja la TX pendiente.

    Al perder la lease no se puede afirmar que el output nuevo sea nuestro ni que
    se haya restaurado el estado previo. ``rollback_completed=False`` significa
    justamente que no hay restore confirmado: cerrar como ROLLED_BACK mentiría.
    """
    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "viejo")

    async def _corre_ok() -> PandoraResult:
        _escribir_output(salida, "nuevo")
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    svc = _svc_con_salida_real(
        lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_ok, journal=mock_journal
    )

    with patch("sky_claw.local.tools.pandora_service.SnapshotTransactionLock", _LeaseLostLock):
        result = await svc.generate_animations()

    assert result["success"] is False  # la exclusividad no estuvo garantizada
    mock_journal.mark_transaction_rolled_back.assert_not_called()  # queda PENDING
    mock_journal.commit_transaction.assert_not_called()
    assert _leer_output(salida) == "nuevo", "no había restore que hacer; nada debió revertirse"


@pytest.mark.asyncio
async def test_cancelacion_post_stack_pre_commit_deja_tx_pendiente_y_libera_lock(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
) -> None:
    """Cancelar el commit no convierte un output aplicado en rollback ficticio."""
    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "viejo")

    async def _corre_ok() -> PandoraResult:
        _escribir_output(salida, "nuevo")
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    mock_journal.commit_transaction.side_effect = asyncio.CancelledError
    svc = _svc_con_salida_real(
        lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_ok, journal=mock_journal
    )

    with pytest.raises(asyncio.CancelledError):
        await svc.generate_animations()

    assert _leer_output(salida) == "nuevo"
    mock_journal.commit_transaction.assert_awaited_once_with(77)
    mock_journal.mark_transaction_rolled_back.assert_not_called()
    assert await lock_manager.get_lock_info(BEHAVIOR_GRAPHS_RESOURCE_ID) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("restore_falla", [False, True], ids=["restore_confirmado", "restore_fallido"])
async def test_cancelacion_durante_move_aside_refleja_el_undo_en_journal(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
    restore_falla: bool,
) -> None:
    """El journal observa el undo aunque ``__aenter__`` no haya completado."""
    import threading

    from sky_claw.local.tools import _dir_rollback
    from sky_claw.local.tools._dir_rollback import DirectoryRollback

    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "previo")
    runner = AsyncMock()
    svc = _svc_con_salida_real(lock_manager, snapshot_manager, game=game, exe=exe, corrida=runner, journal=mock_journal)

    rename_real = type(salida).rename
    rename_empezo = threading.Event()
    permitir_move = threading.Event()
    capturados: list[DirectoryRollback] = []

    class _RollbackCapturado(DirectoryRollback):
        def __init__(
            self,
            target_dir: pathlib.Path,
            *,
            enabled: bool = True,
            should_rollback: Callable[[], bool] | None = None,
            validate_final_target: Callable[[], bool] | None = None,
        ) -> None:
            super().__init__(
                target_dir,
                enabled=enabled,
                should_rollback=should_rollback,
                validate_final_target=validate_final_target,
            )
            capturados.append(self)

    def _rename_controlado(self: pathlib.Path, dst: pathlib.Path) -> pathlib.Path:
        if self == salida:
            rename_empezo.set()
            assert permitir_move.wait(5.0), "el test no liberó el move-aside"
            return rename_real(self, dst)
        if restore_falla and self.name.startswith(f"{salida.name}.rollback-") and dst == salida:
            raise PermissionError("restore bloqueado persistentemente")
        return rename_real(self, dst)

    with (
        patch("sky_claw.local.tools.pandora_service.DirectoryRollback", _RollbackCapturado),
        patch.object(type(salida), "rename", _rename_controlado),
        patch.object(_dir_rollback, "_FS_BACKOFF_SECONDS", 0.0),
    ):
        task = asyncio.create_task(svc.generate_animations())
        assert await asyncio.to_thread(rename_empezo.wait, 5.0), "el move-aside nunca arrancó"
        task.cancel()
        permitir_move.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)

    assert len(capturados) == 1
    assert capturados[0].rollback_completed is (not restore_falla)
    assert runner.await_count == 0
    backups = list(salida.parent.glob(f"{salida.name}.rollback-*"))
    if restore_falla:
        assert not salida.exists()
        assert len(backups) == 1
        mock_journal.mark_transaction_rolled_back.assert_not_called()
    else:
        assert _leer_output(salida) == "previo"
        assert not backups
        mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(77)
    mock_journal.commit_transaction.assert_not_called()
    assert not _dir_rollback._background_tasks
    assert await lock_manager.get_lock_info(BEHAVIOR_GRAPHS_RESOURCE_ID) is None


@pytest.mark.asyncio
async def test_preflight_de_rollback_falla_sin_mutar_y_cierra_journal(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
) -> None:
    """Un rechazo link-aware anterior al rename no deja una TX pendiente ficticia."""
    from sky_claw.local.tools import _dir_rollback

    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "intacto")
    runner = AsyncMock()
    svc = _svc_con_salida_real(lock_manager, snapshot_manager, game=game, exe=exe, corrida=runner, journal=mock_journal)

    with patch.object(
        _dir_rollback,
        "link_kind_and_identity_or_raise",
        return_value=("symlink", salida.lstat()),
    ):
        result = await svc.generate_animations()

    assert result["success"] is False
    assert _leer_output(salida) == "intacto"
    assert not list(salida.parent.glob(f"{salida.name}.rollback-*"))
    assert runner.await_count == 0
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(77)
    mock_journal.commit_transaction.assert_not_called()


@pytest.mark.asyncio
@junction_guard
async def test_swap_del_padre_durante_scandir_no_acepta_arbol_ajeno(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    mock_journal: AsyncMock,
) -> None:
    """La identidad capturada impide validar hijos a través de un padre reemplazado."""
    from sky_claw.local.tools import pandora_service

    game, exe, salida = _rutas_de_salida(tmp_path)
    _escribir_output(salida, "previo")
    esperado = _leer_output(salida)
    ajeno = tmp_path / "ajeno"
    _escribir_output(ajeno, "no tocar")
    desplazado = tmp_path / "output_inspeccionado"

    async def _corre_ok() -> PandoraResult:
        _escribir_output(salida, "generado")
        return PandoraResult(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)

    scandir_real = os.scandir
    inspector_real = pandora_service.link_kind_and_identity_or_raise_with_retry
    intercambio_hecho = False
    inspecciones_descendientes_tras_swap: list[pathlib.Path] = []

    class _EntradaControlada:
        def __init__(self, entrada: os.DirEntry[str]) -> None:
            self._entrada = entrada

        def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
            return self._entrada.stat(follow_symlinks=follow_symlinks)

        def inode(self) -> int:
            return self._entrada.inode()

        @property
        def name(self) -> str:
            nonlocal intercambio_hecho
            if not intercambio_hecho:
                intercambio_hecho = True
                salida.rename(desplazado)
                motivo = crear_junction(salida, ajeno)
                assert motivo is None, motivo
            return self._entrada.name

    class _ScandirControlado:
        def __init__(self, ruta: pathlib.Path) -> None:
            self._real = scandir_real(ruta)

        def __enter__(self) -> _ScandirControlado:
            self._real.__enter__()
            return self

        def __exit__(self, *args: object) -> None:
            self._real.__exit__(*args)

        def __iter__(self) -> _ScandirControlado:
            return self

        def __next__(self) -> _EntradaControlada:
            return _EntradaControlada(next(self._real))

    def _scandir_intercambiado(ruta: os.PathLike[str] | str) -> object:
        if pathlib.Path(ruta) == salida and not intercambio_hecho:
            return _ScandirControlado(salida)
        return scandir_real(ruta)

    def _inspector_instrumentado(ruta: pathlib.Path) -> tuple[str | None, os.stat_result | None]:
        if intercambio_hecho and ruta != salida and ruta.is_relative_to(salida):
            inspecciones_descendientes_tras_swap.append(ruta)
        return inspector_real(ruta)

    svc = _svc_con_salida_real(
        lock_manager, snapshot_manager, game=game, exe=exe, corrida=_corre_ok, journal=mock_journal
    )
    with (
        patch("sky_claw.local.tools.pandora_service.os.scandir", side_effect=_scandir_intercambiado),
        patch(
            "sky_claw.local.tools.pandora_service.link_kind_and_identity_or_raise_with_retry",
            side_effect=_inspector_instrumentado,
        ),
    ):
        result = await svc.generate_animations()

    assert intercambio_hecho is True
    assert inspecciones_descendientes_tras_swap == []
    assert result["success"] is False
    assert _leer_output(salida) == esperado
    assert _leer_output(ajeno) == "no tocar"
    mock_journal.commit_transaction.assert_not_called()


# --------------------------------------------------------------------------- #
# La lista de mods activos de Pandora vive DENTRO de la salida
#
# Rig del 15/12/2026: ``Pandora_Output/Pandora_Engine/ActiveMods.json`` es lo único
# que mantiene apagado un mod que el usuario desactivó; sin ese archivo Pandora 5
# activa todos los mods que encuentra. El move-aside aparta la salida entera, así
# que el servicio siembra la lista en la salida nueva antes de correr Pandora. Esa
# siembra NO cuenta como salida generada: si Pandora no escribe nada más, la
# corrida falla y vuelve la generación anterior.
# --------------------------------------------------------------------------- #

_CACHE = pathlib.Path("Pandora_Engine") / "ActiveMods.json"
_LISTA = '[{"code": "mimod", "active": false, "priority": 1}]'


def _salida_previa_con_lista(game: pathlib.Path) -> pathlib.Path:
    salida = game.resolve() / "Pandora_Output"
    _escribir_output(salida, "anterior")
    (salida / _CACHE).parent.mkdir(parents=True)
    (salida / _CACHE).write_text(_LISTA, encoding="utf-8")
    return salida


@pytest.mark.asyncio
async def test_la_lista_de_mods_activos_se_siembra_en_la_salida_nueva(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    game = _crear_game(tmp_path)
    salida = _salida_previa_con_lista(game)
    visto: dict[str, object] = {}
    runner = _runner_returning(game)
    escribir = runner.run_pandora.side_effect

    async def _run() -> PandoraResult:
        cache = salida / _CACHE
        visto["lista"] = cache.read_text(encoding="utf-8") if cache.exists() else None
        visto["hkx_anterior"] = (salida / "meshes" / "actors" / "defaultmale.hkx").exists()
        return await escribir()

    runner.run_pandora = AsyncMock(side_effect=_run)
    svc = _make_service(lock_manager, snapshot_manager, runner, game)

    result = await svc.generate_animations()

    assert result["success"] is True
    assert visto == {"lista": _LISTA, "hkx_anterior": False}


@pytest.mark.asyncio
async def test_primer_run_no_siembra_nada(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    game = _crear_game(tmp_path)
    salida = game.resolve() / "Pandora_Output"
    visto: dict[str, object] = {}
    runner = _runner_returning(game)
    escribir = runner.run_pandora.side_effect

    async def _run() -> PandoraResult:
        visto["salida_existe"] = salida.exists()
        return await escribir()

    runner.run_pandora = AsyncMock(side_effect=_run)
    svc = _make_service(lock_manager, snapshot_manager, runner, game)

    result = await svc.generate_animations()

    assert result["success"] is True
    assert visto["salida_existe"] is False


@pytest.mark.asyncio
async def test_la_lista_sembrada_no_cuenta_como_salida_generada(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Pandora "termina bien" sin escribir nada: no es éxito y vuelve lo anterior."""
    game = _crear_game(tmp_path)
    salida = _salida_previa_con_lista(game)
    runner = MagicMock()
    runner.run_pandora = AsyncMock(
        return_value=PandoraResult(success=True, return_code=0, stdout="", stderr="", duration_seconds=0.1)
    )
    svc = _make_service(lock_manager, snapshot_manager, runner, game)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert _leer_output(salida) == "anterior"
    assert (salida / _CACHE).read_text(encoding="utf-8") == _LISTA


@pytest.mark.skipif(not puede_crear_symlinks(), reason="este proceso no puede crear symlinks")
@pytest.mark.asyncio
async def test_una_lista_enlazada_en_el_backup_frena_la_corrida_y_restaura(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Revisión adversarial #1215: correr sin la lista activaría los mods que el usuario
    apagó y, al descartar el backup, la selección se perdería. Fail-closed."""
    game = _crear_game(tmp_path)
    salida = game.resolve() / "Pandora_Output"
    _escribir_output(salida, "anterior")
    (salida / _CACHE).parent.mkdir(parents=True)
    ajeno = tmp_path / "ajeno.json"
    ajeno.write_text(_LISTA, encoding="utf-8")
    (salida / _CACHE).symlink_to(ajeno)
    runner = _runner_returning(game)
    svc = _make_service(lock_manager, snapshot_manager, runner, game)

    result = await svc.generate_animations()

    assert result["success"] is False
    runner.run_pandora.assert_not_awaited()
    assert _leer_output(salida) == "anterior"
    assert (salida / _CACHE).is_symlink()


@pytest.mark.asyncio
async def test_generate_animations_lista_ilegible_frena_la_corrida_y_restaura(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Revisión adversarial #1215: la lista existe pero no se puede copiar (acá, es una
    carpeta). Antes se corría igual y se perdía la selección de mods apagados."""
    game = _crear_game(tmp_path)
    salida = game.resolve() / "Pandora_Output"
    _escribir_output(salida, "anterior")
    (salida / _CACHE).mkdir(parents=True)
    runner = _runner_returning(game)
    svc = _make_service(lock_manager, snapshot_manager, runner, game)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert "ActiveMods.json" in result["message"]
    runner.run_pandora.assert_not_awaited()
    assert _leer_output(salida) == "anterior"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "archivos",
    [
        {"Engine.log": "INFO : Pandora Mod 1 : Pandora Base"},
        {"Engine.log": "INFO", "Pandora_Engine/PreviousOutput.txt": "x", "Pandora_Engine/ActiveMods.json": "[]"},
    ],
    ids=["solo_engine_log", "solo_contabilidad_de_pandora"],
)
async def test_generate_animations_sin_animaciones_no_es_exito_y_restaura(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    archivos: dict[str, str],
) -> None:
    """Revisión adversarial #1215: Pandora 5 siempre deja ``Engine.log`` (y su
    contabilidad) en la salida; eso no prueba que haya generado animaciones. Antes
    contaba como salida válida y se descartaba la generación anterior."""
    game = _crear_game(tmp_path)
    salida = game.resolve() / "Pandora_Output"
    _escribir_output(salida, "anterior")

    async def _run() -> PandoraResult:
        for relativa, texto in archivos.items():
            (salida / relativa).parent.mkdir(parents=True, exist_ok=True)
            (salida / relativa).write_text(texto, encoding="utf-8")
        return PandoraResult(success=True, return_code=0, stdout="", stderr="", duration_seconds=0.1)

    runner = MagicMock()
    runner.run_pandora = AsyncMock(side_effect=_run)
    svc = _make_service(lock_manager, snapshot_manager, runner, game)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert _leer_output(salida) == "anterior"


@pytest.mark.asyncio
async def test_generate_animations_lease_perdida_antes_de_lanzar_no_lanza(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Revisión adversarial #1215: los hermanos (DynDOLOD, Grass Cache, LOOT) verifican
    la lease justo antes de mutar; Pandora no lo hacía y corría sin exclusividad."""
    game = _crear_game(tmp_path)
    salida = game.resolve() / "Pandora_Output"
    _escribir_output(salida, "anterior")
    runner = _runner_returning(game)
    svc = _make_service(lock_manager, snapshot_manager, runner, game)

    with patch(
        "sky_claw.app.db.locks.SnapshotTransactionLock.assert_owned",
        AsyncMock(side_effect=LockLeaseLostError("lease perdida antes de lanzar (simulado)")),
    ):
        result = await svc.generate_animations()

    assert result["success"] is False
    runner.run_pandora.assert_not_awaited()
    assert _leer_output(salida) == "anterior"


@pytest.mark.asyncio
async def test_generate_animations_exito_con_settings_sin_restaurar_no_commitea_la_tx(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """CodeRabbit #1215: Pandora generó salida válida pero ``Settings.json`` no volvió a
    su estado previo. La salida y el aviso se conservan; la TX no se commitea."""
    game = _crear_game(tmp_path)
    runner = _runner_returning(game)
    escribir = runner.run_pandora.side_effect
    aviso = "No se pudo devolver Settings.json a su estado previo (simulado)"

    async def _run() -> PandoraResult:
        resultado = await escribir()
        runner.aviso_de_settings = aviso
        return resultado

    runner.run_pandora = AsyncMock(side_effect=_run)
    svc = _svc_with_journal(lock_manager, snapshot_manager, runner, mock_journal, game)

    resultado = await svc.generate_animations()

    mock_journal.commit_transaction.assert_not_called()
    mock_journal.mark_transaction_rolled_back.assert_not_called()
    assert _leer_output(game.resolve() / "Pandora_Output") == "generado"
    # H-3: la corrida salió bien, pero el historial no la registró y el operador tiene que enterarse.
    assert resultado["success"] is True
    assert resultado["message"] == ""
    assert aviso in resultado["aviso_historial"]
    assert "historial" in resultado["aviso_historial"]
    texto, tipo = summarize_ritual_result("pandora", resultado)
    assert tipo == "warning"
    assert aviso in texto


@pytest.mark.asyncio
async def test_generate_animations_settings_sin_restaurar_deja_la_tx_pendiente(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Revisión adversarial #1215: si el runner no pudo devolver ``Settings.json`` a su
    estado previo, el journal no puede afirmar un rollback completo."""
    game = _crear_game(tmp_path)
    runner = _runner_returning(game)
    aviso = "No se pudo devolver Settings.json a su estado previo (simulado)"

    async def _falla() -> PandoraResult:
        runner.aviso_de_settings = aviso
        raise PandoraExecutionError("timeout simulado")

    runner.run_pandora = AsyncMock(side_effect=_falla)
    svc = _svc_with_journal(lock_manager, snapshot_manager, runner, mock_journal, game)

    result = await svc.generate_animations()

    assert result["success"] is False
    assert aviso in result["message"]
    mock_journal.mark_transaction_rolled_back.assert_not_called()


class _LockConLeasePerdida(_LeaseLostLock):
    """Como ``_LeaseLostLock``, pero además expone ``lease_lost`` como el lock real."""

    lease_lost = True


@pytest.mark.asyncio
async def test_generate_animations_con_lease_perdida_veta_restaurar_settings(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
) -> None:
    """Hallazgo CodeRabbit #1215: el Settings.json de Pandora es hermano del move-aside
    y sigue su MISMO veto de lease. Fuera de la corrida el veto queda limpio."""
    from sky_claw.local.tools.pandora_runner import VETO_DE_RESTAURAR_SETTINGS

    game = _crear_game(tmp_path)
    runner = _runner_returning(game)
    escribir = runner.run_pandora.side_effect
    visto: dict[str, object] = {}

    async def _run() -> PandoraResult:
        veto = VETO_DE_RESTAURAR_SETTINGS.get()
        visto["restaura"] = None if veto is None else veto()
        return await escribir()

    runner.run_pandora = AsyncMock(side_effect=_run)
    svc = _make_service(lock_manager, snapshot_manager, runner, game)

    with patch("sky_claw.local.tools.pandora_service.SnapshotTransactionLock", _LockConLeasePerdida):
        await svc.generate_animations()

    assert visto["restaura"] is False
    assert VETO_DE_RESTAURAR_SETTINGS.get() is None
