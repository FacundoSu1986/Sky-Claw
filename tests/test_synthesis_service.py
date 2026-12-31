"""Tests for SynthesisPipelineService.

Sprint 2 (Fase 2): Validates the extracted synthesis service using
SnapshotTransactionLock for transactional protection, event bus
integration, and proper journal lifecycle.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.core.event_bus import CoreEventBus, Event
from sky_claw.app.db.locks import (
    DistributedLockManager,
)
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.local.tools.synthesis_runner import (
    SynthesisExecutionError,
    SynthesisResult,
    SynthesisRunner,
)
from sky_claw.local.tools.synthesis_service import SynthesisPipelineService
from sky_claw.local.validators.preflight import (
    PreflightCheck,
    PreflightReport,
    PreflightStatus,
)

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


@pytest.fixture
def mock_journal() -> AsyncMock:
    journal = AsyncMock()
    journal.begin_transaction = AsyncMock(return_value=1)
    journal.commit_transaction = AsyncMock()
    journal.mark_transaction_rolled_back = AsyncMock()
    return journal


@pytest.fixture
def mock_path_resolver(tmp_path: pathlib.Path) -> MagicMock:
    resolver = MagicMock()
    game_path = tmp_path / "Skyrim"
    data_dir = game_path / "Data"
    data_dir.mkdir(parents=True)
    (data_dir / "Skyrim.esm").write_bytes(b"TES4" + b"\x00" * 128)
    mo2_path = tmp_path / "MO2"
    overwrite = mo2_path / "overwrite"
    overwrite.mkdir(parents=True)
    profile_dir = mo2_path / "profiles" / "Default"
    profile_dir.mkdir(parents=True)
    (profile_dir / "loadorder.txt").write_text("Skyrim.esm\n", encoding="utf-8")
    (profile_dir / "plugins.txt").write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n", encoding="utf-8")
    (profile_dir / "modlist.txt").write_text("", encoding="utf-8")
    patch_path = data_dir / "Bashed Patch, 0.esp"
    patch_path.write_bytes(b"TES4" + bytes(64))
    from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto, clave_de_testigo
    from sky_claw.local.tools.wrye_bash_asistida import TestigoPrevio, huella_de_contexto
    from sky_claw.local.tools.wrye_bash_service import _verificar_con_almacen

    almacen = almacen_por_defecto()
    clave = clave_de_testigo(plugins_txt=profile_dir / "plugins.txt", destino_data=patch_path)
    almacen.guardar(
        clave,
        TestigoPrevio(existia=False, sha256=None),
        huella_contexto=huella_de_contexto(profile_dir / "plugins.txt"),
    )
    _verificar_con_almacen(
        artefacto=patch_path,
        plugins_txt=profile_dir / "plugins.txt",
        destino_data=patch_path,
        testigo_previo=None,
        almacen=almacen,
    )
    synthesis_exe = tmp_path / "Synthesis.exe"
    synthesis_exe.touch()
    patchers = [
        {
            "$type": "Synthesis.Bethesda.Execution.Settings.GithubPatcherSettings, Synthesis.Bethesda.Execution",
            "ID": f"id-{name}",
            "Nickname": name,
            "On": True,
            "RemoteRepoPath": f"https://example.invalid/{name}",
        }
        for name in ("patcher_a", "patcher_b")
    ]
    (tmp_path / "PipelineSettings.json").write_text(
        json.dumps(
            {
                "Version": 2,
                "Profiles": [
                    {
                        "Nickname": "Default",
                        "ID": "profile-default",
                        "TargetRelease": "SkyrimSE",
                        "Groups": [{"On": True, "Name": "Synthesis", "Patchers": patchers}],
                        "SplitIfMaxMastersExceeded": True,
                        "UpdateLoadOrderAfterRun": True,
                    }
                ],
                "WorkingDirectory": str(tmp_path),
            }
        ),
        encoding="utf-8",
    )

    resolver.get_skyrim_path = MagicMock(return_value=game_path)
    resolver.get_mo2_path = MagicMock(return_value=mo2_path)
    resolver.get_active_profile = MagicMock(return_value="Default")
    # Raíz de datos para los consumers migrados (layout portable en tests:
    # install == data) y mods/ consistente con el output esperado.
    resolver.get_mo2_instance_data_root = MagicMock(return_value=mo2_path)
    resolver.get_mo2_mods_path = MagicMock(return_value=mo2_path / "mods")
    resolver.get_synthesis_exe = MagicMock(return_value=synthesis_exe)
    return resolver


@pytest.fixture
async def event_bus() -> CoreEventBus:
    bus = CoreEventBus()
    await bus.start()
    yield bus  # type: ignore[misc]
    await bus.stop()


@pytest.fixture
def synthesis_service(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> SynthesisPipelineService:
    return SynthesisPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        journal=mock_journal,
        path_resolver=mock_path_resolver,
        event_bus=event_bus,
        pipeline_config_path=tmp_path / "nonexistent_pipeline.json",
        synthesis_settings_path=tmp_path / "PipelineSettings.json",
    )


def _make_success_result(output_esp: pathlib.Path) -> SynthesisResult:
    """Helper to build a successful SynthesisResult."""
    return SynthesisResult(
        success=True,
        output_esp=output_esp,
        return_code=0,
        stdout="OK",
        stderr="",
        patchers_executed=["patcher_a", "patcher_b"],
        errors=[],
    )


def _make_failure_result() -> SynthesisResult:
    """Helper to build a failed SynthesisResult."""
    return SynthesisResult(
        success=False,
        output_esp=None,
        return_code=1,
        stdout="",
        stderr="Patcher failed",
        patchers_executed=[],
        errors=["Patcher execution error"],
    )


# =============================================================================
# T1: Happy path
# =============================================================================


@pytest.mark.asyncio
async def test_happy_path_pipeline_succeeds(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Pipeline runs successfully, journal committed, events published."""
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output_esp.touch()

    result = _make_success_result(output_esp)

    with (
        patch.object(SynthesisRunner, "run_pipeline", new_callable=AsyncMock, return_value=result),
        patch.object(
            SynthesisRunner,
            "validate_synthesis_esp",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a", "patcher_b"])

    assert out["success"] is True
    assert out["patchers_executed"] == ["patcher_a", "patcher_b"]
    assert isinstance(out["output_esp"], str)
    mock_journal.begin_transaction.assert_awaited_once()
    mock_journal.commit_transaction.assert_awaited_once_with(1)
    mock_journal.mark_transaction_rolled_back.assert_not_awaited()


# =============================================================================
# T2: Pipeline fails — automatic rollback
# =============================================================================


@pytest.mark.asyncio
async def test_pipeline_failure_triggers_rollback(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """On pipeline failure, ESP is restored and journal rolled back."""
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    original_content = b"original ESP content"
    output_esp.write_bytes(original_content)

    async def _corrupting_pipeline(*args: object, **kwargs: object) -> SynthesisResult:
        """Simulate a pipeline that corrupts the file before failing."""
        output_esp.write_bytes(b"CORRUPTED_BY_PIPELINE")
        return _make_failure_result()

    with (
        patch.object(
            SynthesisRunner,
            "run_pipeline",
            new_callable=AsyncMock,
            side_effect=_corrupting_pipeline,
        ),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is False
    # File should be restored to original content after rollback
    assert output_esp.read_bytes() == original_content
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(1)
    mock_journal.commit_transaction.assert_not_awaited()


@pytest.mark.asyncio
async def test_settings_cambiados_durante_ejecucion_limpian_con_grupos_fijados(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    settings_path = tmp_path / "PipelineSettings.json"

    async def _mutating_pipeline(
        self: SynthesisRunner,
        patcher_ids: list[str],
        *,
        expected_settings_fingerprint: str | None = None,
        expected_load_order_fingerprint: str | None = None,
    ) -> SynthesisResult:
        output_esp.write_bytes(b"PARTIAL")
        payload = json.loads(settings_path.read_text(encoding="utf-8"))
        payload["Profiles"][0]["Groups"][0]["Name"] = "RenamedDuringRun"
        settings_path.write_text(json.dumps(payload), encoding="utf-8")
        return _make_failure_result()

    with patch.object(SynthesisRunner, "run_pipeline", _mutating_pipeline):
        result = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])

    assert result["success"] is False
    assert "changed while Synthesis was running" in result["message"]
    assert not output_esp.exists()
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(1)


@pytest.mark.asyncio
async def test_outputs_que_aparecen_antes_del_lock_no_se_borran_sin_snapshot(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    original = b"created by another transaction"

    class _ConcurrentOutputLock:
        snapshots: list[object] = []
        rollback_completed = False

        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _ConcurrentOutputLock:
            output_esp.write_bytes(original)
            return self

        async def __aexit__(self, *_args: object) -> bool:
            return False

    run_pipeline = AsyncMock(return_value=_make_failure_result())
    with (
        patch("sky_claw.local.tools.synthesis_service.SnapshotTransactionLock", _ConcurrentOutputLock),
        patch.object(SynthesisRunner, "run_pipeline", run_pipeline),
    ):
        result = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])

    assert result["success"] is False
    assert "changed while waiting for the transaction lock" in result["message"]
    assert output_esp.read_bytes() == original
    mock_journal.begin_transaction.assert_not_awaited()
    run_pipeline.assert_not_awaited()


@pytest.mark.asyncio
async def test_mutacion_in_place_de_output_durante_espera_de_lock_aborta_ejecucion(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """H2: modificación de bytes in-place de un ESP existente mientras se espera el lock debe abortar."""
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output_esp.parent.mkdir(parents=True, exist_ok=True)
    initial_bytes = b"initial content before lock"
    output_esp.write_bytes(initial_bytes)
    modified_bytes = b"modified concurrent content during lock wait"

    class _InPlaceMutationLock:
        snapshots: list[object] = []
        rollback_completed = False

        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _InPlaceMutationLock:
            output_esp.write_bytes(modified_bytes)
            return self

        async def __aexit__(self, *_args: object) -> bool:
            return False

    run_pipeline = AsyncMock(return_value=_make_failure_result())
    with (
        patch("sky_claw.local.tools.synthesis_service.SnapshotTransactionLock", _InPlaceMutationLock),
        patch.object(SynthesisRunner, "run_pipeline", run_pipeline),
    ):
        result = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])

    assert result["success"] is False
    assert "changed while waiting for the transaction lock" in result["message"]
    assert output_esp.read_bytes() == modified_bytes
    mock_journal.begin_transaction.assert_not_awaited()
    run_pipeline.assert_not_awaited()


# =============================================================================
# T3: ESP validation fails — rollback triggered
# =============================================================================


@pytest.mark.asyncio
async def test_esp_validation_failure_triggers_rollback(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Corrupt ESP detected during validation triggers rollback."""
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    original_content = b"good ESP before run"
    output_esp.write_bytes(original_content)

    async def _corrupting_success_pipeline(*args: object, **kwargs: object) -> SynthesisResult:
        """Simulate a pipeline that corrupts the file but reports success."""
        output_esp.write_bytes(b"CORRUPTED_ESP_OUTPUT")
        return _make_success_result(output_esp)

    with (
        patch.object(
            SynthesisRunner,
            "run_pipeline",
            new_callable=AsyncMock,
            side_effect=_corrupting_success_pipeline,
        ),
        patch.object(
            SynthesisRunner,
            "validate_synthesis_esp",
            new_callable=AsyncMock,
            return_value=False,
        ),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is False
    assert "validation failed" in out["errors"][0].lower() or "corrupted" in out["errors"][0].lower()
    # File should be restored to original content after rollback
    assert output_esp.read_bytes() == original_content
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(1)


# =============================================================================
# T4: No patchers — early return
# =============================================================================


@pytest.mark.asyncio
async def test_no_patchers_early_return(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Empty patcher list returns error without acquiring lock or journal."""
    with patch.dict(
        "os.environ",
        {
            "SKYRIM_PATH": str(tmp_path / "Skyrim"),
            "MO2_PATH": str(tmp_path / "MO2"),
            "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
        },
    ):
        out = await synthesis_service.execute_pipeline(patcher_ids=[])

    assert out["success"] is False
    assert "No patchers" in out["errors"][0]
    mock_journal.begin_transaction.assert_not_awaited()


@pytest.mark.asyncio
async def test_pipeline_configurado_con_todos_los_patchers_deshabilitados_no_ejecuta_v2(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Si synthesis_pipeline.json existe pero todos los patchers están deshabilitados,
    NO debe hacer fallback a los patchers del V2; debe devolver 'No patchers configured or enabled'."""
    from sky_claw.local.tools.patcher_pipeline import PatcherDefinition, PatcherPipeline

    pipeline_path = tmp_path / "custom_pipeline.json"
    pipeline = PatcherPipeline(pipeline_path)
    pipeline.add_patcher(PatcherDefinition(patcher_id="P1", enabled=False))
    pipeline.to_json(pipeline_path)

    synthesis_service._pipeline_config_path = pipeline_path
    synthesis_service._patcher_pipeline = pipeline

    with patch.dict(
        "os.environ",
        {
            "SKYRIM_PATH": str(tmp_path / "Skyrim"),
            "MO2_PATH": str(tmp_path / "MO2"),
            "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
        },
    ):
        out = await synthesis_service.execute_pipeline(patcher_ids=None)

    assert out["success"] is False
    assert "No patchers configured or enabled" in out["errors"][0]
    mock_journal.begin_transaction.assert_not_awaited()


# =============================================================================
# T5: Runner init failure
# =============================================================================


@pytest.mark.asyncio
async def test_runner_init_failure(
    synthesis_service: SynthesisPipelineService,
    mock_path_resolver: MagicMock,
    mock_journal: AsyncMock,
) -> None:
    """Invalid env paths return error dict without lock or journal."""
    mock_path_resolver.get_skyrim_path = MagicMock(return_value=None)
    mock_path_resolver.get_mo2_path = MagicMock(return_value=None)
    mock_path_resolver.get_mo2_instance_data_root = MagicMock(return_value=None)
    mock_path_resolver.get_synthesis_exe = MagicMock(return_value=None)

    out = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is False
    assert "Cannot initialize" in out["stderr"]
    mock_journal.begin_transaction.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_pipeline_destino_invalido_devuelve_error_dict_sin_runtime_error(
    synthesis_service: SynthesisPipelineService,
    mock_path_resolver: MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    """Caso A: Sin overwrite, resolver de mods para destino lanza RuntimeError -> contrato canónico."""
    # Eliminamos overwrite para forzar la rama mods_dir
    overwrite = mock_path_resolver.get_mo2_path.return_value / "overwrite"
    if overwrite.is_dir():
        overwrite.rmdir()

    mock_path_resolver.get_mo2_mods_path_para_destino.side_effect = RuntimeError(
        "El directorio de mods declarado 'Z:\\Inexistente' no existe."
    )

    # NO debe propagar RuntimeError; debe retornar dict canónico con success=False y message
    res = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])
    assert isinstance(res, dict)
    assert res["success"] is False
    assert "El directorio de mods declarado" in res["message"]
    assert "El directorio de mods declarado" in res["stderr"]
    assert res["output_esp"] is None


@pytest.mark.asyncio
async def test_execute_pipeline_destino_apunta_a_archivo_devuelve_error_dict(
    synthesis_service: SynthesisPipelineService,
    mock_path_resolver: MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    """Caso B: mod_directory apunta a un archivo -> mismo contrato canónico de error."""
    overwrite = mock_path_resolver.get_mo2_path.return_value / "overwrite"
    if overwrite.is_dir():
        overwrite.rmdir()

    mock_path_resolver.get_mo2_mods_path_para_destino.side_effect = RuntimeError(
        "La ruta de mods de MO2 existe pero no es un directorio."
    )

    res = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])
    assert isinstance(res, dict)
    assert res["success"] is False
    assert "existe pero no es un directorio" in res["message"]
    assert res["output_esp"] is None


@pytest.mark.asyncio
async def test_execute_pipeline_runner_init_runtime_error_con_preflight_existente(
    synthesis_service: SynthesisPipelineService,
    mock_path_resolver: MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    """Si el preflight ya existía y el runner falla con RuntimeError, devuelve error canónico."""
    fake_preflight = AsyncMock()
    fake_report = MagicMock()
    fake_report.blocks_mutations = False
    fake_report.status.value = "green"
    fake_preflight.run = AsyncMock(return_value=fake_report)
    synthesis_service._preflight = fake_preflight

    overwrite = mock_path_resolver.get_mo2_path.return_value / "overwrite"
    if overwrite.is_dir():
        overwrite.rmdir()

    mock_path_resolver.get_mo2_mods_path_para_destino.side_effect = RuntimeError(
        "Fallo de resolución de destino en runner."
    )

    res = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])
    assert isinstance(res, dict)
    assert res["success"] is False
    assert "Fallo de resolución de destino en runner." in res["message"]


# =============================================================================
# T6: create_snapshot=False
# =============================================================================


@pytest.mark.asyncio
async def test_create_snapshot_false_con_outputs_exist_falla_cerrado(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Un output previo no se muta si el caller desactiva snapshot y no hay sandbox."""
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output_esp.write_bytes(b"original")

    with (
        patch.object(SynthesisRunner, "run_pipeline", new_callable=AsyncMock) as run_mock,
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"], create_snapshot=False)

    assert out["success"] is False
    assert "require a snapshot" in out["message"]
    assert output_esp.read_bytes() == b"original"
    mock_journal.begin_transaction.assert_not_awaited()
    run_mock.assert_not_awaited()


# =============================================================================
# T7: First run — target ESP doesn't exist
# =============================================================================


@pytest.mark.asyncio
async def test_first_run_esp_not_exists(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """When target ESP doesn't exist yet, snapshot is skipped and pipeline runs."""
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    # Don't create the file — simulating first run

    result = _make_success_result(output_esp)

    with (
        patch.object(SynthesisRunner, "run_pipeline", new_callable=AsyncMock, return_value=result),
        patch.object(
            SynthesisRunner,
            "validate_synthesis_esp",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is True
    mock_journal.commit_transaction.assert_awaited_once()


# =============================================================================
# T8: Event verification
# =============================================================================


@pytest.mark.asyncio
async def test_events_published(
    synthesis_service: SynthesisPipelineService,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    """Both started and completed events are published with correct topics."""
    received: list[Event] = []
    completed_event = asyncio.Event()

    async def _capture_event(e: Event) -> None:
        received.append(e)
        if e.topic == "synthesis.pipeline.completed":
            completed_event.set()

    event_bus.subscribe("synthesis.pipeline.*", _capture_event)

    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output_esp.touch()
    result = _make_success_result(output_esp)

    with (
        patch.object(SynthesisRunner, "run_pipeline", new_callable=AsyncMock, return_value=result),
        patch.object(
            SynthesisRunner,
            "validate_synthesis_esp",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])

    # Wait deterministically for the completed event to be dispatched
    await asyncio.wait_for(completed_event.wait(), timeout=5.0)

    topics = [e.topic for e in received]
    assert "synthesis.pipeline.started" in topics
    assert "synthesis.pipeline.completed" in topics

    completed = next(e for e in received if e.topic == "synthesis.pipeline.completed")
    assert completed.payload["success"] is True
    assert completed.payload["rolled_back"] is False
    assert completed.source == "synthesis-service"


# =============================================================================
# T9: Lock contention
# =============================================================================


@pytest.mark.asyncio
async def test_lock_contention(
    synthesis_service: SynthesisPipelineService,
    lock_manager: DistributedLockManager,
    tmp_path: pathlib.Path,
) -> None:
    """Pre-acquired lock from another agent returns error dict — no exception raised."""
    # Pre-acquire the lock
    await lock_manager.acquire_lock("Synthesis.esp", "other-agent")

    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output_esp.touch()
    run_result = _make_success_result(output_esp)

    with (
        patch.object(
            SynthesisRunner,
            "run_pipeline",
            new_callable=AsyncMock,
            return_value=run_result,
        ),
        patch.object(
            SynthesisRunner,
            "validate_synthesis_esp",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is False
    assert any("Lock contention" in e for e in out["errors"])


# =============================================================================
# T10: Journal transaction lifecycle
# =============================================================================


@pytest.mark.asyncio
async def test_journal_transaction_lifecycle_success(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """On success: begin_transaction → commit_transaction."""
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output_esp.touch()
    result = _make_success_result(output_esp)

    with (
        patch.object(SynthesisRunner, "run_pipeline", new_callable=AsyncMock, return_value=result),
        patch.object(
            SynthesisRunner,
            "validate_synthesis_esp",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])

    mock_journal.begin_transaction.assert_awaited_once_with(
        description="synthesis_pipeline",
        agent_id="synthesis-service",
    )
    mock_journal.commit_transaction.assert_awaited_once_with(1)


@pytest.mark.asyncio
async def test_journal_transaction_lifecycle_failure(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """On failure: begin_transaction → mark_transaction_rolled_back."""
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output_esp.touch()
    fail_result = _make_failure_result()

    with (
        patch.object(
            SynthesisRunner,
            "run_pipeline",
            new_callable=AsyncMock,
            return_value=fail_result,
        ),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])

    mock_journal.begin_transaction.assert_awaited_once_with(
        description="synthesis_pipeline",
        agent_id="synthesis-service",
    )
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(1)
    mock_journal.commit_transaction.assert_not_awaited()


# =============================================================================
# T11: Unexpected exception marks journal rolled back
# =============================================================================


@pytest.mark.asyncio
async def test_unexpected_exception_marks_journal_rolled_back(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    """An unexpected OSError inside the lock context marks journal rolled back.

    Regression test for the journal transaction leak: if run_pipeline() or
    validate_synthesis_esp() raises an exception that is NOT a domain error
    (SynthesisExecutionError / SynthesisValidationError / LockAcquisitionError),
    the journal transaction must still be marked rolled back and the service
    must return an error dict instead of propagating the exception.
    Additionally, synthesis.pipeline.completed must always be published (success=False).
    """
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output_esp.touch()

    received: list[Event] = []
    completed_event = asyncio.Event()

    async def _capture_event(e: Event) -> None:
        received.append(e)
        if e.topic == "synthesis.pipeline.completed":
            completed_event.set()

    event_bus.subscribe("synthesis.pipeline.*", _capture_event)

    with (
        patch.object(
            SynthesisRunner,
            "run_pipeline",
            new_callable=AsyncMock,
            return_value=_make_success_result(output_esp),
        ),
        patch.object(
            SynthesisRunner,
            "validate_synthesis_esp",
            new_callable=AsyncMock,
            side_effect=OSError("disk read error"),
        ),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])

    # Service must return an error dict — not propagate the exception
    assert out["success"] is False
    assert "Unexpected error" in out["errors"][0]

    # Journal transaction started inside the lock MUST be marked rolled back
    mock_journal.begin_transaction.assert_awaited_once()
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(1)
    mock_journal.commit_transaction.assert_not_awaited()

    # synthesis.pipeline.completed MUST always be published, even on unexpected errors
    await asyncio.wait_for(completed_event.wait(), timeout=5.0)
    completed = next(e for e in received if e.topic == "synthesis.pipeline.completed")
    assert completed.payload["success"] is False


# =============================================================================
# T-27b·1: costura de output_path + run sandboxeado
# =============================================================================


class TestOutputPathInyectable:
    """T-27b·1: el destino de salida es inyectable para que el sandbox de T-27
    pueda redirigir la escritura de Synthesis a `SandboxClone.overwrite_copy`."""

    def _service(self, mock_path_resolver: MagicMock, output_path: pathlib.Path | None = None):
        return SynthesisPipelineService(
            lock_manager=MagicMock(),
            snapshot_manager=MagicMock(),
            journal=AsyncMock(),
            path_resolver=mock_path_resolver,
            event_bus=MagicMock(),
            output_path=output_path,
        )

    def test_override_redirige_el_runner(self, mock_path_resolver: MagicMock, tmp_path: pathlib.Path) -> None:
        destino = tmp_path / "sandbox" / "overwrite"
        destino.mkdir(parents=True)

        svc = self._service(mock_path_resolver, output_path=destino)
        runner = svc._ensure_synthesis_runner()

        assert runner._config.output_path == destino

    def test_sin_override_conserva_el_overwrite_real(
        self, mock_path_resolver: MagicMock, tmp_path: pathlib.Path
    ) -> None:
        """Regresión: los call sites existentes (supervisor) no cambian."""
        svc = self._service(mock_path_resolver)
        runner = svc._ensure_synthesis_runner()

        assert runner._config.output_path == tmp_path / "MO2" / "overwrite"


@pytest.mark.asyncio
async def test_run_sandboxeado_no_toca_el_overwrite_real(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    """El test rojo (2) de T-27 (mitad Synthesis): un run contra el sandbox NO
    toca el `mo2/overwrite` real; su salida queda en la copia y aparece en el
    `diff()` (TECHNICAL_REVIEW_TASKS.md T-27, review Codex #241)."""
    from sky_claw.local.mo2.profile_sandbox import ProfileSandbox

    mo2 = tmp_path / "MO2"
    profile = mo2 / "profiles" / "Default"
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "plugins.txt").write_bytes(b"\xef\xbb\xbf*Skyrim.esm\r\n*Bashed Patch, 0.esp\r\n")

    sandbox = ProfileSandbox(mo2_root=mo2, sandbox_root=tmp_path / "sandbox")
    clone = await sandbox.clone()

    servicio = SynthesisPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        journal=mock_journal,
        path_resolver=mock_path_resolver,
        event_bus=event_bus,
        pipeline_config_path=tmp_path / "nonexistent_pipeline.json",
        output_path=clone.overwrite_copy,
        synthesis_settings_path=tmp_path / "PipelineSettings.json",
    )

    output_esp = clone.overwrite_copy / "Synthesis.esp"

    async def _run_pipeline(
        self: SynthesisRunner,
        patcher_ids: list[str],
        *,
        expected_settings_fingerprint: str | None = None,
        expected_load_order_fingerprint: str | None = None,
    ) -> SynthesisResult:
        # El runner escribe donde su config le dice — que debe ser el clon.
        (self._config.output_path / "Synthesis.esp").write_bytes(b"TES4")
        return _make_success_result(self._config.output_path / "Synthesis.esp")

    with (
        patch.object(SynthesisRunner, "run_pipeline", _run_pipeline),
        patch.object(SynthesisRunner, "validate_synthesis_esp", new_callable=AsyncMock, return_value=True),
    ):
        out = await servicio.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is True
    assert output_esp.exists()  # la salida quedó en la copia
    assert list((mo2 / "overwrite").iterdir()) == []  # el real, intacto

    diff = await sandbox.diff(clone)
    assert any(c.area == "overwrite" and c.relative_path == "Synthesis.esp" and c.kind == "added" for c in diff.changes)


@pytest.mark.asyncio
async def test_fallo_sandboxeado_preserva_la_evidencia(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    """review Codex #258 (P2): con output_path del sandbox y un Synthesis.esp
    previo en el clon, un fallo del pipeline NO debe disparar el rollback del
    snapshot del servicio — el diff debe mostrar la salida parcial (evidencia
    para el operador), no el estado pre-run. Dentro del sandbox, el clon ES el
    mecanismo de rollback (discard)."""
    from sky_claw.local.mo2.profile_sandbox import ProfileSandbox

    mo2 = tmp_path / "MO2"
    profile = mo2 / "profiles" / "Default"
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "plugins.txt").write_bytes(b"\xef\xbb\xbf*Skyrim.esm\r\n*Bashed Patch, 0.esp\r\n")
    # Un Synthesis.esp previo en el overwrite real → se clona al sandbox y el
    # servicio lo snapshotearia (create_snapshot=True default) si no fuera
    # por el bypass sandboxeado.
    (mo2 / "overwrite" / "Synthesis.esp").write_bytes(b"VIEJO")

    sandbox = ProfileSandbox(mo2_root=mo2, sandbox_root=tmp_path / "sandbox")
    clone = await sandbox.clone()

    servicio = SynthesisPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        journal=mock_journal,
        path_resolver=mock_path_resolver,
        event_bus=event_bus,
        pipeline_config_path=tmp_path / "nonexistent_pipeline.json",
        output_path=clone.overwrite_copy,
        synthesis_settings_path=tmp_path / "PipelineSettings.json",
    )

    async def _run_pipeline(
        self: SynthesisRunner,
        patcher_ids: list[str],
        *,
        expected_settings_fingerprint: str | None = None,
        expected_load_order_fingerprint: str | None = None,
    ) -> SynthesisResult:
        # El pipeline escribe salida parcial y después falla.
        (self._config.output_path / "Synthesis.esp").write_bytes(b"PARCIAL")
        return _make_failure_result()

    with patch.object(SynthesisRunner, "run_pipeline", _run_pipeline):
        out = await servicio.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is False
    # La evidencia se preserva: el clon conserva la salida parcial, NO el
    # snapshot restaurado del estado previo.
    assert (clone.overwrite_copy / "Synthesis.esp").read_bytes() == b"PARCIAL"
    diff = await sandbox.diff(clone)
    assert any(
        c.area == "overwrite" and c.relative_path == "Synthesis.esp" and c.kind == "modified" for c in diff.changes
    )


# =============================================================================
# T-16c·2: gate de preflight en Synthesis (STAGE 7 del pipeline)
# =============================================================================


class _FakePreflight:
    """Preflight inyectable: ``run()`` devuelve un reporte fijo (gate de T-16c·2)."""

    def __init__(self, report: PreflightReport) -> None:
        self._report = report
        self.ran = False

    async def run(self) -> PreflightReport:
        self.ran = True
        return self._report


def _limits_report(status: PreflightStatus, summary: str) -> PreflightReport:
    """Reporte con un solo check de límites de plugins (el failure mode típico
    de Synthesis: >254 masters) en el estado pedido."""
    return PreflightReport(
        status=status,
        checks=(PreflightCheck(name="plugin_limits", status=status, summary=summary, details=()),),
    )


def _svc_with_preflight(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
    preflight: object,
) -> SynthesisPipelineService:
    return SynthesisPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        journal=mock_journal,
        path_resolver=mock_path_resolver,
        event_bus=event_bus,
        pipeline_config_path=tmp_path / "nonexistent_pipeline.json",
        preflight=preflight,  # type: ignore[arg-type]  # fake duck-typed en tests
        synthesis_settings_path=tmp_path / "PipelineSettings.json",
    )


@pytest.mark.asyncio
async def test_preflight_red_blocks_synthesis_without_running(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    # Un preflight ROJO (p.ej. 254 masters excedidos, o output sin permisos) frena
    # Synthesis ANTES de tocar nada: no corre el pipeline, no abre transacción.
    red = _limits_report(PreflightStatus.RED, "255 plugins full: excede el límite de slots del engine (254).")
    svc = _svc_with_preflight(
        lock_manager, snapshot_manager, mock_journal, mock_path_resolver, event_bus, tmp_path, _FakePreflight(red)
    )

    with patch.object(SynthesisRunner, "run_pipeline", new_callable=AsyncMock) as run_mock:
        out = await svc.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is False
    assert out["reason"] == "PreflightBlocked"
    assert out["preflight"]["status"] == "red"
    run_mock.assert_not_awaited()
    mock_journal.begin_transaction.assert_not_awaited()


@pytest.mark.asyncio
async def test_preflight_yellow_runs_and_surfaces(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    yellow = _limits_report(PreflightStatus.YELLOW, "250/254 plugins full: cerca del límite.")
    svc = _svc_with_preflight(
        lock_manager, snapshot_manager, mock_journal, mock_path_resolver, event_bus, tmp_path, _FakePreflight(yellow)
    )
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output_esp.touch()

    with (
        patch.object(
            SynthesisRunner, "run_pipeline", new_callable=AsyncMock, return_value=_make_success_result(output_esp)
        ),
        patch.object(SynthesisRunner, "validate_synthesis_esp", new_callable=AsyncMock, return_value=True),
    ):
        out = await svc.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is True
    assert out["preflight"]["status"] == "yellow"  # el warning se surface, no bloquea


@pytest.mark.asyncio
async def test_preflight_green_does_not_attach(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    green = _limits_report(PreflightStatus.GREEN, "Load order dentro de límites.")
    svc = _svc_with_preflight(
        lock_manager, snapshot_manager, mock_journal, mock_path_resolver, event_bus, tmp_path, _FakePreflight(green)
    )
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output_esp.touch()

    with (
        patch.object(
            SynthesisRunner, "run_pipeline", new_callable=AsyncMock, return_value=_make_success_result(output_esp)
        ),
        patch.object(SynthesisRunner, "validate_synthesis_esp", new_callable=AsyncMock, return_value=True),
    ):
        out = await svc.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is True
    assert "preflight" not in out


@pytest.mark.asyncio
async def test_ensure_preflight_builds_permissions_over_output_no_loot_version(
    synthesis_service: SynthesisPipelineService,
) -> None:
    # Smoke de construcción (sin inyectar): el preflight de Synthesis prueba
    # escritura sobre el output y NO cablea la versión de LOOT (irrelevante).
    preflight = synthesis_service._ensure_preflight()
    assert preflight is not None
    report = await preflight.run()
    names = {c.name for c in report.checks}
    assert "write_permissions" in names
    assert "loot_version" not in names
    assert report.blocks_mutations is False


def _bare_service(resolver: MagicMock) -> SynthesisPipelineService:
    return SynthesisPipelineService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        journal=AsyncMock(),
        path_resolver=resolver,
        event_bus=MagicMock(),
    )


def test_build_modlist_checks_uses_mo2_profile_load_order(tmp_path: pathlib.Path) -> None:
    # review Codex #306: masters/límites se cablean desde el plugins.txt del
    # PERFIL MO2 activo (profiles/<perfil>/plugins.txt).
    game = tmp_path / "Skyrim"
    (game / "Data").mkdir(parents=True)
    mo2 = tmp_path / "MO2"
    (mo2 / "mods" / "ModA").mkdir(parents=True)
    (mo2 / "mods" / "ModA" / "A.esp").write_bytes(b"TES4")
    (mo2 / "overwrite").mkdir()
    profile_dir = mo2 / "profiles" / "Default"
    profile_dir.mkdir(parents=True)
    (profile_dir / "plugins.txt").write_bytes(b"\xef\xbb\xbf*A.esp\r\n")

    resolver = MagicMock()
    resolver.get_skyrim_path = MagicMock(return_value=game)
    resolver.get_mo2_path = MagicMock(return_value=mo2)
    resolver.get_active_profile = MagicMock(return_value="Default")

    masters, limits = _bare_service(resolver)._build_modlist_checks(game, mo2)

    assert masters is not None and limits is not None  # cableado desde el perfil MO2


def test_build_modlist_checks_ignores_localappdata_without_mo2_profile(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # review Codex #306: sin plugins.txt en el perfil MO2, el gate NO se cae al
    # %LOCALAPPDATA% global que reescribe LOOT — valida solo el perfil activo.
    game = tmp_path / "Skyrim"
    (game / "Data").mkdir(parents=True)
    mo2 = tmp_path / "MO2"
    (mo2 / "mods").mkdir(parents=True)
    (mo2 / "overwrite").mkdir()
    (mo2 / "profiles" / "Default").mkdir(parents=True)  # perfil SIN plugins.txt
    # Un plugins.txt global que el resolver de unión hubiera tomado primero.
    lad_game = tmp_path / "LocalAppData" / "Skyrim Special Edition"
    lad_game.mkdir(parents=True)
    (lad_game / "plugins.txt").write_bytes(b"\xef\xbb\xbf*Global.esp\r\n")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))

    resolver = MagicMock()
    resolver.get_skyrim_path = MagicMock(return_value=game)
    resolver.get_mo2_path = MagicMock(return_value=mo2)
    resolver.get_active_profile = MagicMock(return_value="Default")

    # Sin perfil resoluble → (None, None), NO se cae a LOCALAPPDATA.
    assert _bare_service(resolver)._build_modlist_checks(game, mo2) == (None, None)


# =============================================================================
# T-26 (ADR 0002): ActionManifest en Synthesis (tercer productor tras LOOT y
# xEdit). El entry point mutante (execute_pipeline) persiste el manifiesto
# fail-closed ANTES de mutar. El FlightReport (T-28) NO se emite acá: Synthesis
# corre SIEMPRE en sandbox con commit diferido a la promoción, así que el cierre
# post-vuelo con las rutas reales pertenece al promotion flow (follow-up, review
# #309). Los tests corren contra un OperationJournal REAL (como
# test_loot_service/test_xedit_service).
# =============================================================================


@pytest.fixture
async def real_journal(tmp_path: pathlib.Path):  # noqa: ANN201
    """OperationJournal real sobre una DB temporal (espejo de test_xedit_service)."""
    from sky_claw.app.db.journal import OperationJournal

    j = OperationJournal(tmp_path / "synthesis_journal.db")
    await j.open()
    yield j  # type: ignore[misc]
    await j.close()


async def _ops_ultima_tx(journal):  # noqa: ANN001, ANN202
    (ultima,) = await journal.list_recent_transactions(limit=1)
    return await journal.get_operations_by_transaction(ultima.transaction_id)


async def _manifiesto_ultima_tx(journal):  # noqa: ANN001, ANN202
    """El op del ActionManifest (no el del FlightReport, discriminado por ``kind``)."""
    from sky_claw.app.orchestrator.preview.action_manifest import ActionManifest

    metas = [
        e.metadata
        for e in await _ops_ultima_tx(journal)
        if e.metadata and e.metadata.get("ritual_id") and e.metadata.get("kind") != "flight_report"
    ]
    assert len(metas) == 1
    return ActionManifest.model_validate(metas[0])


async def _informe_ultima_tx(journal):  # noqa: ANN001, ANN202
    from sky_claw.app.orchestrator.preview.flight_report import FlightReport

    return [
        FlightReport.model_validate(e.metadata)
        for e in await _ops_ultima_tx(journal)
        if e.metadata and e.metadata.get("kind") == "flight_report"
    ]


def _svc_real_journal(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal: object,
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> SynthesisPipelineService:
    return SynthesisPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        journal=journal,  # type: ignore[arg-type]
        path_resolver=mock_path_resolver,
        event_bus=event_bus,
        pipeline_config_path=tmp_path / "nonexistent_pipeline.json",
        synthesis_settings_path=tmp_path / "PipelineSettings.json",
    )


@pytest.mark.asyncio
async def test_black_box_persiste_manifiesto(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    real_journal,  # noqa: ANN001
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    """Un pipeline exitoso persiste un ActionManifest (tool=Synthesis, con el ESP
    de salida en files_touched) ANTES de mutar (T-26). El FlightReport NO se emite
    en execute_pipeline (sandbox con commit diferido → follow-up del promotion flow)."""
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output_esp.touch()
    svc = _svc_real_journal(lock_manager, snapshot_manager, real_journal, mock_path_resolver, event_bus, tmp_path)

    with (
        patch.object(
            SynthesisRunner, "run_pipeline", new_callable=AsyncMock, return_value=_make_success_result(output_esp)
        ),
        patch.object(SynthesisRunner, "validate_synthesis_esp", new_callable=AsyncMock, return_value=True),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await svc.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is True
    manifest = await _manifiesto_ultima_tx(real_journal)
    assert manifest.tool == "Synthesis"
    assert str(output_esp) in manifest.files_touched
    # T-28 fuera de scope acá: no se emite informe en execute_pipeline (review #309).
    assert await _informe_ultima_tx(real_journal) == []


@pytest.mark.asyncio
async def test_sin_manifiesto_no_ejecuta_patchers(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    real_journal,  # noqa: ANN001
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    """Si la persistencia del manifiesto falla, el pipeline NO corre (fail-closed):
    ningún patcher se ejecuta y el resultado trae reason=ActionManifestFailed (T-26)."""
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output_esp.touch()
    svc = _svc_real_journal(lock_manager, snapshot_manager, real_journal, mock_path_resolver, event_bus, tmp_path)
    run_pipeline = AsyncMock(return_value=_make_success_result(output_esp))

    with (
        patch.object(real_journal, "persist_action_manifest", AsyncMock(side_effect=RuntimeError("boom"))),
        patch.object(SynthesisRunner, "run_pipeline", run_pipeline),
        patch.object(SynthesisRunner, "validate_synthesis_esp", new_callable=AsyncMock, return_value=True),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await svc.execute_pipeline(patcher_ids=["patcher_a"])

    run_pipeline.assert_not_awaited()  # fail-closed: no se mutó nada
    assert out["success"] is False
    assert out["reason"] == "ActionManifestFailed"


@pytest.mark.asyncio
async def test_fallo_del_manifiesto_no_propaga_si_el_rollback_marking_falla(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    real_journal,  # noqa: ANN001
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    """Si el journal ya falló al persistir el manifiesto Y vuelve a fallar al marcar
    la TX rolled_back, execute_pipeline igual devuelve ActionManifestFailed sin
    propagar la excepción secundaria (guardado, review #309)."""
    output_esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output_esp.touch()
    svc = _svc_real_journal(lock_manager, snapshot_manager, real_journal, mock_path_resolver, event_bus, tmp_path)
    run_pipeline = AsyncMock(return_value=_make_success_result(output_esp))

    with (
        patch.object(real_journal, "persist_action_manifest", AsyncMock(side_effect=RuntimeError("boom"))),
        patch.object(real_journal, "mark_transaction_rolled_back", AsyncMock(side_effect=RuntimeError("also down"))),
        patch.object(SynthesisRunner, "run_pipeline", run_pipeline),
        patch.object(SynthesisRunner, "validate_synthesis_esp", new_callable=AsyncMock, return_value=True),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await svc.execute_pipeline(patcher_ids=["patcher_a"])

    run_pipeline.assert_not_awaited()
    assert out["success"] is False
    assert out["reason"] == "ActionManifestFailed"  # la excepción secundaria no lo enmascaró


# =============================================================================
# Falso verde del runner (éxito textual sin output atribuible) → rollback
# =============================================================================


@pytest.mark.asyncio
async def test_success_textual_sin_output_atribuible_dispara_rollback(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    """Runner REAL (sin mock de run_pipeline): exit 0 + texto de éxito +
    ``Synthesis.esp`` preexistente retirado antes del run y NO re-creado por
    la corrida → el runner no atribuye output → el service convierte el
    resultado fallido en excepción DENTRO del lock → rollback del snapshot +
    TX marcada rolled_back (contrato de éxito sin falso verde, y sin sacar la
    decisión de fallo fuera del lock)."""
    esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    original = b"TES4" + b"\x00" * 200
    esp.write_bytes(original)

    # El runner REAL construye el argv con el perfil activo (string, no MagicMock).
    mock_path_resolver.get_active_profile = MagicMock(return_value="Default")

    svc = _svc_real_journal(lock_manager, snapshot_manager, mock_journal, mock_path_resolver, event_bus, tmp_path)

    async def _phantom(_args: list[str], **_kwargs: object) -> tuple[bytes, bytes, int]:
        # El proceso "corre" con éxito textual pero NO toca el esp.
        return b"Successfully generated patch output", b"", 0

    restore_spy = AsyncMock(wraps=snapshot_manager.restore_snapshot)
    with (
        patch.object(snapshot_manager, "restore_snapshot", restore_spy),
        patch("sky_claw.local.tools.synthesis_runner.run_capture", _phantom),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await svc.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is False
    assert "not produced" in out["message"]
    mock_journal.commit_transaction.assert_not_awaited()
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(1)
    # El restore REAL fue invocado (spy sobre el snapshot_manager, no inferencia
    # por contenido). El esp fue RETIRADO antes del run y el restore lo
    # re-materializó desde el snapshot: el read_bytes demuestra el restore.
    restore_spy.assert_awaited_once()
    assert esp.read_bytes() == original


@pytest.mark.asyncio
async def test_fallo_tras_modificacion_real_restaura_el_snapshot(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    """R13 — el rollback se observa sobre una modificación REAL del archivo
    snapshot-eado: la corrida escribe un esp corrupto (runner REAL, sin mock de
    run_pipeline) → el service lo valida (TES4) → falla DENTRO del lock →
    restore_snapshot invocado → el contenido vuelve al original."""
    esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    original = b"TES4" + b"\x00" * 200
    esp.write_bytes(original)

    mock_path_resolver.get_active_profile = MagicMock(return_value="Default")

    svc = _svc_real_journal(lock_manager, snapshot_manager, mock_journal, mock_path_resolver, event_bus, tmp_path)

    async def _corrompe(_args: list[str], **_kwargs: object) -> tuple[bytes, bytes, int]:
        # El run reescribe el esp (modificación real del snapshot target) con
        # contenido inválido.
        esp.write_bytes(b"CORRUPTED")
        return (
            b"[patcher_a] Starting run.\n"
            b"[patcher_a] Run successful.\n"
            b"Exported patch to final destination: out\\Synthesis.esp\n",
            b"",
            0,
        )

    restore_spy = AsyncMock(wraps=snapshot_manager.restore_snapshot)
    with (
        patch.object(snapshot_manager, "restore_snapshot", restore_spy),
        patch("sky_claw.local.tools.synthesis_runner.run_capture", _corrompe),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await svc.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is False
    assert "validation failed" in out["message"] or "corrupted" in out["message"]
    restore_spy.assert_awaited_once()
    mock_journal.commit_transaction.assert_not_awaited()
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(1)
    # Contenido realmente restaurado desde el snapshot (la corrida lo corrompió).
    assert esp.read_bytes() == original


# =============================================================================
# Idempotencia de reruns: mismos bytes + escritura real == SUCCESS
# =============================================================================


@pytest.mark.asyncio
async def test_rerun_idempotente_con_mismos_bytes_es_exito(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    """CASO I — una corrida válida que regenera EXACTAMENTE los mismos bytes
    que la corrida anterior es SUCCESS: la evidencia es que ESTA corrida
    produjo el archivo (retirado antes del run y re-creado por él), no que los
    bytes difieran. Runner REAL, sin mock de run_pipeline."""
    esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    original = b"TES4" + b"\x00" * 200
    esp.write_bytes(original)  # output de la corrida anterior

    mock_path_resolver.get_active_profile = MagicMock(return_value="Default")

    svc = _svc_real_journal(lock_manager, snapshot_manager, mock_journal, mock_path_resolver, event_bus, tmp_path)

    async def _reescribe_igual(_args: list[str], **_kwargs: object) -> tuple[bytes, bytes, int]:
        # Mismo load order + mismos patchers → salida determinista idéntica.
        esp.write_bytes(original)
        return (
            b"[patcher_a] Starting run.\n"
            b"[patcher_a] Run successful.\n"
            b"Exported patch to final destination: out\\Synthesis.esp\n",
            b"",
            0,
        )

    with (
        patch("sky_claw.local.tools.synthesis_runner.run_capture", _reescribe_igual),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await svc.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is True
    assert out["output_esp"] == str(esp)
    mock_journal.commit_transaction.assert_awaited_once_with(1)
    mock_journal.mark_transaction_rolled_back.assert_not_awaited()
    assert esp.read_bytes() == original


@pytest.mark.asyncio
async def test_stale_sin_escritura_tras_retirada_falla_y_restaura(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    """CASO II — el esp viejo se retira antes del run y la corrida NO escribe
    nada: no existe producción demostrable → fail + rollback restaura el viejo.
    El ``read_bytes`` final SÍ demuestra restore: el archivo fue retirado y el
    restore lo volvió a materializar desde el snapshot."""
    esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    original = b"TES4" + b"\x00" * 200
    esp.write_bytes(original)

    mock_path_resolver.get_active_profile = MagicMock(return_value="Default")

    svc = _svc_real_journal(lock_manager, snapshot_manager, mock_journal, mock_path_resolver, event_bus, tmp_path)

    async def _phantom_no_escribe(_args: list[str], **_kwargs: object) -> tuple[bytes, bytes, int]:
        # exit 0 + éxito textual, pero el proceso no produce el output.
        return b"Successfully generated patch output", b"", 0

    restore_spy = AsyncMock(wraps=snapshot_manager.restore_snapshot)
    with (
        patch.object(snapshot_manager, "restore_snapshot", restore_spy),
        patch("sky_claw.local.tools.synthesis_runner.run_capture", _phantom_no_escribe),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await svc.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is False
    assert "not produced" in out["message"]
    restore_spy.assert_awaited_once()
    mock_journal.commit_transaction.assert_not_awaited()
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(1)
    assert esp.read_bytes() == original  # re-materializado por el restore


@pytest.mark.asyncio
async def test_service_standalone_rechaza_patcher_omitido_con_exit_0_y_esp_valido(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    event_bus: CoreEventBus,
    tmp_path: pathlib.Path,
) -> None:
    """Service standalone activa require_patcher_receipts=True y bloquea exit 0 + ESP válido sin recibos."""
    esp = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    original = b"TES4" + b"\x00" * 200
    esp.write_bytes(original)

    mock_path_resolver.get_active_profile = MagicMock(return_value="Default")
    svc = _svc_real_journal(lock_manager, snapshot_manager, mock_journal, mock_path_resolver, event_bus, tmp_path)

    async def _sin_recibo(_args: list[str], **_kwargs: object) -> tuple[bytes, bytes, int]:
        esp.write_bytes(b"TES4" + b"\x00" * 210)
        return b"[patcher_a] Starting run.\nExported patch to final destination: out\\Synthesis.esp\n", b"", 0

    with (
        patch("sky_claw.local.tools.synthesis_runner.run_capture", _sin_recibo),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        out = await svc.execute_pipeline(patcher_ids=["patcher_a"])

    assert out["success"] is False
    assert "patcher_a" in out["message"]
    mock_journal.commit_transaction.assert_not_awaited()
    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(1)
    assert esp.read_bytes() == original


@pytest.mark.parametrize("tipo_error", [SynthesisExecutionError, ValueError])
async def test_incidente_registrado_antes_de_cancelar_rollback(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    tipo_error: type[Exception],
) -> None:
    causa = tipo_error("fallo de prueba antes de recuperar")
    mock_journal.mark_transaction_rolled_back.side_effect = asyncio.CancelledError
    with (
        patch.object(SynthesisRunner, "run_pipeline", new_callable=AsyncMock, side_effect=causa),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
        pytest.raises(asyncio.CancelledError),
    ):
        await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])

    mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(1)
    (registro,) = [
        r for r in caplog.records if getattr(r, "pipeline_stage", None) == 7 and str(causa) in r.getMessage()
    ]
    assert registro.tx_id == 1
    assert registro.args == (causa,)
    if tipo_error is ValueError:
        assert registro.exc_info and registro.exc_info[1] is causa


async def test_guard_etapa6_sin_recibo_no_inicia_transaccion(
    caplog: pytest.LogCaptureFixture,
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """La ausencia de recibo no puede abrir la TX ni lanzar el ejecutor."""
    from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto

    almacen_por_defecto().ruta.unlink()
    output = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output.touch()
    resultado = _make_success_result(output)
    with (
        patch.object(SynthesisRunner, "run_pipeline", new_callable=AsyncMock, return_value=resultado) as ejecutar,
        patch.object(SynthesisRunner, "validate_synthesis_esp", new_callable=AsyncMock, return_value=True),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        salida = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a", "patcher_b"])
    assert not salida["success"]
    assert salida["stderr"].startswith("Stage 6 readiness:")
    assert "Acción:" in salida["stderr"]
    (registro,) = [
        r for r in caplog.records if getattr(r, "pipeline_stage", None) == 7 and "Stage 6 readiness" in r.getMessage()
    ]
    assert registro.tx_id is None
    assert salida["stderr"] in registro.getMessage()
    mock_journal.begin_transaction.assert_not_awaited()
    ejecutar.assert_not_awaited()


async def test_guard_etapa6_con_recibo_y_parche_ganador_permite_transaccion(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """El camino verde usa evidencia durable real, no un bypass de prueba."""
    from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto, clave_de_testigo
    from sky_claw.local.tools.wrye_bash_asistida import TestigoPrevio, huella_de_contexto
    from sky_claw.local.tools.wrye_bash_service import _verificar_con_almacen

    perfil = tmp_path / "MO2" / "profiles" / "Default"
    plugins = perfil / "plugins.txt"
    plugins.write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n", encoding="utf-8")
    (perfil / "modlist.txt").write_text("", encoding="utf-8")
    parche = tmp_path / "MO2" / "overwrite" / "Bashed Patch, 0.esp"
    parche.write_bytes(b"TES4" + bytes(64))
    destino = tmp_path / "Skyrim" / "Data" / parche.name
    destino.write_bytes(parche.read_bytes())
    almacen = almacen_por_defecto()
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=destino)
    almacen.guardar(clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(plugins))
    _verificar_con_almacen(
        artefacto=parche, plugins_txt=plugins, destino_data=destino, testigo_previo=None, almacen=almacen
    )
    output = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    output.touch()
    with (
        patch.object(
            SynthesisRunner, "run_pipeline", new_callable=AsyncMock, return_value=_make_success_result(output)
        ) as ejecutar,
        patch.object(SynthesisRunner, "validate_synthesis_esp", new_callable=AsyncMock, return_value=True),
        patch.dict(
            "os.environ",
            {
                "SKYRIM_PATH": str(tmp_path / "Skyrim"),
                "MO2_PATH": str(tmp_path / "MO2"),
                "SYNTHESIS_EXE": str(tmp_path / "Synthesis.exe"),
            },
        ),
    ):
        salida = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a", "patcher_b"])
    assert salida["success"]
    mock_journal.begin_transaction.assert_awaited_once()
    ejecutar.assert_awaited_once()


def test_guard_filtra_splits_historicos_a_partir_del_grupo_explicito(
    synthesis_service: SynthesisPipelineService, tmp_path: pathlib.Path
) -> None:
    from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto, clave_de_testigo
    from sky_claw.local.tools.wrye_bash_asistida import TestigoPrevio, huella_de_contexto
    from sky_claw.local.tools.wrye_bash_service import _verificar_con_almacen

    perfil = tmp_path / "MO2" / "profiles" / "Default"
    plugins = perfil / "plugins.txt"
    plugins.write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n*Synthesis_2.esp\n", encoding="utf-8")
    parche = tmp_path / "Skyrim" / "Data" / "Bashed Patch, 0.esp"
    almacen = almacen_por_defecto()
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=parche)
    almacen.guardar(clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(plugins))
    _verificar_con_almacen(
        artefacto=parche, plugins_txt=plugins, destino_data=parche, testigo_previo=None, almacen=almacen
    )
    plugins.write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n*Synthesis.esp\n", encoding="utf-8")
    assert (
        synthesis_service._readiness_etapa6(
            ("Synthesis.esp",), ("Synthesis",), "Default", tmp_path / "MO2", tmp_path / "Skyrim"
        )
        == "COMMITTED_FRESH"
    )


async def test_mutacion_de_modlist_al_esperar_lock_bloquea_antes_de_tx(
    synthesis_service: SynthesisPipelineService, mock_journal: AsyncMock, tmp_path: pathlib.Path
) -> None:
    """La evaluación ocurre bajo el lock, no antes de esperar por él."""
    modlist = tmp_path / "MO2" / "profiles" / "Default" / "modlist.txt"

    class LockQueMuta:
        snapshots: list[object] = []
        rollback_completed = False

        def __init__(self, **kwargs: object) -> None:
            pass

        async def __aenter__(self):
            modlist.write_text("+Otro mod\n", encoding="utf-8")
            return self

        async def __aexit__(self, *args: object) -> bool:
            return False

    ejecutar = AsyncMock(return_value=_make_failure_result())
    with (
        patch("sky_claw.local.tools.synthesis_service.SnapshotTransactionLock", LockQueMuta),
        patch.object(SynthesisRunner, "run_pipeline", ejecutar),
    ):
        salida = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])
    assert not salida["success"]
    assert "STALE" in salida["message"]
    mock_journal.begin_transaction.assert_not_awaited()
    ejecutar.assert_not_awaited()


async def test_sandbox_consulta_recibo_canonico_no_staging(
    synthesis_service: SynthesisPipelineService, mock_journal: AsyncMock, tmp_path: pathlib.Path
) -> None:
    """El journal diferido no es fuente de evidencia previa a la corrida."""
    from sky_claw.app.db.journal import StagingJournal

    copia = tmp_path / "sandbox" / "overwrite"
    copia.mkdir(parents=True)
    salida = copia / "Synthesis.esp"
    salida.touch()
    staging = StagingJournal(mock_journal)
    synthesis_service._journal = staging
    synthesis_service._output_path = copia

    async def publicar(*args, **kwargs):
        from tests._perfil_mo2_sintetico import sembrar_synthesis

        sembrar_synthesis(copia)
        return _make_success_result(salida)

    with (
        patch.object(StagingJournal, "get_last_operation", side_effect=AssertionError("no consultar staging")),
        patch.object(SynthesisRunner, "run_pipeline", publicar),
    ):
        resultado = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])
    assert resultado["success"]
    assert len(list(copia.glob("*.json.mohidden"))) == 1
    mock_journal.begin_transaction.assert_awaited_once()


async def test_guard_observa_mutacion_durante_contencion_real_del_lock(
    synthesis_service: SynthesisPipelineService,
    lock_manager: DistributedLockManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Una contención SQLite real fuerza la mutación antes de adquirir el lock."""
    import sky_claw.app.db.locks as locks_module

    lock_manager._max_retries = 10
    lock_manager._backoff_base = 0.3
    rival = await lock_manager.acquire_lock(SynthesisPipelineService.RESOURCE_ID, "rival")
    esperando = asyncio.Event()

    def observar_log(mensaje: str, *args: object, **kwargs: object) -> None:
        if mensaje.startswith("Lock busy, retrying"):
            esperando.set()

    ejecutar = AsyncMock(return_value=_make_failure_result())
    rival_liberado = False
    with (
        patch.object(locks_module.logger, "debug", side_effect=observar_log),
        patch.object(SynthesisRunner, "run_pipeline", ejecutar),
    ):
        tarea = asyncio.create_task(synthesis_service.execute_pipeline(patcher_ids=["patcher_a"]))
        try:
            await asyncio.wait_for(esperando.wait(), timeout=10)
            modlist = tmp_path / "MO2" / "profiles" / "Default" / "modlist.txt"
            modlist.write_text("+Otro mod\n", encoding="utf-8")
            rival_liberado = await lock_manager.release_lock(
                rival.resource_id, rival.agent_id, acquired_at=rival.acquired_at
            )
            assert rival_liberado
            salida = await asyncio.wait_for(tarea, timeout=10)
        finally:
            if not rival_liberado:
                await lock_manager.release_lock(rival.resource_id, rival.agent_id, acquired_at=rival.acquired_at)
            if not tarea.done():
                tarea.cancel()
                await asyncio.gather(tarea, return_exceptions=True)
    assert not salida["success"]
    assert "STALE" in salida["message"]
    mock_journal.begin_transaction.assert_not_awaited()
    ejecutar.assert_not_awaited()


@pytest.mark.parametrize("estado_existente", [False, True], ids=["directorio-ausente", "directorio-vacio"])
async def test_guard_sin_almacen_no_modifica_arbol_runtime(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    estado_existente: bool,
) -> None:
    """Una denegación no crea ni directorios, ni el JSON, ni lockfiles."""
    from sky_claw.config import SystemPaths

    raiz = tmp_path / "runtime_nuevo"
    if estado_existente:
        raiz.mkdir()
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: raiz))
    antes = sorted(str(p.relative_to(raiz)) for p in raiz.rglob("*")) if raiz.exists() else []
    ejecutar = AsyncMock(return_value=_make_failure_result())
    with patch.object(SynthesisRunner, "run_pipeline", ejecutar):
        resultado = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])
    despues = sorted(str(p.relative_to(raiz)) for p in raiz.rglob("*")) if raiz.exists() else []
    assert not resultado["success"]
    assert "MISSING" in resultado["message"]
    assert raiz.exists() == estado_existente
    assert despues == antes
    mock_journal.begin_transaction.assert_not_awaited()
    ejecutar.assert_not_awaited()


def test_guard_ignora_mod_salida_y_lee_recibo_una_vez(
    synthesis_service: SynthesisPipelineService, tmp_path: pathlib.Path
) -> None:
    from sky_claw.local.tools.etapa6_testigos import AlmacenJSON
    from sky_claw.local.tools.output_targets import SYNTHESIS_MANAGED_MOD_NAME

    synthesis_service._data_visibility_domain = "virtual_usvfs"
    mods = tmp_path / "MO2" / "mods"
    (mods / SYNTHESIS_MANAGED_MOD_NAME).mkdir(parents=True)
    synthesis_service._path_resolver.get_mo2_mods_path_best_effort.return_value = mods
    modlist = tmp_path / "MO2" / "profiles" / "Default" / "modlist.txt"
    modlist.write_text(f"+{SYNTHESIS_MANAGED_MOD_NAME}\n", encoding="utf-8")
    leer = AlmacenJSON.leer_recibo
    with patch.object(AlmacenJSON, "leer_recibo", autospec=True, side_effect=leer) as lecturas:
        assert (
            synthesis_service._readiness_etapa6(
                ("Synthesis.esp",), ("Synthesis",), "Default", tmp_path / "MO2", tmp_path / "Skyrim"
            )
            == "COMMITTED_FRESH"
        )
        assert lecturas.call_count == 1
    modlist.write_text(f"+{SYNTHESIS_MANAGED_MOD_NAME}\n+Otro\n", encoding="utf-8")
    assert (
        synthesis_service._readiness_etapa6(
            ("Synthesis.esp",), ("Synthesis",), "Default", tmp_path / "MO2", tmp_path / "Skyrim"
        )
        == "STALE"
    )


async def test_sandbox_sin_recibo_no_inicia_transaccion(
    synthesis_service: SynthesisPipelineService, mock_journal: AsyncMock, tmp_path: pathlib.Path
) -> None:
    from sky_claw.app.db.journal import StagingJournal
    from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto

    almacen_por_defecto().ruta.unlink()
    copia = tmp_path / "sandbox" / "overwrite"
    copia.mkdir(parents=True)
    synthesis_service._journal = StagingJournal(mock_journal)
    synthesis_service._output_path = copia
    ejecutar = AsyncMock(return_value=_make_failure_result())
    with patch.object(SynthesisRunner, "run_pipeline", ejecutar):
        resultado = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])
    assert not resultado["success"]
    assert "MISSING" in resultado["message"]
    mock_journal.begin_transaction.assert_not_awaited()
    ejecutar.assert_not_awaited()


def test_guard_salida_clasica_solo_cuando_es_destino(
    synthesis_service: SynthesisPipelineService, tmp_path: pathlib.Path
) -> None:
    from sky_claw.local.tools.output_targets import SYNTHESIS_MOD_NAME

    mo2 = tmp_path / "MO2"
    mods = mo2 / "mods"
    (mods / SYNTHESIS_MOD_NAME).mkdir(parents=True)
    synthesis_service._path_resolver.get_mo2_mods_path_best_effort.return_value = mods
    modlist = mo2 / "profiles" / "Default" / "modlist.txt"
    modlist.write_text(f"+{SYNTHESIS_MOD_NAME}\n", encoding="utf-8")
    # No se ignora un mod del usuario si el destino real sigue siendo overwrite.
    assert (
        synthesis_service._readiness_etapa6(
            ("Synthesis.esp",), ("Synthesis",), "Default", tmp_path / "MO2", tmp_path / "Skyrim"
        )
        == "STALE"
    )
    (mo2 / "overwrite").rmdir()
    assert (
        synthesis_service._readiness_etapa6(
            ("Synthesis.esp",), ("Synthesis",), "Default", tmp_path / "MO2", tmp_path / "Skyrim"
        )
        == "COMMITTED_FRESH"
    )


def test_guard_sandbox_no_excluye_mod_clasico_ajeno(
    synthesis_service: SynthesisPipelineService, tmp_path: pathlib.Path
) -> None:
    mo2 = tmp_path / "MO2"
    (mo2 / "overwrite").rmdir()
    mods = mo2 / "mods"
    (mods / "Synthesis Output").mkdir(parents=True)
    synthesis_service._path_resolver.get_mo2_mods_path_best_effort.return_value = mods
    synthesis_service._output_path = tmp_path / "sandbox" / "overwrite"
    (mo2 / "profiles" / "Default" / "modlist.txt").write_text("+Synthesis Output\n", encoding="utf-8")
    assert (
        synthesis_service._readiness_etapa6(
            ("Synthesis.esp",), ("Synthesis",), "Default", tmp_path / "MO2", tmp_path / "Skyrim"
        )
        == "STALE"
    )


async def test_guard_denegado_no_crea_ni_restaura_snapshots(
    synthesis_service: SynthesisPipelineService,
    snapshot_manager: FileSnapshotManager,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto

    almacen_por_defecto().ruta.unlink()
    salida = tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    salida.write_bytes(b"original")
    antes = set((tmp_path / "snapshots").rglob("*"))
    with (
        patch.object(snapshot_manager, "create_snapshot", wraps=snapshot_manager.create_snapshot) as crear,
        patch.object(snapshot_manager, "restore_snapshot", wraps=snapshot_manager.restore_snapshot) as restaurar,
        patch.object(SynthesisRunner, "run_pipeline", new_callable=AsyncMock) as ejecutar,
    ):
        resultado = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"], create_snapshot=True)
    assert not resultado["success"] and "MISSING" in resultado["message"]
    crear.assert_not_awaited()
    restaurar.assert_not_awaited()
    ejecutar.assert_not_awaited()
    mock_journal.begin_transaction.assert_not_awaited()
    assert salida.read_bytes() == b"original"
    assert set((tmp_path / "snapshots").rglob("*")) == antes


def test_error_de_enlace_en_readiness_deja_warning_con_ruta(
    synthesis_service: SynthesisPipelineService,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from sky_claw.local.tools import stage_readiness

    def fallar(_perfil):
        raise OSError("enlace inseguro: /ruta/perfil")

    monkeypatch.setattr(stage_readiness, "capturar_perfil", fallar)
    assert (
        synthesis_service._readiness_etapa6(
            ("Synthesis.esp",), ("Synthesis",), "Default", tmp_path / "MO2", tmp_path / "Skyrim"
        )
        == "STALE"
    )
    assert "/ruta/perfil" in caplog.text and "enlace inseguro" in caplog.text


@pytest.mark.parametrize("raiz_cambiada", ["mo2", "game"])
def test_guard_rechaza_raices_distintas_del_runner(
    synthesis_service: SynthesisPipelineService, tmp_path: pathlib.Path, raiz_cambiada: str
) -> None:
    mo2_esperado, game_esperado = tmp_path / "MO2", tmp_path / "Skyrim"
    otro = tmp_path / "otra_instancia"
    otro.mkdir()
    if raiz_cambiada == "mo2":
        synthesis_service._path_resolver.get_mo2_instance_data_root.return_value = otro
    else:
        synthesis_service._path_resolver.get_skyrim_path.return_value = otro
    assert (
        synthesis_service._readiness_etapa6(("Synthesis.esp",), ("Synthesis",), "Default", mo2_esperado, game_esperado)
        == "STALE"
    )


def test_error_de_programacion_en_readiness_se_registra(
    synthesis_service: SynthesisPipelineService,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from sky_claw.local.tools import stage_readiness

    def fallar(_perfil):
        raise ValueError("fallo interno de prueba")

    monkeypatch.setattr(stage_readiness, "capturar_perfil", fallar)
    assert (
        synthesis_service._readiness_etapa6(
            ("Synthesis.esp",), ("Synthesis",), "Default", tmp_path / "MO2", tmp_path / "Skyrim"
        )
        == "STALE"
    )
    assert "fallo interno de prueba" in caplog.text


@pytest.mark.parametrize("raiz_cambiada", ["mo2", "game"])
async def test_cambio_de_instancia_al_esperar_lock_bloquea_antes_de_tx(
    synthesis_service: SynthesisPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
    raiz_cambiada: str,
) -> None:
    import shutil

    origen = tmp_path / ("MO2" if raiz_cambiada == "mo2" else "Skyrim")
    otra = tmp_path / "otra_instancia"
    shutil.copytree(origen, otra)
    resolver = synthesis_service._path_resolver

    class LockQueCambiaRaiz:
        snapshots: list[object] = []
        rollback_completed = False

        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self):
            if raiz_cambiada == "mo2":
                resolver.get_mo2_instance_data_root.return_value = otra
            else:
                resolver.get_skyrim_path.return_value = otra
            return self

        async def __aexit__(self, *_args: object) -> bool:
            return False

    ejecutar = AsyncMock(return_value=_make_failure_result())
    with (
        patch("sky_claw.local.tools.synthesis_service.SnapshotTransactionLock", LockQueCambiaRaiz),
        patch.object(SynthesisRunner, "run_pipeline", ejecutar),
    ):
        resultado = await synthesis_service.execute_pipeline(patcher_ids=["patcher_a"])
    assert not resultado["success"] and "STALE" in resultado["message"]
    mock_journal.begin_transaction.assert_not_awaited()
    ejecutar.assert_not_awaited()
