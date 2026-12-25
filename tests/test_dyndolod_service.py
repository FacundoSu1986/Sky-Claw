"""Tests for DynDOLODPipelineService.

Sprint 2, Fase 3: Validates transactional pipeline execution, event
publication, journal lifecycle, and rollback on unexpected errors.
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import logging
import pathlib
import threading
import time
import types
import warnings
from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import sky_claw.local.tools.dyndolod_runner
import sky_claw.local.tools.dyndolod_service
from sky_claw.app.core.event_bus import CoreEventBus
from sky_claw.app.db.locks import (
    DistributedLockManager,
    LockAcquisitionError,
    LockInfo,
    LockLeaseLostError,
)
from sky_claw.app.db.snapshot_manager import FileSnapshotManager, SnapshotInfo
from sky_claw.local.tools.dyndolod_runner import (
    MARCADORES_DE_COMPLETITUD,
    DynDOLODConfig,
    DynDOLODExecutionError,
    DynDOLODPipelineResult,
    DynDOLODRunner,
    DynDOLODTimeoutError,
    DynDOLODValidationError,
    ReadinessMode,
    ToolExecutionResult,
)
from sky_claw.local.tools.dyndolod_service import DynDOLODPipelineService
from sky_claw.local.tools.output_targets import HerramientaDynDOLOD, derivar_layout_de_dyndolod
from sky_claw.local.validators.preflight import (
    PreflightCheck,
    PreflightReport,
    PreflightStatus,
)
from sky_claw.logging_config import correlacion_de_transaccion, pipeline_tx_id_var
from tests._symlink_guard import crear_junction, junction_guard, symlink_guard


def _mock_config(tmp_path: pathlib.Path) -> MagicMock:
    """``DynDOLODConfig`` mockeado, con un ``output_layout`` REAL.

    El servicio deriva los subroots exclusivos de ``runner._config.output_layout``;
    un ``MagicMock`` desnudo haría que ``layout.texgen_root / nombre`` sea otro
    mock y el ``DirectoryRollback`` explotaría con un target no-Path.
    """
    config = MagicMock()
    config.output_layout = derivar_layout_de_dyndolod(external_work_root=tmp_path / "Work Root")
    # P2.2: sin fence cableado, el runner mockeado no consulta ownership.
    config.fence_ownership = None
    return config


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def mock_lock_manager() -> AsyncMock:
    mgr = AsyncMock(spec=DistributedLockManager)
    # Par acquire/get_lock_info COHERENTES para assert_owned (mismo objeto ⇒
    # token acquired_at matchea).
    lock_info_fija = LockInfo(
        resource_id="dyndolod-pipeline",
        agent_id="dyndolod-pipeline-service",
        acquired_at=time.time(),
        expires_at=time.time() + 3600.0,
    )
    mgr.acquire_lock = AsyncMock(return_value=lock_info_fija)
    mgr.get_lock_info = AsyncMock(return_value=lock_info_fija)
    mgr.release_lock = AsyncMock(return_value=True)
    return mgr


@pytest.fixture
def mock_snapshot_manager() -> AsyncMock:
    mgr = AsyncMock(spec=FileSnapshotManager)
    mgr.create_snapshot = AsyncMock(
        return_value=SnapshotInfo(
            snapshot_id="snap-001",
            original_path="/mods/DynDOLOD Output/DynDOLOD.esp",
            snapshot_path="/snapshots/snap-001",
            checksum="abc123",
            size_bytes=1024,
            created_at=MagicMock(),
            metadata=None,
        )
    )
    mgr.restore_snapshot = AsyncMock(return_value=True)
    return mgr


@pytest.fixture
def mock_journal() -> AsyncMock:
    journal = AsyncMock()
    journal.begin_transaction = AsyncMock(return_value=42)
    journal.commit_transaction = AsyncMock()
    journal.mark_transaction_rolled_back = AsyncMock()
    journal.log_operation = AsyncMock()
    # D2 (PR #493): sin handoff activo por defecto — los tests preexistentes
    # ejercitan la semántica legacy ("sin handoff → camino histórico").
    journal.consultar_handoff_activo = AsyncMock(return_value=None)
    # Post-D2 (F-002): sin evidencia huérfana por defecto — el hot path no debe
    # correr el digest real del árbol en estos tests de comportamiento legacy.
    journal.transacciones_que_nombran = AsyncMock(return_value=[])
    return journal


@pytest.fixture
def mock_path_resolver() -> MagicMock:
    resolver = MagicMock()
    resolver.get_skyrim_path = MagicMock(return_value=None)
    resolver.get_mo2_path = MagicMock(return_value=None)
    resolver.get_mo2_instance_data_root = MagicMock(return_value=None)
    resolver.get_mo2_mods_path = MagicMock(return_value=None)
    resolver.get_dyndolod_exe = MagicMock(return_value=None)
    resolver.get_texgen_exe = MagicMock(return_value=None)
    return resolver


@pytest.fixture
def mock_event_bus() -> AsyncMock:
    bus = AsyncMock(spec=CoreEventBus)
    bus.publish = AsyncMock()
    return bus


@pytest.fixture
def service(
    mock_lock_manager: AsyncMock,
    mock_snapshot_manager: AsyncMock,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    mock_event_bus: AsyncMock,
) -> DynDOLODPipelineService:
    return DynDOLODPipelineService(
        lock_manager=mock_lock_manager,
        snapshot_manager=mock_snapshot_manager,
        journal=mock_journal,
        path_resolver=mock_path_resolver,
        event_bus=mock_event_bus,
        mo2_profile="Default",  # D2: el gate de perfil exige identidad de dueño
    )


@pytest.mark.asyncio
async def test_cobertura_de_staging_no_confirmada_no_es_critica(
    service: DynDOLODPipelineService,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """La cobertura cruda pendiente es una limitación conocida, no un fallo de rollback."""
    rollback = MagicMock(rollback_completed=True)

    with caplog.at_level(logging.DEBUG, logger="SkyClaw.DynDOLODPipelineService"):
        rolled_back = await service._cerrar_tx_tras_rollback(
            42,
            [rollback],
            journal_committed=False,
            mutation_started=True,
            mutation_coverage_complete=False,
            contexto="fallo del pipeline",
        )

    assert rolled_back is False
    assert caplog.records[-1].levelno == logging.WARNING
    assert "staging" in caplog.records[-1].message
    assert not any(record.levelno >= logging.ERROR for record in caplog.records)
    service._journal.mark_transaction_rolled_back.assert_not_awaited()


def _make_success_result(
    *,
    run_texgen: bool = True,
    texgen_mod: pathlib.Path | None = None,
    dyndolod_mod: pathlib.Path | None = None,
    dyndolod_output: pathlib.Path | None = pathlib.Path("/tmp/DynDOLOD_Output"),
) -> DynDOLODPipelineResult:
    """Construye un ``DynDOLODPipelineResult`` exitoso.

    ``dyndolod_output`` permite el caso U-06 de ``_find_dyndolod_output`` que no
    ubicó la salida (``None``); su default conserva el comportamiento previo.
    ``ToolExecutionResult`` es frozen, así que hay que fijarlo al construir.
    """
    texgen_result = (
        ToolExecutionResult(
            success=True,
            tool_name="TexGen",
            return_code=0,
            stdout="OK",
            stderr="",
            output_path=pathlib.Path("/tmp/textures"),
            duration_seconds=10.0,
        )
        if run_texgen
        else None
    )

    dyndolod_result = ToolExecutionResult(
        success=True,
        tool_name="DynDOLOD",
        return_code=0,
        stdout="OK",
        stderr="",
        output_path=dyndolod_output,
        duration_seconds=30.0,
    )

    return DynDOLODPipelineResult(
        success=True,
        texgen_result=texgen_result,
        dyndolod_result=dyndolod_result,
        texgen_mod_path=texgen_mod or pathlib.Path("/mods/TexGen Output"),
        dyndolod_mod_path=dyndolod_mod or pathlib.Path("/mods/DynDOLOD Output"),
        errors=[],
    )


def _make_failure_result() -> DynDOLODPipelineResult:
    """Helper to build a failed DynDOLODPipelineResult."""
    return DynDOLODPipelineResult(
        success=False,
        texgen_result=None,
        dyndolod_result=None,
        errors=["TexGen failed"],
    )


# =============================================================================
# Happy path
# =============================================================================


@pytest.mark.asyncio
async def test_execute_success_publishes_events(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Successful pipeline publishes started and completed events."""
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(return_value=_make_success_result())
    mock_runner.validate_dyndolod_output = AsyncMock(return_value=True)

    # Provide _config for path resolution
    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config

    service._runner = mock_runner

    result = await service.execute(preset="High", run_texgen=True, create_snapshot=False)

    assert result["success"] is True

    # Verify started + completed events published
    assert mock_event_bus.publish.call_count == 2
    started_event = mock_event_bus.publish.call_args_list[0][0][0]
    completed_event = mock_event_bus.publish.call_args_list[1][0][0]
    assert started_event.topic == "pipeline.dyndolod.started"
    assert completed_event.topic == "pipeline.dyndolod.completed"
    assert completed_event.payload["success"] is True

    # Journal committed
    mock_journal.begin_transaction.assert_called_once()
    mock_journal.commit_transaction.assert_called_once_with(42)
    mock_journal.mark_transaction_rolled_back.assert_not_called()


@pytest.mark.asyncio
async def test_execute_success_returns_pipeline_data(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """Successful execution returns dataclass fields in the dict."""
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(return_value=_make_success_result())
    mock_runner.validate_dyndolod_output = AsyncMock(return_value=True)

    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config

    service._runner = mock_runner

    result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    assert result["success"] is True
    assert "duration_seconds" in result


# =============================================================================
# Domain error handling
# =============================================================================


@pytest.mark.asyncio
async def test_execute_domain_error_sin_snapshot_deja_tx_pendiente(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Sin snapshot, un error posterior al runner no puede afirmar rollback."""
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(return_value=_make_failure_result())

    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config

    service._runner = mock_runner

    result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    assert result["success"] is False
    assert result["rolled_back"] is False

    mock_journal.mark_transaction_rolled_back.assert_not_called()
    mock_journal.commit_transaction.assert_not_called()

    # Completed event emitted with error
    completed_calls = [
        c for c in mock_event_bus.publish.call_args_list if c[0][0].topic == "pipeline.dyndolod.completed"
    ]
    assert len(completed_calls) == 1
    assert completed_calls[0][0][0].payload["success"] is False


@pytest.mark.asyncio
async def test_execute_timeout_error_deja_tx_pendiente(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Un timeout puede haber tocado staging no protegido: la TX queda pendiente."""
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(
        side_effect=DynDOLODTimeoutError(timeout_seconds=14400, tool_name="DynDOLOD")
    )

    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config

    service._runner = mock_runner

    result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    assert result["success"] is False
    assert result["rolled_back"] is False
    mock_journal.mark_transaction_rolled_back.assert_not_called()


# =============================================================================
# PREVENCIÓN T11: Unexpected exception safety net
# =============================================================================


@pytest.mark.asyncio
async def test_unexpected_oserror_reports_pending_and_emits_completed(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Un OSError post-run deja PENDING si las mutaciones no están cubiertas."""
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(side_effect=OSError("Disk full during validation"))

    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config

    service._runner = mock_runner

    result = await service.execute(preset="Low", run_texgen=False, create_snapshot=False)

    # Must NOT raise — returns error dict
    assert result["success"] is False
    assert result["rolled_back"] is False
    assert "Disk full" in result["errors"][0]

    mock_journal.mark_transaction_rolled_back.assert_not_called()
    mock_journal.commit_transaction.assert_not_called()

    # Completed event emitted with error details
    completed_calls = [
        c for c in mock_event_bus.publish.call_args_list if c[0][0].topic == "pipeline.dyndolod.completed"
    ]
    assert len(completed_calls) == 1
    payload = completed_calls[0][0][0].payload
    assert payload["success"] is False
    assert payload["rolled_back"] is False


@pytest.mark.asyncio
async def test_unexpected_error_no_intenta_cerrar_journal_sin_cobertura(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Sin cobertura completa ni siquiera intenta el cierre best-effort del journal."""
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(side_effect=RuntimeError("Unexpected crash"))

    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config

    service._runner = mock_runner

    result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    assert result["success"] is False
    assert result["rolled_back"] is False
    mock_journal.mark_transaction_rolled_back.assert_not_called()

    # Completed event still emitted
    completed_calls = [
        c for c in mock_event_bus.publish.call_args_list if c[0][0].topic == "pipeline.dyndolod.completed"
    ]
    assert len(completed_calls) == 1


# =============================================================================
# Lock contention
# =============================================================================


@pytest.mark.asyncio
async def test_lock_acquisition_failure_returns_error(
    service: DynDOLODPipelineService,
    mock_lock_manager: AsyncMock,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """LockAcquisitionError returns error dict without touching journal."""
    mock_lock_manager.acquire_lock = AsyncMock(
        side_effect=LockAcquisitionError("dyndolod-pipeline", "dyndolod-pipeline-service")
    )

    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config
    service._runner = mock_runner

    result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    assert result["success"] is False
    assert "Lock acquisition failed" in result["errors"][0]

    # Journal never started
    mock_journal.begin_transaction.assert_not_called()
    mock_journal.commit_transaction.assert_not_called()
    mock_journal.mark_transaction_rolled_back.assert_not_called()


# =============================================================================
# Init failure
# =============================================================================


@pytest.mark.asyncio
async def test_runner_init_failure_returns_error(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
) -> None:
    """If _ensure_runner raises, execute returns error dict with events."""
    with patch.dict("os.environ", {}, clear=True):
        result = await service.execute(preset="Medium", run_texgen=True)

    assert result["success"] is False
    assert len(result["errors"]) > 0

    # Both started and completed events still published
    assert mock_event_bus.publish.call_count == 2


# =============================================================================
# Validation failure
# =============================================================================


@pytest.mark.asyncio
async def test_validation_failure_deja_tx_pendiente(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """La validación falla después del runner: staging puede quedar parcial.

    También ancla la NO-duplicación (review Qodo, PR #464, "Duplicación de
    señal" + "Sobreconteo de señal"): antes del primer fix, el guard de
    ``validate_dyndolod_output`` logueaba el incidente Y el handler de dominio lo
    volvía a loguear al capturar el ``DynDOLODExecutionError`` que ese mismo
    guard lanza. El guard ya no loguea; su mensaje llega al handler vía
    ``str(exc)``. Y antes del segundo fix, tanto el handler como
    ``_log_result_error`` llevaban ``pipeline_stage`` — un ``COUNT(*) WHERE
    pipeline_stage=9`` contaba 2 por este incidente (más el CRITICAL de rollback
    incompleto que este mismo escenario dispara: 3, no 2 — la primera versión de
    este test filtraba solo ``levelno == ERROR`` y ese CRITICAL quedaba invisible
    al ancla, exactamente el hueco que la review señaló). Ahora
    ``_log_result_error`` está exento (`_REGISTROS_EXENTOS_DE_ETAPA`, identificado
    por `operation_type`), así que el conteo por etapa baja a 2: el handler +
    el CRITICAL de rollback incompleto — dos hechos reales distintos (la etapa
    falló, y el rollback no cerró), no una repetición del mismo incidente.
    """
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(return_value=_make_success_result())
    mock_runner.validate_dyndolod_output = AsyncMock(return_value=False)

    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config

    service._runner = mock_runner

    with caplog.at_level(logging.WARNING, logger="SkyClaw.DynDOLODPipelineService"):
        result = await service.execute(preset="High", run_texgen=True, create_snapshot=False)

    assert result["success"] is False
    assert result["rolled_back"] is False
    mock_journal.mark_transaction_rolled_back.assert_not_called()

    con_etapa = [r for r in caplog.records if getattr(r, "pipeline_stage", None) is not None]
    assert len(con_etapa) == 2, (
        f"se esperaban 2 registros con pipeline_stage (handler + rollback incompleto), "
        f"no {len(con_etapa)}: {[(r.levelname, r.getMessage()) for r in con_etapa]}"
    )
    textos = [r.getMessage() for r in con_etapa]
    assert any("DynDOLOD output validation failed" in texto for texto in textos), (
        "el mensaje del guard se perdió al dejar de loguearlo ahí directamente"
    )
    assert all(r.tx_id is not None for r in con_etapa), "los registros con etapa deben correlacionarse por tx_id"

    outcome = [r for r in caplog.records if getattr(r, "operation_type", None) == "dyndolod_pipeline_failed"]
    assert len(outcome) == 1, "el outcome-record (_log_result_error) debe seguir emitiéndose, sin pipeline_stage"
    assert getattr(outcome[0], "pipeline_stage", None) is None
    assert outcome[0].tx_id is not None
    # El resultado del rollback viaja en el outcome-record (review Qodo, PR #464,
    # "Perdida de senal" 2a vuelta): al adelantar el logger.error del handler se
    # perdio el "rolled_back=%s" de su mensaje, y en la rama de EXITO del rollback
    # no quedaba ningun registro que lo dijera — solo el dict que devuelve execute().
    assert outcome[0].rolled_back is False


@pytest.mark.asyncio
async def test_exit_cero_sin_output_path_no_se_reporta_como_exito(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """U-06: exit 0 pero SIN directorio de salida localizable no es éxito.

    ``_find_dyndolod_output`` devuelve ``None`` cuando no encuentra el output en
    ninguna de sus ubicaciones candidatas (solo loguea un warning). El guard de
    validación estaba encadenado a ``and result.dyndolod_result.output_path``, así
    que con ``None`` la validación se SALTEABA entera y el ritual commiteaba el
    journal reportando éxito — falso verde por exit-code (U-06) sobre un estado
    donde no se sabe si DynDOLOD escribió algo.

    También ancla la NO-duplicación (review Qodo, PR #464, "Duplicación de
    señal" + "Sobreconteo de señal") — ver `test_validation_failure_deja_tx_pendiente`
    para el detalle del conteo esperado; acá se ejercita el guard hermano de
    "sin directorio de salida localizable".
    """
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(return_value=_make_success_result(dyndolod_output=None))
    mock_runner.validate_dyndolod_output = AsyncMock(return_value=True)

    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config

    service._runner = mock_runner

    with caplog.at_level(logging.WARNING, logger="SkyClaw.DynDOLODPipelineService"):
        result = await service.execute(preset="High", run_texgen=True, create_snapshot=False)

    assert result["success"] is False
    assert result["rolled_back"] is False
    mock_journal.commit_transaction.assert_not_called()
    mock_journal.mark_transaction_rolled_back.assert_not_called()
    # Sin path no hay nada que validar: el fallo es anterior a la validación.
    mock_runner.validate_dyndolod_output.assert_not_awaited()

    con_etapa = [r for r in caplog.records if getattr(r, "pipeline_stage", None) is not None]
    assert len(con_etapa) == 2, (
        f"se esperaban 2 registros con pipeline_stage (handler + rollback incompleto), "
        f"no {len(con_etapa)}: {[(r.levelname, r.getMessage()) for r in con_etapa]}"
    )
    textos = [r.getMessage() for r in con_etapa]
    assert any("DynDOLOD no dejó un directorio de salida localizable" in texto for texto in textos), (
        "el mensaje del guard se perdió al dejar de loguearlo ahí directamente"
    )
    assert all(r.tx_id is not None for r in con_etapa), "los registros con etapa deben correlacionarse por tx_id"

    outcome = [r for r in caplog.records if getattr(r, "operation_type", None) == "dyndolod_pipeline_failed"]
    assert len(outcome) == 1, "el outcome-record (_log_result_error) debe seguir emitiéndose, sin pipeline_stage"
    assert getattr(outcome[0], "pipeline_stage", None) is None
    assert outcome[0].tx_id is not None
    # El resultado del rollback viaja en el outcome-record (review Qodo, PR #464,
    # "Perdida de senal" 2a vuelta): al adelantar el logger.error del handler se
    # perdio el "rolled_back=%s" de su mensaje, y en la rama de EXITO del rollback
    # no quedaba ningun registro que lo dijera — solo el dict que devuelve execute().
    assert outcome[0].rolled_back is False


@pytest.mark.asyncio
async def test_exit_cero_sin_dyndolod_result_no_se_reporta_como_exito(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """U-06 (review Qodo): la otra mitad del guard encadenado.

    Hoy ``run_full_pipeline`` computa ``success`` exigiendo ``dyndolod_result is
    not None``, así que este estado NO es alcanzable — pero el tipo lo permite, y
    el criterio del repo (U-11) es no reportar éxito sobre un estado indeterminado
    solo porque "no debería pasar". Sin este guard, un ``dyndolod_result`` en
    ``None`` volvería a saltear la validación entera y commitear como éxito.
    """
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(
        return_value=DynDOLODPipelineResult(
            success=True,
            texgen_result=None,
            dyndolod_result=None,
            errors=[],
        )
    )
    mock_runner.validate_dyndolod_output = AsyncMock(return_value=True)

    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config

    service._runner = mock_runner

    result = await service.execute(preset="High", run_texgen=False, create_snapshot=False)

    assert result["success"] is False
    assert result["rolled_back"] is False
    mock_journal.commit_transaction.assert_not_called()
    mock_journal.mark_transaction_rolled_back.assert_not_called()
    mock_runner.validate_dyndolod_output.assert_not_awaited()


# =============================================================================
# Tests: DynDOLODPipelineService — dry_run / preview (plan-only estimate)
# =============================================================================


@pytest.mark.asyncio
async def test_execute_dry_run_estimates_lods_without_running(
    service: DynDOLODPipelineService,
    mock_path_resolver: MagicMock,
    mock_event_bus: AsyncMock,
    mock_journal: AsyncMock,
    mock_lock_manager: AsyncMock,
) -> None:
    """dry_run=True returns a plan-only LOD estimate; runs no exe, touches nothing.

    DynDOLOD is the most expensive stage (GBs, 30+ min) so the preview must NOT
    run it: no runner, no lock, no journal transaction, no events.  The estimate
    is derived from the resolver paths alone (no DynDOLOD binary required).
    """
    mods = pathlib.Path("/mods")
    mock_path_resolver.get_mo2_mods_path = MagicMock(return_value=mods)

    result = await service.execute(preset="High", run_texgen=True, dry_run=True)

    assert result["status"] == "dry_run_preview"
    change_set = result["change_set"]
    assert change_set["stage"] == "dyndolod"
    assert change_set["executed_for_real"] is False

    plan = change_set["lod_plan"]
    assert plan["preset"] == "High"
    assert "DynDOLOD.esp" in plan["would_generate"]
    assert any("DynDOLOD Output" in d for d in plan["output_dirs"])

    # The whole expensive path is skipped: nothing locked, journaled, or emitted.
    mock_lock_manager.acquire_lock.assert_not_awaited()
    mock_journal.begin_transaction.assert_not_awaited()
    mock_event_bus.publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_dry_run_without_texgen_omits_texgen(
    service: DynDOLODPipelineService,
    mock_path_resolver: MagicMock,
) -> None:
    """run_texgen=False keeps TexGen out of the estimated outputs."""
    mock_path_resolver.get_mo2_mods_path = MagicMock(return_value=pathlib.Path("/mods"))

    result = await service.execute(preset="Medium", run_texgen=False, dry_run=True)

    plan = result["change_set"]["lod_plan"]
    assert plan["preset"] == "Medium"
    assert not any("TexGen" in item for item in plan["would_generate"])


# =============================================================================
# DD-1: rollback move-aside del directorio DynDOLOD Output/
# =============================================================================


def _mock_runner_with_output(mods: pathlib.Path) -> AsyncMock:
    """Runner mock con _config real y los nombres de mod expuestos."""
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_config = _mock_config(mods)
    mock_config.mo2_mods_path = mods
    mock_runner._config = mock_config
    # spec=DynDOLODRunner deja los class attrs como Mock; fijarlos a los strings reales.
    mock_runner.DYNDOLLOD_MOD_NAME = "DynDOLOD Output"
    mock_runner.TEXGEN_MOD_NAME = "TexGen Output"
    return mock_runner


@pytest.mark.asyncio
async def test_directory_rollback_restores_output_on_failure(
    service: DynDOLODPipelineService,
    mock_snapshot_manager: AsyncMock,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """El output vuelve, pero staging no cubierto impide afirmar rollback total."""
    mods = tmp_path / "mods"
    output_dir = mods / "DynDOLOD Output"
    output_dir.mkdir(parents=True)
    (output_dir / "sentinel.esp").write_text("ORIGINAL", encoding="utf-8")
    (output_dir / "textures").mkdir()
    (output_dir / "textures" / "a.dds").write_bytes(b"\xde\xad")

    runner = _mock_runner_with_output(mods)

    async def _fake_pipeline(**_kwargs: object) -> DynDOLODPipelineResult:
        # El move-aside dejó el dir movido; el runner "regenera" un parcial y falla.
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "partial.esp").write_text("PARTIAL", encoding="utf-8")
        raise DynDOLODExecutionError("boom durante la generación")

    runner.run_full_pipeline = AsyncMock(side_effect=_fake_pipeline)
    service._runner = runner

    result = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert result["success"] is False
    assert result["rolled_back"] is False
    mock_journal.mark_transaction_rolled_back.assert_not_called()
    # Directorio original restaurado byte-a-byte; el parcial se descartó.
    assert (output_dir / "sentinel.esp").read_text(encoding="utf-8") == "ORIGINAL"
    assert (output_dir / "textures" / "a.dds").read_bytes() == b"\xde\xad"
    assert not (output_dir / "partial.esp").exists()
    assert not list(mods.glob("DynDOLOD Output.rollback-*"))  # sin backups huérfanos
    # El .esp ya NO se snapshotea vía FileSnapshotManager (target_files=[]).
    mock_snapshot_manager.create_snapshot.assert_not_called()


@pytest.mark.asyncio
async def test_staging_parcial_deja_tx_pendiente_aunque_output_se_restaure(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """No se declara rollback total sobre staging que el move-aside no protege."""
    mods = tmp_path / "mods"
    output_dir = mods / "DynDOLOD Output"
    output_dir.mkdir(parents=True)
    (output_dir / "original.esp").write_text("ORIGINAL", encoding="utf-8")
    mo2 = tmp_path / "MO2"
    mo2.mkdir()
    staging = mo2 / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME
    tools = tmp_path / "DynDOLOD"
    tools.mkdir()

    runner = _mock_runner_with_output(mods)
    runner._config.mo2_path = mo2
    runner._config.dyndolod_exe = tools / "DynDOLODx64.exe"

    async def _pipeline_parcial(**_kwargs: object) -> DynDOLODPipelineResult:
        # El servicio recrea vacío el mod apartado (R0 brokered 1): ya existe.
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "partial.esp").write_text("PARTIAL", encoding="utf-8")
        staging.mkdir()
        (staging / "partial.txt").write_text("STAGING", encoding="utf-8")
        raise DynDOLODExecutionError("fallo tras escribir staging")

    runner.run_full_pipeline = AsyncMock(side_effect=_pipeline_parcial)
    service._runner = runner

    result = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert result["success"] is False
    assert result["rolled_back"] is False
    assert (output_dir / "original.esp").read_text(encoding="utf-8") == "ORIGINAL"
    assert not (output_dir / "partial.esp").exists()
    assert (staging / "partial.txt").read_text(encoding="utf-8") == "STAGING"
    mock_journal.mark_transaction_rolled_back.assert_not_called()


@pytest.mark.asyncio
async def test_directory_rollback_discards_backup_on_success(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """create_snapshot=True: en éxito queda el output nuevo y el backup se descarta."""
    mods = tmp_path / "mods"
    output_dir = mods / "DynDOLOD Output"
    output_dir.mkdir(parents=True)
    (output_dir / "old.esp").write_text("OLD", encoding="utf-8")

    runner = _mock_runner_with_output(mods)

    async def _fake_pipeline(**_kwargs: object) -> DynDOLODPipelineResult:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "new.esp").write_text("NEW", encoding="utf-8")
        return _make_success_result(run_texgen=False)

    runner.run_full_pipeline = AsyncMock(side_effect=_fake_pipeline)
    runner.validate_dyndolod_output = AsyncMock(return_value=True)
    service._runner = runner

    result = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert result["success"] is True
    assert (output_dir / "new.esp").read_text(encoding="utf-8") == "NEW"
    assert not (output_dir / "old.esp").exists()  # el output previo se descartó (regenerado)
    assert not list(mods.glob("DynDOLOD Output.rollback-*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("restore_falla", [False, True], ids=["restore_confirmado", "restore_fallido"])
async def test_cancelacion_durante_enter_refleja_undo_en_journal(
    service: DynDOLODPipelineService,
    mock_lock_manager: AsyncMock,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
    restore_falla: bool,
) -> None:
    """DynDOLOD registra el rollback antes de entrar y respeta su outcome real."""
    import threading

    from sky_claw.local.tools import _dir_rollback
    from sky_claw.local.tools._dir_rollback import DirectoryRollback

    mods = tmp_path / "mods"
    output_dir = mods / "DynDOLOD Output"
    output_dir.mkdir(parents=True)
    (output_dir / "sentinel.esp").write_text("ORIGINAL", encoding="utf-8")
    runner = _mock_runner_with_output(mods)
    runner.run_full_pipeline = AsyncMock()
    service._runner = runner

    rename_real = pathlib.Path.rename
    move_empezo = threading.Event()
    permitir_move = threading.Event()
    capturados: list[DirectoryRollback] = []

    class _RollbackCapturado(DirectoryRollback):
        def __init__(
            self,
            target_dir: pathlib.Path,
            *,
            enabled: bool = True,
            should_rollback: Callable[[], bool] | None = None,
        ) -> None:
            super().__init__(target_dir, enabled=enabled, should_rollback=should_rollback)
            capturados.append(self)

    def _rename_controlado(self: pathlib.Path, dst: pathlib.Path) -> pathlib.Path:
        if self == output_dir:
            move_empezo.set()
            assert permitir_move.wait(5.0), "el test no liberó el move-aside"
            return rename_real(self, dst)
        if restore_falla and self.name.startswith(f"{output_dir.name}.rollback-") and dst == output_dir:
            raise PermissionError("restore bloqueado persistentemente")
        return rename_real(self, dst)

    with (
        patch("sky_claw.local.tools.dyndolod_service.DirectoryRollback", _RollbackCapturado),
        patch.object(pathlib.Path, "rename", _rename_controlado),
        patch.object(_dir_rollback, "_FS_BACKOFF_SECONDS", 0.0),
    ):
        task = asyncio.create_task(service.execute(preset="Medium", run_texgen=False, create_snapshot=True))
        assert await asyncio.to_thread(move_empezo.wait, 5.0)
        task.cancel()
        permitir_move.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)

    assert len(capturados) == 1
    assert capturados[0].rollback_completed is (not restore_falla)
    runner.run_full_pipeline.assert_not_awaited()
    backups = list(mods.glob("DynDOLOD Output.rollback-*"))
    if restore_falla:
        assert not output_dir.exists()
        assert len(backups) == 1
        mock_journal.mark_transaction_rolled_back.assert_not_called()
    else:
        assert (output_dir / "sentinel.esp").read_text(encoding="utf-8") == "ORIGINAL"
        assert not backups
        mock_journal.mark_transaction_rolled_back.assert_awaited_once_with(42)
    assert not _dir_rollback._background_tasks
    mock_lock_manager.release_lock.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancelacion_post_commit_no_remarca_journal_ni_revierte_output(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Una cancelación del flight report ocurre después del punto de no retorno.

    También ancla la exención `dyndolod_post_commit_cancelled` (review
    CodeRabbit, PR #464): con ``journal_committed=True`` cuando llega la
    cancelación, la etapa 9 ya tuvo éxito — el WARNING de este escenario NO debe
    llevar `pipeline_stage` (contaría un fallo de la etapa que no existió), pero
    SÍ debe seguir siendo identificable (`operation_type`) y correlacionable
    (`tx_id`).
    """
    mods = tmp_path / "mods"
    output_dir = mods / "DynDOLOD Output"
    output_dir.mkdir(parents=True)
    (output_dir / "old.esp").write_text("OLD", encoding="utf-8")
    runner = _mock_runner_with_output(mods)

    async def _pipeline_ok(**_kwargs: object) -> DynDOLODPipelineResult:
        output_dir.mkdir(parents=True, exist_ok=True)  # el servicio recrea vacío el mod apartado (R0 brokered 1)
        (output_dir / "new.esp").write_text("NEW", encoding="utf-8")
        return _make_success_result(run_texgen=False)

    runner.run_full_pipeline = AsyncMock(side_effect=_pipeline_ok)
    runner.validate_dyndolod_output = AsyncMock(return_value=True)
    service._runner = runner

    with (
        patch.object(service, "_emit_flight_report", AsyncMock(side_effect=asyncio.CancelledError)),
        pytest.raises(asyncio.CancelledError),
        caplog.at_level(logging.WARNING, logger="SkyClaw.DynDOLODPipelineService"),
    ):
        await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    mock_journal.commit_transaction.assert_awaited_once_with(42)
    mock_journal.mark_transaction_rolled_back.assert_not_called()
    assert (output_dir / "new.esp").read_text(encoding="utf-8") == "NEW"
    assert not (output_dir / "old.esp").exists()
    assert not list(mods.glob("DynDOLOD Output.rollback-*"))

    con_etapa = [r for r in caplog.records if getattr(r, "pipeline_stage", None) is not None]
    assert con_etapa == [], f"cancelación post-commit no debe contarse como fallo de la etapa: {con_etapa}"

    exentos = [r for r in caplog.records if getattr(r, "operation_type", None) == "dyndolod_post_commit_cancelled"]
    assert len(exentos) == 1, "debe emitirse exactamente un registro identificable de cancelación post-commit"
    assert exentos[0].tx_id == 42


@pytest.mark.asyncio
async def test_cancelacion_durante_cierre_de_tx_no_pierde_el_log_del_incidente(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """El log del incidente sobrevive una cancelación DENTRO de `_cerrar_tx_tras_rollback`.

    Review Qodo, PR #464, "Pérdida de señal": el fix de "Duplicación de señal"
    movió el `logger.error` del incidente a DESPUÉS de
    `await self._cerrar_tx_tras_rollback(...)` en tres handlers. Si la task se
    cancela durante ese await —cancelable de verdad: contiene
    `await self._journal.mark_transaction_rolled_back(tx_id)`, que
    `except Exception` NO atrapa porque `CancelledError` hereda de
    `BaseException`—, la excepción se propaga desde DENTRO del handler y nada
    de lo que sigue se ejecuta. Antes del fix, eso significaba perder el
    registro del incidente por completo, no solo contarlo de más.

    Ejercita `_ActionManifestError`, no el handler de dominio, porque es el
    escenario donde el await es alcanzable HOY con datos reales: el manifiesto
    se emite ANTES de `mutation_started = True`, así que `dir_rollbacks` está
    vacío y `_cerrar_tx_tras_rollback` toma la rama que SÍ llama a
    `mark_transaction_rolled_back` (a diferencia del handler de dominio, donde
    `mutation_coverage_complete` está hoy hardcodeado en `False` y la función
    nunca llega a ese await — ver comentario "Cobertura honesta" en el
    servicio). El fix se aplicó a los tres handlers por igual porque el
    principio no depende de qué rama es alcanzable hoy.
    """
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    mock_runner._config = mock_config
    mock_runner.DYNDOLLOD_MOD_NAME = "DynDOLOD Output"
    mock_runner.TEXGEN_MOD_NAME = "TexGen Output"
    service._runner = mock_runner

    mock_journal.mark_transaction_rolled_back = AsyncMock(side_effect=asyncio.CancelledError)

    with (
        patch.object(
            service,
            "_emit_action_manifest",
            AsyncMock(side_effect=sky_claw.local.tools.dyndolod_service._ActionManifestError("boom del manifiesto")),
        ),
        caplog.at_level(logging.ERROR, logger="SkyClaw.DynDOLODPipelineService"),
        pytest.raises(asyncio.CancelledError),
    ):
        await service.execute(preset="Medium", run_texgen=False, create_snapshot=False)

    incidente = [r for r in caplog.records if "no se pudo emitir el ActionManifest" in r.getMessage()]
    assert len(incidente) == 1, (
        f"el log del incidente debe sobrevivir la cancelación del cierre de TX: {caplog.records}"
    )
    assert incidente[0].pipeline_stage == sky_claw.local.tools.dyndolod_service._ETAPA_DYNDOLOD
    assert incidente[0].tx_id == 42


@pytest.mark.asyncio
async def test_cancelacion_durante_cierre_de_tx_descarta_el_progreso_de_la_corrida(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Hallazgo de CodeRabbit en #937: la última muestra no puede sobrevivir a la corrida que terminó.

    Una corrida emite un latido y después falla; el handler del fallo hace ``await _cerrar_tx_tras_rollback`` y la
    cancelación cae AHÍ, antes de ``_publicar_evento_terminal`` → ``_publish_completed`` (lo único que descartaba la
    muestra). Mismo escenario que el test de arriba (el manifiesto falla ANTES de ``mutation_started``, así que ese
    await es alcanzable con datos reales), con un latido de por medio.
    """
    from sky_claw.local.tools.dyndolod_runner import ProgresoDeHerramienta

    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    mock_runner._config = mock_config
    mock_runner.DYNDOLLOD_MOD_NAME = "DynDOLOD Output"
    mock_runner.TEXGEN_MOD_NAME = "TexGen Output"
    service._runner = mock_runner
    mock_journal.mark_transaction_rolled_back = AsyncMock(side_effect=asyncio.CancelledError)
    muestra_viva: list[bool] = []

    async def _latido_y_falla(*_args: object, **_kwargs: object) -> None:
        await service._al_progresar(  # noqa: SLF001
            ProgresoDeHerramienta(
                tool_name="DynDOLOD",
                elapsed_seconds=125.5,
                log_path="C:/DynDOLOD/Logs/DynDOLOD_SSE_log.txt",
                log_bytes=4096,
                log_idle_seconds=7.25,
            )
        )
        muestra_viva.append(service.progreso_actual is not None)
        raise sky_claw.local.tools.dyndolod_service._ActionManifestError("boom del manifiesto")

    with (
        patch.object(service, "_emit_action_manifest", AsyncMock(side_effect=_latido_y_falla)),
        pytest.raises(asyncio.CancelledError),
    ):
        await service.execute(preset="Medium", run_texgen=False, create_snapshot=False)

    assert muestra_viva == [True], "precondición: hubo una muestra viva cuando la corrida falló"
    assert service.progreso_actual is None


@pytest.mark.asyncio
async def test_cancelacion_durante_commit_sella_todos_los_outputs_antes_de_liberar_lock(
    service: DynDOLODPipelineService,
    mock_lock_manager: AsyncMock,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """El commit de dos outputs es una sola unidad terminal pese a cancelaciones repetidas."""
    import threading

    from sky_claw.local.tools import _dir_rollback

    mods = tmp_path / "mods"
    dyndolod_dir = mods / "DynDOLOD Output"
    texgen_dir = mods / "TexGen Output"
    for output_dir in (dyndolod_dir, texgen_dir):
        output_dir.mkdir(parents=True)
        (output_dir / "old.txt").write_text("OLD", encoding="utf-8")

    runner = _mock_runner_with_output(mods)

    async def _pipeline_ok(**_kwargs: object) -> DynDOLODPipelineResult:
        for output_dir in (dyndolod_dir, texgen_dir):
            output_dir.mkdir(parents=True, exist_ok=True)  # el servicio recrea vacío el mod apartado (R0 brokered 1)
            (output_dir / "new.txt").write_text("NEW", encoding="utf-8")
        return _make_success_result(run_texgen=True)

    runner.run_full_pipeline = AsyncMock(side_effect=_pipeline_ok)
    runner.validate_dyndolod_output = AsyncMock(return_value=True)
    service._runner = runner

    rmtree_real = _dir_rollback.rmtree_link_aware
    primer_discard_empezo = threading.Event()
    permitir_primer_discard = threading.Event()
    orden: list[str] = []

    def _rmtree_controlado(ruta: pathlib.Path, *, limpiar_readonly: bool = False) -> None:
        if ruta.name.startswith("DynDOLOD Output.rollback-"):
            orden.append("dyndolod_discard_empezo")
            primer_discard_empezo.set()
            assert permitir_primer_discard.wait(5.0), "el test no liberó el primer discard"
            rmtree_real(ruta, limpiar_readonly=limpiar_readonly)
            orden.append("dyndolod_discard_termino")
            return
        if ruta.name.startswith("TexGen Output.rollback-"):
            orden.append("texgen_discard_empezo")
            rmtree_real(ruta, limpiar_readonly=limpiar_readonly)
            orden.append("texgen_discard_termino")
            return
        rmtree_real(ruta, limpiar_readonly=limpiar_readonly)

    async def _release_lock(*_args: object, **_kwargs: object) -> bool:
        orden.append("lock_liberado")
        return True

    mock_lock_manager.release_lock.side_effect = _release_lock

    with patch.object(_dir_rollback, "rmtree_link_aware", _rmtree_controlado):
        task = asyncio.create_task(service.execute(preset="High", run_texgen=True, create_snapshot=True))
        try:
            assert await asyncio.to_thread(primer_discard_empezo.wait, 5.0)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
        finally:
            permitir_primer_discard.set()

        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)

    assert orden.index("dyndolod_discard_termino") < orden.index("texgen_discard_empezo")
    assert orden.index("texgen_discard_termino") < orden.index("lock_liberado")
    for output_dir in (dyndolod_dir, texgen_dir):
        assert (output_dir / "new.txt").read_text(encoding="utf-8") == "NEW"
        assert not (output_dir / "old.txt").exists()
    assert not list(mods.glob("*.rollback-*"))
    mock_journal.commit_transaction.assert_awaited_once_with(42)
    mock_journal.mark_transaction_rolled_back.assert_not_called()
    mock_lock_manager.release_lock.assert_awaited_once()
    assert not _dir_rollback._background_tasks


# =============================================================================
# S-4: drain con cota en el path de éxito
# =============================================================================


class _EOFStream:
    """StreamReader falso que devuelve EOF de inmediato."""

    async def read(self, _n: int) -> bytes:
        return b""


class _HangingStream:
    """StreamReader falso que nunca emite EOF (simula un nieto que heredó el pipe)."""

    async def read(self, _n: int) -> bytes:
        await asyncio.Event().wait()  # se bloquea para siempre
        return b""  # pragma: no cover


class TestExecuteProcessDrainGrace:
    """S-4: el branch de salida normal no debe colgarse si un drain nunca ve EOF.

    Si DynDOLOD/TexGen deja un nieto que hereda el pipe y sobrevive al padre, el
    write-end nunca cierra y `_drain` no recibe EOF. Sin una cota, el `gather` del
    path de éxito colgaría `_execute_process` pasado incluso el timeout global.
    """

    async def test_fija_cwd_explicito_para_el_subproceso(self) -> None:
        from sky_claw.local.tools import dyndolod_runner as ddl

        proc = MagicMock()
        proc.stdout = _EOFStream()
        proc.stderr = _EOFStream()
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)

        config = MagicMock(timeout_seconds=3600, heartbeat_interval=60)
        config.fence_ownership = None  # P2.2: runner directo, sin fence
        runner = ddl.DynDOLODRunner(config, readiness=ReadinessMode.DISABLED_FOR_TEST)
        cwd = pathlib.Path.cwd()

        with patch.object(ddl.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)) as create_process:
            await runner._execute_process(pathlib.Path("DynDOLODx64.exe"), [], "DynDOLOD")

        assert create_process.call_args.kwargs["cwd"] == cwd

    async def test_drain_colgado_en_exito_retorna_dentro_del_grace(self) -> None:
        from sky_claw.local.tools import dyndolod_runner as ddl

        proc = MagicMock()
        proc.stdout = _EOFStream()
        proc.stderr = _HangingStream()  # este drain nunca termina
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)  # el proceso "salió" con éxito

        config = MagicMock()
        config.timeout_seconds = 3600
        config.heartbeat_interval = 60
        config.fence_ownership = None  # P2.2: runner directo, sin fence
        runner = ddl.DynDOLODRunner(config, readiness=ReadinessMode.DISABLED_FOR_TEST)

        with (
            patch.object(ddl.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)),
            patch.object(ddl, "_DRAIN_GRACE_SECONDS", 0.1),
        ):
            # Con el fix retorna dentro del grace (0.1s); sin él, el gather del
            # path de éxito cuelga y este wait_for externo dispararía TimeoutError.
            stdout, stderr, return_code, _duration = await asyncio.wait_for(
                runner._execute_process(pathlib.Path("DynDOLODx64.exe"), [], "DynDOLOD"),
                timeout=5.0,
            )

        assert return_code == 0
        assert stdout == ""  # EOF inmediato
        assert stderr == ""  # drain cancelado tras el grace → output parcial

    async def test_salida_normal_con_nieto_cierra_el_job(self) -> None:
        """U-07: en la salida NORMAL con un nieto que heredó el pipe (drain colgado),
        el proceso se mete en un Job Object kill-on-close y se CIERRA (``close_job``)
        tras drenar. En Windows eso aniquila al nieto huérfano que ``kill_and_reap``
        ya no alcanza (el padre salió y el nieto se reparentó). Espiamos ambos helpers;
        contra el código previo (sin job) el patch de estos símbolos ni existía."""
        from sky_claw.local.tools import dyndolod_runner as ddl

        proc = MagicMock()
        proc.stdout = _EOFStream()
        proc.stderr = _HangingStream()  # nieto que sobrevive al padre
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)  # el proceso "salió" con éxito

        config = MagicMock()
        config.timeout_seconds = 3600
        config.heartbeat_interval = 60
        config.fence_ownership = None  # P2.2: runner directo, sin fence
        runner = ddl.DynDOLODRunner(config, readiness=ReadinessMode.DISABLED_FOR_TEST)

        assign_spy = MagicMock(return_value=4242)
        close_spy = MagicMock()
        with (
            patch.object(ddl.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)),
            patch.object(ddl, "_DRAIN_GRACE_SECONDS", 0.1),
            patch.object(ddl, "assign_kill_on_close_job", assign_spy),
            patch.object(ddl, "close_job", close_spy),
        ):
            await asyncio.wait_for(
                runner._execute_process(pathlib.Path("DynDOLODx64.exe"), [], "DynDOLOD"),
                timeout=5.0,
            )

        assign_spy.assert_called_once_with(proc.pid)
        close_spy.assert_called_once_with(4242)


# =============================================================================
# Cancelación externa — limpieza de proceso y drains
# =============================================================================


class _DrainUntilReleased:
    """Stream que permite observar si el runner cancela el drain."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.finished = asyncio.Event()

    async def read(self, _n: int) -> bytes:
        try:
            await self.release.wait()
            return b""
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        finally:
            self.finished.set()


class TestExecuteProcessCancellation:
    async def test_cancelacion_externa_mata_proceso_y_cancela_drains(self) -> None:
        """Un shutdown no deja DynDOLOD ni sus readers vivos en segundo plano."""
        from sky_claw.local.tools import dyndolod_runner as ddl

        wait_started = asyncio.Event()
        process_reaped = asyncio.Event()
        stdout = _DrainUntilReleased()
        stderr = _DrainUntilReleased()
        proc = MagicMock()
        proc.pid = None
        proc.returncode = None
        proc.stdout = stdout
        proc.stderr = stderr

        async def _wait() -> int:
            wait_started.set()
            await process_reaped.wait()
            proc.returncode = -9
            return -9

        def _kill() -> None:
            process_reaped.set()

        proc.wait = _wait
        proc.kill = MagicMock(side_effect=_kill)
        config = MagicMock(timeout_seconds=3600, heartbeat_interval=60)
        config.fence_ownership = None  # P2.2: runner directo, sin fence
        runner = ddl.DynDOLODRunner(config, readiness=ReadinessMode.DISABLED_FOR_TEST)

        with patch.object(ddl.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)):
            task = asyncio.create_task(runner._execute_process(pathlib.Path("DynDOLODx64.exe"), [], "DynDOLOD"))
            try:
                await wait_started.wait()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task

                proc.kill.assert_called_once()
                assert stdout.cancelled.is_set()
                assert stderr.cancelled.is_set()
            finally:
                stdout.release.set()
                stderr.release.set()
                await stdout.finished.wait()
                await stderr.finished.wait()


# =============================================================================
# T-16c·3: gate de preflight en DynDOLOD (antes de un run de 30+ min / GBs)
# =============================================================================


class _FakePreflight:
    """Preflight inyectable: ``run()`` devuelve un reporte fijo."""

    def __init__(self, report: PreflightReport) -> None:
        self._report = report
        self.ran = False

    async def run(self) -> PreflightReport:
        self.ran = True
        return self._report


def _perm_report(status: PreflightStatus, summary: str) -> PreflightReport:
    """Reporte con un solo check de permisos (el failure mode típico de DynDOLOD:
    el dir de salida read-only) en el estado pedido."""
    return PreflightReport(
        status=status,
        checks=(PreflightCheck(name="write_permissions", status=status, summary=summary, details=()),),
    )


def _svc_with_preflight(
    mock_lock_manager: AsyncMock,
    mock_snapshot_manager: AsyncMock,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    mock_event_bus: AsyncMock,
    preflight: object,
) -> DynDOLODPipelineService:
    return DynDOLODPipelineService(
        lock_manager=mock_lock_manager,
        snapshot_manager=mock_snapshot_manager,
        journal=mock_journal,
        path_resolver=mock_path_resolver,
        event_bus=mock_event_bus,
        preflight=preflight,  # type: ignore[arg-type]  # fake duck-typed en tests
        mo2_profile="Default",  # D2: el gate de perfil exige identidad de dueño
    )


def _wire_runner(service: DynDOLODPipelineService, tmp_path: pathlib.Path) -> AsyncMock:
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(return_value=_make_success_result())
    mock_runner.validate_dyndolod_output = AsyncMock(return_value=True)
    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config
    service._runner = mock_runner
    return mock_runner


@pytest.mark.asyncio
async def test_preflight_red_blocks_dyndolod_without_running(
    mock_lock_manager: AsyncMock,
    mock_snapshot_manager: AsyncMock,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Un preflight ROJO (p.ej. el dir de salida sin permisos) frena DynDOLOD ANTES
    de tocar nada: no adquiere lock, no abre transacción, no corre el pipeline."""
    red = _perm_report(PreflightStatus.RED, "Data/output sin permisos de escritura.")
    svc = _svc_with_preflight(
        mock_lock_manager, mock_snapshot_manager, mock_journal, mock_path_resolver, mock_event_bus, _FakePreflight(red)
    )
    runner = _wire_runner(svc, tmp_path)

    result = await svc.execute(preset="High", run_texgen=True, create_snapshot=False)

    assert result["success"] is False
    assert result["reason"] == "PreflightBlocked"
    assert result["preflight"]["status"] == "red"
    assert result["assisted"] is True  # contrato único: la etapa es asistida también en preflight rojo
    runner.run_full_pipeline.assert_not_awaited()
    mock_journal.begin_transaction.assert_not_awaited()


@pytest.mark.asyncio
async def test_preflight_yellow_no_bloquea_y_surface(
    mock_lock_manager: AsyncMock,
    mock_snapshot_manager: AsyncMock,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Un preflight AMARILLO no bloquea el run, pero se adjunta al result para el panel."""
    yellow = _perm_report(PreflightStatus.YELLOW, "Overwrite con residuos.")
    svc = _svc_with_preflight(
        mock_lock_manager,
        mock_snapshot_manager,
        mock_journal,
        mock_path_resolver,
        mock_event_bus,
        _FakePreflight(yellow),
    )
    _wire_runner(svc, tmp_path)

    result = await svc.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    assert result["success"] is True
    assert result["preflight"]["status"] == "yellow"
    mock_journal.commit_transaction.assert_awaited_once()


@pytest.mark.asyncio
async def test_preflight_green_no_ensucia_el_result(
    mock_lock_manager: AsyncMock,
    mock_snapshot_manager: AsyncMock,
    mock_journal: AsyncMock,
    mock_path_resolver: MagicMock,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Un preflight VERDE no agrega la clave ``preflight`` (comportamiento actual intacto)."""
    green = _perm_report(PreflightStatus.GREEN, "Escritura verificada.")
    svc = _svc_with_preflight(
        mock_lock_manager,
        mock_snapshot_manager,
        mock_journal,
        mock_path_resolver,
        mock_event_bus,
        _FakePreflight(green),
    )
    _wire_runner(svc, tmp_path)

    result = await svc.execute(preset="Low", run_texgen=False, create_snapshot=False)

    assert result["success"] is True
    assert "preflight" not in result


@pytest.mark.asyncio
async def test_ensure_preflight_construye_sensores_con_mo2_resoluble(
    mock_lock_manager: AsyncMock,
    mock_snapshot_manager: AsyncMock,
    mock_journal: AsyncMock,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Con game/MO2 resolubles, ``_ensure_preflight`` arma un PreflightService real
    (no None) — el gate deja de ser un no-op."""
    game = tmp_path / "Skyrim"
    (game / "Data").mkdir(parents=True)
    mo2 = tmp_path / "MO2"
    (mo2 / "mods").mkdir(parents=True)
    (mo2 / "overwrite").mkdir()

    resolver = MagicMock()
    resolver.get_skyrim_path = MagicMock(return_value=game)
    resolver.get_mo2_path = MagicMock(return_value=mo2)
    # Raíz de datos para el preflight (portable: install == data).
    resolver.get_mo2_instance_data_root = MagicMock(return_value=mo2)
    resolver.get_mo2_mods_path = MagicMock(return_value=mo2 / "mods")
    resolver.get_skyrim_path_raw = MagicMock(return_value=game)
    resolver.get_active_profile = MagicMock(return_value="Default")

    svc = DynDOLODPipelineService(
        lock_manager=mock_lock_manager,
        snapshot_manager=mock_snapshot_manager,
        journal=mock_journal,
        path_resolver=resolver,
        event_bus=mock_event_bus,
    )

    preflight = svc._ensure_preflight()
    assert preflight is not None  # sensores cableados, no un no-op


def _resolver_para_permisos(tmp_path: pathlib.Path) -> MagicMock:
    game = tmp_path / "Skyrim"
    (game / "Data").mkdir(parents=True)
    mo2 = tmp_path / "MO2"
    (mo2 / "mods").mkdir(parents=True)
    exe = tmp_path / "DynDOLOD" / "DynDOLODx64.exe"
    exe.parent.mkdir(parents=True)
    resolver = MagicMock()
    resolver.get_skyrim_path = MagicMock(return_value=game)
    resolver.get_mo2_path = MagicMock(return_value=mo2)
    resolver.get_mo2_instance_data_root = MagicMock(return_value=mo2)
    resolver.get_mo2_mods_path = MagicMock(return_value=mo2 / "mods")
    resolver.get_dyndolod_exe = MagicMock(return_value=exe)
    resolver.get_skyrim_path_raw = MagicMock(return_value=game)
    resolver.get_active_profile = MagicMock(return_value="Default")
    return resolver


def _workspace_fake(
    root: pathlib.Path,
    *,
    ownership: object | None = None,
):
    """`WorkspaceResuelto` mínimo para tests que no ejercen la lease real.

    El service sólo consume `root`, `assert_owned()` y `ownership.lease_lost`;
    los tests de ownership usan el fake controlable `_OwnershipFake` o la
    coordinación real de `test_dyndolod_workspace.py`.
    """
    from sky_claw.local.tools import dyndolod_workspace as ws

    return ws.WorkspaceResuelto(
        root=root,
        binding=ws.BindingDocument(
            schema_version=1,
            binding_id="binding-de-test",
            resource_binding=ws.ResourceBinding(
                game_path=str(root / "game"),
                mo2_instance_data_root=str(root / "mo2-data"),
                mo2_mods_path=str(root / "mo2-data" / "mods"),
            ),
        ),
        estado=ws.EstadoDelRoot.C_BINDING_COMPATIBLE,
        recien_inicializado=False,
        ownership=ownership,  # type: ignore[arg-type]  # fake duck-typed
    )


def _svc(
    resolver: MagicMock,
    mock_lock_manager,
    mock_snapshot_manager,
    mock_journal,
    mock_event_bus,
    *,
    workspace: object | None = None,
):

    return DynDOLODPipelineService(
        lock_manager=mock_lock_manager,
        snapshot_manager=mock_snapshot_manager,
        journal=mock_journal,
        path_resolver=resolver,
        event_bus=mock_event_bus,
        mo2_profile="Default",  # D2: el gate de perfil exige identidad de dueño
        workspace=workspace,  # type: ignore[arg-type]  # fake duck-typed
    )


def test_permission_targets_incluye_staging_y_empaquetado(
    mock_lock_manager: AsyncMock,
    mock_snapshot_manager: AsyncMock,
    mock_journal: AsyncMock,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """El sensor de permisos sondea el empaquetado (mods/*), el staging crudo bajo
    los subroots EXCLUSIVOS derivados del `WorkspaceResuelto` inyectado, y el
    dir del exe donde escribe su log e INI (P2.2)."""
    resolver = _resolver_para_permisos(tmp_path)
    external = tmp_path / "Work Root"
    svc = _svc(
        resolver,
        mock_lock_manager,
        mock_snapshot_manager,
        mock_journal,
        mock_event_bus,
        workspace=_workspace_fake(external),
    )
    mo2 = tmp_path / "MO2"
    exe_dir = tmp_path / "DynDOLOD"
    layout = derivar_layout_de_dyndolod(external_work_root=external)

    targets = svc._permission_targets()

    # Empaquetado bajo mods/
    assert mo2 / "mods" in targets
    assert mo2 / "mods" / "DynDOLOD Output" in targets
    assert mo2 / "mods" / "TexGen Output" in targets
    # Staging crudo bajo los subroots exclusivos del layout
    assert external in targets
    assert layout.family_root in targets
    assert layout.texgen_root in targets
    assert layout.texgen_root / "textures" in targets
    assert layout.dyndolod_root in targets
    assert layout.dyndolod_root / "DynDOLOD_Output" in targets
    assert layout.texgen_root / "TexGen_Output" not in targets
    # El root legacy del juego ya NO es raíz de staging productiva.
    assert (tmp_path / "Skyrim" / "Sky-Claw" / "DynDOLOD") not in targets
    # Dir del exe: el log que `_leer_log` lee para dar el veredicto vive ahí.
    assert exe_dir in targets
    assert exe_dir / "Logs" in targets
    # La adivinanza de raíces de STAGING ajenas (mo2/exe) murió con -o:
    assert mo2 / "DynDOLOD_Output" not in targets
    assert mo2 / "TexGen_Output" not in targets
    assert exe_dir / "DynDOLOD_Output" not in targets
    assert exe_dir / "TexGen_Output" not in targets


def test_permission_targets_incluye_output_inexistente_freshness(
    mock_lock_manager: AsyncMock,
    mock_snapshot_manager: AsyncMock,
    mock_journal: AsyncMock,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Freshness (review #311 F1): la ruta del output empaquetado está en los
    targets aunque el dir NO exista al construir — así un output creado read-only
    en un run posterior se sondea (el checker se salta los inexistentes)."""
    resolver = _resolver_para_permisos(tmp_path)
    svc = _svc(resolver, mock_lock_manager, mock_snapshot_manager, mock_journal, mock_event_bus)
    output = tmp_path / "MO2" / "mods" / "DynDOLOD Output"
    assert not output.exists()  # todavía no existe (primer run / limpiado)

    assert output in svc._permission_targets()  # igual está en la lista de sondeo


# =============================================================================
# T-26/T-28: caja negra de vuelo en DynDOLOD (4.º productor tras LOOT/xEdit/Synthesis)
# =============================================================================


@pytest.fixture
async def real_journal(tmp_path: pathlib.Path):  # noqa: ANN201
    from sky_claw.app.db.journal import OperationJournal

    j = OperationJournal(tmp_path / "dyndolod_journal.db")
    await j.open()
    yield j  # type: ignore[misc]
    await j.close()


async def _ops_ultima_tx(journal):  # noqa: ANN001, ANN202
    (ultima,) = await journal.list_recent_transactions(limit=1)
    return await journal.get_operations_by_transaction(ultima.transaction_id)


async def _manifiesto_ultima_tx(journal):  # noqa: ANN001, ANN202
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
    mock_lock_manager: AsyncMock,
    mock_snapshot_manager: AsyncMock,
    real_journal: object,
    mock_path_resolver: MagicMock,
    mock_event_bus: AsyncMock,
) -> DynDOLODPipelineService:
    return DynDOLODPipelineService(
        lock_manager=mock_lock_manager,
        snapshot_manager=mock_snapshot_manager,
        journal=real_journal,  # type: ignore[arg-type]
        path_resolver=mock_path_resolver,
        event_bus=mock_event_bus,
        mo2_profile="Default",  # D2: el gate de perfil exige identidad de dueño
    )


def _wire_runner_ok(service: DynDOLODPipelineService, tmp_path: pathlib.Path) -> AsyncMock:
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(return_value=_make_success_result())
    mock_runner.validate_dyndolod_output = AsyncMock(return_value=True)
    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    mock_config.mo2_path = tmp_path / "MO2"
    mock_config.dyndolod_exe = tmp_path / "DynDOLOD" / "DynDOLODx64.exe"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config
    service._runner = mock_runner
    return mock_runner


@pytest.mark.asyncio
async def test_dyndolod_persiste_manifiesto_y_informe(
    mock_lock_manager: AsyncMock,
    mock_snapshot_manager: AsyncMock,
    real_journal,  # noqa: ANN001
    mock_path_resolver: MagicMock,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Un run exitoso persiste un ActionManifest (tool=DynDOLOD, con el mod de
    salida en files_touched) ANTES de mutar y un FlightReport DESPUÉS (T-26/T-28)."""
    svc = _svc_real_journal(mock_lock_manager, mock_snapshot_manager, real_journal, mock_path_resolver, mock_event_bus)
    _wire_runner_ok(svc, tmp_path)

    result = await svc.execute(preset="High", run_texgen=True, create_snapshot=False)

    assert result["success"] is True
    manifest = await _manifiesto_ultima_tx(real_journal)
    assert manifest.tool == "DynDOLOD"
    # Empaquetado bajo mods/
    assert str(tmp_path / "mods" / "DynDOLOD Output") in manifest.files_touched
    # Staging crudo bajo los subroots exclusivos del layout (no una raíz compartida)
    layout = derivar_layout_de_dyndolod(external_work_root=tmp_path / "Work Root")
    assert str(layout.dyndolod_root / "DynDOLOD_Output") in manifest.files_touched
    assert str(layout.texgen_root / "textures") in manifest.files_touched
    assert str(layout.dyndolod_root) in manifest.files_touched
    assert str(layout.texgen_root) in manifest.files_touched
    assert str(layout.texgen_root / "TexGen_Output") not in manifest.files_touched
    informes = await _informe_ultima_tx(real_journal)
    assert len(informes) == 1
    assert informes[0].transaction_status == "committed"


@pytest.mark.asyncio
async def test_dyndolod_sin_manifiesto_no_ejecuta(
    mock_lock_manager: AsyncMock,
    mock_snapshot_manager: AsyncMock,
    real_journal,  # noqa: ANN001
    mock_path_resolver: MagicMock,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Si la persistencia del manifiesto falla, el pipeline NO corre (fail-closed):
    reason=ActionManifestFailed y la TX se marca rolled_back."""
    svc = _svc_real_journal(mock_lock_manager, mock_snapshot_manager, real_journal, mock_path_resolver, mock_event_bus)
    runner = _wire_runner_ok(svc, tmp_path)

    with patch.object(real_journal, "persist_action_manifest", AsyncMock(side_effect=RuntimeError("boom"))):
        result = await svc.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    runner.run_full_pipeline.assert_not_awaited()  # fail-closed: no se mutó nada
    assert result["success"] is False
    assert result["reason"] == "ActionManifestFailed"


@pytest.mark.asyncio
async def test_dyndolod_informe_falla_no_rompe_run(
    mock_lock_manager: AsyncMock,
    mock_snapshot_manager: AsyncMock,
    real_journal,  # noqa: ANN001
    mock_path_resolver: MagicMock,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """El FlightReport es best-effort: un fallo al persistirlo NO rompe un run ya
    exitoso (misma disciplina que LOOT/xEdit)."""
    svc = _svc_real_journal(mock_lock_manager, mock_snapshot_manager, real_journal, mock_path_resolver, mock_event_bus)
    _wire_runner_ok(svc, tmp_path)

    with patch.object(real_journal, "persist_flight_report", AsyncMock(side_effect=OSError("disk full"))):
        result = await svc.execute(preset="Low", run_texgen=False, create_snapshot=False)

    assert result["success"] is True  # el informe roto no tumba el run
    manifest = await _manifiesto_ultima_tx(real_journal)
    assert manifest.tool == "DynDOLOD"


# =============================================================================
# U-06 — validate_dyndolod_output sobre el runner REAL (no mockeado)
#
# Todos los tests de servicio de arriba mockean ``validate_dyndolod_output``, así
# que su cuerpo real nunca se ejercía. Estos lo cubren directamente.
# =============================================================================


def _runner_para_validacion() -> DynDOLODRunner:
    """Runner con config falsa: ``validate_dyndolod_output`` solo mira el path."""
    return DynDOLODRunner(MagicMock(), readiness=ReadinessMode.DISABLED_FOR_TEST)


@pytest.mark.asyncio
async def test_validate_output_falla_si_falta_dyndolod_esp(tmp_path: pathlib.Path) -> None:
    """U-06: un ``.esp`` cualquiera NO alcanza — hay que exigir ``DynDOLOD.esp``.

    El docstring de la función ya prometía "Contiene DynDOLOD.esp", pero su
    ausencia solo logueaba un warning y seguía hasta ``return True``: un run que
    dejó ESPs sueltos (o el output de otra tool) se validaba como bueno y el
    pipeline construía encima de LODs inexistentes.
    """
    output = tmp_path / "DynDOLOD_Output"
    output.mkdir()
    (output / "Otro.esp").touch()  # hay un .esp, pero NO es el que importa

    assert await _runner_para_validacion().validate_dyndolod_output(output) is False


@pytest.mark.asyncio
async def test_validate_output_acepta_salida_con_dyndolod_esp(tmp_path: pathlib.Path) -> None:
    """Contracara del anterior: con ``DynDOLOD.esp`` presente sí valida (no se
    endureció de más)."""
    output = tmp_path / "DynDOLOD_Output"
    output.mkdir()
    (output / "DynDOLOD.esp").touch()

    assert await _runner_para_validacion().validate_dyndolod_output(output) is True


@pytest.mark.asyncio
async def test_validate_output_rechaza_un_directorio_llamado_dyndolod_esp(tmp_path: pathlib.Path) -> None:
    """Review CodeRabbit: ``exists()`` acepta un DIRECTORIO llamado ``DynDOLOD.esp``.

    Ese output se validaría y empaquetaría sin contener el plugin, que es el mismo
    falso verde que U-06 ataca. Hay que exigir un archivo regular (``is_file()``).
    """
    output = tmp_path / "DynDOLOD_Output"
    output.mkdir()
    (output / "Otro.esp").touch()  # pasa la guarda de "hay algún .esp"
    (output / "DynDOLOD.esp").mkdir()  # ...pero el "plugin" es un directorio

    assert await _runner_para_validacion().validate_dyndolod_output(output) is False


@pytest.mark.asyncio
async def test_validate_output_rechaza_dir_inexistente_o_vacio(tmp_path: pathlib.Path) -> None:
    """Guardas previas intactas tras el endurecimiento (regresión)."""
    runner = _runner_para_validacion()

    assert await runner.validate_dyndolod_output(tmp_path / "no_existe") is False

    vacio = tmp_path / "vacio"
    vacio.mkdir()
    assert await runner.validate_dyndolod_output(vacio) is False

    sin_esp = tmp_path / "sin_esp"
    sin_esp.mkdir()
    (sin_esp / "textura.dds").touch()
    assert await runner.validate_dyndolod_output(sin_esp) is False


# =============================================================================
# U-06 — post-check por LOG (los binarios son GUI: no escriben a stdout)
#
# Los casos de arriba mockean el proceso; acá se ejercita el runner REAL con
# logs escritos en tmp_path: un exit code 0 con línea de error en el log (o sin
# artefacto en el -o:) NO es éxito — el falso verde que U-06 persigue.
# =============================================================================


class _EjecucionFalsa:
    """Fake de ``_execute_process``: resultado fijo y captura del argv.

    ``al_ejecutar`` corre DENTRO de la llamada, que es donde la herramienta real
    escribe su salida. Crear el staging antes del ``with`` modela una corrida
    ANTERIOR: desde PR-3 el runner directo ya no distingue ese estado —lo impide
    el born-empty del servicio, no el post-check—, así que los tests que
    ejercitan esa garantía lo hacen a nivel del boundary transaccional.
    """

    def __init__(self, return_code: int = 0, al_ejecutar: Callable[[], None] | None = None) -> None:
        """Fija el código de salida y, opcionalmente, qué escribe la corrida."""
        self.return_code = return_code
        self.al_ejecutar = al_ejecutar
        self.argvs: list[list[str]] = []

    async def __call__(self, *args: object, **kwargs: object) -> tuple[str, str, int, float]:
        self.argvs.append(list(kwargs["args"]))
        if self.al_ejecutar is not None:
            self.al_ejecutar()
        return "", "", self.return_code, 1.0


def _escribir_salida(directorio: pathlib.Path, nombre: str, contenido: bytes = b"\x00") -> None:
    """Escribe un archivo en el staging, como hace la herramienta DURANTE la corrida.

    Los tests lo pasan por ``al_ejecutar`` para modelar el orden real de la
    corrida. La atribución física del artefacto la da el born-empty del subroot
    exclusivo en el boundary transaccional (PR-3), no una comparación pre/post.
    """
    directorio.mkdir(parents=True, exist_ok=True)
    (directorio / nombre).write_bytes(contenido)


def _mirror_a_data(origen: pathlib.Path, data_dir: pathlib.Path) -> None:
    """Materializa ``origen`` bajo ``data_dir/<nombre>``, byte a byte.

    Modela lo que el operador tiene que hacer con su instancia de MO2: Sky-Claw
    corre standalone y no hereda la USVFS, así que el `Data` que DynDOLOD abre es
    el FÍSICO (ver `docs/operations/deployment_standalone_usvfs.md`). El pipeline
    no materializa nada por su cuenta — sólo se niega a lanzar DynDOLOD si el
    resultado de esa materialización no está.
    """
    destino = data_dir / origen.name
    for archivo in sorted(p for p in origen.rglob("*") if p.is_file()):
        espejo = destino / archivo.relative_to(origen)
        espejo.parent.mkdir(parents=True, exist_ok=True)
        espejo.write_bytes(archivo.read_bytes())


def _runner_texgen(tmp_path: pathlib.Path) -> tuple[DynDOLODConfig, DynDOLODRunner]:
    """Runner real con config mínima: game + exes existen, Logs/ controlable."""
    game = tmp_path / "game"
    game.mkdir()
    exe_dir = tmp_path / "DynDOLOD"
    exe_dir.mkdir()
    dyndolod_exe = exe_dir / "DynDOLODx64.exe"
    dyndolod_exe.touch()
    texgen_exe = exe_dir / "TexGenx64.exe"
    texgen_exe.touch()
    config = DynDOLODConfig(
        game_path=game,
        mo2_path=tmp_path / "MO2",
        mo2_mods_path=tmp_path / "MO2" / "mods",
        dyndolod_exe=dyndolod_exe,
        texgen_exe=texgen_exe,
        external_work_root=tmp_path / "Work Root",
    )
    return config, DynDOLODRunner(config, readiness=ReadinessMode.DISABLED_FOR_TEST)


def _escribir_log(tmp_path: pathlib.Path, tool: str, contenido: str) -> pathlib.Path:
    log = tmp_path / "DynDOLOD" / "Logs" / f"{tool}_SSE_log.txt"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(contenido, encoding="utf-8")
    return log


def _apendear_log(tmp_path: pathlib.Path, tool: str, contenido: str) -> pathlib.Path:
    """Agrega al final del log, como hace el binario real entre sesiones.

    `_escribir_log` TRUNCA, que es lo que hace falta para montar el estado previo
    de un test. Para simular lo que escribe LA CORRIDA hay que apendear: el log
    normal de DynDOLOD apendea entre sesiones (dyndolod.info/Messages), y desde
    que el append se demuestra por digest del prefijo, reescribir los mismos
    bytes ya no cuenta como evidencia nueva — mismo tamaño, sin bytes nuevos.
    """
    log = tmp_path / "DynDOLOD" / "Logs" / f"{tool}_SSE_log.txt"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(contenido)
    return log


#: El marcador de FIN DE CORRIDA de cada herramienta, elegido a propósito y NO por
#: posición. `MARCADORES_DE_COMPLETITUD[tool][0]` ataba estos ~10 tests al orden de
#: la tupla del runner: reordenarla les cambiaba el sujeto en silencio y seguían
#: verdes, porque cualquier marcador satisface `completo` (revisor, PR #488).
_MARCADOR_DE_FIN = {
    "TexGen": "TexGen completed successfully",
    "DynDOLOD": "DynDOLOD plugins generated successfully",
}


def _corrida_que_completa(
    tmp_path: pathlib.Path,
    tool: str,
    escribir_salida: Callable[[], object],
    log: str | None = None,
):
    """Devuelve un ``al_ejecutar`` que escribe la salida **y el log**, como el binario real.

    El log tiene que aparecer DURANTE la corrida: desde T2 el marcador de
    completitud sólo cuenta si el log cambió respecto de la firma tomada antes de
    lanzar. Escribirlo en el cuerpo del test —antes del `patch`— lo deja idéntico
    entre las dos puntas y la corrida sale roja por marcador rancio, que es
    justamente el falso verde que el gate viene a cerrar.
    """

    def _ejecutar() -> None:
        escribir_salida()
        _escribir_log(tmp_path, tool, _log_completo(tool) if log is None else log)

    return _ejecutar


def _log_completo(tool: str, extra: str = "", *, raiz_de_salida: pathlib.Path | None = None) -> str:
    """Un log al que NO le falta el marcador de completitud de ``tool``.

    Desde T2 el veredicto exige que la herramienta declare que terminó: el gate
    de artefacto prueba que la salida existe, no que la corrida haya llegado al
    final. Los tests cuyo sujeto es el artefacto, el staging o el empaquetado usan
    este helper para no repetir el marcador —que es DISTINTO por herramienta— y,
    sobre todo, para que agregar una herramienta nueva no los deje pasando por
    omisión.

    ``raiz_de_salida`` es el ``-o:`` administrado que el eco debe declarar. El
    default (``C:\\out\\``) es SINTÉTICO y no coincide con el root del test: desde
    que el desvío de ``-o:`` viaja al resultado estructurado, eso deja una
    advertencia legítima en ``ToolExecutionResult.warnings``. Los tests que
    asertan sobre ``warnings`` pasan el root real —el eco del binario real es el
    argv que Sky-Claw le pasó, medido en el rig de T5— y así la corrida queda
    COINCIDE; el resto conserva el default para no atarse al layout que elige
    ``_runner_texgen``.
    """
    marcador = _MARCADOR_DE_FIN[tool]
    assert marcador in MARCADORES_DE_COMPLETITUD[tool], f"el runner dejó de reconocer el marcador de fin de {tool}"
    eco = "C:\\out\\" if raiz_de_salida is None else f"{raiz_de_salida}\\"
    return f"[00:00:01] Using Output Path: {eco}\n{extra}[00:10:00] {marcador}\n"


@pytest.mark.asyncio
async def test_exit_cero_con_error_en_log_no_es_exito(tmp_path: pathlib.Path) -> None:
    """U-06: exit 0 + línea de error en el log real → success=False (TexGen).

    El sujeto es **el gate de terminales, aislado**: el log que la corrida escribe
    lleva el marcador de completitud DE TEXGEN, así que `post.completo` es True y
    el único conjunto que puede tumbar el veredicto es `not post.terminales`.
    Antes este test pasaba por el motivo equivocado —le faltaba el marcador, y
    encima escribía el log de DynDOLOD— y borrar `not post.terminales` de las dos
    fórmulas dejaba la suite entera en verde (revisor qodo, PR #488; confirmado
    por mutación).
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME

    fake = _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(
            tmp_path,
            "TexGen",
            lambda: _escribir_salida(staging, "a.dds"),
            log=_log_completo("TexGen", extra="[00:00:01] Error: object LOD generation failed\n"),
        ),
    )
    with patch.object(runner, "_execute_process", fake):
        result = await runner.run_texgen()

    assert result.success is False
    # Un `Error:` que NO está en `NO_FATALES_DEL_DOMINIO` se clasifica terminal por
    # la regla fail-closed. Se reporta la LÍNEA COMPLETA, con timestamp: en un log
    # de 121 líneas de error, el timestamp es cómo el operador la ubica.
    assert result.errors == ["[00:00:01] Error: object LOD generation failed"]
    assert fake.argvs[0][0] == "-sse"


@pytest.mark.asyncio
async def test_exit_cero_con_error_en_log_no_es_exito_dyndolod(tmp_path: pathlib.Path) -> None:
    """El mismo criterio para DynDOLOD: exit 0 + log en error → success=False.

    Hermano del de TexGen y con el mismo aislamiento: el log lleva el marcador de
    DynDOLOD, así que lo único que falla es el gate de terminales.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    staging = config.dyndolod_root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME
    fake = _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(
            tmp_path,
            "DynDOLOD",
            lambda: _escribir_salida(staging, "DynDOLOD.esp"),
            log=_log_completo("DynDOLOD", extra="[00:00:10] Fatal: exception while processing\n"),
        ),
    )
    with patch.object(runner, "_execute_process", fake):
        result = await runner.run_dyndolod(preset="Medium")

    assert result.success is False
    assert result.errors == ["[00:00:10] Fatal: exception while processing"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "lanzar"),
    [
        ("TexGen", lambda r: r.run_texgen()),
        ("DynDOLOD", lambda r: r.run_dyndolod(preset="Medium")),
    ],
    ids=["TexGen", "DynDOLOD"],
)
async def test_exit_cero_sin_artefacto_no_es_exito(tmp_path: pathlib.Path, tool: str, lanzar) -> None:
    """U-06: exit 0 sin artefacto en el -o: → success=False, POR el artefacto.

    El caso AÍSLA el conjunto de artefacto: la corrida sale con `rc == 0`, escribe
    su log completo DURANTE la corrida —marcador actual, sin terminales— y no deja
    artefacto. Los otros tres conjuntos están satisfechos, así que lo único que
    puede tumbarla es el artefacto.

    Antes no aislaba nada: la corrida no escribía tampoco el log, así que caía por
    "log ausente" y el conjunto de artefacto no participaba. Medido por mutación:
    borrar `post.artefacto` de LAS DOS fórmulas de éxito dejaba la suite entera
    verde — el conjunto que contiene el defecto del preset (#463) no tenía ni un
    ancla.

    Parametrizado sobre los DOS lanzadores porque la fórmula está escrita dos
    veces, palabra por palabra: con un solo caso, borrarla de `run_texgen` y
    dejarla en `run_dyndolod` pasa sin que nadie lo vea.
    """
    _, runner = _runner_texgen(tmp_path)

    # El log lo escribe LA CORRIDA: si se escribiera antes del `patch`, el veredicto
    # caería por continuidad y volveríamos a probar otra cosa.
    fake = _EjecucionFalsa(return_code=0, al_ejecutar=_corrida_que_completa(tmp_path, tool, lambda: None))
    with patch.object(runner, "_execute_process", fake):
        result = await lanzar(runner)

    assert result.success is False
    assert result.return_code == 0, "el exit code era 0: lo que falla es el artefacto"
    assert result.output_path is not None  # el staging se resuelve aunque no exista
    # Y cae POR el artefacto: ninguna de las otras tres razones aparece.
    assert not [e for e in result.errors if "log" in e.lower() or "marcador" in e.lower()], result.errors


@pytest.mark.asyncio
async def test_exit_cero_con_artefacto_y_log_limpio_es_exito(tmp_path: pathlib.Path) -> None:
    """Contracara: exit 0 + DynDOLOD.esp + log sin errores → success=True."""
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    staging = config.dyndolod_root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME

    fake = _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(
            tmp_path,
            "DynDOLOD",
            lambda: _escribir_salida(staging, "DynDOLOD.esp"),
            # El eco declara el root ADMINISTRADO, como el binario real: la corrida
            # es COINCIDE y `warnings == []` mide "log limpio", no un desvío.
            log=_log_completo("DynDOLOD", raiz_de_salida=config.dyndolod_root),
        ),
    )
    with patch.object(runner, "_execute_process", fake):
        result = await runner.run_dyndolod(preset="High")

    assert result.success is True
    assert result.output_path == staging
    assert result.warnings == []


@pytest.mark.asyncio
async def test_warning_en_log_no_tumba_el_exito(tmp_path: pathlib.Path) -> None:
    """Un warning (no error) con artefacto y exit 0 sigue siendo éxito."""
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    fake = _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(
            tmp_path,
            "TexGen",
            lambda: _escribir_salida(staging, "a.dds"),
            log=_log_completo(
                "TexGen", "[00:00:02] Warning: 2 LOD textures skipped\n", raiz_de_salida=config.texgen_root
            ),
        ),
    )
    with patch.object(runner, "_execute_process", fake):
        result = await runner.run_texgen()

    assert result.success is True
    # Línea completa, con timestamp, igual que `errors`. Las dos fuentes de
    # `warnings` —los no-fatales de dominio y los `Warning:` del binario— comparten
    # forma; mezclarlas volvía inútil el dedupe entre ellas (revisor, PR #488).
    assert result.warnings == ["[00:00:02] Warning: 2 LOD textures skipped"]


@pytest.mark.asyncio
async def test_log_ausente_es_fallo_aunque_el_artefacto_exista(tmp_path: pathlib.Path) -> None:
    """Sin log no hay completitud verificable, y eso es rojo. INVIERTE el contrato previo.

    Hasta T2 esto era `success=True`: el SOP §2.9 punto 3 declaraba la ausencia
    del log "a warning, not a failure — the hard gate is the artifact". El propio
    §2.9 explicaba por qué esa regla no se sostiene: una app GUI que el operador
    cerró a mitad **sale con código 0 sin flushear el log**, y el gate de artefacto
    solo prueba que la salida existe, no que la corrida haya terminado. Con las
    dos cosas juntas —exit 0, artefacto presente, sin log— el falso verde entra
    entero, que es el modo de falla que la etapa 9 arrastra desde #440.

    Fail-closed: "no pude verificar que terminó" no puede leerse como "terminó
    bien". El SOP se enmendó en este mismo cambio; este test es lo que lo hace
    ejecutable en vez de prosa.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME

    fake = _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(tmp_path, "DynDOLOD", lambda: _escribir_salida(staging, "a.dds")),
    )
    with patch.object(runner, "_execute_process", fake):
        result = await runner.run_texgen()

    assert result.success is False
    assert result.errors
    assert "no está o no se pudo leer" in result.errors[0]


@pytest.mark.asyncio
async def test_la_herramienta_puede_escribir_directo_en_la_raiz(tmp_path: pathlib.Path) -> None:
    """Interpretación B de -o: (escribe directo, sin subcarpeta): fallback acotado.

    El candidato ``root/<StagingName>`` no existe pero ``root`` sí tiene el
    artefacto: la resolución no puede perder la salida real del run.
    """
    config, runner = _runner_texgen(tmp_path)
    root = config.dyndolod_root
    assert root is not None

    fake = _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(tmp_path, "DynDOLOD", lambda: _escribir_salida(root, "DynDOLOD.esp")),
    )
    with patch.object(runner, "_execute_process", fake):
        result = await runner.run_dyndolod(preset="Medium")

    assert result.success is True
    assert result.output_path == root


@pytest.mark.asyncio
async def test_texgen_acepta_textures_generado_durante_la_corrida(tmp_path: pathlib.Path) -> None:
    """T3: el artefacto físico real de TexGen es ``root/textures``."""
    config, runner = _runner_texgen(tmp_path)
    root = config.texgen_root
    assert root is not None
    artefacto = root / "textures" / "terrain" / "lodgen" / "example.dds"

    def _escribir_textura_real() -> None:
        artefacto.parent.mkdir(parents=True)
        artefacto.write_bytes(b"dds")

    fake = _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(tmp_path, "TexGen", _escribir_textura_real),
    )
    with patch.object(runner, "_execute_process", fake):
        result = await runner.run_texgen()

    assert result.success is True
    assert result.output_path == root / "textures"


@pytest.mark.asyncio
async def test_texgen_output_obsoleto_no_es_fallback(tmp_path: pathlib.Path) -> None:
    """T3: crear el staging legado durante la corrida no satisface el contrato."""
    config, runner = _runner_texgen(tmp_path)
    root = config.texgen_root
    assert root is not None
    legado = root / "TexGen_Output"

    fake = _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(
            tmp_path,
            "TexGen",
            lambda: _escribir_salida(legado, "legacy.dds"),
        ),
    )
    with patch.object(runner, "_execute_process", fake):
        result = await runner.run_texgen()

    assert result.success is False
    assert result.output_path == root / "textures"


@pytest.mark.asyncio
async def test_texgen_no_acepta_el_staging_de_dyndolod_como_salida(tmp_path: pathlib.Path) -> None:
    """T3/M3: una escritura ajena bajo ``root`` no puede pasar por TexGen.

    Si ``root/textures`` no existe y la raíz contiene ``DynDOLOD_Output``
    escrito durante esta corrida, un fallback a ``root`` lo aceptaría como salida de
    TexGen y el empaquetado copiaría el staging de DynDOLOD dentro de
    "TexGen Output". TexGen se resuelve SOLO bajo ``root/textures``:
    sin salida real, fail-closed.
    """
    config, runner = _runner_texgen(tmp_path)
    root = config.texgen_root
    assert root is not None
    ajeno = root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME

    fake = _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(
            tmp_path,
            "TexGen",
            lambda: _escribir_salida(ajeno, "DynDOLOD.esp", b"ajeno"),
        ),
    )
    with patch.object(runner, "_execute_process", fake):
        result = await runner.run_texgen()

    assert result.output_path == root / "textures"
    assert result.success is False  # sin salida de TexGen real: fail-closed


@pytest.mark.asyncio
async def test_pipeline_entrega_a_packaging_la_fuente_texgen_exacta(tmp_path: pathlib.Path) -> None:
    """T3/M4: el gate de artefacto y el packaging consumen el mismo ``root/textures`` exacto."""
    config, runner = _runner_texgen(tmp_path)
    assert config.texgen_root is not None and config.dyndolod_root is not None and config.data_dir is not None
    texgen = config.texgen_root / "textures"
    dyndolod = config.dyndolod_root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME
    # La salida de TexGen existe y está materializada en el `Data` que DynDOLOD
    # va a abrir: sin eso el gate de visibilidad (hallazgo C de #493) corta antes
    # del spawn y este test mediría el corte, no la fuente que recibe el packaging.
    _escribir_salida(texgen, "a.dds", b"dds")
    _mirror_a_data(texgen, config.data_dir)
    llamadas: list[tuple[pathlib.Path, str, bool]] = []

    async def _empaquetar(
        output_path: pathlib.Path,
        mod_name: str,
        *,
        preservar_directorio_raiz: bool = False,
        veto_de_rollback: Callable[[], bool] | None = None,
    ) -> pathlib.Path:
        llamadas.append((output_path, mod_name, preservar_directorio_raiz))
        return config.mo2_mods_path / mod_name

    texgen_result = ToolExecutionResult(True, "TexGen", 0, "", "", output_path=texgen)
    dyndolod_result = ToolExecutionResult(True, "DynDOLOD", 0, "", "", output_path=dyndolod)
    with (
        patch.object(runner, "run_texgen", AsyncMock(return_value=texgen_result)),
        patch.object(runner, "run_dyndolod", AsyncMock(return_value=dyndolod_result)),
        patch.object(runner, "_package_output_as_mod", _empaquetar),
    ):
        result = await runner.run_full_pipeline(run_texgen=True)

    assert result.success is True
    assert llamadas == [
        (texgen, DynDOLODRunner.TEXGEN_MOD_NAME, True),
        (dyndolod, DynDOLODRunner.DYNDOLLOD_MOD_NAME, False),
    ]


@pytest.mark.asyncio
async def test_pipeline_preserva_textures_como_raiz_data_del_mod_mo2(tmp_path: pathlib.Path) -> None:
    """T3: empaquetar ``root/textures`` no puede eliminar el prefijo Data-relative."""
    config, runner = _runner_texgen(tmp_path)
    assert config.texgen_root is not None and config.dyndolod_root is not None
    texgen = config.texgen_root / "textures"
    dyndolod = config.dyndolod_root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME
    _escribir_salida(texgen / "terrain", "example.dds", b"dds")
    _escribir_salida(dyndolod, "DynDOLOD.esp", b"esp")
    # Idem: el mod conserva `textures/` como raíz Data-relative, y para llegar a
    # empaquetarlo el handoff con DynDOLOD tiene que estar demostrado.
    assert config.data_dir is not None
    _mirror_a_data(texgen, config.data_dir)

    texgen_result = ToolExecutionResult(True, "TexGen", 0, "", "", output_path=texgen)
    dyndolod_result = ToolExecutionResult(True, "DynDOLOD", 0, "", "", output_path=dyndolod)
    with (
        patch.object(runner, "run_texgen", AsyncMock(return_value=texgen_result)),
        patch.object(runner, "run_dyndolod", AsyncMock(return_value=dyndolod_result)),
    ):
        result = await runner.run_full_pipeline(run_texgen=True)

    mod_texgen = config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME
    assert result.success is True
    assert (mod_texgen / "textures" / "terrain" / "example.dds").read_bytes() == b"dds"
    assert not (mod_texgen / "terrain").exists()


# =============================================================================
# PR-3 — el veredicto NO compara firmas del artefacto
#
# Después de PR-2, el root de cada herramienta es EXCLUSIVO y nace VACÍO: el
# servicio lo aparta completo con `DirectoryRollback` y `_preparar_root_vacio`
# verifica 0 entradas antes del spawn, con la lease de ownership viva. Con eso,
# "lo que hay adentro del root" y "lo que esta corrida generó" son el mismo
# conjunto, y el gate de frescura del artefacto —comparar una firma pre/post de
# mtime/tamaño— quedó arquitectónicamente redundante. PR-3 lo retira.
#
# Lo que NO se retira: la atribución del log por corrida (`_firma_del_log`,
# `_validar_completitud_de_la_corrida`, `_digest_de_stream`). El log no vive
# dentro del root born-empty: una sesión anterior puede haberlo dejado con su
# marcador, así que la frontera "qué parte del log es de ESTA corrida" sigue
# siendo load-bearing. El éxito sigue exigiendo rc válido AND artefacto
# requerido presente en su subroot exclusivo AND completitud de esta corrida AND
# sin terminales de esta corrida.
# =============================================================================


def test_la_machinery_de_frescura_de_artefactos_no_esta_en_el_veredicto() -> None:
    """M8 — la comparación pre/post retirada no puede volver por accidente.

    El gate de frescura del artefacto era un predicado ∃ ("algo cambió") que
    nació para compensar que el staging no se limpiaba entre corridas. PR-2 lo
    eliminó de raíz: el root de cada herramienta entra al move-aside, se recrea
    vacío y se verifica antes del spawn. Este ancla congela la AUSENCIA: si
    alguien reintroduce `_firmas_de_salida`/`_firma_de_veredicto` como requisito
    del veredicto, el test rompe y obliga a decidirlo explícitamente.
    """
    cls = _clase_runner_ast()
    metodos = {m.name for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert "_firmas_de_salida" not in metodos
    assert "_firma_de_veredicto" not in metodos

    post_check = next(m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name == "_post_check")
    assert "_firma_de_veredicto" not in _llamadas(post_check)

    for nombre in ("run_texgen", "run_dyndolod"):
        lanzador = next(m for m in cls.body if isinstance(m, ast.AsyncFunctionDef) and m.name == nombre)
        assert "_firmas_de_salida" not in _referencias(lanzador), (
            f"{nombre} volvió a tomar una firma previa del artefacto"
        )


@pytest.mark.asyncio
async def test_t1_dyndolod_born_empty_output_y_completitud_es_exito(tmp_path: pathlib.Path) -> None:
    """T1 — root born-empty + salida creada + completitud actual → PASS.

    Sin comparación pre/post de mtime: lo que decide es que el root estaba vacío
    al lanzar (atribución física) y que la salida requerida y el marcador de la
    corrida están presentes.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.dyndolod_root is not None
    root = config.dyndolod_root
    root.mkdir(parents=True, exist_ok=True)
    observado: dict[str, tuple[bool, bool, tuple[str, ...]]] = {}

    def _spawn() -> None:
        observado["root@spawn"] = _estado_del_root(root)
        _escribir_salida(root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME, "DynDOLOD.esp", b"esp")
        _escribir_log(tmp_path, "DynDOLOD", _log_completo("DynDOLOD"))

    fake = _EjecucionFalsa(return_code=0, al_ejecutar=_spawn)
    with patch.object(runner, "_execute_process", fake):
        result = await runner.run_dyndolod(preset="Medium")

    assert observado["root@spawn"] == (True, True, ()), "el root no estaba born-empty al lanzar"
    assert result.success is True, result.errors
    assert result.errors == []


@pytest.mark.asyncio
async def test_t2_texgen_born_empty_texturas_y_completitud_es_exito(tmp_path: pathlib.Path) -> None:
    """T2 — el hermano de T1: TexGen con su root born-empty y ``textures``."""
    config, runner = _runner_texgen(tmp_path)
    assert config.texgen_root is not None
    root = config.texgen_root
    root.mkdir(parents=True, exist_ok=True)
    observado: dict[str, tuple[bool, bool, tuple[str, ...]]] = {}

    def _spawn() -> None:
        observado["root@spawn"] = _estado_del_root(root)
        _escribir_salida(root / DynDOLODRunner.TEXGEN_OUTPUT_NAME, "a.dds", b"dds")
        _escribir_log(tmp_path, "TexGen", _log_completo("TexGen"))

    fake = _EjecucionFalsa(return_code=0, al_ejecutar=_spawn)
    with patch.object(runner, "_execute_process", fake):
        result = await runner.run_texgen()

    assert observado["root@spawn"] == (True, True, ()), "el root no estaba born-empty al lanzar"
    assert result.success is True, result.errors
    assert result.errors == []


class _RollbackQueNoAparta:
    """``DirectoryRollback`` que NO mueve el root: modela la precondición violada.

    La born-empty real depende del move-aside; si éste no ocurre, el residuo
    queda en el root y `_preparar_root_vacio` tiene que negarse a lanzar.
    """

    def __init__(self, target: pathlib.Path, *, should_rollback: object = None) -> None:
        del should_rollback
        self.target = target
        self.rollback_completed = True
        #: Sin move-aside no hay backup (mismo contrato que ``DirectoryRollback.backup``).
        self.backup: pathlib.Path | None = None

    async def __aenter__(self) -> _RollbackQueNoAparta:
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        return False

    async def commit(self) -> None:
        return None


@pytest.mark.asyncio
async def test_t7_root_no_born_empty_impide_el_spawn(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """T7 — sin born-empty el servicio NO lanza: el corte vive antes del spawn.

    El gate retirado por PR-3 no se reemplaza dentro del post-check: la
    precondición de atribución física es del boundary transaccional, y acá se
    ejercita con el move-aside anulado a propósito.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    layout = config.output_layout
    residuo = layout.dyndolod_root / "residuo_de_otra_corrida.esp"
    _escribir_salida(layout.dyndolod_root, "residuo_de_otra_corrida.esp", b"RESIDUO")
    _servicio_con_workspace(service, runner)

    fake = _EjecucionFalsaPorTool({})
    with (
        patch.object(runner, "_execute_process", fake),
        patch.object(sky_claw.local.tools.dyndolod_service, "DirectoryRollback", _RollbackQueNoAparta),
    ):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is False
    assert fake.tools == [], "se lanzó una herramienta con el root no vacío"
    # El bloqueo provino del tool root residual, no de otra causa: el motivo lo
    # redacta `_preparar_root_vacio` con el root y sus entradas.
    assert any("no está vacío" in e for e in result.get("errors", [])), result.get("errors")
    assert residuo.read_bytes() == b"RESIDUO"
    assert not (config.mo2_mods_path / DynDOLODRunner.DYNDOLLOD_MOD_NAME).exists()


@pytest.mark.asyncio
async def test_t8_ownership_perdido_antes_del_packaging_no_copia_bytes(tmp_path: pathlib.Path) -> None:
    """T8 — con la lease perdida el packaging falla cerrado y no toca ``mods/``.

    El fence del runner corre ANTES de la primera lectura del subroot: copiar
    bytes de un root que otro dueño puede estar mutando no es atribuible.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    layout = config.output_layout
    fuente = layout.dyndolod_root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME
    _escribir_salida(fuente, "DynDOLOD.esp", b"esp")
    ownership = _OwnershipFake()
    ownership.lease_lost = True
    object.__setattr__(config, "fence_ownership", ownership.assert_owned)

    with pytest.raises(LockLeaseLostError):
        await runner._package_output_as_mod(fuente, runner.DYNDOLLOD_MOD_NAME)

    assert ownership.fences == 1
    assert not (config.mo2_mods_path / DynDOLODRunner.DYNDOLLOD_MOD_NAME).exists()


#: Los dos subroots del layout con el selector que `_exigir_root_born_empty`
#: debe usar por `tool_name`. Parametrizar la FAMILIA (y no muestrear DynDOLOD)
#: es el contrato del ancla: cubrir una sola herramienta dejaba a la otra sin
#: prueba del boundary que PR-3 endureció.
_ROOTS_POR_HERRAMIENTA = [
    pytest.param("TexGen", lambda config: config.texgen_root, id="TexGen"),
    pytest.param("DynDOLOD", lambda config: config.dyndolod_root, id="DynDOLOD"),
]


def _proceso_falso() -> MagicMock:
    """Proceso falso con streams EOF y salida 0, para los DR del runner directo.

    Configurado también en los casos que esperan bloqueo: si una mutación de la
    selección de root dejara pasar el spawn, `_execute_process` completa y el
    `pytest.raises` falla rápido con "DID NOT RAISE" en vez de colgarse drenando
    un mock sin configurar.
    """
    proc = MagicMock()
    proc.stdout = _EOFStream()
    proc.stderr = _EOFStream()
    proc.returncode = 0
    proc.wait = AsyncMock(return_value=0)
    return proc


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool_name", "selector_de_root"), _ROOTS_POR_HERRAMIENTA)
async def test_dr1_root_con_residuo_no_spawnea_en_el_runner_directo(
    tmp_path: pathlib.Path,
    tool_name: str,
    selector_de_root: Callable[[DynDOLODConfig], pathlib.Path | None],
) -> None:
    """DR1 — cada herramienta bloquea con residuo en SU propio subroot.

    En el camino productivo la precondición la garantiza el servicio; el runner
    directo (rig, tests) no tenía guard equivalente, así que un artefacto
    presente podía ser residuo de otra corrida y el veredicto de PR-3 lo habría
    tratado como de hoy. Fail-closed: con residuo, no hay spawn — y el residuo
    queda intacto.
    """
    from sky_claw.local.tools import dyndolod_runner as ddl

    config, runner = _runner_texgen(tmp_path)
    root = selector_de_root(config)
    assert root is not None
    residuo = root / "residuo_de_otra_corrida.bin"
    _escribir_salida(root, residuo.name, b"corrida anterior")
    spawn = AsyncMock(return_value=_proceso_falso())

    with (
        patch.object(ddl.asyncio, "create_subprocess_exec", spawn),
        pytest.raises(DynDOLODExecutionError, match="no está vacío"),
    ):
        await runner._execute_process(config.dyndolod_exe, [], tool_name)

    spawn.assert_not_awaited(), "se lanzó el proceso con residuo en el root"
    assert residuo.read_bytes() == b"corrida anterior"


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool_name", "selector_de_root"), _ROOTS_POR_HERRAMIENTA)
@pytest.mark.parametrize("estado_del_root", ["vacio", "ausente"])
async def test_dr2_root_born_empty_spawnea_en_el_runner_directo(
    tmp_path: pathlib.Path,
    tool_name: str,
    selector_de_root: Callable[[DynDOLODConfig], pathlib.Path | None],
    estado_del_root: str,
) -> None:
    """DR2 — contracara de DR1: root vacío o ausente habilita el spawn.

    Las dos formas que el contrato admite: el servicio crea el root vacío antes
    del spawn, y en el runner directo un root todavía ausente tampoco tiene
    residuo que contaminar. Parametrizado sobre las dos herramientas.
    """
    from sky_claw.local.tools import dyndolod_runner as ddl

    config, runner = _runner_texgen(tmp_path)
    root = selector_de_root(config)
    assert root is not None
    # La raíz administrada existe por contrato P0 (el binding se publicó ahí):
    # el guard de contención física la exige para validar la cadena.
    assert config.external_work_root is not None
    config.external_work_root.mkdir(parents=True, exist_ok=True)
    if estado_del_root == "vacio":
        root.mkdir(parents=True, exist_ok=True)
    else:
        assert not root.exists(), "el montaje del test debía dejar el root ausente"
    spawn = AsyncMock(return_value=_proceso_falso())

    with patch.object(ddl.asyncio, "create_subprocess_exec", spawn):
        stdout, stderr, return_code, _duracion = await runner._execute_process(config.dyndolod_exe, [], tool_name)

    spawn.assert_awaited_once()
    assert (stdout, stderr, return_code) == ("", "", 0)


#: Herramienta + su subroot + el subroot del sibling. La aislación se prueba en
#: las DOS direcciones: el residuo del hermano no puede bloquear ni ser ignorado
#: por el guard de la herramienta que corre.
_ROOT_Y_SIBLING = [
    pytest.param("TexGen", lambda config: config.texgen_root, lambda config: config.dyndolod_root, id="TexGen"),
    pytest.param("DynDOLOD", lambda config: config.dyndolod_root, lambda config: config.texgen_root, id="DynDOLOD"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool_name", "selector_de_root", "selector_del_sibling"), _ROOT_Y_SIBLING)
async def test_dr3_el_residuo_del_sibling_no_bloquea_el_spawn(
    tmp_path: pathlib.Path,
    tool_name: str,
    selector_de_root: Callable[[DynDOLODConfig], pathlib.Path | None],
    selector_del_sibling: Callable[[DynDOLODConfig], pathlib.Path | None],
) -> None:
    """DR3 — `tool_name` selecciona SOLO el subroot propio.

    El root de la herramienta que corre está vacío y el del hermano tiene
    residuo: el spawn debe proceder. T9 cubre la aislación del ARTEFACTO en el
    post-check (mismo recurso, boundary distinto); acá se prueba el boundary
    inmediatamente previo al spawn.
    """
    from sky_claw.local.tools import dyndolod_runner as ddl

    config, runner = _runner_texgen(tmp_path)
    root = selector_de_root(config)
    sibling = selector_del_sibling(config)
    assert root is not None and sibling is not None
    root.mkdir(parents=True, exist_ok=True)
    _escribir_salida(sibling, "residuo_del_sibling.bin", b"ajeno")
    spawn = AsyncMock(return_value=_proceso_falso())

    with patch.object(ddl.asyncio, "create_subprocess_exec", spawn):
        _stdout, _stderr, return_code, _duracion = await runner._execute_process(config.dyndolod_exe, [], tool_name)

    spawn.assert_awaited_once()
    assert return_code == 0
    assert (sibling / "residuo_del_sibling.bin").read_bytes() == b"ajeno"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "ajeno", "lanzar"),
    [
        ("TexGen", "DynDOLOD.esp", lambda r: r.run_texgen()),
        ("DynDOLOD", "a.dds", lambda r: r.run_dyndolod(preset="Medium")),
    ],
    ids=["TexGen", "DynDOLOD"],
)
async def test_t9_el_output_del_sibling_no_valida(
    tmp_path: pathlib.Path,
    tool: str,
    ajeno: str,
    lanzar,
) -> None:
    """T9 — bytes del sibling NO cuentan como salida de esta herramienta.

    Cada corrida escribe SOLO en el root de la OTRA herramienta, con su log
    completo y exit 0. El gate de artefacto mira únicamente el subroot propio:
    ``textures`` para TexGen, ``DynDOLOD.esp`` bajo el root de DynDOLOD.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.texgen_root is not None and config.dyndolod_root is not None

    def _escribir_en_el_sibling() -> None:
        if tool == "TexGen":
            _escribir_salida(config.dyndolod_root, ajeno, b"ajeno")
        else:
            _escribir_salida(config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME, ajeno, b"ajeno")
        _escribir_log(tmp_path, tool, _log_completo(tool))

    fake = _EjecucionFalsa(return_code=0, al_ejecutar=_escribir_en_el_sibling)
    with patch.object(runner, "_execute_process", fake):
        result = await lanzar(runner)

    assert result.success is False
    assert result.return_code == 0, "el exit code era 0: lo que falla es el artefacto"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "artefacto", "lanzar"),
    [
        ("TexGen", "a.dds", lambda r: r.run_texgen()),
        ("DynDOLOD", "DynDOLOD.esp", lambda r: r.run_dyndolod(preset="Medium")),
    ],
    ids=["TexGen", "DynDOLOD"],
)
async def test_t10_la_raiz_de_familia_no_es_output_valido(
    tmp_path: pathlib.Path,
    tool: str,
    artefacto: str,
    lanzar,
) -> None:
    """T10 — escribir en el namespace de FAMILIA no satisface ningún output.

    La familia ``<external>/DynDOLOD`` contiene a los dos subroots y no es
    unidad empaquetable ni candidata de salida: la corrida escribe ahí, con log
    completo y exit 0, y el veredicto sigue siendo rojo.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    family = config.output_layout.family_root

    def _escribir_en_la_familia() -> None:
        if tool == "TexGen":
            _escribir_salida(family / DynDOLODRunner.TEXGEN_OUTPUT_NAME, artefacto, b"familia")
        else:
            _escribir_salida(family, artefacto, b"familia")
        _escribir_log(tmp_path, tool, _log_completo(tool))

    fake = _EjecucionFalsa(return_code=0, al_ejecutar=_escribir_en_la_familia)
    with patch.object(runner, "_execute_process", fake):
        result = await lanzar(runner)

    assert result.success is False
    assert result.return_code == 0, "el exit code era 0: lo que falla es el artefacto"


# =============================================================================
# ANCLA de la familia del post-check
#
# La propiedad, enunciada como mecanismo y no como recordatorio de proceso:
#
#   Todo post-check de una etapa asistida decide sobre evidencia de ESTA corrida,
#   leída sin bloquear el event loop.
#
# Los dos hallazgos que este ancla ataja llegaron juntos y por la misma vía: el
# post-check nuevo se escribió al lado de `_package_output_as_mod` —que ya cruzaba
# a un hilo con un comentario explicando por qué— y no lo siguió; y el gate de
# artefacto se escribió sin fecha, así que la salida de la corrida anterior lo
# satisfacía igual (eso lo cerró PR-2 con el born-empty; PR-3 retiró la firma
# pre/post). Un caso escrito a mano para cada uno no ataja al tercero: acá se
# DETECTA la familia por AST y se congela, así que un post-check nuevo rompe el
# ancla hasta que declare su frontera de hilo y su atribución de la evidencia.
# =============================================================================


def _clase_runner_ast() -> ast.ClassDef:
    """AST de ``DynDOLODRunner``, leído del fuente real del módulo."""
    fuente = pathlib.Path(sky_claw.local.tools.dyndolod_runner.__file__).read_text(encoding="utf-8")
    return next(n for n in ast.parse(fuente).body if isinstance(n, ast.ClassDef) and n.name == "DynDOLODRunner")


def _llamadas(nodo: ast.AST) -> set[str]:
    """Nombres de atributo llamados dentro de ``nodo`` (``self.x()`` → ``x``)."""
    return {n.func.attr for n in ast.walk(nodo) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}


def _corre_en_hilo(nodo: ast.AST, metodo: str) -> bool:
    """¿Hay un ``asyncio.to_thread(self.<metodo>, …)`` dentro de ``nodo``?

    Mira la llamada COMPLETA —función y argumento— en vez de constatar que los
    dos nombres aparecen sueltos: una implementación que corre ``self.<metodo>()``
    en el event loop y threadea cualquier otra cosa satisface lo segundo y no lo
    primero (review CodeRabbit, PR #441).
    """
    return any(
        isinstance(llamada.func, ast.Attribute)
        and llamada.func.attr == "to_thread"
        and any(isinstance(arg, ast.Attribute) and arg.attr == metodo for arg in llamada.args)
        for llamada in ast.walk(nodo)
        if isinstance(llamada, ast.Call)
    )


def _referencias(nodo: ast.AST) -> set[str]:
    """Atributos MENCIONADOS dentro de ``nodo``, se llamen o no.

    Hace falta porque el método que cruza a un hilo viaja como *argumento*
    (``to_thread(self._post_check, …)``), no como llamada: mirar solo los
    ``Call`` lo daría por ausente.
    """
    return {n.attr for n in ast.walk(nodo) if isinstance(n, ast.Attribute)}


def _miembros_de_la_familia(cls: ast.ClassDef) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    """Miembros que sondean el disco para dar el veredicto. Predicado ÚNICO.

    Vive en un solo lugar porque los dos anclas —el congelamiento del conjunto y
    el chequeo de que ninguno sea ``async``— tienen que hablar del MISMO
    universo. Con el predicado duplicado, agregar un prefijo en uno y no en el
    otro deja al miembro nuevo fuera del ancla de event loop sin que falle nadie:
    la clase de defecto que estos tests existen para atajar, dentro de los tests
    mismos (review CodeRabbit, PR #441).
    """
    return {
        m.name: m
        for m in cls.body
        if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
        and (
            m.name.startswith(("_find_", "_leer_", "_parse_log", "_valida", "validate_", "_firma"))
            or m.name in {"_post_check", "_candidatos_de_salida", "_tiene_artefacto"}
        )
    }


def test_la_familia_del_post_check_esta_congelada() -> None:
    """El conjunto de métodos que sondean el disco para dar el veredicto.

    Igualdad LITERAL: agregar un `_find_*`/`_leer_*`/`_valida*` sin cablearlo al
    post-check rompe acá. Es el mismo instrumento que `RITUAL_TOOL_MAP` en
    `test_ritual_dispatch.py` — enumerar, no muestrear.
    """
    cls = _clase_runner_ast()
    familia = {
        m.name
        for m in cls.body
        if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
        and (
            m.name.startswith(("_find_", "_leer_", "_parse_log", "_valida", "validate_", "_firma"))
            or m.name in {"_post_check", "_candidatos_de_salida", "_tiene_artefacto"}
        )
    }
    assert familia == {
        "_post_check",
        "_candidatos_de_salida",
        "_tiene_artefacto",
        # T2: el marcador de completitud también tiene que ser de ESTA corrida. El
        # log NO vive en el root born-empty, así que su firma sigue viva; la del
        # artefacto la retiró PR-3 (el born-empty da la atribución física).
        "_firma_del_log",
        # T2: y la firma sola no alcanza si el binario apendea su log, así que el
        # marcador se busca sólo en los bytes que esta corrida agregó.
        "_validar_completitud_de_la_corrida",
        "_leer_log",
        "_parse_log",
        "_find_texgen_output",
        "_find_dyndolod_output",
        "validate_dyndolod_output",
        "_validar_salida_dyndolod",
    }


def test_la_familia_del_post_check_no_corre_en_el_event_loop() -> None:
    """Cada miembro es síncrono, salvo el wrapper público que delega a un hilo.

    Un miembro ``async def`` que toque disco directo es I/O bloqueante en el hilo
    del loop (P2 de ``coding_conventions.md``): congela la UI de NiceGUI mientras
    lee un log que llega a decenas de MB.
    """
    cls = _clase_runner_ast()
    miembros = {
        m.name: m
        for m in cls.body
        if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
        and (
            m.name.startswith(("_find_", "_leer_", "_parse_log", "_valida", "validate_", "_firma"))
            or m.name in {"_post_check", "_candidatos_de_salida", "_tiene_artefacto"}
        )
    }

    asincronicos = {n for n, m in miembros.items() if isinstance(m, ast.AsyncFunctionDef)}
    # `validate_dyndolod_output` es API pública (la consume el servicio): sigue
    # siendo async, pero delega. Cualquier otro async en la familia es el defecto.
    assert asincronicos == {"validate_dyndolod_output"}
    assert "to_thread" in _llamadas(miembros["validate_dyndolod_output"])


def test_los_lanzadores_cruzan_el_post_check_a_un_hilo() -> None:
    """Los DOS lanzadores llevan el post-check a `to_thread`. Enumerados, no elegidos.

    `run_texgen` y `run_dyndolod` son la pareja hermana clásica de este repo: el
    defecto original del contrato CLI fue exactamente un fix que aterrizó en uno
    y no en el otro.
    """
    cls = _clase_runner_ast()
    lanzadores = {
        m.name: m for m in cls.body if isinstance(m, ast.AsyncFunctionDef) and m.name in {"run_texgen", "run_dyndolod"}
    }
    assert set(lanzadores) == {"run_texgen", "run_dyndolod"}

    for nombre, nodo in lanzadores.items():
        assert _corre_en_hilo(nodo, "_post_check"), (
            f"{nombre} debe ejecutar _post_check vía asyncio.to_thread. Afirmar que "
            "to_thread y _post_check aparecen sueltos en el mismo método no alcanza: "
            "pasa igual si el post-check corre en el loop y se threadea otra cosa."
        )


# =============================================================================
# Etapa 9 ASISTIDA — evento, resultado y chequeo de rutas de config
# =============================================================================


@pytest.mark.asyncio
async def test_started_event_anuncia_etapa_asistida(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """El started event lleva ``assisted=True`` e instrucciones para el operador.

    La etapa 9 no tiene modo desatendido (preset y worldspaces son botones de la
    GUI): el evento debe decírselo a quien lo consuma, con qué hacer.
    """
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(return_value=_make_success_result())
    mock_runner.validate_dyndolod_output = AsyncMock(return_value=True)
    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config
    service._runner = mock_runner

    await service.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    started_event = mock_event_bus.publish.call_args_list[0][0][0]
    payload = started_event.payload
    assert payload["assisted"] is True
    assert payload["operator_instructions"].strip() != ""


@pytest.mark.asyncio
async def test_resultado_exitoso_lleva_assisted(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """El dict que consume el panel anuncia la etapa asistida (canal visible)."""
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(return_value=_make_success_result())
    mock_runner.validate_dyndolod_output = AsyncMock(return_value=True)
    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config
    service._runner = mock_runner

    result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    assert result["success"] is True
    assert result["assisted"] is True


@pytest.mark.asyncio
async def test_ruta_de_config_faltante_bloquea_antes_del_lock(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Un ``plugins_file`` declarado que no existe frena el run ANTES del lock.

    El mismo fallo adentro costaría un diálogo modal de la herramienta y horas
    de timeout. ``data_dir`` existe; el que falta es el plugins_file declarado.
    """
    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(return_value=_make_success_result())
    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    (tmp_path / "Data").mkdir()
    mock_config.data_dir = tmp_path / "Data"
    mock_config.ini_dir = None
    mock_config.plugins_file = tmp_path / "no_existe" / "Plugins.txt"
    mock_runner._config = mock_config
    service._runner = mock_runner

    result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    assert result["success"] is False
    assert "Plugins.txt" in result["message"]
    mock_runner.run_full_pipeline.assert_not_awaited()
    mock_journal.begin_transaction.assert_not_awaited()
    mock_journal.commit_transaction.assert_not_called()


# =============================================================================
# ANCLA — SOP §5 regla 5: el índice de etapa en los fallos del pipeline
# =============================================================================
# La regla 5 de `sky_claw/local/AGENTS.md` exige registrar el índice de etapa
# cada vez que una tool falla: es la señal primaria de depuración. Hasta acá no
# tenía gate y envejeció como el ~94% de los ítems normativos que `AGENTS.md`
# admite no tener verificación. Dentro de UN SOLO método —`execute`— tres
# handlers nombraban la etapa y cinco no, incluido el que atrapa la mayoría de
# los fallos reales (`DynDOLODExecutionError`/`DynDOLODTimeoutError`, donde
# `run_full_pipeline` desemboca los `DynDOLODValidationError`).
#
# El contrato es la forma ESTRUCTURADA (`extra={"pipeline_stage": 9}` o
# `subprocess_error_extra(pipeline_stage=9)`), no la prosa. Motivo: es la única
# consultable en los logs, y las prosas del repo son irreconciliables entre sí
# —"(stage 9)" en dyndolod, "(fase 6)"/"[FASE-6]" en wrye_bash— así que un ancla
# sobre texto sería un pantano de regex que además bendice el drift. La prosa que
# ya existe se conserva por legibilidad humana; lo que se verifica es el campo.
#
# El ancla NO se limita a los `except`. La primera versión sí lo hacía y dejaba
# tres agujeros que encontró la review del PR #464: el preflight en rojo y la
# ruta de config faltante salen por `return`, no por `raise`; y
# `_log_result_error` —el registro canónico `dyndolod_pipeline_failed`, el que
# consulta un dashboard— vive en un helper que los handlers LLAMAN. Etiquetar el
# handler y no el registro que emite es exactamente el defecto que este ancla
# existe para atajar, cometido dentro de su propio fix. Por eso el universo es
# TODO registro de fallo del módulo, esté dentro de un `except` o no.
# =============================================================================

#: Nombre de la constante que fija la etapa en `dyndolod_service.py`. El ancla la
#: resuelve por AST y verifica su VALOR, así que centralizar el número no afloja
#: la verificación: un `= 8` rompe igual que un literal suelto.
_NOMBRE_DE_LA_CONSTANTE = "_ETAPA_DYNDOLOD"

#: Los OCHO `*_service.py` clasificados por COBERTURA REAL: qué fracción de sus
#: registros de fallo emite el campo. La primera versión clasificaba por MENCIÓN
#: de la cadena `"pipeline_stage"` en cualquier parte del AST, y la review Qodo
#: del PR #464 mostró que eso se podía "pagar" con una docstring: una sola
#: mención movía el servicio a la columna de los que cumplen sin que un solo
#: `logger.error` emitiera nada. Era el muestreo que el ancla principal de este
#: mismo PR prohíbe, reintroducido a nivel de archivo.
#:
#: Clasificar por registro además corrigió un dato que yo mismo había afirmado
#: mal: `grass_cache_service.py` NO cumple —emite el campo en 1 de sus 10
#: registros de fallo—. El único servicio completo del repo es `dyndolod`.
_SERVICIOS_COMPLETOS = {"dyndolod_service.py"}
_SERVICIOS_PARCIALES = {"grass_cache_service.py", "wrye_bash_service.py"}
_SERVICIOS_SIN_COBERTURA = {
    "bodyslide_service.py": "etapa 3; PR 2a extrajo la tool sin cambio de conducta: sin registros de fallo, error solo por payload",
    "loot_service.py": "etapa 5; hoy solo la emite su runner (loot/cli.py)",
    "pandora_service.py": "etapa 4; solo prosa (stage 4)",
    "synthesis_service.py": "etapa 7; solo prosa (stage 7)",
    "vramr_service.py": "etapa SIN DETERMINAR; no marca la etapa de ninguna forma",
    "xedit_service.py": "etapa 1; solo prosa QuickAutoClean (stage 1)",
    "xedit_bridge_service.py": "SIN ETAPA: auditoría nativa a pedido (ADR 0018), fuera de las etapas del SOP",
}


def _modulo_servicio_ast() -> ast.Module:
    """AST del módulo ``dyndolod_service`` completo, leído del fuente real."""
    fuente = pathlib.Path(sky_claw.local.tools.dyndolod_service.__file__).read_text(encoding="utf-8")
    return ast.parse(fuente)


def _metodo_execute_ast() -> ast.AsyncFunctionDef:
    """AST de ``DynDOLODPipelineService.execute``, del fuente real del módulo."""
    cls = next(
        n for n in _modulo_servicio_ast().body if isinstance(n, ast.ClassDef) and n.name == "DynDOLODPipelineService"
    )
    return next(m for m in cls.body if isinstance(m, ast.AsyncFunctionDef) and m.name == "execute")


def _metodo_que_contiene(nodo: ast.AST, raiz: ast.AST) -> str | None:
    """Nombre del método/función MÁS CERCANO que contiene ``nodo``, o ``None``.

    Se usa para anclar exenciones por UBICACIÓN y no solo por la cadena de
    ``operation_type``, que es copiable (ver `_REGISTROS_EXENTOS_DE_ETAPA`).
    """
    contenedores = [
        n
        for n in ast.walk(raiz)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and n.lineno <= nodo.lineno <= (n.end_lineno or n.lineno)
    ]
    if not contenedores:
        return None
    return min(contenedores, key=lambda n: (n.end_lineno or n.lineno) - n.lineno).name


def _nombre_de_excepcion(handler: ast.ExceptHandler) -> str:
    """Tipos que atrapa un ``except``; ``except (A, B)`` -> ``"A, B"``."""
    tipo = handler.type
    if tipo is None:
        return "<bare>"
    nodos = tipo.elts if isinstance(tipo, ast.Tuple) else [tipo]
    return ", ".join(sorted(ast.unparse(n) for n in nodos))


#: Niveles de ``logger.<nivel>(...)`` que cuentan como registro de FALLO en este
#: servicio. Se define una vez y la usan tanto `_registros_de_fallo` como su
#: ancla de congelamiento (`test_los_niveles_de_fallo_estan_congelados`), para
#: que el universo que un docstring PROMETE y el que el código CUBRE no puedan
#: divergir en silencio — que es, literalmente, la tercera vez que esta review
#: encuentra ese patrón en este mismo archivo (mención-vs-emisión, helper
#: sin-nombre, y ahora nivel-de-log faltante).
#:
#: ``exception`` entró tras la review Qodo del PR #464: quedaba fuera pese a que
#: el docstring de `_registros_de_fallo` afirmaba cubrir "todo registro de
#: fallo". No es hipotético — `dyndolod_runner.py`, vecino directo de este
#: servicio, ya usa ``logger.exception`` tres veces; es el idiom estándar para
#: loguear con traceback, así que es exactamente el método que alguien
#: escribiría en un ``except`` nuevo del servicio sin pensarlo dos veces.
_NIVELES_DE_FALLO = frozenset({"error", "warning", "critical", "exception"})

#: Niveles de logging que este servicio SÍ usa pero que no son un fallo. Sirve de
#: contraste explícito para el ancla de abajo: un nivel que no está en ninguno de
#: los dos conjuntos es el caso que el gate debe atrapar, no dejar pasar callado.
_NIVELES_NEUTROS = frozenset({"info", "debug"})


def _nombre_del_logger_de_modulo(arbol: ast.Module) -> str | None:
    """Nombre de la ÚNICA variable de módulo asignada desde ``logging.getLogger(...)``.

    ``None`` si hay cero o más de una — ambos casos son responsabilidad de quien
    llama: cero significa "no hay logger que analizar", más de una significa que
    la premisa de `_registros_de_fallo` (un único receptor) no aplica y no debe
    asumirse en silencio.
    """

    def _es_get_logger(valor: ast.AST) -> bool:
        return (
            isinstance(valor, ast.Call)
            and isinstance(valor.func, ast.Attribute)
            and valor.func.attr == "getLogger"
            and isinstance(valor.func.value, ast.Name)
            and valor.func.value.id == "logging"
        )

    nombres = [
        nodo.targets[0].id
        for nodo in arbol.body
        if isinstance(nodo, ast.Assign)
        and len(nodo.targets) == 1
        and isinstance(nodo.targets[0], ast.Name)
        and _es_get_logger(nodo.value)
    ]
    return nombres[0] if len(nombres) == 1 else None


def _registros_de_fallo(nodo: ast.AST) -> list[ast.Call]:
    """Llamadas ``logger.<nivel>(...)`` de ``_NIVELES_DE_FALLO`` dentro de ``nodo``.

    Los niveles de `_NIVELES_DE_FALLO` cuentan como registro de fallo en ESTE
    servicio: es de una sola etapa, y sus ``warning`` reportan fallos (preflight
    en rojo, cobertura de staging no demostrada, cancelación). Un aviso que no
    sea un fallo tiene ``info``/``debug`` disponibles; si alguna vez hace falta
    un ``warning`` neutro, que rompa el ancla y se decida explícitamente — para
    eso es un gate.

    DEPENDE de que el módulo analizado tenga un único logger llamado literalmente
    ``logger`` (review Qodo, PR #464): un alias (``_log = logging.getLogger(...)``)
    o un segundo logger no se detectan, y un registro emitido a través de ellos
    quedaría fuera del universo sin que el gate lo note. No se generaliza a
    "cualquier nombre que referencie un ``logging.Logger``" a propósito —eso es
    resolución de alias sin límite claro por AST estático, y el propio hallazgo
    la marca severidad baja-media—; en cambio, la premisa se congela con
    `test_dyndolod_service_liga_su_logger_al_nombre_logger`.

    Esa ancla cubre SOLO `dyndolod_service.py` (review Qodo, PR #464,
    "Contradicción en anclas" — este mismo párrafo afirmaba antes que cubría los
    ocho `*_service.py`, y el ancla real nunca lo hizo: drift documentación-vs-gate
    dentro del propio PR que existe para eliminarlo). Esta función también corre
    sobre los otros siete servicios y sobre todo `sky_claw/local/` — ahí la
    precondición NO está verificada: un alias los dejaría clasificados como ya
    están (`sin_cobertura` o su categoría actual, ver `_SERVICIOS_SIN_COBERTURA`),
    sin romper CI. Es un hueco aceptado, no cerrado: esos siete ya son deuda no
    verificada al 100% por otras razones, y extender el ancla a los ocho volvía a
    acoplar el merge de un PR ajeno a este archivo (mismo hallazgo, "Acoplamiento
    anclas").
    """
    return [
        llamada
        for llamada in ast.walk(nodo)
        if isinstance(llamada, ast.Call)
        and isinstance(llamada.func, ast.Attribute)
        and isinstance(llamada.func.value, ast.Name)
        and llamada.func.value.id == "logger"
        and llamada.func.attr in _NIVELES_DE_FALLO
    ]


def _constantes_de_modulo(arbol: ast.Module) -> dict[str, object]:
    """Constantes de módulo con valor literal: ``_ETAPA = 9`` → ``{"_ETAPA": 9}``."""
    constantes: dict[str, object] = {}
    for nodo in arbol.body:
        if (
            isinstance(nodo, ast.AnnAssign)
            and isinstance(nodo.target, ast.Name)
            and isinstance(nodo.value, ast.Constant)
        ):
            constantes[nodo.target.id] = nodo.value.value
        elif isinstance(nodo, ast.Assign) and isinstance(nodo.value, ast.Constant):
            for destino in nodo.targets:
                if isinstance(destino, ast.Name):
                    constantes[destino.id] = nodo.value.value
    return constantes


def _nodo_de_la_etapa(llamada: ast.Call) -> ast.expr | None:
    """Nodo usado como valor de ``pipeline_stage`` en el ``extra``, o ``None``.

    Reconoce las dos formas estructuradas del repo: el dict literal
    (``extra={"pipeline_stage": X}``, como `grass_cache_service.py`) y ESE helper
    puntual (``extra=subprocess_error_extra(..., pipeline_stage=X)``, como
    `logging_config.py`, que usan `loot/cli.py` y `xedit/runner.py`) — no
    cualquier llamada que exponga el kwarg. Un ``extra=otro_helper(pipeline_stage=9)``
    no cuenta: nada garantiza que otro helper decore el dict que le llega al
    logger de la misma forma (review CodeRabbit, PR #464). Tampoco reconoce la
    prosa: un ``"DynDOLOD (stage 9): ..."`` suelto no cuenta.

    Devuelve el NODO y no un bool para que quien llame distinga un literal suelto
    de una referencia a la constante del módulo — la diferencia que impide que el
    número quede duplicado en trece sitios (review Qodo, PR #464).
    """
    return _valor_de_clave_en_extra(llamada, "pipeline_stage")


def _valor_de_clave_en_extra(llamada: ast.Call, clave: str) -> ast.expr | None:
    """Nodo del valor de ``clave`` en el ``extra=`` de ``llamada``, o ``None``.

    Reconoce las MISMAS dos formas que documenta `_nodo_de_la_etapa` (dict
    literal y el kwarg de ese helper puntual) para CUALQUIER clave, no solo
    ``pipeline_stage``. Antes miraba únicamente el dict literal, con la premisa
    escrita de que "``operation_type``/``tx_id`` son claves propias de este
    módulo — ningún registro las emite vía ese helper hoy". Esa premisa venció
    cuando `dyndolod_runner.py` empezó a emitir ``tx_id`` dentro de
    ``subprocess_error_extra`` en sus dos fallos por exit code: con la versión
    vieja, esos dos registros pasaban por "sin tx_id" y el ancla de correlación
    del runner era imposible de satisfacer sin abandonar el helper canónico del
    repo. Es la premisa-que-envejece que este archivo persigue, esta vez en un
    helper del propio archivo.
    """
    for kw in llamada.keywords:
        if kw.arg != "extra":
            continue
        if isinstance(kw.value, ast.Dict):
            for k, v in zip(kw.value.keys, kw.value.values, strict=True):
                if isinstance(k, ast.Constant) and k.value == clave:
                    return v
        elif (
            isinstance(kw.value, ast.Call)
            and isinstance(kw.value.func, ast.Name)
            and kw.value.func.id == "subprocess_error_extra"
        ):
            for interno in kw.value.keywords:
                if interno.arg == clave:
                    return interno.value
    return None


#: Registros de fallo de este módulo que NO llevan `pipeline_stage` porque no
#: son, semánticamente, un fallo de la etapa 9 — y la excepción está acá para
#: que sea DECIDIDA y VERIFICADA, no un hueco silencioso (review Qodo, PR #464,
#: "Sobreconteo de señal"). Mapea el `operation_type` propio que cada uno debe
#: llevar en su lugar → el motivo de la exención. Un registro sin
#: `pipeline_stage` cuyo `operation_type` no esté acá sigue rompiendo el ancla
#: principal; uno que esté acá pero no lleve `tx_id` también.
#: Cada exención declara, además del motivo, el MÉTODO donde vive el único
#: registro que la usa. El `operation_type` solo no alcanza como identidad
#: (review Qodo, PR #464, "Exención de etapa copiable"): es una cadena copiable,
#: y un `logger.error` nuevo en cualquier otra ruta del módulo que copiara
#: `extra={"operation_type": "dyndolod_pipeline_failed", "tx_id": tx_id}` pasaba
#: las dos anclas sin `pipeline_stage` —reproducido: 2 passed— dejando un fallo
#: real de la etapa 9 sin señal estructurada. Es el patrón de copiar-el-gemelo
#: que el repo documenta como su defecto dominante, aplicado al mecanismo de
#: exención que este PR introdujo. Anclar el método hace que la exención sea una
#: propiedad del SITIO, no de la cadena.
_REGISTROS_EXENTOS_DE_ETAPA = {
    "dyndolod_flight_report_persist_failed": {
        "metodo": "_emit_flight_report",
        "motivo": (
            "_emit_flight_report solo se alcanza tras un pipeline YA exitoso (único "
            "call site: en execute, después del commit) — un fallo ahí es de "
            "infraestructura de journaling, no de la etapa 9. Etiquetarlo con la "
            "etapa haría que un fallo que no implica que DynDOLOD falló se contara "
            "como si lo hubiera hecho, en cualquier alerta agrupando por pipeline_stage."
        ),
    },
    "dyndolod_pipeline_failed": {
        "metodo": "_log_result_error",
        "motivo": (
            "_log_result_error es el outcome-record del fallo, gemelo de _log_result "
            "(éxito, que usa info y tampoco lleva la etapa) — SIEMPRE se emite junto "
            "al logger.error del handler que lo llama, nunca solo, así que por "
            "construcción es una repetición mecánica del MISMO incidente que ese "
            "handler ya reportó con pipeline_stage. Llevarla también acá duplicaba el "
            "conteo de un COUNT(*) WHERE pipeline_stage=9 (review Qodo, PR #464, "
            "'Sobreconteo de señal') — el mismo problema que 'Duplicación de señal' ya "
            "había cerrado, reintroducido por el propio fix. Se identifica por "
            "operation_type, que ya tenía antes de que se le agregara pipeline_stage."
        ),
    },
    "dyndolod_post_commit_cancelled": {
        "metodo": "execute",
        "motivo": (
            "Rama del handler except asyncio.CancelledError cuando journal_committed "
            "ya es True (review CodeRabbit, PR #464): commit_transaction ya corrió, "
            "así que la etapa 9 tuvo éxito — la cancelación es de un paso posterior "
            "best-effort (confirmar rollbacks / emitir el flight report), no de la "
            "etapa. Mismo criterio que dyndolod_flight_report_persist_failed. El "
            "WARNING pre-commit del mismo handler SÍ sigue llevando pipeline_stage: "
            "ahí la etapa realmente no completó. Vive en `execute` (no en un helper "
            "propio), así que su ancla de ubicación es más débil que las otras dos — "
            "lo que la protege de una copia suelta es que el ancla exige que sea el "
            "ÚNICO registro del módulo con ese operation_type."
        ),
    },
    "dyndolod_completed_no_publicado": {
        "metodo": "_publicar_evento_terminal",
        "motivo": (
            "_publicar_evento_terminal publica el evento terminal de TODOS los caminos de "
            "salida, incluido el handler de CancelledError, donde el bus puede estar "
            "deteniéndose justo porque es un shutdown. Que el evento no se publique es un "
            "fallo de la infraestructura de notificación, NO de la etapa 9: la etapa se "
            "canceló (o ya había comiteado) por su propio camino, que ya emitió su registro. "
            "Etiquetarlo con la etapa contaría dos veces el mismo incidente en un COUNT "
            "agrupado por pipeline_stage. Mismo criterio que "
            "dyndolod_flight_report_persist_failed; vive en un helper propio (no en "
            "`execute`), así que su ancla de ubicación es la fuerte."
        ),
    },
    "dyndolod_completed_indeterminado": {
        "metodo": "_publicar_evento_terminal",
        "motivo": (
            "El intento de publicación terminal fue cancelado y su desenlace es "
            "INDETERMINADO (el evento pudo haber sido admitido en la cola o no). Es el "
            "mismo caso que dyndolod_completed_no_publicado —infraestructura de "
            "notificación, no la etapa 9— visto desde el otro lado: en vez de fallar, el "
            "intento quedó a mitad de camino. La etapa ya reportó su desenlace por su "
            "propio camino; contarlo como fallo de etapa duplicaría el incidente."
        ),
    },
    "dyndolod_completed_intento_duplicado": {
        "metodo": "_publicar_evento_terminal",
        "motivo": (
            "Se descartó un SEGUNDO intento de publicar el evento terminal del mismo "
            "ciclo. Es un fallo de la infraestructura de notificación —el bus no "
            "confirmó el primer intento— y no de la etapa 9, que ya emitió su "
            "registro. Etiquetarlo con la etapa contaría el mismo incidente dos veces."
        ),
    },
}


def _auditar_cobertura_de_etapa(
    arbol: ast.Module,
    exenciones: dict[str, dict[str, str]],
) -> tuple[list[str], list[str]]:
    """Audita TODOS los registros de fallo de ``arbol`` contra la regla 5.

    Devuelve ``(sin_cobertura, duplicados)``: la lista de registros que no
    cumplen y la de ``operation_type`` exentos usados en más de un sitio. Quien
    llama arma los mensajes de assert, que son específicos del módulo auditado.

    Una sola implementación para el servicio Y para el runner a propósito. La
    alternativa —escribirle al runner su propio bucle "parecido"— es el defecto
    dominante que `../AGENTS.md` describe, cometido dentro del archivo de anclas
    que existe para atajarlo: un endurecimiento futuro (el chequeo de UBICACIÓN
    lo fue, el de UNICIDAD también) aterrizaría en una copia y no en la otra, y
    el módulo olvidado se quedaría con la versión débil sin que nada fallara.
    Acá el runner no puede quedar atrás: comparte la pieza, no el recordatorio.
    """
    registros = _registros_de_fallo(arbol)
    assert registros, "no se detectó ningún registro de fallo: el ancla quedaría vacía"

    usos_por_operation_type: dict[str, list[str]] = {}
    sin_cobertura: list[str] = []
    for c in registros:
        etiqueta = f"{c.func.attr}:{c.lineno}"
        if _nodo_de_la_etapa(c) is not None:
            continue
        operation_type = _valor_de_clave_en_extra(c, "operation_type")
        nombre_op = operation_type.value if isinstance(operation_type, ast.Constant) else None
        exencion = exenciones.get(nombre_op) if isinstance(nombre_op, str) else None
        if exencion is None or not isinstance(nombre_op, str):
            sin_cobertura.append(f"{etiqueta}: sin pipeline_stage y sin exención válida en operation_type")
            continue
        usos_por_operation_type.setdefault(nombre_op, []).append(etiqueta)
        if _valor_de_clave_en_extra(c, "tx_id") is None:
            sin_cobertura.append(f"{etiqueta}: exento de pipeline_stage ({nombre_op}) pero sin tx_id")
        metodo = _metodo_que_contiene(c, arbol)
        if metodo != exencion["metodo"]:
            sin_cobertura.append(
                f"{etiqueta}: usa la exención {nombre_op!r}, declarada solo para "
                f"{exencion['metodo']!r}, pero vive en {metodo!r}"
            )

    duplicados = sorted(f"{op}: {sitios}" for op, sitios in usos_por_operation_type.items() if len(sitios) > 1)
    return sin_cobertura, duplicados


def test_la_familia_de_handlers_de_execute_esta_congelada() -> None:
    """Los ``except`` de ``execute``, CON multiplicidad. Igualdad literal.

    Lista ordenada y no conjunto (review Codex del PR #464): con un ``set``, un
    segundo ``except Exception`` alrededor de una operación hermana nueva se
    deduplicaría contra el que ya está, el congelamiento no rompería y el handler
    nuevo entraría sin que nadie lo revisara — justo lo que el ancla promete
    impedir. Es el instrumento de `RITUAL_TOOL_MAP` en `test_ritual_dispatch.py`.
    """
    familia = sorted(
        _nombre_de_excepcion(h) for h in ast.walk(_metodo_execute_ast()) if isinstance(h, ast.ExceptHandler)
    )

    assert familia == [
        "DynDOLODExecutionError",
        "DynDOLODExecutionError, DynDOLODTimeoutError",
        "Exception",
        # #655/H2: el callback `_sellar_restauracion_de_texgen` (registro en el
        # AsyncExitStack, corre en el unwind entre los DirectoryRollback y el
        # lock) lleva DOS guards fail-closed, ambos `except Exception` por
        # diseño: (1) la re-evaluación del veto de leases — un veto que no se
        # puede evaluar no autoriza afirmar restauración (mismo criterio de
        # `_veto_permite_restaurar`); (2) el boundary del journal — un fallo de
        # escritura deja la evidencia VIVA, que es la dirección segura. Ninguno
        # de los dos propaga: el callback no puede enmascarar la excepción del
        # unwind ni romper el cierre.
        "Exception",
        "Exception",
        # T2 (cierre del ciclo `started` → `completed`): el ÚNICO punto de
        # suspensión entre `_publish_started` y el try protegido es el gate de
        # resume (`_consultar_resume`), que corre FUERA de ese try. Sin cinturón,
        # una cancelación ahí —o un fallo inesperado de la consulta— salía sin
        # evento terminal y el consumidor del bus quedaba viendo "corriendo" para
        # siempre. Los dos handlers publican el terminal best-effort y RE-LANZAN:
        # la observabilidad cierra el ciclo sin cambiar el veredicto de `execute`.
        "Exception",
        "JournalTransactionError, LockLeaseLostError, OSError",
        "LockAcquisitionError",
        "_ActionManifestError",
        "_CertificacionPreservadaError",
        # Handler EXTERNO del pipeline: cleanup mínimo + `_cerrar_tx_tras_rollback`.
        "asyncio.CancelledError",
        # #592.1 (ventana de cancelación): handler INTERNO alrededor de la
        # preservación. `commit()` sella el protector de forma síncrona, así que una
        # cancelación DURANTE su discard best-effort deja el move-aside preservado
        # pero pierde el `return` de `_preservar_mod_de_texgen`. Recupera el path y
        # re-lanza la CancelledError intacta para que el cierre lo clasifique como
        # PRESERVADA/PENDIENTE y no como "rollback INCOMPLETO".
        "asyncio.CancelledError",
        # T2: el cinturón del gate de resume (ver el `Exception` de arriba).
        "asyncio.CancelledError",
    ]


def test_los_niveles_de_fallo_estan_congelados() -> None:
    """Todo ``logger.<nivel>`` del módulo está clasificado — fallo o neutro.

    Sin esto, el universo que `_registros_de_fallo` cubre puede reducirse en
    silencio: es la MISMA clase de hallazgo que ya cerró esta review dos veces
    (mención-vs-emisión, helper sin nombrar) reaparecida una tercera, sobre el
    propio helper de enumeración. No alcanza con congelar `_NIVELES_DE_FALLO`
    como constante aislada —eso ancla la intención, no el uso real—: acá se
    recorren TODOS los ``logger.<algo>(...)`` que aparecen en el módulo y se
    exige que cada nivel usado esté en `_NIVELES_DE_FALLO` o en
    `_NIVELES_NEUTROS`. Un nivel nuevo (``logger.log(...)``, o un método que
    todavía no existe) no cuenta como neutro por default: rompe acá hasta que
    alguien decida a qué lado pertenece.
    """
    arbol = _modulo_servicio_ast()
    niveles_usados = {
        llamada.func.attr
        for llamada in ast.walk(arbol)
        if isinstance(llamada, ast.Call)
        and isinstance(llamada.func, ast.Attribute)
        and isinstance(llamada.func.value, ast.Name)
        and llamada.func.value.id == "logger"
    }
    assert niveles_usados, "no se detectó ninguna llamada a logger.*: el ancla quedaría vacía"

    sin_clasificar = niveles_usados - _NIVELES_DE_FALLO - _NIVELES_NEUTROS
    assert sin_clasificar == set(), (
        f"niveles de logging sin clasificar como fallo o neutro: {sin_clasificar}. "
        "Agregar a _NIVELES_DE_FALLO o _NIVELES_NEUTROS en tests/test_dyndolod_service.py."
    )
    assert {"error", "warning", "critical", "exception"} == _NIVELES_DE_FALLO


def test_todo_registro_de_fallo_del_servicio_nombra_la_etapa() -> None:
    """SOP §5 regla 5 sobre CADA registro de fallo del módulo, detectado por AST.

    Universo = todo ``logger.error``/``warning``/``critical``/``exception`` del
    módulo, no solo los que están dentro de un ``except``. Las fugas que esto
    cierra y que un ancla limitada a los handlers dejaba pasar:

    - el preflight en rojo y la ruta de config faltante devuelven el fallo con
      ``return``, sin pasar por ningún ``except``;
    - ``_log_result_error`` emite el registro canónico ``dyndolod_pipeline_failed``
      —el que consulta un dashboard— desde un helper que los handlers llaman, así
      que etiquetar el handler no lo alcanza;
    - un ``any(...)`` por handler daba por bueno el bloque entero con que UNO solo
      de sus registros llevara el campo.

    Un registro puede satisfacer el ancla de DOS formas: llevando
    ``pipeline_stage`` (el caso normal), o siendo una exención DECIDIDA en
    `_REGISTROS_EXENTOS_DE_ETAPA` —porque no es semánticamente un fallo de la
    etapa 9— con su propio ``operation_type`` Y ``tx_id`` en el ``extra`` (review
    Qodo, PR #464, "Sobreconteo de señal": sin esto, el único registro exento de
    hoy podría perder silenciosamente su correlación al perder pipeline_stage).

    La exención se verifica por UBICACIÓN, no solo por la cadena: cada entrada
    declara el método donde vive su único registro, y el ancla exige (a) que el
    registro esté en ESE método y (b) que sea el ÚNICO del módulo con ese
    ``operation_type``. Sin eso, la identidad de la exención era una cadena
    copiable (review Qodo, PR #464, "Exención de etapa copiable"): reproducido —
    un `logger.error` nuevo en el handler de `LockAcquisitionError` copiando
    ``extra={"operation_type": "dyndolod_pipeline_failed", "tx_id": tx_id}``
    pasaba esta ancla y su compañera (2 passed) sin `pipeline_stage`, dejando un
    fallo real de la etapa 9 sin señal estructurada.
    """
    sin_cobertura, duplicados = _auditar_cobertura_de_etapa(_modulo_servicio_ast(), _REGISTROS_EXENTOS_DE_ETAPA)

    assert duplicados == [], (
        f"operation_type exento usado en más de un registro: {duplicados}. Cada exención cubre UN "
        f"registro concreto; un segundo sitio necesita su propia entrada o su propio pipeline_stage."
    )

    assert sin_cobertura == [], (
        f"registros de fallo de dyndolod_service.py sin cobertura completa: {sin_cobertura}. "
        f'Agregar extra={{"pipeline_stage": {_NOMBRE_DE_LA_CONSTANTE}}}, o si no es un fallo de la '
        f"etapa, un operation_type propio en _REGISTROS_EXENTOS_DE_ETAPA + tx_id (SOP §5 regla 5)."
    )


def test_todo_registro_con_etapa_lleva_tx_id() -> None:
    """Todo registro CON ``pipeline_stage`` también lleva ``tx_id`` en ``extra``.

    Ancla separada de `test_todo_registro_de_fallo_del_servicio_nombra_la_etapa`
    a propósito: esa verifica `tx_id` solo para el caso de EXENCIÓN; esta cubre
    el caso normal (con etapa), que se coló sin `tx_id` en 4 sitios distintos
    durante esta misma review (review Qodo, PR #464, "Correlación incompleta" +
    "tx_id ausente" — dos rondas encontrando el mismo hueco en sitios distintos,
    la clase de defecto que este repo señala como dominante: arreglar un hermano
    y dejar al resto igual).

    `tx_id` en el TEXTO interpolado del mensaje (``"TX %d"``) no cuenta: una
    consulta estructurada no puede filtrar por prosa. `_valor_de_clave_en_extra`
    solo mira el dict de ``extra``, así que un mensaje con ``tx_id`` humano-legible
    pero sin la clave en `extra` sigue rompiendo este ancla — es la distinción
    exacta que motivó "Correlación incompleta".

    El único caso donde `tx_id` legítimamente vale `None` (el preflight en rojo,
    antes de que la transacción exista) ya NO es una excepción que este ancla
    tenga que conocer: `tx_id` se declara antes del preflight precisamente para
    que la regla sea universal — `None` es un valor honesto para "sin TX", no la
    ausencia de la clave.
    """
    arbol = _modulo_servicio_ast()
    con_etapa = [c for c in _registros_de_fallo(arbol) if _nodo_de_la_etapa(c) is not None]
    assert con_etapa, "no se detectó ningún registro con pipeline_stage: el ancla quedaría vacía"

    sin_tx_id = sorted(f"{c.func.attr}:{c.lineno}" for c in con_etapa if _valor_de_clave_en_extra(c, "tx_id") is None)

    assert sin_tx_id == [], (
        f"registros con pipeline_stage pero sin tx_id en extra: {sin_tx_id}. "
        'Agregar "tx_id": tx_id al extra (SOP §5 regla 5).'
    )


def _bloque_de_companeros(nodo: ast.AST, raiz: ast.AST) -> ast.AST | None:
    """El ``except`` que contiene a ``nodo``; si no está en uno, su función.

    NO considera ``ast.If`` a propósito (review CodeRabbit, PR #464). Una versión
    anterior tomaba el bloque compuesto más CHICO que envolviera al nodo, ``if``
    incluido — y eso invertía la dirección útil para buscar compañeros: un
    ``self._log_result_error(...)`` dentro de un ``if`` anidado en un ``except``
    quedaba con el ``if`` como bloque, mientras su ``logger.error`` compañero vive
    directamente en el ``except``, fuera del ``if``. Resultado: el ancla fallaba
    sobre código CORRECTO (falso negativo, reproducido antes de corregir).

    Para esta búsqueda la dirección correcta es ENSANCHAR hasta el handler, no
    estrechar. El ``except`` sigue siendo un límite estricto —no se ensancha hasta
    la función cuando hay uno—, así que un compañero de OTRO handler no cuenta: eso
    mantiene el ancla tan fuerte como antes para el caso que sí importa.
    """
    handlers = [
        n
        for n in ast.walk(raiz)
        if isinstance(n, ast.ExceptHandler) and n.lineno <= nodo.lineno <= (n.end_lineno or n.lineno)
    ]
    if handlers:
        return min(handlers, key=lambda n: (n.end_lineno or n.lineno) - n.lineno)

    funciones = [
        n
        for n in ast.walk(raiz)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and n.lineno <= nodo.lineno <= (n.end_lineno or n.lineno)
    ]
    return min(funciones, key=lambda n: (n.end_lineno or n.lineno) - n.lineno, default=None)


def test_log_result_error_siempre_tiene_companero_con_etapa() -> None:
    """La premisa de la exención `dyndolod_pipeline_failed`, verificada, no solo escrita.

    `_REGISTROS_EXENTOS_DE_ETAPA` justifica esa exención en prosa: "SIEMPRE se
    emite junto al logger.error del handler que lo llama, nunca solo". Hasta
    este ancla, nada comprobaba esa premisa — `test_todo_registro_de_fallo_del_servicio_nombra_la_etapa`
    solo mira que el registro exento lleve `operation_type`/`tx_id` en su propio
    `extra`, sin inspeccionar el bloque que lo contiene (review Qodo, PR #464,
    "Exención latente"). Un futuro call site de `_log_result_error` sin un
    `logger.<nivel>` con `pipeline_stage` ANTES en el mismo `except` pasaría el
    ancla existente en silencio y reintroduciría el subconteo de fallos de la
    etapa 9 que "Sobreconteo de señal" cerró — exactamente lo que AGENTS.md
    describe como "un párrafo justificando el recorte no cuenta como
    verificación".

    Acotado a ESTA exención a propósito: las otras dos
    (`dyndolod_flight_report_persist_failed`, `dyndolod_post_commit_cancelled`)
    tienen premisas de ALCANZABILIDAD ("solo se llega tras un pipeline exitoso",
    "solo cuando journal_committed es True") — propiedades de flujo de datos en
    tiempo de ejecución, no de co-ocurrencia textual con otro log en el mismo
    bloque. Verificarlas requeriría un analizador de flujo real, no una
    inspección AST estática razonable; se aceptan como límite documentado, igual
    que la decisión ya tomada de no resolver alias de logger arbitrarios.
    """
    arbol = _modulo_servicio_ast()
    llamadas_log_result_error = [
        c
        for c in ast.walk(arbol)
        if isinstance(c, ast.Call)
        and isinstance(c.func, ast.Attribute)
        and c.func.attr == "_log_result_error"
        and isinstance(c.func.value, ast.Name)
        and c.func.value.id == "self"
    ]
    assert llamadas_log_result_error, "no se detectó ninguna llamada a self._log_result_error: el ancla quedaría vacía"

    sin_companero = []
    for llamada in llamadas_log_result_error:
        bloque = _bloque_de_companeros(llamada, arbol)
        if bloque is None:
            sin_companero.append(f"_log_result_error:{llamada.lineno} (sin bloque contenedor detectado)")
            continue
        companeros = [
            r for r in _registros_de_fallo(bloque) if r.lineno < llamada.lineno and _nodo_de_la_etapa(r) is not None
        ]
        if not companeros:
            sin_companero.append(f"_log_result_error:{llamada.lineno}")

    assert sin_companero == [], (
        f"llamadas a _log_result_error sin un logger.<nivel> con pipeline_stage ANTES en el "
        f"mismo bloque: {sin_companero}. La exención dyndolod_pipeline_failed asume que este "
        f"registro nunca es la única señal del incidente — si un call site nuevo rompe eso, "
        f"agregarle su propio logger.error con pipeline_stage antes de la llamada."
    )


def test_la_etapa_es_una_constante_del_modulo_y_no_un_literal_repetido() -> None:
    """El 9 se define UNA vez y TODOS los registros referencian ESE nombre.

    El ancla anterior exigía el literal `9` (`ast.Constant`), lo que dejaba dos
    problemas señalados por la review Qodo del PR #464: el número quedaba
    duplicado en cada registro de fallo del módulo, y un refactor legítimo a una
    constante con nombre ROMPÍA el test — un gate que castiga la mejora que él
    mismo debería incentivar. Acá se invierte: el literal suelto es lo que falla.

    Verificar "no es literal" no basta (review Qodo, PR #464, ronda posterior):
    la versión anterior solo exigía que el nodo NO fuera `ast.Constant`, sin
    resolver a qué nombre apunta ni si ese nombre vale 9. Una constante hermana
    —`_MI_ETAPA = 8` a nivel de módulo, usada en un registro nuevo— pasaba las
    dos aserciones (no es literal; `_ETAPA_DYNDOLOD` sigue valiendo 9) mientras
    ese registro emitía `pipeline_stage=8` en runtime: el número duplicado con
    la mitad desactualizada que este ancla dice prevenir, sin que nada fallara.
    Ahora se resuelve el `ast.Name` de CADA registro contra `_constantes_de_modulo`
    y se exige que sea EXACTAMENTE `_NOMBRE_DE_LA_CONSTANTE` —no cualquier nombre
    que resuelva a 9: dos constantes con el mismo valor también rompen "un solo
    sitio que corregir si el DAG se reordena", que es la promesa completa.

    Lo que este ancla NO puede hacer, y conviene no aparentar: atar ese 9 al orden
    real del DAG. Ese orden vive como tabla en prosa en `sky_claw/local/AGENTS.md`
    §1, que la propia sección aclara que todavía no se hace cumplir en tiempo de
    ejecución; no hay registro de etapas en código del que derivarlo
    (`GenerateLodsStrategy` no menciona ninguna etapa). Centralizar el número es
    la mitad que sí se puede hacer hoy: deja UN solo sitio que corregir si el DAG
    se reordena, en vez de uno por cada registro de fallo.
    """
    arbol = _modulo_servicio_ast()
    constantes = _constantes_de_modulo(arbol)

    assert constantes.get(_NOMBRE_DE_LA_CONSTANTE) == 9, (
        f"{_NOMBRE_DE_LA_CONSTANTE} debe ser una constante de módulo con valor 9 "
        f"(SOP §1: DynDOLOD es la etapa 9); hoy vale {constantes.get(_NOMBRE_DE_LA_CONSTANTE)!r}"
    )

    mal_referenciados = []
    for c in _registros_de_fallo(arbol):
        nodo = _nodo_de_la_etapa(c)
        if nodo is None:
            continue
        if isinstance(nodo, ast.Constant):
            mal_referenciados.append(f"{c.func.attr}:{c.lineno} (literal {nodo.value!r} en vez de nombre)")
        elif not (isinstance(nodo, ast.Name) and nodo.id == _NOMBRE_DE_LA_CONSTANTE):
            nombre = nodo.id if isinstance(nodo, ast.Name) else ast.unparse(nodo)
            mal_referenciados.append(f"{c.func.attr}:{c.lineno} (usa {nombre!r}, no {_NOMBRE_DE_LA_CONSTANTE!r})")

    assert mal_referenciados == [], (
        f"registros que no referencian {_NOMBRE_DE_LA_CONSTANTE} exactamente: {mal_referenciados}"
    )


def test_dyndolod_service_liga_su_logger_al_nombre_logger() -> None:
    """Precondición de la que depende `test_todo_registro_de_fallo_del_servicio_nombra_la_etapa`.

    `_registros_de_fallo` reconoce únicamente ``logger.<nivel>(...)`` por nombre
    literal. Eso es correcto en la medida en que el módulo tenga un único logger
    llamado ``logger`` — lo que hoy se cumple, pero nada lo impedía de dejar de
    cumplirse en silencio: un segundo logger o un alias
    (``_log = logging.getLogger(...)``) harían que la clasificación cuente
    registros reales como inexistentes, sin que ningún assert lo note (review
    Qodo, PR #464).

    Acotado a ESTE módulo, no a los ocho ``*_service.py``. La primera versión
    verificaba los ocho, y una review posterior del mismo PR (comment "Acoplamiento
    anclas") mostró el costo: un rename legítimo del logger en un servicio que este
    PR no posee rompería este archivo, acoplando el merge de un PR ajeno a mantener
    los tests de este. Los otros siete no necesitan esta precondición para las
    garantías que ESTE PR hace — su cobertura ya está documentada como deuda no
    verificada al 100% (`_SERVICIOS_SIN_COBERTURA`/`_SERVICIOS_PARCIALES`), así que
    un alias no detectado ahí los deja clasificados como estaban, sin acoplar nada.
    """
    arbol = _modulo_servicio_ast()
    nombre = _nombre_del_logger_de_modulo(arbol)

    assert nombre == "logger", (
        f"dyndolod_service.py debe tener un único `logger = logging.getLogger(...)` de "
        f"módulo; _registros_de_fallo no cubre correctamente el caso medido ({nombre!r})."
    )


#: Orden de la escala de cobertura, para comparar "mejor que" / "peor que" sin
#: depender de qué tan lejos está cada extremo.
_ORDEN_DE_COBERTURA = {"sin_cobertura": 0, "parcial": 1, "completo": 2}


def _registro_cubierto(c: ast.Call, exenciones: dict[str, dict[str, str]] = _REGISTROS_EXENTOS_DE_ETAPA) -> bool:
    """¿El registro satisface la regla 5 — etapa O exención válida?

    Mismo criterio de `test_todo_registro_de_fallo_del_servicio_nombra_la_etapa`:
    un registro exento (`operation_type` en `exenciones` + `tx_id` presente)
    cuenta como cubierto para la clasificación de cobertura, igual que uno con
    `pipeline_stage`. Sin esto, los registros exentos degradaban `dyndolod` de
    completo a parcial — una regresión FALSA: están exentos con justificación
    declarada, no sin cubrir.

    El diccionario de exenciones es PARÁMETRO y no una constante global porque el
    runner tiene el suyo (`_REGISTROS_EXENTOS_DE_ETAPA_RUNNER`): compartir uno
    solo dejaría que un registro del servicio se exima con la justificación
    escrita para un registro del runner —y al revés—, que es la cadena copiable
    contra la que la review Qodo del PR #464 endureció este mecanismo, un nivel
    más arriba. El default es el del servicio para que los llamadores existentes
    no cambien de significado al pasar por acá.

    Deliberadamente NO repite la verificación estructural (método declarado +
    unicidad del `operation_type`) que hace el ancla principal: esto es un
    clasificador de cobertura para comparar módulos entre sí, y si un registro
    fingiera una exención, el ancla principal ya rompe antes — no hace falta que
    los dos caminos dupliquen la misma regla para que el gate la sostenga.
    """
    if _nodo_de_la_etapa(c) is not None:
        return True
    operation_type = _valor_de_clave_en_extra(c, "operation_type")
    nombre_op = operation_type.value if isinstance(operation_type, ast.Constant) else None
    return nombre_op in exenciones and _valor_de_clave_en_extra(c, "tx_id") is not None


def _categoria_medida(
    registros: list[ast.Call],
    exenciones: dict[str, dict[str, str]] = _REGISTROS_EXENTOS_DE_ETAPA,
) -> str:
    cubiertos = [c for c in registros if _registro_cubierto(c, exenciones)]
    if registros and len(cubiertos) == len(registros):
        return "completo"
    if cubiertos:
        return "parcial"
    return "sin_cobertura"


def _categoria_declarada(nombre: str) -> str | None:
    if nombre in _SERVICIOS_COMPLETOS:
        return "completo"
    if nombre in _SERVICIOS_PARCIALES:
        return "parcial"
    if nombre in _SERVICIOS_SIN_COBERTURA:
        return "sin_cobertura"
    return None


def test_los_servicios_no_regresan_de_su_cobertura_declarada() -> None:
    """Los OCHO ``*_service.py``, clasificados uno por uno. Nadie entra solo.

    La regla es del pipeline entero, no de DynDOLOD. Congelar solo el conjunto de
    los que CUMPLEN dejaba la exención como subproducto; este ancla enumera los
    ocho, así que un servicio nuevo no está declarado en ningún lado y rompe el
    test hasta que se decida dónde clasificarlo.

    Que la deuda esté enumerada NO equivale a haberla verificado: seis servicios
    siguen sin emitir el campo, y `AGENTS.md` es explícito en que el párrafo que
    justifica un recorte no cuenta como verificación. Esto la acota y la hace
    fallar si crece; cerrarla es un PR por servicio (cinco tienen su etapa ya
    determinada por la prosa que arrastran, `vramr` no marca ninguna).

    NO es igualdad estricta contra el snapshot congelado (review Qodo, PR #464,
    "Acoplamiento anclas"). La primera versión sí lo era, y eso significaba que el
    primer PR ajeno que cumpliera la regla que este mismo PR instituye —cerrar la
    deuda de `synthesis_service.py`, por ejemplo— rompía este test sin que su
    cambio tuviera nada de malo. Reproducido antes de corregir: simular ese cierre
    en `synthesis_service.py` rompía `assert sin_cobertura == set(_SERVICIOS_SIN_COBERTURA)`
    con la versión anterior.

    NI siquiera el conteo de archivos es igualdad estricta (review Qodo, PR #464,
    segunda ronda de "Acoplamiento anclas"): un `assert len(servicios) == 8` residual
    reintroducía exactamente el mismo acoplamiento para "aparece un noveno
    servicio" — un PR ajeno agregando un tool nuevo lo rompía aunque clasificara
    correctamente el servicio en las constantes de ESTE archivo, porque el
    conteo seguiría sin dar 8. Es puramente redundante con `sin_declarar`, que ya
    detecta el mismo caso con un mensaje más accionable (nombra el servicio, no
    solo "cambió el universo") — eliminado.

    La dirección que sí importa bloquear es la opuesta: un servicio que
    RETROCEDE de lo declarado (`dyndolod` deja de estar completo, o cualquiera
    pierde cobertura que tenía) es una regresión real dentro del alcance de este
    repo y debe fallar. Una mejora no declarada no bloquea el merge —no es este
    PR quien la introduce ni quien debe mantenerla al día— pero se avisa por
    `warnings.warn` para que alguien actualice las constantes eventualmente.
    """
    tools = pathlib.Path(sky_claw.local.tools.dyndolod_service.__file__).parent
    servicios = sorted(p.name for p in tools.glob("*_service.py"))

    sin_declarar, regresiones, mejoras = [], [], []
    for nombre in servicios:
        medida = _categoria_medida(_registros_de_fallo(ast.parse((tools / nombre).read_text(encoding="utf-8"))))
        declarada = _categoria_declarada(nombre)
        if declarada is None:
            sin_declarar.append(nombre)
        elif _ORDEN_DE_COBERTURA[medida] < _ORDEN_DE_COBERTURA[declarada]:
            regresiones.append(f"{nombre}: declarado {declarada}, medido {medida}")
        elif _ORDEN_DE_COBERTURA[medida] > _ORDEN_DE_COBERTURA[declarada]:
            mejoras.append(f"{nombre}: declarado {declarada}, medido {medida}")

    assert sin_declarar == [], f"servicios nuevos sin clasificar en ningún conjunto: {sin_declarar}"
    assert regresiones == [], f"servicios que retrocedieron de su cobertura declarada: {regresiones}"

    if mejoras:
        warnings.warn(
            f"servicios con MÁS cobertura que la declarada — actualizar las constantes "
            f"_SERVICIOS_COMPLETOS/_SERVICIOS_PARCIALES/_SERVICIOS_SIN_COBERTURA en "
            f"tests/test_dyndolod_service.py: {mejoras}",
            stacklevel=1,
        )


# =============================================================================
# SOP §5 regla 5 — `dyndolod_runner.py`, el runner de la etapa 9
#
# Deuda que el PR #464 enumeró y ancló sin cerrar (`_RUNNER_SIN_COBERTURA`:
# "0 de sus 24 registros de fallo emiten pipeline_stage o tx_id"). Se cierra acá,
# con las MISMAS piezas que auditan al servicio — `_auditar_cobertura_de_etapa`,
# `_registros_de_fallo`, `_nodo_de_la_etapa`— y no con copias "parecidas".
#
# Lo que este cierre cambia en la métrica, y hay que decirlo fuerte porque un
# reviewer futuro lo va a leer como regresión: el servicio ya emitía EXACTAMENTE
# un registro etiquetado por incidente, así que `COUNT(*) WHERE pipeline_stage=9`
# contaba incidentes. Todo fallo del runner sube al servicio y allí se etiqueta:
# en cuanto el runner también etiqueta, un solo fallo de TexGen produce DOS filas
# con el campo (la del runner, con exit code y causa técnica; la del servicio,
# con la transacción). Eso NO es el sobreconteo que "Sobreconteo de señal"
# cerró —que era el mismo hecho repetido dentro de una capa— sino dos capas
# describiendo el mismo incidente, que es justamente el join que faltaba.
# La métrica correcta pasa a ser `COUNT(DISTINCT tx_id) WHERE pipeline_stage=9`,
# y por eso `tx_id` no es opcional acá: sin él, contar incidentes se vuelve
# imposible y el cierre habría degradado lo que el PR #464 construyó.
#
# El `tx_id` NO viaja por parámetro: viaja por `pipeline_tx_id_var`
# (`sky_claw/logging_config.py`), que el servicio setea alrededor de su bloque
# con el runner. Un ContextVar cruza `asyncio.to_thread` y `create_task`, así que
# alcanza a `_generate_meta_ini` (que corre en un hilo) y al heartbeat sin hilar
# nada — y sobre todo: un registro de fallo NUEVO en cualquier método del runner
# lee la misma variable. No hay parámetro que se pueda olvidar de propagar, que
# es exactamente la forma que toma acá el defecto dominante de `../AGENTS.md`.
# =============================================================================

#: Registros de `dyndolod_runner.py` exentos de `pipeline_stage`, con el mismo
#: formato y las mismas reglas que `_REGISTROS_EXENTOS_DE_ETAPA` (su gemelo del
#: servicio): `operation_type` propio + `tx_id`, ubicación declarada, y uno solo
#: por `operation_type`. Diccionario SEPARADO a propósito — compartir uno dejaría
#: que un registro del servicio se eximiera con la justificación escrita para un
#: registro del runner, la cadena copiable de "Exención de etapa copiable" un
#: nivel más arriba.
#:
#: Tres motivos distintos aparecen acá, y conviene no confundirlos:
#:
#: 1. **Best-effort que no falla la etapa**: los dos de
#:    `_limpiar_helpers_en_salida_normal` corren DESPUÉS de que el proceso salió
#:    (el código de salida ya está decidido) y su propio mensaje dice "se continúa";
#:    los dos de `_leer_log` son el caso que el SOP §2.9 declara explícitamente como
#:    advertencia y no fallo ("A missing or unreadable log is a warning, not a failure").
#: 2. **Sonda, no veredicto**: sondear un candidato de staging devuelve un
#:    dato al post-check, que es quien decide y reporta por `run_texgen`/
#:    `run_dyndolod`. `_validar_salida_dyndolod` es el caso más claro y el más
#:    fácil de etiquetar mal: se llama como sonda RUTINARIA sobre los dos
#:    candidatos de DynDOLOD (que el primero no tenga artefacto es lo normal,
#:    no un fallo) Y como gate del servicio vía `validate_dyndolod_output` — y en
#:    ese segundo caso quien reporta el fallo etiquetado es el `except` del
#:    servicio, no esta función. Un registro, dos significados: el SOP §5 pide
#:    ramificar cuando se puede, y acá no se puede sin que la función averigüe
#:    quién la llamó, así que se exime y se documenta.
#: 3. **Repetición mecánica del mismo incidente**: `dyndolod_runner_pipeline_failed`
#:    es el gemelo exacto de `dyndolod_pipeline_failed` (`_log_result_error`) del
#:    servicio — el registro AGREGADO que reporta el resultado del pipeline, no la
#:    causa. Y `dyndolod_meta_ini_no_escrito` loguea-y-relanza: el `except OSError`
#:    de `_package_output_as_mod` convierte esa excepción en el
#:    `DynDOLODValidationError` que `run_full_pipeline` sí etiqueta. Se conserva
#:    (en vez de borrarlo, que es lo que §5 prescribe para un guard redundante)
#:    porque nombra el artefacto —`meta.ini`— que el mensaje del handler no
#:    menciona; exento, no duplicado.
_REGISTROS_EXENTOS_DE_ETAPA_RUNNER = {
    "dyndolod_preflight_backend_fallo": {
        "metodo": "preflight_del_backend",
        "motivo": (
            "B-3: diagnóstico y no veredicto. Si la capability preflight_backend de la strategy LANZA, este registro "
            "lleva la traza local (que no viaja al operador) y el fail-closed devuelve 'no listo'; el que decide el "
            "desenlace y cuenta como registro de la etapa es el del corte en cada sitio (_resultado_de_corte en el "
            "runner, _corte_por_backend_no_listo en la GUI). Etiquetar los dos contaría dos veces el mismo intento."
        ),
    },
    "dyndolod_preset_no_restaurado": {
        "metodo": "_restaurar_preset_sin_gatear",
        "motivo": (
            "#661 P8: causa y no veredicto. El restore del preset corre en el finally de "
            "_execute_process y NUNCA decide la etapa por sí mismo: en la salida normal su fallo "
            "se convierte en el corte PRESET_RESTORE_FAILED (DynDOLODDesatendidoError) que "
            "run_full_pipeline reporta CON etapa; en una salida por excepción la corrida ya falló "
            "y esa excepción es la que lleva la etapa. Etiquetar acá duplicaría el incidente."
        ),
    },
    "dyndolod_drenaje_incompleto": {
        "metodo": "_limpiar_helpers_en_salida_normal",
        "motivo": (
            "Los drains no cerraron dentro de la gracia tras la salida NORMAL del proceso. "
            "El código de salida ya está decidido y el propio mensaje dice que se continúa "
            "con output parcial: la corrida no falla por esto. Etiquetarlo contaría como "
            "fallo de etapa 9 una corrida que puede haber salido con 0 y artefacto presente."
        ),
    },
    "dyndolod_drenaje_fallido": {
        "metodo": "_limpiar_helpers_en_salida_normal",
        "motivo": (
            "Una task de drenaje terminó con excepción, se reporta y se sigue. Mismo criterio "
            "que dyndolod_drenaje_incompleto: es diagnóstico del andamiaje de captura, no el "
            "veredicto de la corrida — que lo dan el exit code, el artefacto y el log."
        ),
    },
    "dyndolod_aviso_operador_incompleto": {
        "metodo": "_informar_operador",
        "motivo": (
            "El aviso POST-final-MATCH ('podés dar Start') no llegó al operador dentro de su "
            "cota. La corrida ya pasó los DOS gates UIA y la instrucción contractual completa "
            "viajó en el texto de la confirmación que el operador leyó para aprobar, así que "
            "esto no falla la etapa: es un canal de cortesía. Mismo criterio que "
            "dyndolod_drenaje_incompleto."
        ),
    },
    "dyndolod_aviso_operador_fallido": {
        "metodo": "_informar_operador",
        "motivo": (
            "El canal de aviso lanzó una excepción. Best-effort por el mismo motivo que el "
            "timeout de arriba: el veredicto de la corrida no depende de que el aviso llegue."
        ),
    },
    "dyndolod_runner_pipeline_failed": {
        "metodo": "run_full_pipeline",
        "motivo": (
            "Registro AGREGADO del resultado del pipeline, gemelo de dyndolod_pipeline_failed "
            "(_log_result_error) en el servicio: por construcción repite un incidente que un "
            "registro más específico y CON etapa ya reportó antes en el mismo método (el fallo "
            "del lanzador, el del empaquetado o el de TexGen sin configurar). Llevar la etapa "
            "acá sumaba una fila más por incidente sobre las dos que ya cuestan las dos capas. "
            "Su premisa —nunca es la única señal— la verifica "
            "test_el_registro_agregado_del_runner_siempre_tiene_companero_con_etapa."
        ),
    },
    "dyndolod_resolucion_de_ownership_fallida": {
        "metodo": "_es_la_raiz_administrada",
        "motivo": (
            "Sonda y no veredicto: no se pudo resolver el candidato contra la raíz administrada "
            "para decidir de quién es. Devuelve True (fail-closed: sin poder atribuirlo, no se "
            "empaqueta) y el veredicto lo emite _package_output_as_mod con su "
            "DynDOLODValidationError, que run_full_pipeline reporta CON etapa. Etiquetar acá "
            "duplicaría ese incidente."
        ),
    },
    "dyndolod_sondeo_de_staging_fallido": {
        "metodo": "_tiene_artefacto",
        "motivo": (
            "No se pudo listar el staging de TexGen. Devuelve False, y el veredicto lo emite "
            "run_texgen con la etapa. Sonda sobre un candidato, no fallo de la etapa."
        ),
    },
    "dyndolod_log_ausente": {
        "metodo": "_leer_log",
        # RE-JUSTIFICADA en T2. La premisa anterior era el SOP §2.9 punto 3: "la
        # ausencia del log es advertencia, no fallo". Esa regla se DEROGÓ — sin log
        # no hay marcador de completitud, y ahora la corrida sale roja. Si el motivo
        # se hubiera dejado como estaba, esta exención seguiría citando una regla que
        # ya no existe, que es el drift que este dict existe para no tener.
        #
        # El fundamento nuevo es otro de los tres que ya usa este dict: SONDA, NO
        # VEREDICTO. `_leer_log` no decide nada; devuelve `None` y el post-check lo
        # agrega en `completo=False`, que el lanzador convierte en el registro
        # etiquetado con etapa y tx_id. Un registro por incidente, emitido por quien
        # tiene el exit code y la evidencia.
        "motivo": (
            "Sonda y no veredicto: `_leer_log` devuelve None y el post-check lo agrega en "
            "`completo=False`; la etapa la emite el lanzador con el resultado de la corrida. "
            "Desde T2 la ausencia del log SÍ falla la corrida — lo que no cambia es quién "
            "reporta la etapa."
        ),
    },
    "dyndolod_firma_de_log_fallida": {
        "metodo": "_firma_del_log",
        "motivo": (
            "Sonda y no veredicto, igual que las firmas del staging: devuelve None y el post-check "
            "lo agrega en `completo=False`; la etapa la emite el lanzador con el resultado."
        ),
    },
    "dyndolod_log_ilegible": {
        "metodo": "_leer_log",
        "motivo": "Mismo criterio que dyndolod_log_ausente (sonda, no veredicto), para el OSError.",
    },
    "dyndolod_meta_ini_no_escrito": {
        "metodo": "_generate_meta_ini",
        "motivo": (
            "Loguea y RELANZA: el except OSError de _package_output_as_mod lo convierte en "
            "DynDOLODValidationError y run_full_pipeline lo reporta con etapa. Es la repetición "
            "que §5 regla 5 prohíbe contar dos veces; se conserva el registro porque nombra "
            "meta.ini —que el mensaje del handler no menciona— pero sin la etapa."
        ),
    },
    "dyndolod_validacion_sin_directorio": {
        "metodo": "_validar_salida_dyndolod",
        "motivo": (
            "_validar_salida_dyndolod se llama como SONDA rutinaria sobre los candidatos de "
            "staging (_tiene_artefacto: que el primero no exista es el caso normal) y como gate "
            "del servicio (validate_dyndolod_output, donde el fallo lo reporta con etapa el "
            "except del servicio). En ninguno de los dos es quien decide el veredicto."
        ),
    },
    "dyndolod_validacion_directorio_vacio": {
        "metodo": "_validar_salida_dyndolod",
        "motivo": "Mismo doble contexto que dyndolod_validacion_sin_directorio, para el staging vacío.",
    },
    "dyndolod_validacion_sin_esp": {
        "metodo": "_validar_salida_dyndolod",
        "motivo": "Mismo doble contexto: no hay ningún .esp en el candidato.",
    },
    "dyndolod_validacion_sin_dyndolod_esp": {
        "metodo": "_validar_salida_dyndolod",
        "motivo": (
            "Mismo doble contexto: hay .esp pero no DynDOLOD.esp (U-06). Es el más tentador de "
            "etiquetar porque suena a fallo definitivo, y sigue siendo el resultado de sondear "
            "UN candidato de dos."
        ),
    },
    "dyndolod_validacion_io_fallida": {
        "metodo": "_validar_salida_dyndolod",
        "motivo": "Mismo doble contexto: OSError sondeando el candidato.",
    },
    "dyndolod_validacion_inesperada": {
        "metodo": "_validar_salida_dyndolod",
        "motivo": "Mismo doble contexto: RuntimeError sondeando el candidato.",
    },
    "dyndolod_progreso_no_reportado": {
        "metodo": "_reportar_progreso",
        "motivo": (
            "H-11: el latido no pudo entregar la muestra de progreso a su observador (bus caído, "
            "snapshot que no se armó). Observador best-effort por diseño, el mismo criterio que "
            "dyndolod_aviso_operador_fallido: el veredicto de la corrida lo dan el exit code, el "
            "artefacto y el log, no que alguien reciba el progreso. Etiquetarlo contaría como fallo "
            "de etapa 9 una corrida que puede terminar bien."
        ),
    },
    "dyndolod_fase_no_reportada": {
        "metodo": "_reportar_fase",
        "motivo": (
            "#997: el aviso de fase del asistido (qué espera Sky-Claw ahora) no llegó a su observador. "
            "Hermano de dyndolod_progreso_no_reportado: observador best-effort que nunca decide la "
            "corrida; los gates UIA y el post-check siguen siendo el veredicto."
        ),
    },
}

#: Cobertura DECLARADA de `dyndolod_runner.py`, con la misma escala que
#: `_ORDEN_DE_COBERTURA`. Reemplaza a `_RUNNER_SIN_COBERTURA` del PR #464, que
#: solo podía expresar "sin_cobertura": ahora que el archivo se cerró, la
#: constante tiene que poder declarar el otro extremo o el ancla de no-regresión
#: quedaría midiendo contra un piso que ya nadie puede violar.
_COBERTURA_DECLARADA_DEL_RUNNER = {"dyndolod_runner.py": "completo"}


def _modulo_runner_ast() -> ast.Module:
    """AST del módulo ``dyndolod_runner`` completo, leído del fuente real."""
    fuente = pathlib.Path(sky_claw.local.tools.dyndolod_runner.__file__).read_text(encoding="utf-8")
    return ast.parse(fuente)


def test_todo_registro_de_fallo_del_runner_nombra_la_etapa() -> None:
    """SOP §5 regla 5 sobre CADA registro de fallo de `dyndolod_runner.py`.

    Gemelo exacto de `test_todo_registro_de_fallo_del_servicio_nombra_la_etapa`
    y —lo que importa— por la MISMA implementación: los dos llaman a
    `_auditar_cobertura_de_etapa`. Escribirle al runner su propio bucle sería el
    defecto que este archivo persigue, cometido en el archivo que lo persigue.

    El runner quedó fuera de las anclas del PR #464 por una asimetría real
    (review Qodo, análisis independiente sobre el PR completo): el ancla de
    emisores congela `loot/cli.py` y `xedit/runner.py` como runners que SÍ emiten
    el campo, pero nunca exigió nada del runner HERMANO del servicio que ese PR
    entero existía para cerrar. Aquel PR lo enumeró como deuda; este lo cierra.
    """
    sin_cobertura, duplicados = _auditar_cobertura_de_etapa(_modulo_runner_ast(), _REGISTROS_EXENTOS_DE_ETAPA_RUNNER)

    assert duplicados == [], (
        f"operation_type exento usado en más de un registro del runner: {duplicados}. Cada exención "
        f"cubre UN registro concreto; un segundo sitio necesita su propia entrada o su propio "
        f"pipeline_stage."
    )

    assert sin_cobertura == [], (
        f"registros de fallo de dyndolod_runner.py sin cobertura completa: {sin_cobertura}. "
        f'Agregar extra={{"pipeline_stage": {_NOMBRE_DE_LA_CONSTANTE}, "tx_id": _tx_id()}}, o si no '
        f"es un fallo de la etapa, un operation_type propio en "
        f"_REGISTROS_EXENTOS_DE_ETAPA_RUNNER + tx_id (SOP §5 regla 5)."
    )


def test_todo_registro_de_fallo_del_runner_lleva_tx_id() -> None:
    """TODO registro del runner lleva `tx_id`, lleve etapa o esté exento.

    Más fuerte que su equivalente del servicio (`test_todo_registro_con_etapa_lleva_tx_id`,
    que cubre los que llevan etapa; los exentos los cubre el ancla principal).
    Acá se exige sobre el universo COMPLETO y en un solo lugar, porque en el
    runner la correlación es la mitad que justifica el cierre: sin `tx_id`, sus
    registros solo se pueden unir al incidente del servicio por timestamp, y
    `COUNT(DISTINCT tx_id) WHERE pipeline_stage=9` —la métrica que reemplaza al
    `COUNT(*)` de una sola capa— deja de existir.

    `tx_id` en el TEXTO del mensaje no cuenta, igual que en el servicio: una
    consulta estructurada no filtra por prosa. Y `None` es un valor honesto —el
    runner corre sin servicio en los tests y `pipeline_tx_id_var` vale None—; lo
    que rompe es la AUSENCIA de la clave.

    **No alcanza con que la clave ESTÉ: tiene que venir de `_tx_id()`.** La
    primera versión solo verificaba presencia, así que un `"tx_id": 42`
    hardcodeado —o un valor de cualquier otra procedencia— pasaba el ancla y
    rompía la correlación en runtime (review Qodo, PR #471, "Ancla solo de
    presencia"). Los tests de comportamiento fijan el VALOR real, pero solo en
    los caminos principales; los registros de sonda y exención restantes
    (`_tiene_artefacto`, `_leer_log` por OSError, los `dyndolod_validacion_*`,
    `dyndolod_meta_ini_no_escrito`) no tienen ninguno,
    y escribirles un test de valor a cada uno es exactamente el muestreo que
    `../AGENTS.md` prohíbe: no ataja al registro número once.

    Verificar la PROCEDENCIA por AST los cubre a todos de una, incluidos los que
    todavía no existen. Es el mismo movimiento que el repo ya hizo con la etapa
    —`test_la_etapa_es_una_constante_del_modulo_y_no_un_literal_repetido` exige
    que el valor sea el NOMBRE de la constante y no cualquier literal que valga
    9— aplicado al otro campo del par.

    Acotado al RUNNER a propósito: el servicio escribe `"tx_id": tx_id` porque
    es el dueño de la variable —él abre la transacción—, mientras que el runner
    solo puede LEER el ContextVar. Son procedencias distintas para el mismo
    campo, y exigirle al servicio la del runner sería falso.
    """
    lector = "_tx_id"
    registros = _registros_de_fallo(_modulo_runner_ast())
    assert registros, "no se detectó ningún registro de fallo en el runner: el ancla quedaría vacía"

    mal_correlacionados = []
    for c in registros:
        etiqueta = f"{c.func.attr}:{c.lineno}"
        nodo = _valor_de_clave_en_extra(c, "tx_id")
        if nodo is None:
            mal_correlacionados.append(f"{etiqueta}: sin tx_id en extra")
        elif not (isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == lector):
            mal_correlacionados.append(f"{etiqueta}: tx_id vale {ast.unparse(nodo)!r} y no {lector}()")

    assert mal_correlacionados == [], (
        f"registros de fallo del runner sin correlación real: {mal_correlacionados}. "
        f'El extra tiene que llevar "tx_id": {lector}() — la clave presente con un valor de otra '
        f"procedencia pasa el ancla y rompe la correlación en runtime (SOP §5 regla 5)."
    )


def test_dyndolod_runner_liga_su_logger_al_nombre_logger() -> None:
    """Precondición del detector, para el runner (gemela de la del servicio).

    `_registros_de_fallo` reconoce únicamente ``logger.<nivel>(...)`` por nombre
    literal, así que un alias (``_log = logging.getLogger(...)``) o un segundo
    logger dejarían registros reales fuera del universo sin que ningún assert lo
    note. El servicio congela esa precondición desde el PR #464; el runner la
    necesita por el mismo motivo y desde ahora, porque sus anclas dependen de
    ella exactamente igual — dejarla sin congelar en el runner mientras el
    servicio la tiene es, otra vez, arreglar un hermano y no al otro.
    """
    nombre = _nombre_del_logger_de_modulo(_modulo_runner_ast())

    assert nombre == "logger", (
        f"dyndolod_runner.py debe tener un único `logger = logging.getLogger(...)` de "
        f"módulo; _registros_de_fallo no cubre correctamente el caso medido ({nombre!r})."
    )


def test_la_etapa_del_runner_es_una_constante_y_coincide_con_la_del_servicio() -> None:
    """El 9 del runner es una constante con nombre, y es el MISMO 9 del servicio.

    Dos mitades. La primera repite para el runner lo que el servicio ya exige: el
    literal suelto falla y cada registro referencia `_ETAPA_DYNDOLOD` por nombre,
    así que un reordenamiento del DAG deja UN sitio por módulo que corregir.

    La segunda cierra lo que ese número duplicado abre. El runner no puede
    importar la constante del servicio (el servicio importa al runner: sería un
    ciclo), así que hay dos definiciones del mismo hecho en dos archivos — y "dos
    escrituras del mismo hecho, nada en el lenguaje que las acople" es la
    situación exacta que `_LETRAS_ADMINISTRADAS` resolvió en el runner con un
    ancla y no con un comentario. Acá igual: si alguien reordena el DAG y toca
    solo un archivo, esto se pone rojo. Sin esta mitad, la mitad de los registros
    de la etapa 9 quedaría reportando 9 y la otra mitad otro número, en silencio.
    """
    arbol = _modulo_runner_ast()
    constantes = _constantes_de_modulo(arbol)

    assert constantes.get(_NOMBRE_DE_LA_CONSTANTE) == 9, (
        f"{_NOMBRE_DE_LA_CONSTANTE} debe ser una constante de módulo con valor 9 en el runner "
        f"(SOP §1: DynDOLOD es la etapa 9); hoy vale {constantes.get(_NOMBRE_DE_LA_CONSTANTE)!r}"
    )

    mal_referenciados = []
    for c in _registros_de_fallo(arbol):
        nodo = _nodo_de_la_etapa(c)
        if nodo is None:
            continue
        if isinstance(nodo, ast.Constant):
            mal_referenciados.append(f"{c.func.attr}:{c.lineno} (literal {nodo.value!r} en vez de nombre)")
        elif not (isinstance(nodo, ast.Name) and nodo.id == _NOMBRE_DE_LA_CONSTANTE):
            nombre = nodo.id if isinstance(nodo, ast.Name) else ast.unparse(nodo)
            mal_referenciados.append(f"{c.func.attr}:{c.lineno} (usa {nombre!r}, no {_NOMBRE_DE_LA_CONSTANTE!r})")

    assert mal_referenciados == [], (
        f"registros del runner que no referencian {_NOMBRE_DE_LA_CONSTANTE} exactamente: {mal_referenciados}"
    )

    assert (
        sky_claw.local.tools.dyndolod_runner._ETAPA_DYNDOLOD == sky_claw.local.tools.dyndolod_service._ETAPA_DYNDOLOD
    ), (
        "el runner y el servicio de la etapa 9 declaran etapas distintas: "
        f"runner={sky_claw.local.tools.dyndolod_runner._ETAPA_DYNDOLOD}, "
        f"servicio={sky_claw.local.tools.dyndolod_service._ETAPA_DYNDOLOD}. "
        "Son dos definiciones del MISMO hecho (el runner no puede importar la del servicio "
        "sin crear un ciclo): un reordenamiento del DAG tiene que tocar las dos."
    )


def test_el_registro_agregado_del_runner_siempre_tiene_companero_con_etapa() -> None:
    """La premisa de la exención `dyndolod_runner_pipeline_failed`, verificada.

    Misma forma y mismo límite que `test_log_result_error_siempre_tiene_companero_con_etapa`:
    el registro agregado se exime porque "nunca es la única señal del incidente",
    y `AGENTS.md` es explícito en que un párrafo justificando el recorte no
    cuenta como verificación. Acá se exige que exista un registro CON etapa
    ANTES, en el mismo bloque de compañeros.

    Es co-ocurrencia TEXTUAL, no alcanzabilidad — igual que su gemelo, y por la
    misma razón (verificar "qué caminos llegan hasta acá" pide un analizador de
    flujo real). El camino concreto que hacía FALSA esta premisa antes de este
    PR —`texgen_exe` sin configurar, que retornaba un resultado fallido sin
    loguear nada, dejando al registro agregado solo— lo cubre un test de
    comportamiento, no este: `test_texgen_sin_configurar_emite_un_registro_de_etapa_9`.
    """
    arbol = _modulo_runner_ast()
    agregados = [
        c
        for c in _registros_de_fallo(arbol)
        if (op := _valor_de_clave_en_extra(c, "operation_type")) is not None
        and isinstance(op, ast.Constant)
        and op.value == "dyndolod_runner_pipeline_failed"
    ]
    assert agregados, "no se detectó el registro agregado del runner: el ancla quedaría vacía"

    sin_companero = []
    for registro in agregados:
        bloque = _bloque_de_companeros(registro, arbol)
        companeros = (
            []
            if bloque is None
            else [
                r
                for r in _registros_de_fallo(bloque)
                if r.lineno < registro.lineno and _nodo_de_la_etapa(r) is not None
            ]
        )
        if not companeros:
            sin_companero.append(f"{registro.func.attr}:{registro.lineno}")

    assert sin_companero == [], (
        f"el registro agregado del runner no tiene un logger.<nivel> con pipeline_stage ANTES en "
        f"el mismo bloque: {sin_companero}. Su exención asume que nunca es la única señal del "
        f"incidente — si un camino nuevo rompe eso, ese camino necesita su propio registro con etapa."
    )


#: Llamadas al runner que ocurren ANTES de que exista la transacción (#661, review
#: CodeRabbit en PR #740): la aprobación remota de la corrida desatendida se toma
#: antes del lock para no retenerlo durante la espera del operador. Sin TX,
#: ``tx_id=None`` es el valor honesto — el mismo que llevan los registros del
#: preflight. Congelado por igualdad y verificado por POSICIÓN: cada una tiene que
#: estar antes de ``begin_transaction``, así que no puede usarse para sacar del
#: ``with`` una llamada que ya tiene transacción.
_LLAMADAS_PREVIAS_A_LA_TRANSACCION = frozenset({"preparar_interaccion_desatendida"})


def test_toda_llamada_al_runner_vive_dentro_de_la_correlacion() -> None:
    """El `with` cubre TODA la interacción con el runner, no la que hoy recordamos.

    Cierra la única brecha real de la segunda pasada de Qodo (PR #471, findings
    "Posible Bug" sobre `_tx_id` y sobre el test de integración, que convergen
    acá): los tests de comportamiento prueban que el `tx_id` llega y que las dos
    capas coinciden, pero **ninguno detecta un `with` que se angoste**. Si un
    refactor dejara `validate_dyndolod_output` afuera, sus registros —todos
    exentos de la etapa— saldrían con `tx_id=None` y perderían la capacidad de
    unirse al incidente, y toda la suite seguiría verde.

    Enumera en vez de muestrear, que es lo que `../AGENTS.md` pide y lo que un
    test escrito a mano para la llamada que hoy existe no da: una llamada NUEVA
    al runner agregada fuera del `with` rompe esto sin que nadie se acuerde de
    la regla. Es el instrumento de `test_el_servicio_real_reenvia_los_extra_args_al_runner`,
    aplicado a la otra propiedad de ese mismo bloque.

    Alcance honesto: solo ve llamadas a MÉTODOS sobre el nombre local ``runner``.
    Las lecturas de atributo (``runner._config``, ``runner.DYNDOLLOD_MOD_NAME``)
    quedan fuera a propósito — no emiten registros. Si alguien renombra la
    variable local, el ancla no se vuelve permisiva en silencio: la aserción de
    no-vacuidad la pone en rojo.
    """
    execute = _metodo_execute_ast()

    rangos = [
        (n.lineno, n.end_lineno or n.lineno)
        for n in ast.walk(execute)
        if isinstance(n, ast.With)
        and any(
            isinstance(item.context_expr, ast.Call)
            and isinstance(item.context_expr.func, ast.Name)
            and item.context_expr.func.id == "correlacion_de_transaccion"
            for item in n.items
        )
    ]
    assert rangos, (
        "`execute` no abre ningún `with correlacion_de_transaccion(...)`: los registros de "
        "fallo del runner saldrían con tx_id=None y no habría cómo unirlos al incidente."
    )

    llamadas = [
        c
        for c in ast.walk(execute)
        if isinstance(c, ast.Call)
        and isinstance(c.func, ast.Attribute)
        and isinstance(c.func.value, ast.Name)
        and c.func.value.id == "runner"
    ]
    assert llamadas, (
        "no se detectó ninguna llamada a un método de `runner` en `execute`: el ancla quedaría "
        "vacía (¿se renombró la variable local?)."
    )

    inicio_tx = min(
        c.lineno
        for c in ast.walk(execute)
        if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "begin_transaction"
    )
    previas = [c for c in llamadas if c.func.attr in _LLAMADAS_PREVIAS_A_LA_TRANSACCION]
    assert {c.func.attr for c in previas} == _LLAMADAS_PREVIAS_A_LA_TRANSACCION
    assert all(c.lineno < inicio_tx for c in previas), "una llamada exenta quedó después de abrir la TX"

    fuera = sorted(
        f"{c.func.attr}:{c.lineno}"
        for c in llamadas
        if c.func.attr not in _LLAMADAS_PREVIAS_A_LA_TRANSACCION and not any(a <= c.lineno <= b for a, b in rangos)
    )
    assert fuera == [], (
        f"llamadas al runner fuera del `with correlacion_de_transaccion(...)`: {fuera}. "
        f"Todo lo que el runner haga por cuenta del servicio tiene que emitir sus registros "
        f"con el tx_id de esta transacción — incluidos los exentos de pipeline_stage, que se "
        f"unen al incidente solo por ese campo."
    )


#: Entradas del runner cuyo nombre es SUYO: ningún otro módulo del repo puede
#: tener un `run_texgen` o un `DynDOLODRunner` que signifique otra cosa, así que
#: verlas alcanza para saber que se está usando este runner.
_ENTRADAS_INEQUIVOCAS = frozenset({"DynDOLODRunner", "run_texgen", "run_dyndolod", "validate_dyndolod_output"})

#: Entradas con nombre GENÉRICO: `run_full_pipeline` es un nombre que cualquier
#: otro runner del repo puede estrenar mañana (`synthesis_runner`, `loot/cli.py`…)
#: sin tener nada que ver con la etapa 9. Detectarlas por nombre suelto acoplaba
#: el merge de un PR ajeno a este archivo —el costo que la review del PR #464
#: llamó "Acoplamiento anclas" y que ya obligó a aflojar dos anclas de este mismo
#: archivo— así que solo cuentan en módulos que IMPORTAN el runner (review Qodo,
#: PR #471, "Falso positivo AST").
_ENTRADAS_AMBIGUAS = frozenset({"run_full_pipeline"})

#: Módulo del runner, para reconocer quién lo importa.
_MODULO_DEL_RUNNER = "dyndolod_runner"

#: Igualdad literal, no "está incluido": el conjunto COMPLETO de sitios de
#: `sky_claw/` que alcanzan al runner. Un sitio nuevo rompe el test hasta que
#: alguien decida si esa superficie participa de la correlación.
_ALCANCE_DEL_RUNNER = {
    ("local/tools/dyndolod_service.py", "_ensure_runner", "DynDOLODRunner"),
    ("local/tools/dyndolod_service.py", "execute", "run_full_pipeline"),
    ("local/tools/dyndolod_service.py", "execute", "validate_dyndolod_output"),
}


def _importa_el_runner(arbol: ast.Module) -> bool:
    """¿El módulo importa algo de ``dyndolod_runner``?"""
    return any(
        isinstance(nodo, ast.ImportFrom) and _MODULO_DEL_RUNNER in (nodo.module or "") for nodo in ast.walk(arbol)
    ) or any(
        isinstance(nodo, ast.Import) and any(_MODULO_DEL_RUNNER in alias.name for alias in nodo.names)
        for nodo in ast.walk(arbol)
    )


def _alcances_del_runner(arbol: ast.Module) -> set[tuple[str, str]]:
    """``(método contenedor, entrada)`` por cada alcance al runner en ``arbol``.

    Las entradas inequívocas cuentan siempre; las ambiguas solo si el módulo
    importa el runner. Ese corte no es simetría estética: el nombre suelto
    ``run_full_pipeline`` puede aparecer mañana en otro runner y romper el ancla
    sin que nadie haya tocado la etapa 9, mientras que para USAR este runner por
    ese método hay que haberlo obtenido de algún lado — y las cuatro entradas
    inequívocas siguen contando sin condición, así que un handler que construya
    o lance el runner queda detectado igual.

    Límite conocido: un módulo que reciba una instancia ya construida (inyección)
    y la llame SOLO por ``run_full_pipeline``, sin importar nada, no se vería.
    Es angosto —construir o usar cualquier otra entrada lo delata— y se prefiere
    a un ancla que se rompa por homonimia.
    """
    admite_ambiguas = _importa_el_runner(arbol)
    alcances = set()
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, ast.Call):
            continue
        if isinstance(nodo.func, ast.Name):
            nombre = nodo.func.id
        elif isinstance(nodo.func, ast.Attribute):
            nombre = nodo.func.attr
        else:
            continue
        if nombre in _ENTRADAS_INEQUIVOCAS or (nombre in _ENTRADAS_AMBIGUAS and admite_ambiguas):
            alcances.add((_metodo_que_contiene(nodo, arbol) or "<módulo>", nombre))
    return alcances


def test_el_detector_de_alcances_ve_una_superficie_nueva() -> None:
    """El detector del ancla de abajo, probado — un detector ciego no ancla nada.

    Mismo criterio que `test_db_connection_invariant.py`, que prueba su detector
    contra cada forma de importar el conector antes de congelar nada: un ancla de
    igualdad literal sobre un conjunto que el detector no sabe llenar pasa
    siempre, y su verde no significa lo que promete.
    """
    con_import = (
        "from sky_claw.local.tools.dyndolod_runner import DynDOLODRunner\n"
        "class Handler:\n"
        "    async def ejecutar(self):\n"
        "        runner = DynDOLODRunner(config)\n"
        "        return await runner.run_full_pipeline()\n"
    )
    assert _alcances_del_runner(ast.parse(con_import)) == {
        ("ejecutar", "DynDOLODRunner"),
        ("ejecutar", "run_full_pipeline"),
    }

    # Sin importar el runner, `run_full_pipeline` es un nombre de cualquiera: no
    # cuenta. Es el falso positivo que acoplaba este archivo a PRs ajenos.
    ajeno = "class OtroRunner:\n    async def run_full_pipeline(self):\n        return await self.correr()\n"
    assert _alcances_del_runner(ast.parse(ajeno)) == set()

    # Pero una entrada INEQUÍVOCA cuenta aunque no haya import: es la forma que
    # tomaría una segunda superficie que reciba el runner ya construido.
    inyectado = "class Handler:\n    async def ejecutar(self, runner):\n        return await runner.run_texgen()\n"
    assert _alcances_del_runner(ast.parse(inyectado)) == {("ejecutar", "run_texgen")}


def test_el_runner_solo_se_alcanza_desde_la_superficie_correlacionada() -> None:
    """Quién puede usar el runner de la etapa 9, enumerado y congelado.

    Cierra el hallazgo más filoso de la review (Qodo, PR #471, "Possible
    Issue"), y tiene razón en el principio: toda la garantía de correlación
    descansa en UN cableado —`correlacion_de_transaccion(tx_id)` dentro de
    `DynDOLODPipelineService.execute`—, y `../AGENTS.md` documenta que este repo
    alcanza cada operación mutante desde DOS superficies (GUI vía
    `SupervisorAgent`→`tool_dispatcher`, agente LLM vía
    `AsyncToolRegistry`→`LLMRouter`), con 9 de 13 episodios auditados siendo
    exactamente "se protegió una y se olvidó la otra".

    El hecho hoy es bueno y las dos superficies CONVERGEN:
    `GenerateLodsStrategy.execute` llama `self.service.execute(**filtered)`, así
    que las dos llegan al mismo `with`. Pero eso estaba escrito en prosa —en el
    SOP y en el cuerpo del PR— y `AGENTS.md` es explícito en que un párrafo
    justificando el recorte NO cuenta como verificación. Es la cuarta vez en
    este mismo PR que una propiedad se afirma sin anclar; esta la cierra.

    Igualdad literal y no "está incluido", como `RITUAL_TOOL_MAP`: un handler
    nuevo que construya su propio `DynDOLODRunner` —o que llame un lanzador
    desde la capa del agente— rompe esto hasta que alguien decida si esa
    superficie abre transacción y participa de la correlación, o si emite
    `tx_id=None` a conciencia. Sin el ancla, esos registros saldrían con
    `pipeline_stage=9` y `tx_id=None`: invisibles para
    `COUNT(DISTINCT tx_id)` —DISTINCT descarta NULLs— y sobrecontados por
    `COUNT(*)`. La degradación exacta que la correlación existe para evitar,
    entrando por la puerta que este repo deja abierta más seguido.

    No cubre `dyndolod_runner.py` en sí: sus llamadas internas
    (`run_full_pipeline` → `run_texgen`) y el ejemplo de su docstring no son
    superficies externas.
    """
    raiz = pathlib.Path(sky_claw.local.__file__).parent.parent
    runner = pathlib.Path(sky_claw.local.tools.dyndolod_runner.__file__).resolve()

    medido = set()
    for archivo in sorted(raiz.rglob("*.py")):
        if archivo.resolve() == runner:
            continue
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        ruta = archivo.relative_to(raiz).as_posix()
        medido |= {(ruta, metodo, entrada) for metodo, entrada in _alcances_del_runner(arbol)}

    assert medido == _ALCANCE_DEL_RUNNER, (
        f"cambió el conjunto de sitios que alcanzan al runner de la etapa 9.\n"
        f"  sobran: {sorted(medido - _ALCANCE_DEL_RUNNER)}\n"
        f"  faltan: {sorted(_ALCANCE_DEL_RUNNER - medido)}\n"
        f"Un alcance nuevo tiene que decidir explícitamente si abre transacción y envuelve "
        f"su uso en `correlacion_de_transaccion(...)`, o si emite tx_id=None a conciencia: "
        f"sin eso, sus registros con pipeline_stage=9 son invisibles para "
        f"COUNT(DISTINCT tx_id) y sobrecontados por COUNT(*)."
    )


def test_dyndolod_runner_no_regresa_de_su_cobertura_declarada() -> None:
    """El runner de la etapa 9, con la MISMA vara que sus ocho servicios hermanos.

    Mismo criterio que `test_los_servicios_no_regresan_de_su_cobertura_declarada`:
    no-regresión, no igualdad estricta (evita el acoplamiento de merge que la
    review Qodo llamó "Acoplamiento anclas"). `dyndolod_runner.py` pasó de
    `sin_cobertura` a `completo`, así que lo que este ancla bloquea ahora es que
    un registro nuevo entre sin etapa ni exención declarada y lo devuelva a
    `parcial`.

    Redundante con `test_todo_registro_de_fallo_del_runner_nombra_la_etapa` en el
    caso normal, y a propósito: aquel falla con el detalle de QUÉ registro está
    sin cubrir, éste mantiene al runner dentro de la misma escala con la que se
    compara a los ocho servicios — que es lo que hace legible "cuánta deuda de la
    regla 5 queda en el repo" sin leer ocho archivos.
    """
    tools = pathlib.Path(sky_claw.local.tools.dyndolod_service.__file__).parent
    ruta = tools / "dyndolod_runner.py"
    assert ruta.exists(), f"cambió la ubicación de dyndolod_runner.py: {ruta}"

    medida = _categoria_medida(_registros_de_fallo(_modulo_runner_ast()), _REGISTROS_EXENTOS_DE_ETAPA_RUNNER)
    declarada = _COBERTURA_DECLARADA_DEL_RUNNER.get(ruta.name)

    assert declarada is not None, "dyndolod_runner.py debe estar clasificado en _COBERTURA_DECLARADA_DEL_RUNNER"
    assert _ORDEN_DE_COBERTURA[medida] >= _ORDEN_DE_COBERTURA[declarada], (
        f"dyndolod_runner.py retrocedió de su cobertura declarada: declarado {declarada}, medido {medida}"
    )

    if _ORDEN_DE_COBERTURA[medida] > _ORDEN_DE_COBERTURA[declarada]:
        warnings.warn(
            f"dyndolod_runner.py tiene MÁS cobertura que la declarada ({medida} vs {declarada}) "
            f"— actualizar _COBERTURA_DECLARADA_DEL_RUNNER en tests/test_dyndolod_service.py",
            stacklevel=1,
        )


def test_los_modulos_que_emiten_el_stage_index_no_dejan_de_hacerlo() -> None:
    """Los módulos conocidos que emiten el stage index en un fallo real no retroceden.

    Cubre lo que el ancla por servicio no ve: los runners. `loot/cli.py` y
    `xedit/runner.py` hardcodean ``pipeline_stage=5``/``=1`` vía
    ``subprocess_error_extra``, que es la razón por la que "los runners son
    stage-agnósticos" no es precedente asentado en este repo (ver §5 regla 5).

    Detecta EMISIÓN, no mención (review Qodo, PR #464). La versión anterior
    marcaba el módulo con que la cadena ``"pipeline_stage"`` apareciera en
    cualquier nodo, lo que tenía dos consecuencias: un servicio podía "cumplir"
    con una docstring, y una edición ajena que nombrara la cadena en un literal
    rompía CI sin que nada real hubiera cambiado.

    NO es igualdad estricta sobre el `rglob` (mismo hallazgo Qodo, "Acoplamiento
    anclas", que en `test_los_servicios_no_regresan_de_su_cobertura_declarada").
    Un PR ajeno que agregue el campo a un QUINTO módulo bajo `sky_claw/local/`
    —de nuevo, exactamente el trabajo que este PR declara pendiente— no debe
    romper este archivo. Lo que sí debe romperlo es que alguno de los cuatro
    conocidos DEJE de emitir el campo, que es la regresión real.
    """
    raiz = pathlib.Path(sky_claw.local.__file__).parent
    conocidos = {
        "loot/cli.py",
        "tools/dyndolod_runner.py",
        "tools/dyndolod_service.py",
        "tools/etapa6_testigos.py",
        "tools/grass_cache_service.py",
        "tools/wrye_bash_service.py",
        "xedit/runner.py",
    }

    emisores = set()
    for archivo in sorted(raiz.rglob("*.py")):
        registros = _registros_de_fallo(ast.parse(archivo.read_text(encoding="utf-8")))
        if any(_nodo_de_la_etapa(c) is not None for c in registros):
            emisores.add(archivo.relative_to(raiz).as_posix())

    perdidos = sorted(conocidos - emisores)
    assert perdidos == [], f"módulos que dejaron de emitir el stage index estructurado: {perdidos}"

    nuevos = sorted(emisores - conocidos)
    if nuevos:
        warnings.warn(
            f"módulos que emiten el stage index y no están en el set conocido de "
            f"tests/test_dyndolod_service.py — actualizar `conocidos`: {nuevos}",
            stacklevel=1,
        )


# =============================================================================
# SOP §5 regla 5 — comportamiento, no forma
#
# Todo lo de arriba es AST: verifica que el campo esté ESCRITO. Nada de eso
# demuestra que el valor LLEGUE al record — un `extra` correcto sobre una
# variable de correlación que nadie setea produce `tx_id: None` en cada línea y
# pasa todas las anclas anteriores. Lo que sigue ejercita el runner real y lee
# los records con caplog. Es la parte que no se puede falsificar copiando forma.
# =============================================================================


@pytest.mark.asyncio
async def test_el_servicio_pone_su_tx_id_al_alcance_del_runner(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """El eslabón que hace útil todo lo demás: el runner VE la transacción.

    `pipeline_tx_id_var` es un ContextVar y no un parámetro, así que ningún ancla
    AST sobre el runner puede probar que alguien lo setea: los 25 registros
    emitirían `tx_id: None` para siempre y toda la suite seguiría verde. Acá se
    mira desde adentro de `run_full_pipeline` —donde corre el runner de verdad—
    y se exige el mismo id que el journal entregó.

    También se verifica que la variable se RESTAURE al salir. Sin el reset, el
    id de una corrida se filtra al resto del proceso y los registros de la
    siguiente etapa quedan correlacionados con una transacción que ya cerró, que
    es peor que no tener correlación: miente en vez de faltar.
    """
    visto: list[int | None] = []

    async def _pipeline_que_mira_la_correlacion(**_kwargs: object) -> DynDOLODPipelineResult:
        visto.append(pipeline_tx_id_var.get())
        return _make_success_result()

    mock_runner = AsyncMock(spec=DynDOLODRunner)
    mock_runner.run_full_pipeline = AsyncMock(side_effect=_pipeline_que_mira_la_correlacion)
    mock_runner.validate_dyndolod_output = AsyncMock(return_value=True)
    mock_config = _mock_config(tmp_path)
    mock_config.mo2_mods_path = tmp_path / "mods"
    (mock_config.mo2_mods_path / "DynDOLOD Output").mkdir(parents=True)
    mock_runner._config = mock_config
    service._runner = mock_runner

    assert pipeline_tx_id_var.get() is None, "el test arranca con la correlación limpia"

    result = await service.execute(preset="High", run_texgen=True, create_snapshot=False)

    assert result["success"] is True
    assert visto == [42], (
        "el runner no vio el tx_id de la transacción del servicio: los registros de fallo del "
        f"runner saldrían con tx_id={visto} y no se podrían unir al incidente. Visto: {visto}"
    )
    assert pipeline_tx_id_var.get() is None, (
        "la correlación no se restauró al salir de execute: el tx_id de esta corrida se filtra "
        "a los registros de las etapas siguientes."
    )


def _records_de_fallo(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """Records de nivel WARNING o superior emitidos por el runner."""
    return [r for r in caplog.records if r.levelno >= logging.WARNING and r.name.endswith("dyndolod_runner")]


@pytest.mark.asyncio
async def test_texgen_sin_configurar_emite_un_registro_de_etapa_9(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """El camino que hacía FALSA la premisa de la exención del registro agregado.

    ``run_texgen`` con ``texgen_exe=None`` devolvía un resultado fallido **sin
    loguear absolutamente nada**, y el pipeline fallaba (el `success` de
    `run_full_pipeline` exige que TexGen haya andado si se lo pidió). Resultado:
    el único registro del incidente era el agregado —el que este PR exime— así
    que exentarlo sin cerrar esto habría dejado un fallo real de la etapa 9 sin
    ninguna señal estructurada. Es alcanzable de verdad: un rig sin `TEXGEN_EXE`
    configurado con el default ``run_texgen=True``.

    El ancla de compañeros (`test_el_registro_agregado_del_runner_siempre_tiene_companero_con_etapa`)
    no puede ver esto: es co-ocurrencia textual y los registros ya co-ocurren en
    el mismo método. Hace falta correr el camino.
    """
    config, _ = _runner_texgen(tmp_path)
    runner = DynDOLODRunner(dataclasses.replace(config, texgen_exe=None), readiness=ReadinessMode.DISABLED_FOR_TEST)

    with caplog.at_level(logging.WARNING), correlacion_de_transaccion(7):
        result = await runner.run_texgen()

    assert result.success is False
    con_etapa = [r for r in _records_de_fallo(caplog) if getattr(r, "pipeline_stage", None) == 9]
    assert con_etapa, (
        "TexGen sin configurar falla la etapa 9 y no dejó ningún registro con pipeline_stage: "
        f"records vistos = {[(r.levelname, r.message) for r in _records_de_fallo(caplog)]}"
    )
    assert [r.tx_id for r in con_etapa] == [7]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lanzador", "tool"),
    [("run_texgen", "TexGen"), ("run_dyndolod", "DynDOLOD")],
)
async def test_el_fallo_por_exit_code_lleva_etapa_y_correlacion(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    lanzador: str,
    tool: str,
) -> None:
    """Los DOS lanzadores, no uno: es el par que define el defecto hermano acá.

    Verifica la forma canónica del repo para un fallo de subproceso
    (`subprocess_error_extra`, la misma que `loot/cli.py` y `xedit/runner.py`) y
    que la etapa y la correlación viajen DENTRO de ese helper — el caso que el
    detector AST no miraba hasta este PR.

    El `exit_code` es lo que justifica que el runner emita la etapa él mismo: el
    handler del servicio nunca lo reconstruye, solo ve el mensaje agregado.
    """
    _, runner = _runner_texgen(tmp_path)
    fake = _EjecucionFalsa(return_code=1)

    with (
        caplog.at_level(logging.WARNING),
        correlacion_de_transaccion(4242),
        patch.object(runner, "_execute_process", fake),
    ):
        result = await getattr(runner, lanzador)()

    assert result.success is False
    con_etapa = [r for r in _records_de_fallo(caplog) if getattr(r, "pipeline_stage", None) == 9]
    assert len(con_etapa) == 1, (
        f"{tool} con exit 1 debe dejar EXACTAMENTE un registro con pipeline_stage en el lanzador; hubo {len(con_etapa)}"
    )
    registro = con_etapa[0]
    assert registro.tx_id == 4242
    assert registro.exit_code == 1
    assert registro.tool == tool
    assert registro.event == "external_process_failed"


@pytest.mark.asyncio
async def test_el_empaquetado_fallido_de_texgen_vuelca_el_pipeline_a_rojo(
    tmp_path: pathlib.Path,
) -> None:
    """T4: el mod de TexGen sin empaquetar corta el pipeline ANTES de DynDOLOD.

    La fórmula de ``success`` exige ``texgen_mod_path`` cuando ``run_texgen`` —
    ese fue el falso verde original (PR #471): DynDOLOD salía bien y el pipeline
    igual reportaba éxito mientras el mod de TexGen nunca llegaba a ``mods/``.
    Pero tumbaba la corrida DEMASIADO TARDE: DynDOLOD ya había corrido 30+ min y
    su mod recién empaquetado iba directo al rollback. Sin salida de TexGen
    instalada según el contrato no hay nada que DynDOLOD pueda consumir, así que
    el corte es ANTES del spawn, no después: `dyndolod_result` queda en `None` y
    nadie empaqueta una corrida que no ocurrió.

    El corte sigue subiendo `needs_deployment=False`: esto se rompió —no hay
    artefacto válido esperando despliegue—, distinción que solo el corte por
    visibilidad merece (F1, review de #493).
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODValidationError

    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    texgen_staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    dyndolod_staging = config.dyndolod_root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME
    # Las DOS herramientas declaran completitud: el sujeto de este test es el
    # empaquetado, no el log, y sin los dos marcadores fallaría por otro motivo.

    corridas = {"n": 0}

    def _ambas_salidas() -> None:
        # Bytes distintos por corrida: cada mod empaquetado tiene que poder
        # distinguirse del anterior por contenido.
        corridas["n"] += 1
        _escribir_salida(texgen_staging, "textura.dds", b"\x00" * corridas["n"])
        _escribir_salida(dyndolod_staging, "DynDOLOD.esp", b"\x00" * corridas["n"])
        # Las DOS declaran completitud, y DURANTE la corrida: el marcador sólo
        # cuenta si esta corrida AGREGÓ bytes al log. Se apendea, como el binario
        # real: reescribir el mismo contenido deja el tamaño igual, y desde que el
        # append se demuestra por digest eso ya no es evidencia de nada. Antes
        # pasaba sólo porque un `mtime` distinto se tomaba por reescritura.
        _apendear_log(tmp_path, "TexGen", _log_completo("TexGen"))
        _apendear_log(tmp_path, "DynDOLOD", _log_completo("DynDOLOD"))

    async def _empaquetar(
        output_path: pathlib.Path,
        mod_name: str,
        *,
        preservar_directorio_raiz: bool = False,
        veto_de_rollback: Callable[[], bool] | None = None,
    ) -> pathlib.Path:
        del output_path, preservar_directorio_raiz
        if mod_name == DynDOLODRunner.TEXGEN_MOD_NAME:
            raise DynDOLODValidationError("Permission denied creating mod: meta.ini")
        return tmp_path / "mods" / mod_name

    fake = _EjecucionFalsa(return_code=0, al_ejecutar=_corrida_que_completa(tmp_path, "TexGen", _ambas_salidas))
    with patch.object(runner, "_execute_process", fake), patch.object(runner, "_package_output_as_mod", _empaquetar):
        result = await runner.run_full_pipeline(run_texgen=True)

    assert result.texgen_result is not None and result.texgen_result.success, (
        "el binario de TexGen anduvo: el fallo es del empaquetado, no de la herramienta"
    )
    assert result.texgen_mod_path is None
    assert result.dyndolod_result is None, "DynDOLOD no corrió: sin TexGen empaquetado no hay spawn"
    assert result.dyndolod_mod_path is None, "no se empaqueta la salida de una corrida que no ocurrió"
    assert result.texgen_packaging_attempted is True, "el boundary del supersede se cruzó aunque fallara"
    assert result.needs_deployment is False, "fallo de packaging es fallo de herramienta, no 'falta desplegar'"
    assert result.success is False, (
        "el pipeline reportó éxito con el mod de TexGen sin empaquetar: MO2 no despliega esas "
        "texturas y el juego queda con los meshes de LOD sin ellas. La fórmula de `success` tiene "
        "que exigir `texgen_mod_path`, igual que ya exige `dyndolod_mod_path` para su rama."
    )
    assert any("Failed to package TexGen output" in e for e in result.errors)


@pytest.mark.asyncio
async def test_el_empaquetado_fallido_de_texgen_no_commitea_la_transaccion(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """La consecuencia transaccional del fix anterior, DECIDIDA y no lateral.

    Ajustar la fórmula de ``success`` para que exija ``texgen_mod_path`` tiene un
    efecto que hay que mirar de frente (review Qodo, PR #471, "Regresión
    transaccional"): un fallo SOLO del empaquetado de TexGen ahora tumba la
    corrida entera — el servicio lanza, el journal NO commitea y los
    `DirectoryRollback` revierten también el mod de DynDOLOD recién empaquetado.

    Es lo correcto y es la doctrina del repo (U-11: no reportar éxito sobre un
    estado indeterminado, nada de commits parciales). Con el mod de TexGen
    ausente el resultado no es usable —MO2 no despliega esas texturas y el juego
    queda con los meshes de LOD sin ellas—, así que "éxito parcial" sería el
    mismo falso verde con otra cara. Y lo que se pierde es acotado: el rollback
    cubre los mods EMPAQUETADOS bajo ``mods/``, no el staging crudo del ``-o:``,
    que queda explícitamente fuera del move-aside.

    Este test fija la DECISIÓN (no commitear) para que sea una semántica elegida
    con gate y no un efecto colateral que el próximo lector tenga que deducir. La
    mecánica del move-aside en sí ya tiene sus propios tests.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODValidationError

    config, runner = _runner_texgen(tmp_path)
    (config.game_path / "Data").mkdir()
    assert config.output_layout is not None
    texgen_staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    dyndolod_staging = config.dyndolod_root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME
    service._runner = runner

    corridas = {"n": 0}

    def _ambas_salidas() -> None:
        corridas["n"] += 1
        _escribir_salida(texgen_staging, "textura.dds", b"\x00" * corridas["n"])
        _escribir_salida(dyndolod_staging, "DynDOLOD.esp", b"\x00" * corridas["n"])

    async def _empaquetar(
        output_path: pathlib.Path,
        mod_name: str,
        *,
        preservar_directorio_raiz: bool = False,
        veto_de_rollback: Callable[[], bool] | None = None,
    ) -> pathlib.Path:
        del output_path, preservar_directorio_raiz
        if mod_name == DynDOLODRunner.TEXGEN_MOD_NAME:
            raise DynDOLODValidationError("Permission denied creating mod: meta.ini")
        return tmp_path / "mods" / mod_name

    fake = _EjecucionFalsa(return_code=0, al_ejecutar=_corrida_que_completa(tmp_path, "TexGen", _ambas_salidas))
    with patch.object(runner, "_execute_process", fake), patch.object(runner, "_package_output_as_mod", _empaquetar):
        resultado = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert resultado["success"] is False
    mock_journal.commit_transaction.assert_not_awaited()
    assert any("TexGen" in str(e) for e in resultado["errors"]), (
        f"el error reportado tiene que nombrar a TexGen: {resultado['errors']}"
    )


@pytest.mark.asyncio
async def test_fallo_de_texgen_atraviesa_el_servicio_por_el_camino_estandar(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """El corte del runner llega al service como un fallo NORMAL, no como rama nueva.

    TexGen muere con exit 1 → el runner corta ANTES de DynDOLOD →
    ``run_full_pipeline`` devuelve ``success=False`` con ``dyndolod_result=None``
    y SIN ``needs_deployment`` → el service lo trata por el camino estándar
    (``raise DynDOLODExecutionError("DynDOLOD pipeline failed: …")``): TX no
    commiteada, sin payload de preservación. El gate nuevo no introduce una
    respuesta transaccional que el service no reconozca.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.data_dir is not None
    config.data_dir.mkdir()
    service._runner = runner

    fake = _EjecucionFalsa(return_code=1)
    run_dyndolod = AsyncMock()
    with (
        patch.object(runner, "_execute_process", fake),
        patch.object(runner, "run_dyndolod", run_dyndolod),
    ):
        resultado = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    run_dyndolod.assert_not_awaited()
    assert resultado["success"] is False
    mock_journal.commit_transaction.assert_not_awaited()
    # Camino estándar de fallo de dominio, con la causa original en el mensaje.
    assert "DynDOLOD pipeline failed" in str(resultado.get("message", "")), resultado.get("message")
    assert any("TexGen" in str(e) for e in resultado["errors"]), resultado["errors"]
    # El corte NO es needs_deployment: nada válido quedó esperando despliegue.
    assert "needs_deployment" not in resultado


@pytest.mark.asyncio
async def test_el_trabajo_ya_despachado_a_un_hilo_conserva_su_transaccion() -> None:
    """Un hilo que sobrevive al `with` sigue reportando la transacción que lo lanzó.

    Existe para que nadie "arregle" esto, porque ya lo reportaron como bug
    (review Qodo, PR #471, "Correlación tras reset en contexto de hilo"). El
    mecanismo que describe es correcto —`asyncio.to_thread` copia el contexto al
    despachar, y el `reset` del `finally` no revierte las copias ya hechas— pero
    la conclusión no: ese registro NO está mal correlacionado.

    La distinción es cuál es el valor correcto. El hilo está haciendo trabajo
    **de** la transacción N (empaquetar la salida de esa corrida), así que su
    registro pertenece al incidente de N aunque N ya se haya abortado mientras
    tanto: "durante la corrida de N, el empaquetado seguía escribiendo cuando nos
    cancelaron" es exactamente el hecho que uno quiere leer. Lo que el `reset`
    previene es lo otro —que un registro de la etapa SIGUIENTE herede el id de la
    anterior—, y las copias por hilo no son eso: llevan N, nunca N+1.

    Visto de cerca, la semántica de copia es un argumento A FAVOR del ContextVar
    sobre un global mutable: con un global, el hilo leería el valor ya reseteado
    y perdería la atribución, o peor, tomaría el de la transacción siguiente.

    La prueba no depende de timing: los dos `Event` fuerzan el orden —el hilo
    lee DESPUÉS de que el `with` se cerró— así que si la copia no conservara el
    valor, acá se leería `None`.
    """
    salio_del_with = threading.Event()
    visto: list[int | None] = []

    def _en_el_hilo() -> None:
        salio_del_with.wait(timeout=5)
        visto.append(pipeline_tx_id_var.get())

    with correlacion_de_transaccion(777):
        tarea = asyncio.create_task(asyncio.to_thread(_en_el_hilo))
        # Que el despacho al hilo ocurra DENTRO del `with`: es ahí donde se copia
        # el contexto.
        await asyncio.sleep(0)

    assert pipeline_tx_id_var.get() is None, "el `with` ya se cerró y el contexto del loop se restauró"
    salio_del_with.set()
    await tarea

    assert visto == [777], (
        "el hilo perdió la transacción bajo la que fue despachado: su trabajo pertenece a esa "
        f"corrida y su registro tiene que poder unirse a ese incidente. Leyó {visto}."
    )


@pytest.mark.asyncio
async def test_la_correlacion_cruza_el_hilo_del_empaquetado(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """La propiedad de la que cuelga el diseño entero, verificada en vez de afirmada.

    Todo el argumento para usar un ContextVar en vez de un parámetro descansa en
    que el contexto se copia hacia el hilo — y `_generate_meta_ini` corre dentro
    del ``asyncio.to_thread(_empaquetar_sincrono)`` de `_package_output_as_mod`,
    así que es el único registro CON etapa que se emite fuera del event loop.
    Hasta acá esa propiedad estaba escrita en tres lugares (el docstring de
    `_tx_id`, el SOP y el mensaje del commit) y verificada en ninguno (review
    Qodo, PR #471, "Correlación en hilos").

    Hoy no hay bug: `asyncio.to_thread` copia el contexto por definición. Lo que
    esto ancla es el futuro — un refactor a `loop.run_in_executor` sin
    `contextvars.copy_context()` dejaría este registro con `tx_id=None` habiendo
    transacción abierta, que es exactamente la "correlación rota en runtime" que
    este mismo PR documenta como defecto y cierra en `subprocess_error_extra`,
    reintroducida en silencio en uno de sus registros con etapa. Y `AGENTS.md` es
    explícito: el párrafo que justifica algo no cuenta como verificarlo.

    El `mod_name` con traversal es sintético a propósito — es la entrada que el
    guard de sandbox existe para rechazar, y la vía más directa para llegar al
    registro sin ensuciar el filesystem del test.
    """
    from sky_claw.app.security.path_validator import PathViolationError

    _, runner = _runner_texgen(tmp_path)
    salida = tmp_path / "staging"
    salida.mkdir()
    (salida / "textura.dds").write_bytes(b"\x00")

    with (
        caplog.at_level(logging.WARNING),
        correlacion_de_transaccion(555),
        pytest.raises(PathViolationError),
    ):
        await runner._package_output_as_mod(salida, "../fuera-del-sandbox")

    bloqueos = [r for r in _records_de_fallo(caplog) if getattr(r, "pipeline_stage", None) == 9]
    assert len(bloqueos) == 1, (
        "el bloqueo de path traversal debe dejar exactamente un registro con la etapa; "
        f"vistos: {[(r.levelname, r.getMessage()[:50]) for r in _records_de_fallo(caplog)]}"
    )
    assert bloqueos[0].tx_id == 555, (
        "la correlación no cruzó el hilo del empaquetado: el registro con pipeline_stage "
        f"salió con tx_id={bloqueos[0].tx_id!r} habiendo transacción abierta. Si "
        "`_package_output_as_mod` dejó de usar `asyncio.to_thread`, el reemplazo tiene que "
        "copiar el contexto explícitamente (`contextvars.copy_context()`)."
    )


@pytest.mark.asyncio
async def test_el_runner_y_el_servicio_reportan_el_mismo_tx_id_para_un_incidente(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """El eslabón de integración: un incidente, dos capas, el MISMO id.

    Es la premisa completa de la métrica que justifica este PR
    —`COUNT(DISTINCT tx_id) WHERE pipeline_stage=9`—: si el id que emite el
    runner no fuera el mismo que usa el handler del servicio, el DISTINCT
    contaría dos incidentes donde hubo uno y el cierre habría empeorado lo que
    arregló.

    Los otros tests verifican los dos EXTREMOS por separado: que el servicio
    deja su tx_id en la variable (con `run_full_pipeline` mockeado) y que el
    runner lo emite cuando se lo seteamos a mano. Ninguno corría el servicio
    real contra el runner real, así que un `with` desplazado a otro punto del
    flujo, o un `tx_id` local que divergiera del que se setea en la variable,
    dejaba la suite verde y la correlación inexistente en producción (review
    Qodo, PR #471, "Integración sin verificar").

    Sin mocks del runner: `_execute_process` es lo único falso, que es la
    frontera del proceso externo.
    """
    _, runner = _runner_texgen(tmp_path)
    # El guard de rutas declaradas del servicio corre antes del lock: `data_dir`
    # tiene default derivado (`<game>/Data`) y sin él la corrida aborta antes de
    # llegar al runner.
    (runner._config.game_path / "Data").mkdir()
    service._runner = runner
    fake = _EjecucionFalsa(return_code=1)

    with caplog.at_level(logging.WARNING), patch.object(runner, "_execute_process", fake):
        resultado = await service.execute(preset="Medium", run_texgen=False, create_snapshot=False)

    assert resultado["success"] is False

    con_etapa = [r for r in caplog.records if getattr(r, "pipeline_stage", None) == 9]
    del_runner = [r for r in con_etapa if r.name.endswith("dyndolod_runner")]
    del_servicio = [r for r in con_etapa if not r.name.endswith("dyndolod_runner")]

    assert del_runner, "el runner no reportó el fallo con la etapa; el incidente pierde su causa técnica"
    assert del_servicio, "el servicio no reportó el fallo con la etapa"
    assert {r.tx_id for r in con_etapa} == {42}, (
        "runner y servicio reportaron el mismo incidente con tx_id distintos: "
        f"runner={[r.tx_id for r in del_runner]}, servicio={[r.tx_id for r in del_servicio]}. "
        "COUNT(DISTINCT tx_id) contaría dos incidentes donde hubo uno."
    )
    # La causa técnica que el handler del servicio no reconstruye — el motivo por
    # el que la etapa también sale del runner y no solo de la capa de arriba.
    assert any(getattr(r, "exit_code", None) == 1 for r in del_runner)


@pytest.mark.asyncio
async def test_sin_transaccion_los_registros_llevan_la_clave_tx_id_en_none(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Sin servicio alrededor, la clave sigue estando — valiendo ``None``.

    Contraparte en RUNTIME de `test_todo_registro_de_fallo_del_runner_lleva_tx_id`,
    que es AST y solo prueba que la clave esté escrita. La distinción no es
    teórica: `subprocess_error_extra` seguía la regla "opcional en None se omite",
    así que los dos registros del runner que pasan por ese helper —dos de los
    únicos diez que llevan `pipeline_stage`— perdían la clave entera al correr
    sin transacción, mientras los otros 23 la llevaban como `None`. El ancla AST
    pasaba igual (review Qodo, PR #471, "Correlación rota en runtime").

    Se ejercita SIN `correlacion_de_transaccion` a propósito: es el uso directo
    del runner, el caso que el docstring de `_tx_id` describe como frecuente y
    honesto. `None` significa "no hay transacción acá"; la ausencia de la clave
    significa "este registro no participa del esquema", y son cosas distintas.
    """
    _, runner = _runner_texgen(tmp_path)
    fake = _EjecucionFalsa(return_code=1)

    with caplog.at_level(logging.WARNING), patch.object(runner, "_execute_process", fake):
        await runner.run_dyndolod()

    registros = _records_de_fallo(caplog)
    assert registros, "el fallo por exit code debe dejar registros"

    sin_clave = [f"{r.levelname}:{r.getMessage()[:60]}" for r in registros if not hasattr(r, "tx_id")]
    assert sin_clave == [], (
        f"registros del runner sin la clave tx_id al correr sin transacción: {sin_clave}. "
        "None es el valor honesto para 'sin TX'; omitir la clave es la excepción que un "
        "test tiene que conocer, que es justo lo que el PR #464 decidió no tallar."
    )
    assert all(r.tx_id is None for r in registros)

    con_etapa = [r for r in registros if getattr(r, "pipeline_stage", None) == 9]
    assert len(con_etapa) == 1, "el registro con la etapa es justamente el que perdía la clave"
    assert con_etapa[0].tx_id is None


@pytest.mark.asyncio
async def test_el_log_ausente_no_es_fallo_de_etapa_pero_si_lleva_correlacion(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """La mitad exenta, ejercitada: sin etapa, con `operation_type` y `tx_id`.

    El SOP §2.9 punto 3 declara que un log ausente es advertencia y no fallo, así
    que este registro NO puede inflar un conteo de fallos de la etapa 9 — pero sí
    tiene que poder unirse al incidente si la corrida termina fallando por otra
    razón. Esa es exactamente la diferencia entre "exento" y "sin cubrir", y es
    la que un ancla AST da por buena leyendo el diccionario de exenciones.

    Se ejercita el post-check real: sin `Logs/TexGen_SSE_log.txt` en el dir del
    exe, `_leer_log` emite su warning.
    """
    _, runner = _runner_texgen(tmp_path)
    fake = _EjecucionFalsa(return_code=0)

    with (
        caplog.at_level(logging.WARNING),
        correlacion_de_transaccion(99),
        patch.object(runner, "_execute_process", fake),
    ):
        await runner.run_texgen()

    ausentes = [r for r in _records_de_fallo(caplog) if getattr(r, "operation_type", None) == "dyndolod_log_ausente"]
    assert len(ausentes) == 1, (
        "el post-check sin log debe emitir su registro exento; records vistos = "
        f"{[(r.levelname, getattr(r, 'operation_type', None)) for r in _records_de_fallo(caplog)]}"
    )
    assert ausentes[0].tx_id == 99
    assert not hasattr(ausentes[0], "pipeline_stage"), (
        "el log ausente NO es un fallo de la etapa 9 (SOP §2.9 punto 3): con pipeline_stage "
        "inflaría el conteo de fallos con corridas exitosas cuyo log no se escribió."
    )


@pytest.mark.asyncio
async def test_la_validacion_de_salida_sondea_sin_declarar_fallo_de_etapa(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """`_validar_salida_dyndolod` es sonda en un contexto y gate en el otro.

    Se la llama como sonda rutinaria sobre los DOS candidatos de staging (que el
    primero no tenga artefacto es el caso normal, no un fallo) y como gate del
    servicio vía `validate_dyndolod_output` —donde el fallo lo reporta con etapa
    el `except` del servicio, no ella—. Un registro, dos significados: el SOP §5
    pide ramificar cuando se puede, y acá no se puede sin que la función averigüe
    quién la llamó. Se exime, y esto lo demuestra sobre el camino real en vez de
    confiar en el párrafo del diccionario.
    """
    _, runner = _runner_texgen(tmp_path)

    with caplog.at_level(logging.WARNING), correlacion_de_transaccion(11):
        assert await runner.validate_dyndolod_output(tmp_path / "no_existe") is False

    sondas = [r for r in _records_de_fallo(caplog) if getattr(r, "operation_type", None) is not None]
    assert [r.operation_type for r in sondas] == ["dyndolod_validacion_sin_directorio"]
    assert sondas[0].tx_id == 11
    assert not any(hasattr(r, "pipeline_stage") for r in sondas), (
        "sondear un candidato de staging no es un fallo de la etapa 9: con pipeline_stage, cada "
        "corrida sana de DynDOLOD sumaría un fallo por cada candidato que no tenía el artefacto."
    )


# =============================================================================
# A/B/C — LAS TRES FRONTERAS DEL HANDOFF TEXGEN → DynDOLOD (review de #493)
#
# Las tres cierran la MISMA falla enunciada tres veces: el pipeline derivaba
# *propiedad* de la *ubicación* y *despliegue* del *empaquetado*.
#
#   A. la raíz administrada es un namespace COMPARTIDO por las dos herramientas,
#      así que empaquetarla entera absorbe el artefacto de la otra;
#   B. el staging de TexGen no nacía vacío, así que el gate de frescura sólo
#      probaba que ALGO cambió — nunca que TODO el árbol fuera de esta corrida;
#   C. empaquetar en `mods/` no prueba nada sobre lo que DynDOLOD va a LEER: el
#      deployment soportado es standalone y el binario recibe `-d:<Data físico>`.
# =============================================================================


@pytest.mark.asyncio
async def test_pipeline_empaqueta_el_root_exclusivo_de_dyndolod_sin_absorber_texgen(
    tmp_path: pathlib.Path,
) -> None:
    """P2.1: con subroots HERMANOS, empaquetar el root exclusivo de DynDOLOD no
    absorbe el artefacto de TexGen (que vive en su propio root).

    Antes de PR-2 la raíz era compartida por ambos ``-o:``, así que empaquetarla
    entera copiaba ``root/textures`` —el artefacto de TexGen— dentro de "DynDOLOD
    Output". Ahora el root de TexGen es un hermano, no un hijo del de DynDOLOD:
    la contaminación es estructuralmente imposible.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.texgen_root is not None and config.dyndolod_root is not None
    # Corrida ANTERIOR de TexGen: su artefacto vive bajo SU root, no bajo el de
    # DynDOLOD.
    _escribir_salida(config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME, "texgen.dds", b"texturas de TexGen")

    fake = _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(
            tmp_path, "DynDOLOD", lambda: _escribir_salida(config.dyndolod_root, "DynDOLOD.esp", b"esp de esta corrida")
        ),
    )
    with patch.object(runner, "_execute_process", fake):
        result = await runner.run_full_pipeline(run_texgen=False)

    mod_dyndolod = config.mo2_mods_path / DynDOLODRunner.DYNDOLLOD_MOD_NAME
    assert result.success is True
    assert mod_dyndolod.exists()
    assert not (mod_dyndolod / DynDOLODRunner.TEXGEN_OUTPUT_NAME).exists(), (
        "el mod de DynDOLOD absorbió el artefacto de TexGen: los subroots dejaron de ser hermanos"
    )


@pytest.mark.asyncio
async def test_la_familia_no_es_empaquetable_aunque_no_haya_textures(tmp_path: pathlib.Path) -> None:
    """A (ancla de política P2.1): la FAMILIA ``<external>/DynDOLOD`` es namespace,
    no unidad empaquetable.

    Un filtro por nombre dejaría pasar cualquier hijo ajeno de la familia. Lo que
    no es empaquetable es el DIRECTORIO de familia —sus hijos pueden pertenecer a
    cualquiera de las dos herramientas—; los subroots de herramienta sí son
    unidades propias. Ninguna corrida produce la familia como ``-o:``, así que el
    guard se ejercita directo.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODValidationError

    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    family = config.output_layout.family_root
    # Residuo ajeno, sin `DynDOLOD.esp` (la existencia no es la que decide: la
    # familia nunca es empaquetable, poblada o no).
    _escribir_salida(family / "residuo.ajeno", "x.dds", b"corrida anterior")

    with pytest.raises(DynDOLODValidationError, match="FAMILIA"):
        await runner._package_output_as_mod(family, DynDOLODRunner.DYNDOLLOD_MOD_NAME)

    assert not (config.mo2_mods_path / DynDOLODRunner.DYNDOLLOD_MOD_NAME).exists()


@pytest.mark.asyncio
async def test_el_staging_de_texgen_no_hereda_archivos_de_una_corrida_anterior(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """B: el staging de TexGen nace VACÍO, así que el mod sólo lleva esta corrida.

    El gate de frescura no alcanzaba para probarlo (y PR-3 lo retiró): con
    ``old.dds`` de una corrida anterior y ``new.dds`` de ésta, la firma agregada
    del árbol CAMBIABA igual y el empaquetado copiaba los dos. La propiedad se
    prueba apartando el staging previo ANTES de lanzar, no midiendo el delta
    después.
    """
    config, runner = _runner_texgen(tmp_path)
    data_dir = config.data_dir
    assert data_dir is not None and config.output_layout is not None
    data_dir.mkdir()
    texgen_staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    dyndolod_staging = config.dyndolod_root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME
    _escribir_salida(texgen_staging, "old.dds", b"corrida anterior")
    service._runner = runner

    def _salidas() -> None:
        _escribir_salida(texgen_staging, "new.dds", b"corrida actual")
        _escribir_salida(dyndolod_staging, "DynDOLOD.esp", b"esp de esta corrida")
        # El operador tiene su árbol de mods materializado: lo que TexGen acaba de
        # generar es visible en el `Data` físico que DynDOLOD va a abrir.
        _mirror_a_data(texgen_staging, data_dir)
        _apendear_log(tmp_path, "TexGen", _log_completo("TexGen"))
        _apendear_log(tmp_path, "DynDOLOD", _log_completo("DynDOLOD"))

    fake = _EjecucionFalsa(return_code=0, al_ejecutar=_salidas)
    with patch.object(runner, "_execute_process", fake):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    mod_texgen = config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME
    assert result["success"] is True, result.get("errors")
    assert (mod_texgen / "textures" / "new.dds").read_bytes() == b"corrida actual"
    assert not (mod_texgen / "textures" / "old.dds").exists(), (
        "el mod de TexGen heredó un archivo que ESTA corrida no generó"
    )


@pytest.mark.asyncio
async def test_el_staging_previo_de_texgen_se_restaura_byte_a_byte_si_texgen_falla(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """B-rollback: apartar el staging previo obliga a poder devolverlo EXACTO."""
    config, runner = _runner_texgen(tmp_path)
    assert config.data_dir is not None and config.output_layout is not None
    config.data_dir.mkdir()
    texgen_staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    _escribir_salida(texgen_staging, "old.dds", b"BYTES-EXACTOS-DE-LA-CORRIDA-ANTERIOR")
    service._runner = runner

    def _parcial_y_muere() -> None:
        _escribir_salida(texgen_staging, "parcial.dds", b"a medias")

    creados: list[object] = []
    _real_dr = sky_claw.local.tools.dyndolod_service.DirectoryRollback

    def _registrar(*args: object, **kwargs: object) -> object:
        dr = _real_dr(*args, **kwargs)
        creados.append(dr)
        return dr

    fake = _EjecucionFalsa(return_code=1, al_ejecutar=_parcial_y_muere)
    with (
        patch.object(runner, "_execute_process", fake),
        patch.object(sky_claw.local.tools.dyndolod_service, "DirectoryRollback", _registrar),
    ):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is False
    assert (texgen_staging / "old.dds").read_bytes() == b"BYTES-EXACTOS-DE-LA-CORRIDA-ANTERIOR"
    assert not (texgen_staging / "parcial.dds").exists()
    assert not list(config.texgen_root.glob(f"{DynDOLODRunner.TEXGEN_OUTPUT_NAME}.rollback-*"))
    # P2.2: el move-aside protege el root COMPLETO de la herramienta, no su
    # subdirectorio de artefacto (`root/textures`).
    del_staging = [dr for dr in creados if getattr(dr, "target", None) == config.texgen_root]
    assert del_staging, "el root de TexGen no quedó bajo un DirectoryRollback"
    assert all(dr.rollback_completed for dr in del_staging)


@pytest.mark.asyncio
async def test_sin_staging_previo_un_texgen_fallido_no_deja_residuo(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """B-rollback, primer run: sin estado previo, el parcial no puede sobrevivir.

    Es la otra mitad del contrato del move-aside: cuando no había nada que
    apartar, "restaurar" significa que el directorio vuelva a NO existir.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.data_dir is not None and config.output_layout is not None
    config.data_dir.mkdir()
    texgen_staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    service._runner = runner

    fake = _EjecucionFalsa(
        return_code=1,
        al_ejecutar=lambda: _escribir_salida(texgen_staging, "parcial.dds", b"a medias"),
    )
    with patch.object(runner, "_execute_process", fake):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is False
    assert not texgen_staging.exists(), "el parcial de un primer run fallido quedó en disco"
    assert not list(config.texgen_root.glob(f"{DynDOLODRunner.TEXGEN_OUTPUT_NAME}.rollback-*"))


def _pipeline_texgen_visible(
    tmp_path: pathlib.Path,
    *,
    materializar: Callable[[pathlib.Path, pathlib.Path], None] | None,
) -> tuple[DynDOLODConfig, DynDOLODRunner, AsyncMock]:
    """Runner con TexGen real y DynDOLOD mockeado, para gatear el spawn.

    ``materializar`` decide qué ve el `Data` FÍSICO que DynDOLOD recibe por
    ``-d:``; ``None`` modela el rig sin materializar, que es el caso que el
    deployment standalone vuelve silencioso.

    **Alcance: oráculo del VALIDADOR, no del camino productivo (F2 del review de
    #493).** ``materializar`` corre DENTRO del TexGen falso, o sea que modela una
    herramienta que escribe en ``Data`` mientras corre — y eso NO existe en
    producción: TexGen real escribe sólo en su ``-o:``, y entre el empaquetado y
    el gate no hay ningún actor que copie a ``Data``. Estos tests prueban que el
    validador acepta lo idéntico y rechaza lo rancio; NO prueban que el pipeline
    pueda alcanzar el estado PASS por sí mismo. La continuación REAL —artefacto
    preservado, despliegue del operador, verificación contra ``Data``— la cubre la
    familia F1 del final del módulo (``test_la_continuacion_usa_el_mod_preservado_
    sin_regenerar_texgen`` y sus hermanos stale/corrupt).
    """
    config, runner = _runner_texgen(tmp_path)
    data_dir = config.data_dir
    assert data_dir is not None and config.output_layout is not None
    data_dir.mkdir()
    texgen_staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    dyndolod_staging = config.dyndolod_root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME

    def _salida_texgen() -> None:
        _escribir_salida(texgen_staging, "a.dds", b"CURRENT!")
        _escribir_salida(texgen_staging / "sub", "b.dds", b"CURRENT-SUB")
        if materializar is not None:
            materializar(texgen_staging, data_dir)

    fake = _EjecucionFalsa(return_code=0, al_ejecutar=_corrida_que_completa(tmp_path, "TexGen", _salida_texgen))

    async def _dyndolod_ok(**_kwargs: object) -> ToolExecutionResult:
        _escribir_salida(dyndolod_staging, "DynDOLOD.esp", b"esp")
        return ToolExecutionResult(True, "DynDOLOD", 0, "", "", output_path=dyndolod_staging)

    run_dyndolod = AsyncMock(side_effect=_dyndolod_ok)
    patch.object(runner, "_execute_process", fake).start()
    patch.object(runner, "run_dyndolod", run_dyndolod).start()
    return config, runner, run_dyndolod


@pytest.mark.asyncio
async def test_no_se_lanza_dyndolod_si_texgen_no_es_visible_en_data(tmp_path: pathlib.Path) -> None:
    """C: empaquetar en ``mods/`` NO es visibilidad, y sin visibilidad no hay spawn.

    Sky-Claw corre standalone: no hereda la USVFS de MO2 y lanza DynDOLOD con
    ``create_subprocess_exec`` contra ``-d:<Data físico>``. Un mod bajo
    ``mo2/mods/`` es invisible ahí salvo que el operador lo haya materializado.
    Sin ese gate, DynDOLOD corría 30+ min generando LODs contra texturas que
    nunca vio y el pipeline salía verde.
    """
    config, runner, run_dyndolod = _pipeline_texgen_visible(tmp_path, materializar=None)
    try:
        result = await runner.run_full_pipeline(run_texgen=True)
    finally:
        patch.stopall()

    mod_texgen = config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME
    assert (mod_texgen / "textures" / "a.dds").exists(), "TexGen sí se generó y se empaquetó"
    run_dyndolod.assert_not_awaited()
    assert result.success is False
    # El corte por visibilidad es el ÚNICO que sube needs_deployment: el mod
    # empaquetado existe y lo único pendiente es que el operador lo materialice.
    assert result.needs_deployment is True


@pytest.mark.asyncio
async def test_el_validador_deja_pasar_cuando_data_tiene_los_mismos_bytes(tmp_path: pathlib.Path) -> None:
    """C-positive (**validator-positive**, no E2E): bytes idénticos ⇒ el gate deja pasar.

    Mata la mutación "el gate siempre falla". El actor que materializa acá es
    sintético —ver el alcance en ``_pipeline_texgen_visible``—, así que este test
    NO afirma nada sobre cómo llega producción a ese estado.
    """
    config, runner, run_dyndolod = _pipeline_texgen_visible(tmp_path, materializar=_mirror_a_data)
    try:
        result = await runner.run_full_pipeline(run_texgen=True)
    finally:
        patch.stopall()

    data_dir = config.data_dir
    assert data_dir is not None
    assert (data_dir / "textures" / "sub" / "b.dds").read_bytes() == b"CURRENT-SUB"
    run_dyndolod.assert_awaited_once()
    assert result.success is True, result.errors


@pytest.mark.asyncio
async def test_no_se_lanza_dyndolod_si_data_tiene_una_version_vieja_de_texgen(tmp_path: pathlib.Path) -> None:
    """C-stale: "existe en Data" no es "es LO QUE ESTA CORRIDA generó".

    El despliegue rancio de una corrida anterior tiene el nombre correcto, el
    tamaño correcto y bytes distintos. Un gate por ``exists()`` —o por tamaño—
    lo da por visible, y es el finding B repetido una capa más arriba.
    """

    def _materializar_viejo(staging: pathlib.Path, data_dir: pathlib.Path) -> None:
        _escribir_salida(data_dir / staging.name, "a.dds", b"OLDBYTE!")  # mismo largo que CURRENT!
        _escribir_salida(data_dir / staging.name / "sub", "b.dds", b"CURRENT-SUB")

    _config, runner, run_dyndolod = _pipeline_texgen_visible(tmp_path, materializar=_materializar_viejo)
    try:
        result = await runner.run_full_pipeline(run_texgen=True)
    finally:
        patch.stopall()

    run_dyndolod.assert_not_awaited()
    assert result.success is False


# =============================================================================
# FAIL-STOP: la etapa TexGen rota no autoriza el spawn de DynDOLOD
#
# El gate C (visibilidad) era la ÚNICA cosa que cortaba antes del spawn. Un
# TexGen que falló —por proceso, por excepción, sin salida atribuible o con su
# empaquetado roto— dejaba `handoff_verificado` en True y DynDOLOD arrancaba
# igual: 30+ min de corrida y un "DynDOLOD Output" recién empaquetado que el
# rollback del servicio revierte, porque la fórmula de `success` ya exigía
# `texgen_mod_path`. El corte es ANTES de `run_dyndolod`, no después.
# =============================================================================


@pytest.mark.asyncio
async def test_texgen_fallido_no_lanza_dyndolod(tmp_path: pathlib.Path) -> None:
    """T1: TexGen reporta `success=False` → DynDOLOD NO se lanza."""
    config, runner = _runner_texgen(tmp_path)
    texgen_result = ToolExecutionResult(False, "TexGen", 1, "", "", errors=["exit 1"])
    run_dyndolod = AsyncMock()
    with (
        patch.object(runner, "run_texgen", AsyncMock(return_value=texgen_result)),
        patch.object(runner, "run_dyndolod", run_dyndolod),
    ):
        result = await runner.run_full_pipeline(run_texgen=True)

    run_dyndolod.assert_not_awaited()
    assert result.success is False
    assert result.dyndolod_result is None, "DynDOLOD no corrió: no hay resultado que emitir"
    # Un fallo de proceso NO es "falta desplegar": nada válido se generó.
    assert result.needs_deployment is False


@pytest.mark.asyncio
async def test_texgen_excepcion_no_lanza_dyndolod(tmp_path: pathlib.Path) -> None:
    """T2: `run_texgen` lanza `DynDOLODExecutionError` → DynDOLOD NO se lanza."""
    config, runner = _runner_texgen(tmp_path)
    run_dyndolod = AsyncMock()
    with (
        patch.object(runner, "run_texgen", AsyncMock(side_effect=DynDOLODExecutionError("boom"))),
        patch.object(runner, "run_dyndolod", run_dyndolod),
    ):
        result = await runner.run_full_pipeline(run_texgen=True)

    run_dyndolod.assert_not_awaited()
    assert result.success is False
    assert result.dyndolod_result is None
    assert result.needs_deployment is False
    assert any("TexGen execution failed" in e for e in result.errors), result.errors


@pytest.mark.asyncio
async def test_texgen_exitoso_sin_output_atribuible_no_lanza_dyndolod(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T3: `success=True` sin `output_path` es un éxito inconsistente — fail-closed.

    Sin la ruta de su salida no hay nada que empaquetar ni cuya visibilidad
    verificar: `success=True` no puede leerse como "la etapa quedó apta" si el
    output contractual no existe.

    La RAZÓN del corte es parte del contrato, no decoración: el empaquetado ni
    siquiera se intentó, así que el log del gate tiene que decir que la salida
    no es atribuible — afirmar "el empaquetado falló" (lo que diría si el
    chequeo de output_path no existiera) es el mensaje falso que esta familia de
    gates vino a eliminar.
    """
    config, runner = _runner_texgen(tmp_path)
    texgen_result = ToolExecutionResult(True, "TexGen", 0, "", "", output_path=None)
    run_dyndolod = AsyncMock()
    with (
        caplog.at_level(logging.WARNING),
        patch.object(runner, "run_texgen", AsyncMock(return_value=texgen_result)),
        patch.object(runner, "run_dyndolod", run_dyndolod),
    ):
        result = await runner.run_full_pipeline(run_texgen=True)

    run_dyndolod.assert_not_awaited()
    assert result.success is False
    assert result.dyndolod_result is None
    assert result.needs_deployment is False
    assert result.texgen_mod_path is None
    # Accionable: el error tiene que nombrar el output faltante, no un genérico.
    assert any("output_path" in e for e in result.errors), result.errors
    # El log del gate nombra la causa real (salida no atribuible), no la falsa
    # (empaquetado fallido, que nunca ocurrió).
    gates: list[logging.LogRecord] = [r for r in _records_de_fallo(caplog) if "DynDOLOD no se lanza" in r.getMessage()]
    assert gates, "el corte del pipeline no emitió el registro del gate"
    assert "salida atribuible" in gates[0].getMessage(), (
        f"la razón del gate es falsa: {gates[0].getMessage()!r} — el empaquetado nunca se intentó"
    )


@pytest.mark.asyncio
async def test_fallo_de_texgen_no_toca_el_output_de_dyndolod(tmp_path: pathlib.Path) -> None:
    """T-efectos: tras un fallo de TexGen, `mods/` queda EXACTAMENTE como estaba.

    No se lanza DynDOLOD, no se intenta empaquetar su salida, no aparece un
    "DynDOLOD Output" nuevo y una trampa preexistente no cambia un byte.
    """
    config, runner = _runner_texgen(tmp_path)
    mod_dyndolod = config.mo2_mods_path / DynDOLODRunner.DYNDOLLOD_MOD_NAME
    _escribir_salida(mod_dyndolod, "preexistente.esp", b"BYTES-DE-UNA-CORRIDA-ANTERIOR")

    empaquetados: list[str] = []

    async def _empaquetar(
        output_path: pathlib.Path,
        mod_name: str,
        *,
        preservar_directorio_raiz: bool = False,
        veto_de_rollback: Callable[[], bool] | None = None,
    ) -> pathlib.Path:
        del output_path, preservar_directorio_raiz
        empaquetados.append(mod_name)
        return config.mo2_mods_path / mod_name

    texgen_result = ToolExecutionResult(False, "TexGen", 1, "", "", errors=["exit 1"])
    run_dyndolod = AsyncMock()
    with (
        patch.object(runner, "run_texgen", AsyncMock(return_value=texgen_result)),
        patch.object(runner, "run_dyndolod", run_dyndolod),
        patch.object(runner, "_package_output_as_mod", _empaquetar),
    ):
        result = await runner.run_full_pipeline(run_texgen=True)

    run_dyndolod.assert_not_awaited()
    assert empaquetados == [], "no se puede intentar empaquetar la salida de una corrida que no ocurrió"
    assert (mod_dyndolod / "preexistente.esp").read_bytes() == b"BYTES-DE-UNA-CORRIDA-ANTERIOR"
    assert sorted(p.name for p in config.mo2_mods_path.iterdir()) == [DynDOLODRunner.DYNDOLLOD_MOD_NAME], (
        "no aparece un 'DynDOLOD Output' nuevo ni ningún otro mod tras el corte"
    )
    assert result.success is False
    assert result.dyndolod_result is None


@pytest.mark.asyncio
async def test_run_texgen_false_sin_output_preservado_lanza_dyndolod(tmp_path: pathlib.Path) -> None:
    """T7: el uso legítimo preexistente —DynDOLOD sin TexGen nuevo— no se rompe.

    Sin un "TexGen Output" administrado por Sky-Claw no hay salida cuya
    visibilidad afirmar, y el camino de Resume/sin-TexGen conserva su contrato.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.data_dir is not None
    config.data_dir.mkdir()
    assert not (config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME).exists()
    dyndolod_staging = config.dyndolod_root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME

    async def _dyndolod_ok(**_kw: object) -> ToolExecutionResult:
        _escribir_salida(dyndolod_staging, "DynDOLOD.esp", b"esp")
        return ToolExecutionResult(True, "DynDOLOD", 0, "", "", output_path=dyndolod_staging)

    run_dyndolod = AsyncMock(side_effect=_dyndolod_ok)
    with patch.object(runner, "run_dyndolod", run_dyndolod):
        result = await runner.run_full_pipeline(run_texgen=False)

    run_dyndolod.assert_awaited_once()
    assert result.success is True, result.errors
    assert result.dyndolod_mod_path is not None


@pytest.mark.asyncio
async def test_run_texgen_false_con_output_preservado_no_visible_no_lanza_dyndolod(
    tmp_path: pathlib.Path,
) -> None:
    """T8: la continuación con un despliegue pendiente corta antes del spawn.

    El mod preservado existe pero el `Data` no lo tiene: el gate de visibilidad
    del camino de Resume sigue siendo el único `needs_deployment=True`.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.data_dir is not None
    config.data_dir.mkdir()
    mod_texgen = config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME
    _escribir_salida(mod_texgen / DynDOLODRunner.TEXGEN_OUTPUT_NAME, "a.dds", b"PRESERVADO")

    run_dyndolod = AsyncMock()
    with patch.object(runner, "run_dyndolod", run_dyndolod):
        result = await runner.run_full_pipeline(run_texgen=False)

    run_dyndolod.assert_not_awaited()
    assert result.success is False
    assert result.dyndolod_result is None
    assert result.needs_deployment is True


# =============================================================================
# POLICY ENUMERABLE DEL GATE DE SPAWN (Finding P1)
# =============================================================================


def test_dyndolod_spawn_policy_congela_la_familia_completa() -> None:
    """La policy de prerrequisitos de TexGen para DynDOLOD está congelada por igualdad exacta."""
    from sky_claw.local.tools.dyndolod_runner import (
        DYNDOLOD_SPAWN_POLICY,
        DYNDOLOD_TEXGEN_GATE_POLICY,
    )

    conceptos_esperados = {
        "texgen_success",
        "attributable_output",
        "packaging_success",
        "visibility_success",
    }
    assert set(DYNDOLOD_TEXGEN_GATE_POLICY.keys()) == conceptos_esperados
    assert set(DYNDOLOD_SPAWN_POLICY.keys()) == conceptos_esperados
    assert tuple(DYNDOLOD_TEXGEN_GATE_POLICY.keys()) == (
        "texgen_success",
        "attributable_output",
        "packaging_success",
        "visibility_success",
    )


@pytest.mark.parametrize(
    ("requisito_fallido", "esperado_en_bloqueo"),
    [
        ("texgen_success", "TexGen no completó su corrida con éxito"),
        ("attributable_output", "salida atribuible"),
        ("packaging_success", "empaquetado"),
        ("visibility_success", "no es visible"),
    ],
)
def test_gate_texgen_falla_si_un_solo_requisito_falla(
    requisito_fallido: str,
    esperado_en_bloqueo: str,
) -> None:
    """Para CADA requisito: si sólo ese requisito falla → DynDOLOD queda bloqueado."""
    from sky_claw.local.tools.dyndolod_runner import TexGenGateState, evaluar_gate_texgen

    texgen_result = ToolExecutionResult(
        success=requisito_fallido != "texgen_success",
        tool_name="TexGen",
        return_code=0 if requisito_fallido != "texgen_success" else 1,
        stdout="",
        stderr="",
        output_path=pathlib.Path("/tmp/texgen_out") if requisito_fallido != "attributable_output" else None,
    )
    texgen_mod_path = pathlib.Path("/tmp/mods/TexGen Output") if requisito_fallido != "packaging_success" else None
    handoff_verificado = requisito_fallido != "visibility_success"
    data_dir = pathlib.Path("/tmp/data")

    state = TexGenGateState(
        texgen_result=texgen_result,
        texgen_mod_path=texgen_mod_path,
        handoff_verificado=handoff_verificado,
        data_dir=data_dir,
        texgen_mod_name="TexGen Output",
    )
    bloqueado = evaluar_gate_texgen(state)
    assert bloqueado is not None
    assert esperado_en_bloqueo in bloqueado


def test_gate_texgen_autoriza_cuando_todos_los_requisitos_son_validos() -> None:
    """Todos los requisitos válidos → DynDOLOD puede ejecutarse."""
    from sky_claw.local.tools.dyndolod_runner import TexGenGateState, evaluar_gate_texgen

    state = TexGenGateState(
        texgen_result=ToolExecutionResult(True, "TexGen", 0, "", "", output_path=pathlib.Path("/tmp/out")),
        texgen_mod_path=pathlib.Path("/tmp/mods/TexGen Output"),
        handoff_verificado=True,
        data_dir=pathlib.Path("/tmp/data"),
        texgen_mod_name="TexGen Output",
    )
    assert evaluar_gate_texgen(state) is None


@pytest.mark.asyncio
async def test_data_dir_none_no_lanza_dyndolod_y_reporta_falta_de_data(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """data_dir=None → DynDOLOD no se lanza, el log identifica falta de Data y no contiene 'visible en None'."""
    config, runner = _runner_texgen(tmp_path)
    object.__setattr__(config, "data_dir", None)
    runner._config = config

    texgen_staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    _escribir_salida(texgen_staging, "a.dds", b"TEXTURA")

    async def _texgen_ok(**_kw: object) -> ToolExecutionResult:
        return ToolExecutionResult(True, "TexGen", 0, "", "", output_path=texgen_staging)

    run_dyndolod = AsyncMock()
    with (
        caplog.at_level(logging.WARNING),
        patch.object(runner, "run_texgen", AsyncMock(side_effect=_texgen_ok)),
        patch.object(runner, "run_dyndolod", run_dyndolod),
    ):
        result = await runner.run_full_pipeline(run_texgen=True)

    run_dyndolod.assert_not_awaited()
    assert result.success is False
    assert result.dyndolod_result is None
    assert result.needs_deployment is False

    # El mensaje del gate identifica falta de Data y NO dice "visible en None"
    gates = [r.getMessage() for r in caplog.records if "DynDOLOD no se lanza" in r.getMessage()]
    assert gates, "no se emitió el registro del gate de spawn"
    gate_msg = gates[0]
    assert "visible en None" not in gate_msg
    assert "Data" in gate_msg
    assert any("Data" in e for e in result.errors)


@pytest.mark.asyncio
async def test_texgen_fallido_con_errors_vacios_agrega_causa_del_gate(
    tmp_path: pathlib.Path,
) -> None:
    """texgen_result.success=False con errors=[] → result.errors recibe la causa del gate (evita 'Unknown error')."""
    config, runner = _runner_texgen(tmp_path)
    texgen_result = ToolExecutionResult(False, "TexGen", 1, "", "", errors=[])
    run_dyndolod = AsyncMock()
    with (
        patch.object(runner, "run_texgen", AsyncMock(return_value=texgen_result)),
        patch.object(runner, "run_dyndolod", run_dyndolod),
    ):
        result = await runner.run_full_pipeline(run_texgen=True)

    run_dyndolod.assert_not_awaited()
    assert result.success is False
    assert result.dyndolod_result is None
    assert len(result.errors) > 0, "result.errors no debe quedar vacío"
    assert any("TexGen no completó" in e for e in result.errors), result.errors
    assert "Unknown error" not in "; ".join(result.errors)


@pytest.mark.asyncio
async def test_texgen_fallido_con_errors_existentes_conserva_errors_sin_duplicar(
    tmp_path: pathlib.Path,
) -> None:
    """texgen_result.success=False con errors existentes → conserva errors específicos sin duplicar ni reemplazar."""
    config, runner = _runner_texgen(tmp_path)
    texgen_result = ToolExecutionResult(False, "TexGen", 1, "", "", errors=["TexGen crashed with SIGSEGV"])
    run_dyndolod = AsyncMock()
    with (
        patch.object(runner, "run_texgen", AsyncMock(return_value=texgen_result)),
        patch.object(runner, "run_dyndolod", run_dyndolod),
    ):
        result = await runner.run_full_pipeline(run_texgen=True)

    run_dyndolod.assert_not_awaited()
    assert result.success is False
    assert result.errors == ["TexGen crashed with SIGSEGV"]


# =============================================================================
# F1 — HANDOFF "NEEDS DEPLOYMENT" (review de #493)
#
# El gate C corta bien, pero el rollback borraba la salida que el propio mensaje
# de error manda materializar: con `create_snapshot=True` —el default de la GUI,
# y el único valor que esa superficie puede producir— el operador quedaba sin
# nada que desplegar y el reintento regeneraba lo mismo para volver a fallar.
# Estos tests fijan la preservación selectiva y su continuación.
# =============================================================================


def _pipeline_con_texgen_current(
    tmp_path: pathlib.Path,
    service: DynDOLODPipelineService,
) -> tuple[DynDOLODConfig, DynDOLODRunner, pathlib.Path, pathlib.Path]:
    """Runner con TexGen que genera CURRENT y un ``Data`` que NO lo tiene."""
    config, runner = _runner_texgen(tmp_path)
    assert config.data_dir is not None and config.output_layout is not None
    config.data_dir.mkdir()
    service._runner = runner
    staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    mod_texgen = config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME
    return config, runner, staging, mod_texgen


def _texgen_que_genera_current(
    tmp_path: pathlib.Path,
    staging: pathlib.Path,
    *,
    marca: str = "1",
) -> _EjecucionFalsa:
    def _salida() -> None:
        _escribir_salida(staging, "a.dds", b"CURRENT!")
        _escribir_salida(staging / "sub", "b.dds", b"CURRENT-SUB")

    return _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(
            tmp_path, "TexGen", _salida, log=_log_completo("TexGen", extra=f"[{marca}]\n")
        ),
    )


@pytest.mark.asyncio
async def test_el_mod_de_texgen_sobrevive_al_fallo_de_visibilidad(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """T-F1: con el DEFAULT de la GUI, CURRENT queda desplegable.

    El corte por visibilidad no es un fallo de herramienta: TexGen corrió, su
    veredicto pasó y su mod quedó empaquetado. Revertirlo junto al resto borraba
    exactamente el artefacto que hay que materializar para poder continuar, y el
    reintento —regenerando lo mismo— volvía a fallar. El staging CRUDO, en
    cambio, sigue revirtiendo: su move-aside es la precondición de B, no una
    comodidad de rollback.
    """
    config, runner, staging, mod_texgen = _pipeline_con_texgen_current(tmp_path, service)
    run_dyndolod = AsyncMock()

    with (
        patch.object(runner, "_execute_process", _texgen_que_genera_current(tmp_path, staging)),
        patch.object(runner, "run_dyndolod", run_dyndolod),
    ):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is False
    assert (mod_texgen / "textures" / "a.dds").read_bytes() == b"CURRENT!"
    assert (mod_texgen / "textures" / "sub" / "b.dds").read_bytes() == b"CURRENT-SUB"
    assert not (staging / "a.dds").exists(), "el staging crudo tiene que revertir igual"
    run_dyndolod.assert_not_awaited()
    assert result["needs_deployment"] is True
    assert result["dyndolod_started"] is False
    assert result["texgen_mod_path"] == str(mod_texgen)


@pytest.mark.asyncio
async def test_el_mod_preservado_es_current_y_no_el_previo(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """T-F1-previo: lo que hay que desplegar es lo que ESTA corrida generó.

    Restaurar el mod anterior sería peor que borrarlo: le devuelve al operador un
    artefacto que parece válido y que no es el que DynDOLOD necesita. El gate
    exige igualdad de bytes justamente porque un despliegue rancio tiene el nombre
    y el tamaño correctos.
    """
    config, runner, staging, mod_texgen = _pipeline_con_texgen_current(tmp_path, service)
    _escribir_salida(mod_texgen / "textures", "a.dds", b"PREVIO!!")

    with (
        patch.object(runner, "_execute_process", _texgen_que_genera_current(tmp_path, staging)),
        patch.object(runner, "run_dyndolod", AsyncMock()),
    ):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is False
    assert (mod_texgen / "textures" / "a.dds").read_bytes() == b"CURRENT!"
    assert (mod_texgen / "textures" / "sub" / "b.dds").read_bytes() == b"CURRENT-SUB"


@pytest.mark.asyncio
async def test_sin_mod_previo_el_primer_run_igual_deja_current_desplegable(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """T-F1-first-run: sin estado previo, "restaurar" era dejar al operador sin nada."""
    config, runner, staging, mod_texgen = _pipeline_con_texgen_current(tmp_path, service)
    assert not mod_texgen.exists()

    with (
        patch.object(runner, "_execute_process", _texgen_que_genera_current(tmp_path, staging)),
        patch.object(runner, "run_dyndolod", AsyncMock()),
    ):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is False
    assert (mod_texgen / "textures" / "a.dds").read_bytes() == b"CURRENT!"
    assert not staging.exists(), "el staging crudo del primer run no puede sobrevivir"
    assert not list(config.texgen_root.glob(f"{DynDOLODRunner.TEXGEN_OUTPUT_NAME}.rollback-*"))


@pytest.mark.asyncio
async def test_el_resultado_no_afirma_rollback_total_con_una_mutacion_preservada(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T-F1-journal: el filesystem y el journal cuentan la MISMA historia.

    Si queda una mutación viva en disco, ``rolled_back`` no puede decir que se
    revirtió todo, la TX no puede marcarse ROLLED_BACK, y la preservación tiene
    que estar NOMBRADA. Las tres cosas a la vez o ninguna.

    El registro es parte de la afirmación, no decoración: ``rolled_back=False`` ya
    lo garantizan dos mecanismos independientes (el protector confirmado reporta
    ``rollback_completed=False``, y la cobertura de mutación es incompleta), así
    que un test que sólo mire ese booleano pasa igual aunque la TX pendiente se
    reporte como "rollback INCOMPLETO — revisar backups manualmente". Esa frase
    describe un estado roto, y acá el estado es deliberado: distinguirlos es lo
    único que hace que el operador sepa que tiene un artefacto esperándolo y no
    un desastre que auditar.
    """
    config, runner, staging, mod_texgen = _pipeline_con_texgen_current(tmp_path, service)

    with (
        caplog.at_level(logging.WARNING, logger="SkyClaw.DynDOLODPipelineService"),
        patch.object(runner, "_execute_process", _texgen_que_genera_current(tmp_path, staging)),
        patch.object(runner, "run_dyndolod", AsyncMock()),
    ):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["rolled_back"] is False, "hay una mutación viva: no se revirtió todo"
    service._journal.mark_transaction_rolled_back.assert_not_awaited()
    service._journal.commit_transaction.assert_not_awaited()
    assert result["needs_deployment"] is True
    assert result["texgen_mod_path"] == str(mod_texgen)
    assert (mod_texgen / "textures" / "a.dds").exists()

    preservacion = [r for r in caplog.records if "PRESERVADA a propósito" in r.getMessage()]
    assert preservacion, "la TX pendiente no nombró la mutación que quedó viva"
    assert str(mod_texgen) in preservacion[0].getMessage()
    assert not [r for r in caplog.records if "rollback INCOMPLETO" in r.getMessage()], (
        "una preservación deliberada se reportó como rollback roto"
    )


@pytest.mark.asyncio
async def test_la_continuacion_usa_el_mod_preservado_sin_regenerar_texgen(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """T-F1-resume-positive: desplegado CURRENT, DynDOLOD arranca sin re-correr TexGen.

    La autoridad es el artefacto PRESERVADO, no una regeneración: no se puede
    asumir que un segundo TexGen produzca los mismos bytes, así que el ciclo se
    cierra verificando el mod guardado contra el ``Data`` materializado.
    """
    config, runner, staging, mod_texgen = _pipeline_con_texgen_current(tmp_path, service)
    dyndolod_staging = config.dyndolod_root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME

    with (
        patch.object(runner, "_execute_process", _texgen_que_genera_current(tmp_path, staging)),
        patch.object(runner, "run_dyndolod", AsyncMock()),
    ):
        await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    # Sin esto el test pasaría por la razón equivocada: si la corrida anterior no
    # dejó el mod, no hay nada que materializar, `Data` queda vacío y —sin gate de
    # continuación— DynDOLOD arrancaba igual. Lo que se está probando es que la
    # continuación se apoya en un artefacto REAL, así que su existencia es parte
    # de la afirmación, no del setup.
    assert (mod_texgen / "textures" / "a.dds").read_bytes() == b"CURRENT!"

    # El operador materializa EXACTAMENTE lo preservado.
    _mirror_a_data(mod_texgen / "textures", config.data_dir)
    assert (config.data_dir / "textures" / "sub" / "b.dds").read_bytes() == b"CURRENT-SUB"

    async def _dyndolod_ok(**_kw: object) -> ToolExecutionResult:
        _escribir_salida(dyndolod_staging, "DynDOLOD.esp", b"esp")
        return ToolExecutionResult(True, "DynDOLOD", 0, "", "", output_path=dyndolod_staging)

    run_dyndolod = AsyncMock(side_effect=_dyndolod_ok)
    with patch.object(runner, "run_dyndolod", run_dyndolod):
        result = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    run_dyndolod.assert_awaited_once()
    assert result["success"] is True, result.get("errors")


@pytest.mark.asyncio
async def test_la_continuacion_no_lanza_dyndolod_con_un_despliegue_rancio(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """T-F1-resume-stale: ``Data`` con la versión PREVIA no habilita la continuación."""
    config, runner, staging, mod_texgen = _pipeline_con_texgen_current(tmp_path, service)
    _escribir_salida(mod_texgen / "textures", "a.dds", b"CURRENT!")
    _escribir_salida(mod_texgen / "textures" / "sub", "b.dds", b"CURRENT-SUB")
    _escribir_salida(config.data_dir / "textures", "a.dds", b"PREVIO!!")

    run_dyndolod = AsyncMock()
    with patch.object(runner, "run_dyndolod", run_dyndolod):
        result = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    run_dyndolod.assert_not_awaited()
    assert result["success"] is False
    assert result["needs_deployment"] is True


@pytest.mark.asyncio
async def test_la_continuacion_no_lanza_dyndolod_con_bytes_distintos_del_mismo_tamano(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """T-F1-resume-corrupt: mismo tamaño no es el mismo contenido.

    Es el finding B una capa más arriba: un gate por ``exists()`` —o por tamaño—
    deja pasar un despliegue corrupto o de otra corrida.
    """
    config, runner, staging, mod_texgen = _pipeline_con_texgen_current(tmp_path, service)
    _escribir_salida(mod_texgen / "textures", "a.dds", b"CURRENT!")
    _escribir_salida(config.data_dir / "textures", "a.dds", b"CORRUPTO")  # mismo largo

    run_dyndolod = AsyncMock()
    with patch.object(runner, "run_dyndolod", run_dyndolod):
        result = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    run_dyndolod.assert_not_awaited()
    assert result["success"] is False


@pytest.mark.asyncio
async def test_dyndolod_sin_texgen_output_empaquetado_no_gatea_la_continuacion(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """El uso legítimo preexistente de ``run_texgen=False`` no se rompe.

    "DynDOLOD sin TexGen porque sus texturas ya existen" es un camino soportado
    para quien nunca empaquetó un TexGen Output con Sky-Claw. El gate de
    continuación cuelga de que ESE mod exista, así que este caso pasa igual.
    """
    config, runner, _staging, mod_texgen = _pipeline_con_texgen_current(tmp_path, service)
    dyndolod_staging = config.dyndolod_root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME
    assert not mod_texgen.exists()

    async def _dyndolod_ok(**_kw: object) -> ToolExecutionResult:
        _escribir_salida(dyndolod_staging, "DynDOLOD.esp", b"esp")
        return ToolExecutionResult(True, "DynDOLOD", 0, "", "", output_path=dyndolod_staging)

    run_dyndolod = AsyncMock(side_effect=_dyndolod_ok)
    with patch.object(runner, "run_dyndolod", run_dyndolod):
        result = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    run_dyndolod.assert_awaited_once()
    assert result["success"] is True, result.get("errors")


def test_la_superficie_de_la_gui_toma_el_default_que_preserva() -> None:
    """T-F1-gui: el caso que debe funcionar es el botón, no un payload del agente.

    La GUI llama ``generate_lods`` sin payload (``RITUAL_TOOL_MAP``), así que el
    valor que llega a ``execute`` es el DEFAULT de la firma. Si ese default
    cambiara, los tests de arriba seguirían verdes mientras la superficie real
    del operador vuelve al callejón sin salida: por eso se afirma el default y no
    sólo el comportamiento.
    """
    import inspect

    from sky_claw.app.gui.controllers.ritual_runner import RITUAL_TOOL_MAP

    assert RITUAL_TOOL_MAP["dyndolod"] == "generate_lods"
    firma = inspect.signature(DynDOLODPipelineService.execute)
    assert firma.parameters["create_snapshot"].default is True


# =============================================================================
# P2.2 — ownership fence, born-empty por herramienta, packaging disjunto
#
# T-PR2-04/05/07/08/09/13/14/20/50. La propiedad que cierran, en una línea:
#
#   workspace con ownership VIVO → root exclusivo born-empty → spawn con fence
#   → salida validada y atribuible → packaging disjunto → commit o rollback.
#
# Cada test ejercita el boundary REAL del servicio (no un helper suelto) y
# afirma el filesystem; los dobles son la frontera del proceso externo
# (`_execute_process`), no la lógica bajo prueba.
# =============================================================================


class _OwnershipFake:
    """Lease de ownership controlable: fence P2.2 sin DB de coordinación."""

    def __init__(self) -> None:
        self.lease_lost = False
        self.fences = 0

    async def assert_owned(self, *, verify_db: bool = True) -> None:
        del verify_db
        self.fences += 1
        if self.lease_lost:
            raise LockLeaseLostError("lease de ownership perdida (test)")


class _EjecucionFalsaPorTool:
    """``_execute_process`` falso con rc y callback POR herramienta."""

    def __init__(
        self,
        callbacks: dict[str, Callable[[], None]],
        return_codes: dict[str, int] | None = None,
    ) -> None:
        self._callbacks = callbacks
        self._return_codes = return_codes or {}
        self.tools: list[str] = []

    async def __call__(self, *_args: object, **kwargs: object) -> tuple[str, str, int, float]:
        tool = str(kwargs.get("tool_name"))
        self.tools.append(tool)
        callback = self._callbacks.get(tool)
        if callback is not None:
            callback()
        return "", "", self._return_codes.get(tool, 0), 1.0


def _estado_del_root(root: pathlib.Path) -> tuple[bool, bool, tuple[str, ...]]:
    """``(existe, vacío, entradas)`` — medido en disco, no supuesto."""
    if not root.exists():
        return (False, False, ())
    entradas = tuple(sorted(p.name for p in root.iterdir()))
    return (True, not entradas, entradas)


def _servicio_con_workspace(
    service: DynDOLODPipelineService,
    runner: DynDOLODRunner,
    *,
    ownership: _OwnershipFake | None = None,
) -> pathlib.Path:
    """Cablea runner + workspace coherentes (mismo root) en el service fixture."""
    layout = runner._config.output_layout
    assert layout is not None
    root = runner._config.external_work_root
    assert root is not None
    # La raíz admitida EXISTE por contrato P0 (el binding se publicó ahí); el
    # guard de contención física la exige para poder validar la cadena.
    root.mkdir(parents=True, exist_ok=True)
    service._runner = runner  # type: ignore[attr-defined]
    # Sin ownership explícito, una lease fake VIVA: los tests que no ejercen el
    # fence no deben fallar por "sin lease".
    service._workspace = _workspace_fake(root, ownership=ownership or _OwnershipFake())  # type: ignore[attr-defined]
    # El service de producción cablea el fence del runner en `_ensure_runner`
    # (spawn y packaging); con un runner inyectado hay que reproducir el mismo
    # contrato o los fences de spawn/packaging no existirían en el test.
    object.__setattr__(runner._config, "fence_ownership", service._fence_del_workspace)
    return root


def _reemplazar_por_junction(enlace: pathlib.Path, destino: pathlib.Path) -> None:
    """Reemplaza ``enlace`` (dir real o ausente) por un junction a ``destino``.

    Modela el ataque de la review P1: el binding se resolvió sobre un directorio
    real y, DESPUÉS del boot, ese componente pasa a redirigir a otro árbol.
    """
    from sky_claw.app.security import links as _links

    if _links.path_present(enlace):
        _links.rmtree_link_aware(enlace)
    enlace.parent.mkdir(parents=True, exist_ok=True)
    if (motivo := crear_junction(enlace, destino)) is not None:
        pytest.fail(f"no se pudo crear el junction: {motivo}")


def _backup_con_archivo(layout, prefijo: str, relativo: str) -> bytes | None:
    """Bytes de ``relativo`` dentro del backup move-aside de ``prefijo``, o None."""
    for backup in layout.family_root.glob(f"{prefijo}.rollback-*"):
        candidato = backup / relativo
        if candidato.is_file():
            return candidato.read_bytes()
    return None


@pytest.mark.asyncio
async def test_tp02_04_cada_root_nace_vacio_antes_de_su_spawn(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """T-PR2-04: residuos en ambos roots → move-aside → root vacío ANTES del spawn.

    El sibling nunca se contamina: cada root se aparta a SU backup y se recrea
    vacío. Lo observado se mide DENTRO del spawn de cada herramienta, que es el
    único punto donde la propiedad "born-empty antes de lanzar" es afirmable.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    layout = config.output_layout
    _escribir_salida(layout.texgen_root / "textures", "vieja.dds", b"RESIDUO-TEXGEN")
    _escribir_salida(layout.dyndolod_root, "viejo.esp", b"RESIDUO-DYNDOLOD")
    _servicio_con_workspace(service, runner)

    observado: dict[str, tuple[bool, bool, tuple[str, ...]]] = {}
    backups_en_spawn: dict[str, bytes | None] = {}

    def _spawn_texgen() -> None:
        observado["texgen_root@texgen"] = _estado_del_root(layout.texgen_root)
        observado["dyndolod_root@texgen"] = _estado_del_root(layout.dyndolod_root)
        backups_en_spawn["texgen"] = _backup_con_archivo(layout, "TexGen", "textures/vieja.dds")
        backups_en_spawn["dyndolod_en_backup_texgen"] = _backup_con_archivo(layout, "TexGen", "viejo.esp")
        _escribir_salida(layout.texgen_root / "textures", "a.dds", b"SOLO-TEXGEN")
        _mirror_a_data(layout.texgen_root / "textures", config.data_dir)
        _apendear_log(tmp_path, "TexGen", _log_completo("TexGen"))

    def _spawn_dyndolod() -> None:
        observado["dyndolod_root@dyndolod"] = _estado_del_root(layout.dyndolod_root)
        observado["texgen_root@dyndolod"] = _estado_del_root(layout.texgen_root)
        backups_en_spawn["dyndolod"] = _backup_con_archivo(layout, "DynDOLOD", "viejo.esp")
        _escribir_salida(layout.dyndolod_root, "DynDOLOD.esp", b"esp")
        _apendear_log(tmp_path, "DynDOLOD", _log_completo("DynDOLOD"))

    fake = _EjecucionFalsaPorTool({"TexGen": _spawn_texgen, "DynDOLOD": _spawn_dyndolod})
    creados: list[object] = []
    _real_dr = sky_claw.local.tools.dyndolod_service.DirectoryRollback

    def _registrar(*args: object, **kwargs: object) -> object:
        dr = _real_dr(*args, **kwargs)
        creados.append(dr)
        return dr

    with (
        patch.object(runner, "_execute_process", fake),
        patch.object(sky_claw.local.tools.dyndolod_service, "DirectoryRollback", _registrar),
    ):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is True, result.get("errors")
    assert fake.tools == ["TexGen", "DynDOLOD"]

    # La FAMILIA nunca es target de move-aside: sólo los roots de herramienta.
    targets_de_staging = {dr.target for dr in creados if dr.target in (layout.texgen_root, layout.dyndolod_root)}
    assert layout.family_root not in {dr.target for dr in creados}
    assert targets_de_staging == {layout.texgen_root, layout.dyndolod_root}

    # La precondición de cada spawn: root existe y está VACÍO.
    assert observado["texgen_root@texgen"] == (True, True, ()), observado
    assert observado["dyndolod_root@texgen"] == (True, True, ()), observado
    assert observado["dyndolod_root@dyndolod"] == (True, True, ()), observado
    # TexGen ya escribió en el suyo cuando su turno pasó, y DynDOLOD no lo tocó.
    assert observado["texgen_root@dyndolod"][0] is True
    assert observado["texgen_root@dyndolod"][1] is False

    # El residuo previo viajó al backup de SU root, sin contaminación cruzada.
    assert backups_en_spawn["texgen"] == b"RESIDUO-TEXGEN"
    assert backups_en_spawn["dyndolod"] == b"RESIDUO-DYNDOLOD"
    assert backups_en_spawn["dyndolod_en_backup_texgen"] is None

    # Commit: los backups se descartan y los mods quedan disjuntos.
    assert not list(layout.family_root.glob("*.rollback-*"))
    mod_texgen = config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME
    mod_dyndolod = config.mo2_mods_path / DynDOLODRunner.DYNDOLLOD_MOD_NAME
    assert (mod_texgen / "textures" / "a.dds").read_bytes() == b"SOLO-TEXGEN"
    assert (mod_dyndolod / "DynDOLOD.esp").read_bytes() == b"esp"


@pytest.mark.asyncio
async def test_r0_brokered_1_los_mods_de_salida_apartados_siguen_presentes_vacios_en_cada_spawn(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """R0 brokered 1 (2026-11-22, rig real): el move-aside no puede dejar un mod HABILITADO sin carpeta.

    El servicio aparta ``TexGen Output`` y ``DynDOLOD Output`` antes del pipeline
    (rollback O(1)). Si el move-aside los deja AUSENTES, todo lector que recorra
    los mods habilitados del perfil —la atestación del spawn brokered, el gate de
    efectividad del handoff— falla cerrado con «el mod habilitado … no existe»
    antes de lanzar TexGen: es exactamente lo que pasó en el rig. La propiedad
    del mecanismo: *durante la corrida, todo mod de salida apartado existe como
    carpeta propia VACÍA*. Una capa vacía no aporta archivos al overlay, igual
    que una ausente, pero el perfil sigue coherente para TODOS sus lectores, sin
    exenciones por lector.

    Se mide DENTRO de cada spawn, con la atestación REAL que usa el backend
    brokered sobre un perfil que habilita los dos mods de salida (los dos
    hermanos: TexGen en su spawn y DynDOLOD en el suyo).
    """
    from sky_claw.local.mo2.vfs_attestation import build_attestation_challenge

    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    layout = config.output_layout
    mods = config.mo2_mods_path
    mod_texgen = mods / DynDOLODRunner.TEXGEN_MOD_NAME
    mod_dyndolod = mods / DynDOLODRunner.DYNDOLLOD_MOD_NAME
    # Salida previa en los dos mods (re-corrida de la etapa 9, el caso del rig).
    _escribir_salida(mod_texgen / "textures", "previa.dds", b"TEXGEN-PREVIO")
    _escribir_salida(mod_dyndolod, "DynDOLOD.esp", b"ESP-PREVIO")
    # Un mod con un canario ausente del Data físico, para que la atestación
    # tenga evidencia elegible cuando los mods de salida están vacíos.
    _escribir_salida(mods / "Canario" / "canario", "ok.txt", b"CANARIO")
    perfil = config.mo2_path / "profiles" / "R0"
    perfil.mkdir(parents=True)
    # MO2 escribe el modlist en prioridad DESCENDENTE: DynDOLOD Output arriba.
    (perfil / "modlist.txt").write_text(
        f"+{DynDOLODRunner.DYNDOLLOD_MOD_NAME}\n+{DynDOLODRunner.TEXGEN_MOD_NAME}\n+Canario\n",
        encoding="utf-8",
    )
    _servicio_con_workspace(service, runner)

    def _atestar() -> str:
        challenge = build_attestation_challenge(
            data_root=config.mo2_path,
            mods_dir=mods,
            profile="R0",
            physical_data_dir=config.data_dir,
        )
        return challenge.source_mod

    observado: dict[str, object] = {}

    def _spawn_texgen() -> None:
        observado["texgen@texgen"] = _estado_del_root(mod_texgen)
        observado["dyndolod@texgen"] = _estado_del_root(mod_dyndolod)
        observado["atestacion@texgen"] = _atestar()
        _escribir_salida(layout.texgen_root / "textures", "a.dds", b"SOLO-TEXGEN")
        _mirror_a_data(layout.texgen_root / "textures", config.data_dir)
        _apendear_log(tmp_path, "TexGen", _log_completo("TexGen"))

    def _spawn_dyndolod() -> None:
        observado["dyndolod@dyndolod"] = _estado_del_root(mod_dyndolod)
        observado["atestacion@dyndolod"] = _atestar()
        _escribir_salida(layout.dyndolod_root, "DynDOLOD.esp", b"esp")
        _apendear_log(tmp_path, "DynDOLOD", _log_completo("DynDOLOD"))

    fake = _EjecucionFalsaPorTool({"TexGen": _spawn_texgen, "DynDOLOD": _spawn_dyndolod})
    # El empaquetado tiene su propio move-aside del mod: con la carpeta vacía
    # recreada, apartarla de nuevo dejaría un SEGUNDO backup del mismo mod (vacío)
    # que la recuperación de arranque tendría que desambiguar. Se registra qué
    # backup produjo cada move-aside del empaquetado.
    _real_dr_runner = sky_claw.local.tools.dyndolod_runner.DirectoryRollback
    backups_del_empaquetado: dict[pathlib.Path, pathlib.Path | None] = {}

    class _DirectoryRollbackRegistrado(_real_dr_runner):  # type: ignore[misc, valid-type]
        async def __aenter__(self):  # type: ignore[no-untyped-def]
            resultado = await super().__aenter__()
            backups_del_empaquetado[self.target] = self.backup
            return resultado

    # Y qué mods recreó vacíos el SERVICIO: tienen que ser exactamente los que la
    # recuperación de arranque trata como "nunca vacíos al commitear". Si un mod
    # entra a una lista y no a la otra, un crash deja ese mod sin auto-restore.
    recreados: list[pathlib.Path] = []
    _real_recrear = sky_claw.local.tools.dyndolod_service._recrear_mod_de_salida_vacio

    def _recrear_registrado(mod_dir: pathlib.Path) -> None:
        recreados.append(mod_dir)
        _real_recrear(mod_dir)

    with (
        patch.object(runner, "_execute_process", fake),
        patch.object(sky_claw.local.tools.dyndolod_runner, "DirectoryRollback", _DirectoryRollbackRegistrado),
        patch.object(sky_claw.local.tools.dyndolod_service, "_recrear_mod_de_salida_vacio", _recrear_registrado),
    ):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    from sky_claw.local.tools.rollback_reconciler import PRODUCTOR_DYNDOLOD, construir_productores_de_move_aside

    productor = next(p for p in construir_productores_de_move_aside(mods_dir=mods) if p.nombre == PRODUCTOR_DYNDOLOD)
    assert sorted(recreados) == sorted(productor.destinos_nunca_vacios), (recreados, productor.destinos_nunca_vacios)

    assert result["success"] is True, result.get("errors")
    assert fake.tools == ["TexGen", "DynDOLOD"]
    # Un solo backup por mod: el del servicio. El empaquetado no apartó nada.
    assert backups_del_empaquetado == {mod_texgen: None, mod_dyndolod: None}, backups_del_empaquetado
    # Los dos mods apartados existen VACÍOS en el spawn de TexGen...
    assert observado["texgen@texgen"] == (True, True, ()), observado
    assert observado["dyndolod@texgen"] == (True, True, ()), observado
    # ...y DynDOLOD Output sigue presente vacío en el spawn de DynDOLOD.
    assert observado["dyndolod@dyndolod"] == (True, True, ()), observado
    # La atestación real no falla en ninguno de los dos spawns: una capa vacía no
    # aporta canario, así que gana el único mod con evidencia.
    assert observado["atestacion@texgen"] == "Canario"
    assert observado["atestacion@dyndolod"] == "Canario"
    # Commit: la salida nueva reemplazó a la previa y no quedan backups.
    assert (mod_texgen / "textures" / "a.dds").read_bytes() == b"SOLO-TEXGEN"
    assert not (mod_texgen / "textures" / "previa.dds").exists()
    assert (mod_dyndolod / "DynDOLOD.esp").read_bytes() == b"esp"
    assert not list(mods.glob("*.rollback-*"))


@pytest.mark.asyncio
async def test_r0_brokered_1_un_fallo_restaura_los_mods_de_salida_sobre_la_carpeta_vacia(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """Contracara del anterior: la carpeta vacía recreada no estorba al rollback.

    Si el pipeline falla después del move-aside, cada mod de salida vuelve byte a
    byte a su estado previo, aunque en su lugar haya quedado la carpeta vacía.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    mods = config.mo2_mods_path
    mod_texgen = mods / DynDOLODRunner.TEXGEN_MOD_NAME
    mod_dyndolod = mods / DynDOLODRunner.DYNDOLLOD_MOD_NAME
    _escribir_salida(mod_texgen / "textures", "previa.dds", b"TEXGEN-PREVIO")
    _escribir_salida(mod_dyndolod, "DynDOLOD.esp", b"ESP-PREVIO")
    _servicio_con_workspace(service, runner)

    fake = _EjecucionFalsaPorTool({}, return_codes={"TexGen": 1})
    with patch.object(runner, "_execute_process", fake):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is False
    assert (mod_texgen / "textures" / "previa.dds").read_bytes() == b"TEXGEN-PREVIO"
    assert sorted(p.name for p in mod_texgen.iterdir()) == ["textures"]
    assert (mod_dyndolod / "DynDOLOD.esp").read_bytes() == b"ESP-PREVIO"
    assert sorted(p.name for p in mod_dyndolod.iterdir()) == ["DynDOLOD.esp"]
    assert not list(mods.glob("*.rollback-*"))


@pytest.mark.asyncio
async def test_r0_brokered_1_un_mod_vacio_previo_sin_snapshot_sobrevive_a_un_empaquetado_fallido(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """El empaquetado sólo descarta la carpeta vacía que ESTA corrida recreó (review CodeRabbit, PR #993).

    Con ``create_snapshot=False`` el servicio no aparta nada, así que una carpeta
    vacía de ``TexGen Output`` que ya existía es del operador: si el empaquetado
    falla, ``DirectoryRollback`` tiene que devolverla. Descartarla antes la perdía
    y dejaba el mod habilitado sin carpeta, el mismo estado que este PR corrige.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    layout = config.output_layout
    mod_texgen = config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME
    mod_texgen.mkdir(parents=True)
    _servicio_con_workspace(service, runner)

    def _spawn_texgen() -> None:
        _escribir_salida(layout.texgen_root / "textures", "a.dds", b"SOLO-TEXGEN")
        _apendear_log(tmp_path, "TexGen", _log_completo("TexGen"))

    def _meta_ini_que_falla(*_args: object) -> None:
        raise OSError("disco lleno escribiendo meta.ini")

    fake = _EjecucionFalsaPorTool({"TexGen": _spawn_texgen})
    with (
        patch.object(runner, "_execute_process", fake),
        patch.object(runner, "_generate_meta_ini", _meta_ini_que_falla),
    ):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    assert result["success"] is False
    assert mod_texgen.is_dir(), "la carpeta vacía previa del operador se perdió"
    assert not any(mod_texgen.iterdir())


@pytest.mark.parametrize("tool_que_falla", ["TexGen", "DynDOLOD"])
@pytest.mark.asyncio
async def test_tp02_05_restauracion_byte_exacta_de_los_roots(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
    tool_que_falla: str,
) -> None:
    """T-PR2-05: por CADA herramienta, un fallo restaura sus bytes previos.

    No sólo el mod empaquetado: el root CRUDO de ambas herramientas vuelve al
    estado previo byte a byte, el archivo no-backup de la familia queda intacto
    y no sobrevive ningún ``.rollback-*`` huérfano.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    layout = config.output_layout
    _escribir_salida(layout.texgen_root / "textures", "texgen.dds", b"BYTES-TEXGEN-PREVIOS")
    _escribir_salida(layout.dyndolod_root, "DynDOLOD.esp", b"BYTES-DYNDOLOD-PREVIOS")
    (layout.family_root / "nota.txt").write_bytes(b"NO-TOCAR")
    _servicio_con_workspace(service, runner)

    def _spawn_texgen() -> None:
        _escribir_salida(layout.texgen_root / "textures", "parcial.dds", b"PARCIAL")
        if tool_que_falla == "TexGen":
            return
        _mirror_a_data(layout.texgen_root / "textures", config.data_dir)
        _apendear_log(tmp_path, "TexGen", _log_completo("TexGen"))

    def _spawn_dyndolod() -> None:
        _escribir_salida(layout.dyndolod_root, "DynDOLOD.esp", b"PARCIAL")
        if tool_que_falla == "DynDOLOD":
            return
        _apendear_log(tmp_path, "DynDOLOD", _log_completo("DynDOLOD"))

    fake = _EjecucionFalsaPorTool(
        {"TexGen": _spawn_texgen, "DynDOLOD": _spawn_dyndolod},
        return_codes={tool_que_falla: 1},
    )
    with patch.object(runner, "_execute_process", fake):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is False
    assert (layout.texgen_root / "textures" / "texgen.dds").read_bytes() == b"BYTES-TEXGEN-PREVIOS"
    assert (layout.dyndolod_root / "DynDOLOD.esp").read_bytes() == b"BYTES-DYNDOLOD-PREVIOS"
    assert (layout.family_root / "nota.txt").read_bytes() == b"NO-TOCAR"
    assert not list(layout.family_root.glob("*.rollback-*")), "quedó un backup huérfano tras restaurar"


@pytest.mark.asyncio
async def test_tp02_13_run_texgen_false_no_toca_el_root_de_texgen(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """T-PR2-13 (§14): con ``run_texgen=False`` el TexGen root queda byte-exacto.

    Su contenido no se aparta, no se vacía, no se recrea y no se empaqueta; el
    resume consume la evidencia ya preservada sin destruirla. El DynDOLOD root
    SÍ nace vacío porque su herramienta va a correr.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    layout = config.output_layout
    _escribir_salida(layout.texgen_root / "textures", "preservado.dds", b"INTACTO")
    (layout.texgen_root / "extra.txt").write_bytes(b"INTACTO-2")
    mod_texgen = config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME
    _escribir_salida(mod_texgen / "textures", "preservado.dds", b"INTACTO")
    _mirror_a_data(mod_texgen / "textures", config.data_dir)
    _servicio_con_workspace(service, runner)

    observado: dict[str, tuple[bool, bool, tuple[str, ...]]] = {}

    def _spawn_dyndolod() -> None:
        observado["dyndolod_root@dyndolod"] = _estado_del_root(layout.dyndolod_root)
        _escribir_salida(layout.dyndolod_root, "DynDOLOD.esp", b"esp")
        _apendear_log(tmp_path, "DynDOLOD", _log_completo("DynDOLOD"))

    fake = _EjecucionFalsaPorTool({"DynDOLOD": _spawn_dyndolod})
    with patch.object(runner, "_execute_process", fake):
        result = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert result["success"] is True, result.get("errors")
    assert fake.tools == ["DynDOLOD"], "TexGen no puede correr en un resume que lo omite"
    assert observado["dyndolod_root@dyndolod"] == (True, True, ())
    # Byte-exact: el root de TexGen no fue movido, vaciado ni recreado.
    assert (layout.texgen_root / "textures" / "preservado.dds").read_bytes() == b"INTACTO"
    assert (layout.texgen_root / "extra.txt").read_bytes() == b"INTACTO-2"
    assert not list(layout.family_root.glob("TexGen.rollback-*"))


@pytest.mark.asyncio
async def test_tp02_07_08_09_packaging_disjunto_y_root_directo_de_dyndolod(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """T-PR2-07/08/09: dos mods disjuntos y aceptación del root DIRECTO.

    TexGen conserva ``textures/`` como prefijo Data-relative; DynDOLOD escribe
    directo en su root exclusivo (sin ``DynDOLOD_Output/``) y el gate de
    artefacto lo autoriza. Ningún mod contiene marcadores de la otra herramienta.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    layout = config.output_layout
    _servicio_con_workspace(service, runner)

    def _spawn_texgen() -> None:
        _escribir_salida(layout.texgen_root / "textures", "ONLY_TEXGEN.dds", b"ONLY_TEXGEN")
        _mirror_a_data(layout.texgen_root / "textures", config.data_dir)
        _apendear_log(tmp_path, "TexGen", _log_completo("TexGen"))

    def _spawn_dyndolod() -> None:
        _escribir_salida(layout.dyndolod_root, "DynDOLOD.esp", b"esp")
        (layout.dyndolod_root / "ONLY_DYNDOLOD.txt").write_bytes(b"ONLY_DYNDOLOD")
        _apendear_log(tmp_path, "DynDOLOD", _log_completo("DynDOLOD"))

    fake = _EjecucionFalsaPorTool({"TexGen": _spawn_texgen, "DynDOLOD": _spawn_dyndolod})
    with patch.object(runner, "_execute_process", fake):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is True, result.get("errors")
    assert str(layout.dyndolod_root) in result["dyndolod_result"]["output_path"]
    mod_texgen = config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME
    mod_dyndolod = config.mo2_mods_path / DynDOLODRunner.DYNDOLLOD_MOD_NAME
    # TexGen: prefijo `textures/` intacto, sin prefijo `TexGen/` aplanado.
    assert (mod_texgen / "textures" / "ONLY_TEXGEN.dds").read_bytes() == b"ONLY_TEXGEN"
    assert not (mod_texgen / "ONLY_DYNDOLOD.txt").exists()
    assert not (mod_texgen / "textures" / "ONLY_DYNDOLOD.txt").exists()
    # DynDOLOD: root directo empaquetado tal cual, sin contaminación de TexGen.
    assert (mod_dyndolod / "DynDOLOD.esp").read_bytes() == b"esp"
    assert (mod_dyndolod / "ONLY_DYNDOLOD.txt").read_bytes() == b"ONLY_DYNDOLOD"
    assert not (mod_dyndolod / "textures").exists()
    assert not (mod_dyndolod / "ONLY_TEXGEN.dds").exists()


@pytest.mark.asyncio
async def test_tp02_50_ownership_valido_prepara_y_spawnea(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """T-PR2-50 (mitad positiva): con lease viva el pipeline prepara y spawnea."""
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    layout = config.output_layout
    ownership = _OwnershipFake()
    _servicio_con_workspace(service, runner, ownership=ownership)

    def _spawn_texgen() -> None:
        _escribir_salida(layout.texgen_root / "textures", "a.dds", b"TEXGEN")
        _mirror_a_data(layout.texgen_root / "textures", config.data_dir)
        _apendear_log(tmp_path, "TexGen", _log_completo("TexGen"))

    def _spawn_dyndolod() -> None:
        _escribir_salida(layout.dyndolod_root, "DynDOLOD.esp", b"esp")
        _apendear_log(tmp_path, "DynDOLOD", _log_completo("DynDOLOD"))

    fake = _EjecucionFalsaPorTool({"TexGen": _spawn_texgen, "DynDOLOD": _spawn_dyndolod})
    with patch.object(runner, "_execute_process", fake):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is True, result.get("errors")
    assert fake.tools == ["TexGen", "DynDOLOD"]
    # Fences observables con `_execute_process` parcheado: pre-move-aside,
    # pre-mkdir y los DOS packagings × DOS fences cada uno — el previo a la copia
    # (P2.2) y el FRESCO posterior al worker terminal (review Codex #709 F2: sin
    # él, la pérdida de lease durante la copia tomaba el camino de ÉXITO y
    # descartaba el backup del mod previo sin consultar el veto). El fence previo
    # al spawn vive DENTRO de `_execute_process` (por eso el fake lo puentea) y
    # tiene su test directo (`test_el_fence_del_runner_corre_antes_del_spawn`).
    assert ownership.fences == 6, f"el fence no se ejecutó en todas las fronteras: {ownership.fences}"


@pytest.mark.asyncio
async def test_el_fence_del_runner_corre_antes_del_spawn(tmp_path: pathlib.Path) -> None:
    """P2.2: `_execute_process` fencea ANTES de `create_subprocess_exec`.

    El test de integración parchea `_execute_process`, así que no puede ver este
    fence: acá se llama al método real con `create_subprocess_exec` falso y la
    lease perdida. Sin fence, el proceso se lanzaría.
    """
    from sky_claw.local.tools import dyndolod_runner as ddl

    config, runner = _runner_texgen(tmp_path)
    ownership = _OwnershipFake()
    ownership.lease_lost = True
    object.__setattr__(config, "fence_ownership", ownership.assert_owned)
    spawn = AsyncMock()

    with (
        patch.object(ddl.asyncio, "create_subprocess_exec", spawn),
        pytest.raises(LockLeaseLostError),
    ):
        await runner._execute_process(config.dyndolod_exe, [], "DynDOLOD")

    assert ownership.fences == 1
    spawn.assert_not_awaited(), "se lanzó el proceso con la lease perdida"


@pytest.mark.asyncio
async def test_tp02_50_ownership_perdido_no_mueve_ni_spawnea(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """T-PR2-50 (mitad negativa): sin lease NO hay move-aside, mkdir ni spawn.

    Se afirma el filesystem, no que ``assert_owned`` fue llamado: el residuo
    previo sigue byte-exacto, no hay backups, no hay mods y el proceso jamás se
    lanzó.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    layout = config.output_layout
    _escribir_salida(layout.texgen_root / "textures", "previo.dds", b"PREVIO-INTACTO")
    ownership = _OwnershipFake()
    ownership.lease_lost = True
    _servicio_con_workspace(service, runner, ownership=ownership)

    fake = _EjecucionFalsaPorTool({})
    with patch.object(runner, "_execute_process", fake):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is False
    assert fake.tools == [], "se lanzó un proceso sin ownership vivo"
    assert (layout.texgen_root / "textures" / "previo.dds").read_bytes() == b"PREVIO-INTACTO"
    assert not list(layout.family_root.glob("*.rollback-*"))
    assert not (config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME).exists()
    assert not (config.mo2_mods_path / DynDOLODRunner.DYNDOLLOD_MOD_NAME).exists()
    service._journal.mark_transaction_rolled_back.assert_awaited_once()


@pytest.mark.asyncio
async def test_lease_perdida_a_mitad_veta_el_restore_y_preserva_al_nuevo_dueno(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """§18/§20: con la lease perdida, el rollback NO pisa la mutación del nuevo dueño.

    El ``DirectoryRollback`` veta el restore (``_conserva_las_leases`` incluye la
    lease del workspace): el backup queda para recovery manual y la TX sigue
    PENDING, que es la verdad — hay una mutación viva.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    layout = config.output_layout
    _escribir_salida(layout.texgen_root / "textures", "previo.dds", b"PREVIO")
    ownership = _OwnershipFake()
    _servicio_con_workspace(service, runner, ownership=ownership)

    def _spawn_texgen() -> None:
        ownership.lease_lost = True
        _escribir_salida(layout.texgen_root / "textures", "nuevo_dueno.dds", b"NUEVO-DUENO")

    fake = _EjecucionFalsaPorTool({"TexGen": _spawn_texgen}, return_codes={"TexGen": 1})
    with patch.object(runner, "_execute_process", fake):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is False
    assert result["rolled_back"] is False, "no se puede afirmar rollback con la exclusividad perdida"
    # El backup del estado previo queda; la mutación del nuevo dueño sobrevive.
    assert list(layout.family_root.glob("TexGen.rollback-*")), "el backup se descartó sin recuperación"
    assert (layout.texgen_root / "textures" / "nuevo_dueno.dds").read_bytes() == b"NUEVO-DUENO"
    assert not (layout.texgen_root / "textures" / "previo.dds").exists()
    service._journal.mark_transaction_rolled_back.assert_not_awaited()


@pytest.mark.asyncio
async def test_el_rollback_local_ocurre_antes_de_soltar_la_exclusion(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """§18: el restore de los move-aside corre ANTES de liberar el lock.

    El interleaving peligroso: soltar la exclusión, dejar entrar a otro dueño y
    recién entonces restaurar el backup encima de su salida. El ``AsyncExitStack``
    lo impide por construcción (los ``DirectoryRollback`` salen antes que el
    lock), y acá se mide el orden real en el camino de EXCEPCIÓN.
    """
    from sky_claw.local.tools import _dir_rollback

    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    layout = config.output_layout
    _escribir_salida(layout.texgen_root / "textures", "previo.dds", b"PREVIO")
    _servicio_con_workspace(service, runner)

    def _spawn_texgen() -> None:
        _escribir_salida(layout.texgen_root / "textures", "parcial.dds", b"PARCIAL")

    fake = _EjecucionFalsaPorTool({"TexGen": _spawn_texgen}, return_codes={"TexGen": 1})
    orden: list[str] = []
    _rmtree_real = _dir_rollback.rmtree_link_aware

    def _rmtree_controlado(ruta: object, *args: object, **kwargs: object) -> None:
        orden.append("restore_empezo")
        _rmtree_real(ruta, *args, **kwargs)
        orden.append("restore_termino")

    async def _release(*_args: object, **_kwargs: object) -> bool:
        orden.append("lock_liberado")
        return True

    service._lock_manager.release_lock.side_effect = _release
    with (
        patch.object(_dir_rollback, "rmtree_link_aware", _rmtree_controlado),
        patch.object(runner, "_execute_process", fake),
    ):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is False
    assert "restore_termino" in orden, "el parcial no se restauró"
    assert "lock_liberado" in orden
    assert orden.index("restore_termino") < orden.index("lock_liberado"), (
        "el lock se liberó antes de terminar el rollback: otro proceso puede entrar y el restore le pisaría la salida"
    )


@pytest.mark.asyncio
async def test_enospc_falla_antes_de_copiar_y_no_toca_la_fuente(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-PR2-20 (§29): sin espacio, FAIL antes de copiar; el raw queda intacto."""
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    fuente = config.output_layout.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    _escribir_salida(fuente, "a.dds", b"BYTES-RAW")
    monkeypatch.setattr(
        sky_claw.local.tools.dyndolod_runner.shutil,
        "disk_usage",
        lambda _p: types.SimpleNamespace(free=1),
    )

    with pytest.raises(DynDOLODValidationError, match="espacio"):
        await runner._package_output_as_mod(
            fuente,
            DynDOLODRunner.TEXGEN_MOD_NAME,
            preservar_directorio_raiz=True,
        )

    assert (fuente / "a.dds").read_bytes() == b"BYTES-RAW"
    assert not (config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME).exists()


@pytest.mark.asyncio
async def test_copia_parcial_falla_sin_borrar_el_source(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-PR2-20 (§30): una copia que falla a mitad deja el source recuperable."""
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    fuente = config.output_layout.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    _escribir_salida(fuente, "a.dds", b"BYTES-RAW")

    def _copytree_parcial(_src: object, dst: object, **_kw: object) -> None:
        destino = pathlib.Path(str(dst))
        destino.mkdir(parents=True, exist_ok=True)
        (destino / "parcial.bin").write_bytes(b"PARC")
        raise OSError("fallo de copia a mitad")

    monkeypatch.setattr(sky_claw.local.tools.dyndolod_runner.shutil, "copytree", _copytree_parcial)

    with pytest.raises(DynDOLODValidationError):
        await runner._package_output_as_mod(
            fuente,
            DynDOLODRunner.TEXGEN_MOD_NAME,
            preservar_directorio_raiz=True,
        )

    assert (fuente / "a.dds").read_bytes() == b"BYTES-RAW", "el source raw se perdió tras la copia fallida"


@pytest.mark.asyncio
@pytest.mark.parametrize("etiqueta", ["sibling", "family", "legacy", "afuera", "enlace"])
async def test_el_packaging_rechaza_fuentes_ajenas_al_subroot(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    etiqueta: str,
) -> None:
    """T-PR2-14 (§24/§26): la fuente del mod pertenece a SU subroot, o no se copia.

    Sibling, familia, legacy, ruta externa y enlace son todas fail-closed; la
    contención es sobre rutas RESUELTAS para que un junction intermedio no haga
    pasar por adentro algo que resuelve afuera.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    layout = config.output_layout
    if etiqueta == "sibling":
        fuente = layout.dyndolod_root
        _escribir_salida(fuente, "DynDOLOD.esp", b"esp")
    elif etiqueta == "family":
        fuente = layout.family_root
        _escribir_salida(fuente / "residuo", "x.dds", b"x")
    elif etiqueta == "legacy":
        fuente = config.game_path.resolve() / "Sky-Claw" / "DynDOLOD" / "textures"
        _escribir_salida(fuente, "viejo.dds", b"viejo")
    elif etiqueta == "afuera":
        fuente = tmp_path / "afuera"
        _escribir_salida(fuente, "x.dds", b"x")
    else:
        fuente = layout.texgen_root / "textures"
        _escribir_salida(fuente, "a.dds", b"a")
        from sky_claw.app.security import links as _links

        real = _links.link_kind_or_raise_with_retry

        def _solo_la_fuente_es_enlace(ruta: pathlib.Path) -> str | None:
            # Selectivo: el guard del MOD destino no debe hacer pasar este test
            # por la razón equivocada cuando la mutación desactiva el de la fuente.
            return "junction" if pathlib.Path(ruta) == fuente else real(ruta)

        monkeypatch.setattr(
            sky_claw.local.tools.dyndolod_runner,
            "link_kind_or_raise_with_retry",
            _solo_la_fuente_es_enlace,
        )

    with pytest.raises(DynDOLODValidationError):
        await runner._package_output_as_mod(
            fuente,
            DynDOLODRunner.TEXGEN_MOD_NAME,
            preservar_directorio_raiz=True,
        )

    assert not (config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME).exists()


def test_el_service_no_declara_el_legacy_como_fuente_ni_target() -> None:
    """Ancla T-PR2-14: el service importa SÓLO la derivación productiva del layout.

    El root legacy `<game>/Sky-Claw/DynDOLOD` es recovery-only (ADR 0011 §2.9):
    ninguna corrida nueva lo usa, mueve, adopta ni empaqueta. Congelar el import
    rompe si un productor nuevo lo cablea acá.
    """
    import ast

    fuente = pathlib.Path(sky_claw.local.tools.dyndolod_service.__file__).read_text(encoding="utf-8")
    arbol = ast.parse(fuente)
    importados_de_output_targets: set[str] = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.ImportFrom) and nodo.module == "sky_claw.local.tools.output_targets":
            importados_de_output_targets.update(alias.name for alias in nodo.names)
    # PR-2b1: ``carpetas_de_salida_de_synthesis`` es del lado de la LECTURA (los destinos de
    # Synthesis que el guard de etapas previas escanea), no un destino ni una fuente de DynDOLOD.
    assert importados_de_output_targets == {"derivar_layout_de_dyndolod", "carpetas_de_salida_de_synthesis"}
    nombres = {nodo.id for nodo in ast.walk(arbol) if isinstance(nodo, ast.Name)}
    assert "dyndolod_legacy_recovery_target" not in nombres


# =============================================================================
# P2.2 — blocker P1: symlink/junction introducido en un ANCESTRO tras el boot
#
# El ownership lógico de P2.0 sigue siendo válido (el registro apunta al path
# original), pero un symlink o junction en un componente intermedio hace
# que TODA mutación administrada —rename, mkdir, spawn, copia— aterrice fuera
# del workspace admitido. La contención lógica no lo ve: candidato y raíz
# resuelven al mismo árbol externo. Estos tests ejercitan el boundary REAL con
# junctions de Windows y afirman el filesystem, no el helper aislado.
# =============================================================================


@junction_guard
@pytest.mark.asyncio
async def test_t1_family_junction_despues_del_boot_aborta_antes_del_move_aside(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """T1: ``<root>/DynDOLOD`` reemplazado por junction → NO rename, NO spawn.

    Sin el guard físico, el ``DirectoryRollback`` renombraría el junction (o su
    contenido externo) y el backup podría quedar fuera del workspace. El aborto
    ocurre antes de la primera mutación y el árbol externo queda byte-exacto.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    layout = config.output_layout
    root = _servicio_con_workspace(service, runner)

    outside = tmp_path / "Outside"
    _escribir_salida(outside / "TexGen", "evil.dds", b"EVIL")
    (outside / "DynDOLOD").mkdir()
    _reemplazar_por_junction(layout.family_root, outside)

    fake = _EjecucionFalsaPorTool({})
    with patch.object(runner, "_execute_process", fake):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is False
    assert fake.tools == [], "se lanzó un proceso con la cadena física redirigida"
    assert not list(root.rglob("*.rollback-*")), "el move-aside dejó un backup por la cadena redirigida"
    assert not list(outside.rglob("*.rollback-*"))
    assert (outside / "TexGen" / "evil.dds").read_bytes() == b"EVIL"
    assert not (config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME).exists()
    assert not (config.mo2_mods_path / DynDOLODRunner.DYNDOLLOD_MOD_NAME).exists()


@junction_guard
@pytest.mark.asyncio
async def test_el_fence_de_la_corrida_valida_la_cadena_fisica_antes_de_mutar(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """El fence pre-move-aside corre ownership Y cadena física (blocker P1).

    Es el boundary semántico "antes de la primera mutación": aunque
    ``_preparar_root_vacio`` también revalide, este guard es el que evita que el
    ``DirectoryRollback`` llegue a renombrar un tool root redirigido por un
    junction. Se ejerce directo sobre el fence para que su ausencia no quede
    tapada por la segunda red.
    """
    from sky_claw.app.security import links as _links

    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    layout = config.output_layout
    _servicio_con_workspace(service, runner)
    outside = tmp_path / "Outside"
    outside.mkdir()
    _reemplazar_por_junction(layout.family_root, outside)

    with pytest.raises(_links.ContencionFisicaVioladaError, match="junction"):
        await service._fence_de_roots_de_la_corrida([layout.texgen_root, layout.dyndolod_root])


@junction_guard
def test_t2_born_empty_no_toca_el_arbol_externo_con_junction_en_ancestro(tmp_path: pathlib.Path) -> None:
    """T2: ``_preparar_root_vacio`` revalida la cadena y no crea ni toca afuera.

    El guard corre DENTRO del worker thread, en la misma unidad que el ``mkdir``:
    con ``<root>/DynDOLOD`` apuntando a otro árbol, no se crea ``outside/TexGen``
    ni ``outside/DynDOLOD`` y el residuo externo queda intacto.
    """
    from sky_claw.app.security import links as _links
    from sky_claw.local.tools.dyndolod_service import _preparar_root_vacio

    external = tmp_path / "Work Root"
    external.mkdir()
    outside = tmp_path / "Outside"
    _escribir_salida(outside / "TexGen", "residuo.dds", b"RESIDUO")
    _reemplazar_por_junction(external / "DynDOLOD", outside)

    with pytest.raises(_links.ContencionFisicaVioladaError):
        _preparar_root_vacio(external / "DynDOLOD" / "TexGen", workspace_root=external)

    assert (outside / "TexGen" / "residuo.dds").read_bytes() == b"RESIDUO"
    assert not (outside / "DynDOLOD").exists()
    assert not (outside / "TexGen" / "textures").exists()


@junction_guard
@pytest.mark.asyncio
async def test_t3_spawn_aborta_con_junction_en_ancestro(tmp_path: pathlib.Path) -> None:
    """T3: ownership lógico no alcanza; el spawn exige cadena física real.

    ``run_texgen`` captura el fallo como corrida fallida (contrato del lanzador)
    y ``create_subprocess_exec`` no se invoca: spawn count = 0.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    external = config.external_work_root
    assert external is not None
    external.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "Outside"
    (outside / "TexGen").mkdir(parents=True)
    _reemplazar_por_junction(config.output_layout.family_root, outside)

    # Proceso falso que termina de inmediato: si el guard NO abortara, el spawn
    # ocurriría y el assert de abajo tiene que poder verlo sin colgar el test.
    proc = MagicMock()
    proc.stdout = _EOFStream()
    proc.stderr = _EOFStream()
    proc.returncode = 0
    proc.wait = AsyncMock(return_value=0)
    spawn = AsyncMock(return_value=proc)
    with patch.object(sky_claw.local.tools.dyndolod_runner.asyncio, "create_subprocess_exec", spawn):
        result = await runner.run_texgen()

    assert result.success is False
    spawn.assert_not_awaited(), "se lanzó la herramienta con el ancestro redirigido"


@junction_guard
@pytest.mark.asyncio
async def test_t4_packaging_aborta_con_junction_compartido(tmp_path: pathlib.Path) -> None:
    """T4: la fuente no pertenece FÍSICAMENTE al workspace aunque ``resolve`` diga que sí.

    Con ``<root>/DynDOLOD`` → junction, ``source.resolve()`` y
    ``tool_root.resolve()`` apuntan ambos al árbol externo y la contención lógica
    pasa; el guard físico es el que detecta el junction y evita copiar
    ``outside/TexGen/textures`` como si fuera salida propia.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    layout = config.output_layout
    outside = tmp_path / "Outside"
    _escribir_salida(outside / "TexGen" / "textures", "evil.dds", b"EVIL")
    external = config.external_work_root
    assert external is not None
    external.mkdir(parents=True, exist_ok=True)
    _reemplazar_por_junction(layout.family_root, outside)

    fuente = layout.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    # La contención lógica da verde: por eso el guard físico es necesario.
    assert fuente.resolve().is_relative_to(layout.texgen_root.resolve())

    with pytest.raises(DynDOLODValidationError, match="F.SICAMENTE|redirigido"):
        await runner._package_output_as_mod(
            fuente,
            DynDOLODRunner.TEXGEN_MOD_NAME,
            preservar_directorio_raiz=True,
        )

    assert not (config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME).exists()
    assert (outside / "TexGen" / "textures" / "evil.dds").read_bytes() == b"EVIL"


@junction_guard
@pytest.mark.asyncio
async def test_t5_junction_en_componente_intermedio_bajo_el_family(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """T5: ANY ancestor — el enlace puede estar en el tool root, no sólo en family.

    ``<root>/DynDOLOD`` real y ``<root>/DynDOLOD/TexGen`` junction a otro árbol:
    el pipeline aborta antes de mutar y el árbol externo queda intacto.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    layout = config.output_layout
    root = _servicio_con_workspace(service, runner)

    outside = tmp_path / "Outside"
    _escribir_salida(outside / "textures", "evil.dds", b"EVIL")
    _reemplazar_por_junction(layout.texgen_root, outside)

    fake = _EjecucionFalsaPorTool({})
    with patch.object(runner, "_execute_process", fake):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert result["success"] is False
    assert fake.tools == []
    assert not list(root.rglob("*.rollback-*"))
    assert not list(outside.rglob("*.rollback-*"))
    assert (outside / "textures" / "evil.dds").read_bytes() == b"EVIL"


# =============================================================================
# Prerrequisitos CLI de #593: -m:/-p: en el CAMINO PRODUCTIVO
# =============================================================================
#
# El runner sabía emitir -m:/-p: desde siempre, pero `_ensure_runner` construía
# `DynDOLODConfig` sin pasar `ini_dir`/`plugins_file`, así que el argv productivo
# los omitía aunque existieran las fuentes. Los tests construían la config a
# mano, así que el hueco era invisible. Estos tests entran por donde entra
# producción: `DynDOLODPipelineService` → `_ensure_runner()` → `DynDOLODConfig`
# → `_build_xedit_args()`, con un `PathResolutionService` REAL sobre una
# instancia MO2 sintética (raíz de datos con espacios: la rama del rig real).


def _entorno_mo2_cli(
    tmp_path: pathlib.Path,
    *,
    perfil: str = "Default",
    con_plugins: bool = True,
    nombre_juego: str = "Skyrim Special Edition",
) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path, pathlib.Path]:
    """Instancia MO2 sintética: ``(game, data_root, exe, plugins_file)``.

    La instancia es "de datos" según el contrato de ``MO2_PATH`` (sin
    ``ModOrganizer.exe`` y con ``mods/``): la misma evidencia que usa el
    preflight (#595) para descubrir la raíz de datos, sin fabricar un INI.
    ``nombre_juego`` permite el nombre de carpeta real del modo VR (``Skyrim VR``),
    del que ``DynDOLODConfig`` infiere el game mode cuando no se pasa explícito.
    """
    game = tmp_path / nombre_juego
    (game / "Data").mkdir(parents=True, exist_ok=True)
    data_root = tmp_path / "MO2 Instancia"
    (data_root / "mods").mkdir(parents=True, exist_ok=True)
    perfil_dir = data_root / "profiles" / perfil
    perfil_dir.mkdir(parents=True, exist_ok=True)
    plugins_file = perfil_dir / "plugins.txt"
    if con_plugins:
        plugins_file.write_text("*Skyrim.esm\n*Update.esm\n", encoding="utf-8")
    exe = tmp_path / "DynDOLOD 209" / "DynDOLODx64.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text("", encoding="utf-8")
    exe.with_name("TexGenx64.exe").write_text("", encoding="utf-8")
    return game, data_root, exe, plugins_file


def _exportar_entorno_de_cli(
    monkeypatch: pytest.MonkeyPatch,
    *,
    game: pathlib.Path,
    data_root: pathlib.Path,
    exe: pathlib.Path,
    ini_dir: pathlib.Path | None = None,
) -> None:
    monkeypatch.setenv("SKYRIM_PATH", str(game))
    monkeypatch.setenv("MO2_PATH", str(data_root))
    # El runner exige `get_mo2_mods_path()` (paso 1: override explícito) antes de
    # resolver la identidad del perfil; sin esto, una metadata corrupta explota
    # en el accessor viejo antes de llegar a la frontera que este test mide.
    monkeypatch.setenv("MO2_MODS_PATH", str(data_root / "mods"))
    monkeypatch.setenv("DYNDLOD_EXE", str(exe))
    monkeypatch.setenv("TEXGEN_EXE", str(exe.with_name("TexGenx64.exe")))
    if ini_dir is not None:
        monkeypatch.setenv("DYNDLOD_INI_DIR", str(ini_dir))


def _resolver_real_de_cli(
    tmp_path: pathlib.Path,
    *,
    perfil: str | None,
    mo2_install_dir: pathlib.Path | None = None,
) -> object:
    """``PathResolutionService`` REAL con sandbox sobre ``tmp_path``.

    Real y no un MagicMock a propósito: el wiring de ``-p:`` tiene que pasar por
    la autoridad de perfil que ya usan el preflight y el handoff
    (``get_mo2_instance_data_root`` + ``get_active_profile``), no por un doble
    que devuelve lo que el test quiere. ``mo2_install_dir`` permite cerrar la
    auto-detección (una instalación inyectada que no valida se trata como
    "sin instalación conocida", sin degradar al entorno/auto-detección), que es
    lo que hace determinista al test de modo standalone en cualquier máquina.
    """
    from sky_claw.app.core.path_resolver import PathResolutionService
    from sky_claw.app.security.path_validator import PathValidator

    return PathResolutionService(
        path_validator=PathValidator(roots=[tmp_path]),
        profile_name=perfil,
        mo2_install_dir=mo2_install_dir,
    )


def _svc_de_cli(
    *,
    resolver: object,
    workspace: object | None = None,
    mo2_profile: str = "Default",
) -> DynDOLODPipelineService:
    return DynDOLODPipelineService(
        lock_manager=AsyncMock(spec=DistributedLockManager),
        snapshot_manager=AsyncMock(spec=FileSnapshotManager),
        journal=AsyncMock(),
        path_resolver=resolver,  # type: ignore[arg-type]
        event_bus=AsyncMock(spec=CoreEventBus),
        mo2_profile=mo2_profile,
        workspace=workspace,  # type: ignore[arg-type]  # fake duck-typed
    )


def _elemento(argv: list[str], prefijo: str) -> list[str]:
    return [a for a in argv if a.startswith(prefijo)]


@pytest.mark.asyncio
async def test_ensure_runner_cablea_el_plugins_txt_del_perfil_activo(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """K1/K3/K18: el camino productivo pasa ``-p:`` con el ARCHIVO del perfil.

    ``_ensure_runner`` construía la config sin ``plugins_file``, así que el
    runner —que sí sabe emitirlo— quedaba mudo en producción. Acá se ejercita
    el camino completo con la autoridad real de resolución: la raíz de datos de
    la instancia y el ``get_active_profile()`` de la sesión.

    ``-p:`` apunta a un ARCHIVO (``...\\plugins.txt``, sin ``\\`` final), no al
    directorio del perfil. Y el ``-o:`` sigue saliendo del layout externo
    exclusivo: cablear ``-p:`` no cambia la raíz administrada.
    """
    game, data_root, exe, plugins_file = _entorno_mo2_cli(tmp_path)
    _exportar_entorno_de_cli(monkeypatch, game=game, data_root=data_root, exe=exe)
    external = tmp_path / "Work Root con espacios"
    svc = _svc_de_cli(resolver=_resolver_real_de_cli(tmp_path, perfil="Default"), workspace=_workspace_fake(external))

    runner = svc._ensure_runner()

    esperado = plugins_file.resolve()
    assert runner._config.plugins_file == esperado
    argv = runner._build_xedit_args(None, herramienta=HerramientaDynDOLOD.DYNDOLOD)
    p = _elemento(argv, "-p:")
    assert len(p) == 1, f"exactamente un -p:: {argv}"
    assert p[0] == f"-p:{esperado}"
    assert not p[0].endswith("\\"), "-p: es un ARCHIVO: sin backslash final"
    assert p[0] != f"-p:{esperado.parent}\\", "no debe apuntar al directorio del perfil"
    # K18: el -o: sigue siendo el subroot exclusivo del layout externo.
    o = _elemento(argv, "-o:")
    layout = derivar_layout_de_dyndolod(external_work_root=external)
    assert o == [f"-o:{layout.dyndolod_root}\\"]


@symlink_guard
def test_ensure_runner_rechaza_plugins_txt_symlink_fuera_de_la_instancia(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """``-p:`` falla cerrado si plugins.txt resuelve fuera de INSTANCE_DATA_ROOT."""
    game, data_root, exe, plugins_file = _entorno_mo2_cli(tmp_path)
    externo = tmp_path_factory.mktemp("plugins_fuera_de_instancia") / "plugins.txt"
    externo.write_text("*Skyrim.esm\n", encoding="utf-8")
    plugins_file.unlink()
    plugins_file.symlink_to(externo)

    _exportar_entorno_de_cli(monkeypatch, game=game, data_root=data_root, exe=exe)
    svc = _svc_de_cli(resolver=_resolver_real_de_cli(tmp_path, perfil="Default"))

    with pytest.raises(DynDOLODExecutionError, match="escapa la raíz de datos"):
        svc._ensure_runner()


@junction_guard
def test_ensure_runner_rechaza_profile_junction_fuera_de_la_instancia(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Windows: un junction en profiles/<perfil> tampoco puede escapar ``-p:``."""
    import shutil

    game, data_root, exe, plugins_file = _entorno_mo2_cli(tmp_path)
    perfil_dir = plugins_file.parent
    shutil.rmtree(perfil_dir)
    perfil_externo = tmp_path_factory.mktemp("perfil_fuera_de_instancia")
    (perfil_externo / "plugins.txt").write_text("*Skyrim.esm\n", encoding="utf-8")
    motivo = crear_junction(perfil_dir, perfil_externo)
    assert motivo is None, motivo

    _exportar_entorno_de_cli(monkeypatch, game=game, data_root=data_root, exe=exe)
    svc = _svc_de_cli(resolver=_resolver_real_de_cli(tmp_path, perfil="Default"))

    with pytest.raises(DynDOLODExecutionError, match="escapa la raíz de datos"):
        svc._ensure_runner()


@pytest.mark.asyncio
async def test_ensure_runner_usa_el_perfil_de_la_sesion_y_no_otro(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """C1: el ``plugins.txt`` es el del perfil ACTIVO, nunca el de otro perfil.

    Con dos perfiles en la instancia, un wiring que eligiera "el primero" o el
    default global afirmaría una identidad que el pipeline no tiene: el perfil
    de la sesión (``--profile``/``MO2_PROFILE``) es el que MO2 va a usar, y el
    que el handoff durable registra como dueño. El resolver inyectado manda
    sobre ``MO2_PROFILE`` (precedencia ya anclada en
    ``test_perfil_sesion_invariante``), así que este test fija esa misma
    precedencia en el borde del argv.
    """
    game, data_root, exe, plugins_file = _entorno_mo2_cli(tmp_path, perfil="Requiem")
    _entorno_mo2_cli(tmp_path, perfil="Default")  # segundo perfil, con su propio plugins.txt
    monkeypatch.setenv("MO2_PROFILE", "Default")
    _exportar_entorno_de_cli(monkeypatch, game=game, data_root=data_root, exe=exe)
    svc = _svc_de_cli(resolver=_resolver_real_de_cli(tmp_path, perfil="Requiem"), mo2_profile="Requiem")

    runner = svc._ensure_runner()

    assert runner._config.plugins_file == plugins_file.resolve()


@pytest.mark.asyncio
async def test_ensure_runner_falla_cerrado_con_perfil_peligroso(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """C2: un nombre de perfil con traversal no puede convertirse en ``-p:``.

    El perfil es el ÚNICO valor que se concatena a ``profiles/<perfil>/`` para
    formar el archivo que el binario va a leer. Sin la primitiva de componente
    seguro (``assert_safe_component``, el patrón del repo), un ``..\\otro``
    produce un ``-p:`` que sale del perfil admitido. Fail-closed: el runner ni
    se construye.
    """
    game, data_root, exe, _ = _entorno_mo2_cli(tmp_path)
    _exportar_entorno_de_cli(monkeypatch, game=game, data_root=data_root, exe=exe)
    monkeypatch.setenv("MO2_PROFILE", "..\\otro")
    svc = _svc_de_cli(resolver=_resolver_real_de_cli(tmp_path, perfil=None))

    with pytest.raises(DynDOLODExecutionError, match="perfil"):
        svc._ensure_runner()


@pytest.mark.asyncio
async def test_ensure_runner_falla_cerrado_con_metadata_de_instancia_corrupta(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """C3 (separación): metadata corrupta NO se lee como "modo standalone".

    La instancia declaró una ``base_directory`` relativa: el resolver estricto
    la rechaza. Si ``_ensure_runner`` usara el accessor best-effort, ese caso
    degradaba a "sin raíz de datos" → ``-p:`` omitido en silencio, que es
    exactamente mezclar "no hay MO2" con "hay MO2 y no lo pude resolver". Con
    un perfil que el pipeline afirma usar, la única respuesta honesta es no
    spawnear.
    """
    game, data_root, exe, _ = _entorno_mo2_cli(tmp_path)
    (data_root / "ModOrganizer.ini").write_text("[Settings]\nbase_directory=relativo/mods\n", encoding="utf-8")
    _exportar_entorno_de_cli(monkeypatch, game=game, data_root=data_root, exe=exe)
    svc = _svc_de_cli(resolver=_resolver_real_de_cli(tmp_path, perfil="Default"))

    with pytest.raises(DynDOLODExecutionError, match="MO2|instancia"):
        svc._ensure_runner()


@pytest.mark.asyncio
async def test_ensure_runner_cablea_el_ini_dir_explicito(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """K2/K4/K5: con autoridad explícita de INIs, ``-m:`` sale como DIRECTORIO.

    La única autoridad que este PR reconoce para ``-m:`` es la declaración
    explícita del operador (``DYNDLOD_INI_DIR``, resuelta y validada por el
    resolver): el doc oficial de DynDOLOD prohíbe apuntar a perfiles de MO2
    (*"Do not link to files or folders in mod manager profiles"*) y derivar
    ``Documents\\My Games`` a ciegas es una heurística de nombre que este PR no
    inventa. Con la autoridad presente, el switch va con ``\\`` final (es un
    directorio) y con la ruta CON espacios en UN solo elemento del argv.
    """
    game, data_root, exe, _ = _entorno_mo2_cli(tmp_path)
    ini_dir = tmp_path / "My Games" / "Skyrim Special Edition"
    ini_dir.mkdir(parents=True)
    (ini_dir / "Skyrim.ini").write_text("[General]\n", encoding="utf-8")
    (ini_dir / "SkyrimPrefs.ini").write_text("[Display]\n", encoding="utf-8")
    _exportar_entorno_de_cli(monkeypatch, game=game, data_root=data_root, exe=exe, ini_dir=ini_dir)
    svc = _svc_de_cli(resolver=_resolver_real_de_cli(tmp_path, perfil="Default"))

    runner = svc._ensure_runner()

    esperado = ini_dir.resolve()
    assert runner._config.ini_dir == esperado
    argv = runner._build_xedit_args(None, herramienta=HerramientaDynDOLOD.DYNDOLOD)
    m = _elemento(argv, "-m:")
    assert m == [f"-m:{esperado}\\"], f"-m: es un DIRECTORIO con \\ final: {argv}"
    assert " " in m[0], "la ruta con espacios viaja en UN elemento de argv"


@pytest.mark.asyncio
async def test_ensure_runner_rechaza_ini_dir_declarado_inexistente(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """K2 (mitad fail-closed): declarar un ``DYNDLOD_INI_DIR`` inválido no se ignora.

    Si el valor declarado no es un directorio existente, tratarlo como "no
    declarado" repetiría el defecto que este PR cierra: una decisión del
    operador que se pierde sin señal y un ``-m:`` que desaparece del argv.
    """
    game, data_root, exe, _ = _entorno_mo2_cli(tmp_path)
    _exportar_entorno_de_cli(
        monkeypatch,
        game=game,
        data_root=data_root,
        exe=exe,
        ini_dir=tmp_path / "My Games" / "no-existe",
    )
    svc = _svc_de_cli(resolver=_resolver_real_de_cli(tmp_path, perfil="Default"))

    with pytest.raises(DynDOLODExecutionError, match="DYNDLOD_INI_DIR"):
        svc._ensure_runner()


#: Nombre de carpeta de juego por modo efectivo. El de VR es el que el binario
#: reporta (*"Skyrim VR"*) y el que ``DynDOLODConfig`` usa para inferir el modo
#: cuando ``_ensure_runner`` no lo pasa explícito.
_NOMBRE_DE_JUEGO_POR_MODO_EN_SERVICE: dict[str, str] = {
    "sse": "Skyrim Special Edition",
    "tes5vr": "Skyrim VR",
}


@pytest.mark.parametrize("modo", ["sse", "tes5vr"])
@pytest.mark.asyncio
async def test_ensure_runner_falla_cerrado_si_el_ini_dir_no_tiene_la_ini_del_modo(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    modo: str,
) -> None:
    """#601: la carpeta declarada tiene que ser la del game mode EFECTIVO (pre-spawn).

    ``get_dyndolod_ini_dir`` sólo prueba "path absoluto existente que es
    directorio": una carpeta vacía —o con la INI que el modo no abre— satisfacía el
    prerequisito y la corrida moría DESPUÉS del spawn (rig 2026-09-20: TES5VR +
    carpeta con sólo ``SkyrimVR.ini`` → ``Fatal: Could not find ini``). La
    validación mode-aware vive en ``DynDOLODConfig.__post_init__``, así que
    ``_ensure_runner`` —la única frontera que construye la config productiva—
    falla antes de que exista el runner. El mensaje lleva los tres datos
    accionables: modo, carpeta y archivo esperado.
    """
    game, data_root, exe, _ = _entorno_mo2_cli(
        tmp_path,
        nombre_juego=_NOMBRE_DE_JUEGO_POR_MODO_EN_SERVICE[modo],
    )
    ini_dir = tmp_path / "My Games" / _NOMBRE_DE_JUEGO_POR_MODO_EN_SERVICE[modo]
    ini_dir.mkdir(parents=True)
    (ini_dir / "SkyrimVR.ini").write_text("[General]\n", encoding="utf-8")
    _exportar_entorno_de_cli(monkeypatch, game=game, data_root=data_root, exe=exe, ini_dir=ini_dir)
    svc = _svc_de_cli(resolver=_resolver_real_de_cli(tmp_path, perfil="Default"))

    with pytest.raises(DynDOLODExecutionError) as excinfo:
        svc._ensure_runner()

    mensaje = str(excinfo.value)
    assert modo in mensaje, f"el mensaje tiene que nombrar el game mode efectivo: {mensaje!r}"
    assert str(ini_dir.resolve()) in mensaje, f"el mensaje tiene que nombrar la carpeta declarada: {mensaje!r}"
    assert "Skyrim.ini" in mensaje, f"el mensaje tiene que nombrar el archivo esperado: {mensaje!r}"


@pytest.mark.parametrize("modo", ["sse", "tes5vr"])
@pytest.mark.asyncio
async def test_execute_no_spawnea_con_ini_dir_incompatible(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    modo: str,
) -> None:
    """#601: ``execute`` corta con la INI incompatible y NO llama a ``create_subprocess_exec``.

    La aceptación del issue no se conforma con que un auxiliar lance: el camino
    PRODUCTIVO tiene que fallar antes del spawn. Acá se corre ``execute`` completo
    —con workspace inyectado, para que el único bloqueo posible sea la INI— y se
    espía el punto de creación del proceso: ``spawn.assert_not_awaited()``.

    El control del mismo test cierra la vacuidad: con la INI correcta, el mismo
    entorno sí construye el runner. Es decir, lo único que cambia entre el camino
    verde y el rojo es el CONTENIDO de la carpeta declarada.
    """
    nombre_juego = _NOMBRE_DE_JUEGO_POR_MODO_EN_SERVICE[modo]
    game, data_root, exe, _ = _entorno_mo2_cli(tmp_path, nombre_juego=nombre_juego)
    ini_correcta = tmp_path / "My Games" / nombre_juego
    ini_correcta.mkdir(parents=True)
    (ini_correcta / "Skyrim.ini").write_text("[General]\n", encoding="utf-8")
    ini_incompatible = tmp_path / "My Games" / "otra-carpeta"
    ini_incompatible.mkdir(parents=True)
    (ini_incompatible / "SkyrimVR.ini").write_text("[General]\n", encoding="utf-8")
    external = tmp_path / "Work Root con espacios"

    _exportar_entorno_de_cli(monkeypatch, game=game, data_root=data_root, exe=exe, ini_dir=ini_correcta)
    control = _svc_de_cli(
        resolver=_resolver_real_de_cli(tmp_path, perfil="Default"),
        workspace=_workspace_fake(external),
    )
    assert control._ensure_runner()._config.ini_dir == ini_correcta.resolve()

    monkeypatch.setenv("DYNDLOD_INI_DIR", str(ini_incompatible))
    svc = _svc_de_cli(
        resolver=_resolver_real_de_cli(tmp_path, perfil="Default"),
        workspace=_workspace_fake(external),
    )
    spawn = AsyncMock()
    with patch.object(sky_claw.local.tools.dyndolod_runner.asyncio, "create_subprocess_exec", spawn):
        result = await svc.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    assert result["success"] is False
    spawn.assert_not_awaited(), "se intentó lanzar la herramienta con una INI incompatible declarada"
    assert "Skyrim.ini" in result["message"], result["message"]
    assert modo in result["message"], result["message"]
    assert "NO CONFIGURADO" not in result["message"], (
        f"el corte tiene que ser la INI, no el workspace: {result['message']!r}"
    )


@pytest.mark.parametrize("modo", ["sse", "tes5vr"])
@pytest.mark.asyncio
async def test_execute_revalida_la_ini_en_cada_corrida_con_runner_cacheado(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    modo: str,
) -> None:
    """#601 (hallazgo de revisión): el runner se cachea, la INI se revalida por corrida.

    ``_ensure_runner`` devuelve el MISMO runner en la segunda corrida de la sesión,
    así que la validación de ``DynDOLODConfig.__post_init__`` —que corrió una sola
    vez— no cubre que la INI desaparezca entre corridas (renombrada, borrada, disco
    desconectado). Sin esta revalidación, la segunda corrida spawnearía con un
    ``-m:`` que ya no tiene la INI: exactamente el ``Fatal: Could not find ini``
    que #601 cierra. El gate por ejecución (antes del lock y de cualquier spawn)
    usa la MISMA autoridad que la construcción:
    ``DynDOLODConfig.ini_primaria_requerida``.
    """
    nombre_juego = _NOMBRE_DE_JUEGO_POR_MODO_EN_SERVICE[modo]
    game, data_root, exe, _ = _entorno_mo2_cli(tmp_path, nombre_juego=nombre_juego)
    ini_dir = tmp_path / "My Games" / nombre_juego
    ini_dir.mkdir(parents=True)
    ini = ini_dir / "Skyrim.ini"
    ini.write_text("[General]\n", encoding="utf-8")
    _exportar_entorno_de_cli(monkeypatch, game=game, data_root=data_root, exe=exe, ini_dir=ini_dir)
    external = tmp_path / "Work Root con espacios"
    svc = _svc_de_cli(
        resolver=_resolver_real_de_cli(tmp_path, perfil="Default"),
        workspace=_workspace_fake(external),
    )

    # Primera corrida de la sesión: construye y CACHEA el runner (INI presente).
    assert svc._ensure_runner()._config.ini_dir == ini_dir.resolve()

    # La INI desaparece entre corridas.
    ini.unlink()

    spawn = AsyncMock()
    with patch.object(sky_claw.local.tools.dyndolod_runner.asyncio, "create_subprocess_exec", spawn):
        result = await svc.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    assert result["success"] is False
    spawn.assert_not_awaited(), "se lanzó la herramienta con una INI que ya no está"
    assert "Skyrim.ini" in result["message"], result["message"]
    assert str(ini.resolve()) in result["message"], result["message"]


def test_la_fuente_de_plugins_separa_standalone_de_instancia_irresoluble() -> None:
    """C3 (separación): ``None`` es "no hay instancia", nunca "no la pude resolver".

    Los dos casos viven a un ``isinstance`` de distancia y por eso se fijan
    juntos: sin instancia MO2 (rig directo, resolver doblado) la fuente es
    ``None`` —no hay perfil que afirmar—; con la instancia declarada pero
    irresoluble, la frontera levanta ``DynDOLODExecutionError`` en vez de
    devolver ``None``. Colapsarlos haría que una metadata corrupta se leyera
    como "modo standalone" y el argv quedara sin ``-p:`` sin señal.

    Nota de alcance: por ``_ensure_runner`` el caso "sin instancia" es
    inalcanzable hoy —el runner exige ``MO2_PATH``/``MO2_MODS_PATH`` resueltos—,
    así que se ejercita la frontera directamente; el día que el runner acepte
    un camino sin MO2, la propiedad ya está fijada acá.
    """
    resolver = MagicMock()
    resolver.get_mo2_instance_data_root_estricto = MagicMock(return_value=None)
    svc = _svc_de_cli(resolver=resolver)
    assert svc._plugins_txt_del_perfil_activo() is None

    resolver.get_mo2_instance_data_root_estricto = MagicMock(
        side_effect=RuntimeError("la instancia MO2 declaró una base_directory relativa")
    )
    with pytest.raises(DynDOLODExecutionError, match="MO2"):
        svc._plugins_txt_del_perfil_activo()


@pytest.mark.asyncio
async def test_execute_no_lanza_sin_plugins_txt_del_perfil(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """C3: perfil conocido + ``plugins.txt`` ausente ⇒ NO se spawnnea.

    No hay fallback al registro/default global cuando el pipeline afirma operar
    sobre un perfil MO2 determinado: un ``-p:`` que apunte a un archivo
    inexistente lo haría morir adentro de la GUI (30+ min de timeout), y
    omitirlo deja que el binario elija otra fuente — las dos formas de terminar
    afirmando un load order que nadie verificó. El gate corre ANTES del lock y
    del spawn.
    """
    game, data_root, exe, plugins_file = _entorno_mo2_cli(tmp_path, con_plugins=False)
    _exportar_entorno_de_cli(monkeypatch, game=game, data_root=data_root, exe=exe)
    external = tmp_path / "Work Root"
    svc = _svc_de_cli(resolver=_resolver_real_de_cli(tmp_path, perfil="Default"), workspace=_workspace_fake(external))
    svc._preflight = _FakePreflight(_perm_report(PreflightStatus.GREEN, "escritura OK"))  # type: ignore[assignment]

    assert not plugins_file.exists()
    resultado = await svc.execute(preset="Medium", run_texgen=True)

    assert resultado["success"] is False
    assert "plugins.txt" in resultado["message"]
    assert svc._lock_manager.acquire_lock.await_count == 0, "el lock no se toma para un run que no puede spawnear"
    assert svc._runner is not None
    assert svc._runner._config.plugins_file == plugins_file.resolve(), (
        "la fuente declarada es la del perfil activo (y su ausencia es la que bloquea)"
    )


# =============================================================================
# Ciclo de vida: todo `started` tiene su `completed` — y el fallo lleva el log
# =============================================================================
#
# La auditoría de la etapa 9 midió que `execute()` publicaba
# `pipeline.dyndolod.started` y luego `pipeline.dyndolod.completed` por TODOS sus
# caminos de salida salvo uno: la rama `except asyncio.CancelledError`. Un
# consumidor del bus (la GUI, el notificador de operador) veía "corriendo" para
# siempre tras una cancelación o un shutdown. Y el payload de fallo sólo llevaba
# el texto de las líneas terminales: ninguna pista de DÓNDE estaba el log que las
# produjo, así que un consumidor no podía adjuntarlo.


def _eventos_publicados(bus: AsyncMock) -> list[tuple[str, dict[str, object]]]:
    """``(topic, payload)`` de cada ``publish`` esperado, en orden."""
    return [(llamada.args[0].topic, llamada.args[0].payload) for llamada in bus.publish.await_args_list]


@pytest.mark.asyncio
async def test_la_cancelacion_antes_del_commit_publica_completed_fallido(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    mods = tmp_path / "mods"
    (mods / "DynDOLOD Output").mkdir(parents=True)
    runner = _mock_runner_with_output(mods)
    runner.run_full_pipeline = AsyncMock(side_effect=asyncio.CancelledError)
    service._runner = runner

    with pytest.raises(asyncio.CancelledError):
        await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    eventos = _eventos_publicados(mock_event_bus)
    assert [topic for topic, _ in eventos] == ["pipeline.dyndolod.started", "pipeline.dyndolod.completed"]
    completed = eventos[-1][1]
    assert completed["success"] is False
    assert completed["dyndolod_success"] is False
    assert completed["errors"], "la cancelación debe quedar nombrada en el evento terminal"
    assert "cancel" in str(completed["errors"][0]).lower()  # type: ignore[index]
    assert completed["log_paths"] == (), "una cancelación no adjunta logs: no hay un fallo de herramienta que explicar"


@pytest.mark.asyncio
async def test_la_cancelacion_post_commit_publica_completed_exitoso(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Tras el commit la etapa YA tuvo éxito: el evento terminal lo dice, no inventa un fallo."""
    mods = tmp_path / "mods"
    output_dir = mods / "DynDOLOD Output"
    output_dir.mkdir(parents=True)
    runner = _mock_runner_with_output(mods)

    async def _pipeline_ok(**_kwargs: object) -> DynDOLODPipelineResult:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "new.esp").write_text("NEW", encoding="utf-8")
        return _make_success_result(run_texgen=False)

    runner.run_full_pipeline = AsyncMock(side_effect=_pipeline_ok)
    runner.validate_dyndolod_output = AsyncMock(return_value=True)
    service._runner = runner

    with (
        patch.object(service, "_emit_flight_report", AsyncMock(side_effect=asyncio.CancelledError)),
        pytest.raises(asyncio.CancelledError),
    ):
        await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    eventos = _eventos_publicados(mock_event_bus)
    assert [topic for topic, _ in eventos] == ["pipeline.dyndolod.started", "pipeline.dyndolod.completed"]
    completed = eventos[-1][1]
    assert completed["success"] is True
    assert completed["dyndolod_success"] is True
    assert completed["errors"] == ()


@pytest.mark.asyncio
async def test_un_bus_caido_no_enmascara_la_cancelacion_y_deja_un_registro_identificable(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mods = tmp_path / "mods"
    (mods / "DynDOLOD Output").mkdir(parents=True)
    runner = _mock_runner_with_output(mods)
    runner.run_full_pipeline = AsyncMock(side_effect=asyncio.CancelledError)
    service._runner = runner
    # `started` entra; el `completed` de la cancelación encuentra el bus detenido.
    mock_event_bus.publish = AsyncMock(side_effect=[None, RuntimeError("el bus se detuvo")])

    with (
        caplog.at_level(logging.WARNING, logger="SkyClaw.DynDOLODPipelineService"),
        pytest.raises(asyncio.CancelledError),
    ):
        await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    registros = [r for r in caplog.records if getattr(r, "operation_type", None) == "dyndolod_completed_no_publicado"]
    assert len(registros) == 1
    assert registros[0].tx_id == 42
    assert getattr(registros[0], "pipeline_stage", None) is None, (
        "no publicar el evento terminal no es un fallo de la etapa 9: no debe contarse como tal"
    )


def _runner_con_firma_real(runner: AsyncMock, rutas: dict[str, pathlib.Path]) -> AsyncMock:
    """Doble de runner cuya firma de continuidad es la del runner REAL.

    ``_ruta_del_log`` se redirige al tmp y ``_firma_del_log``/``_digest_del_prefijo``
    se toman de la implementación de producción: un doble con su propio digest
    probaría el doble, no el contrato de procedencia. ``_firma_del_log`` resuelve el
    path por ``self._ruta_del_log``, así que redirigir ese método alcanza.
    """
    runner._ruta_del_log = MagicMock(side_effect=lambda tool: rutas[tool])
    runner._firma_del_log = DynDOLODRunner._firma_del_log.__get__(runner)
    runner._digest_del_prefijo = DynDOLODRunner._digest_del_prefijo.__get__(runner)
    return runner


def _log(path: pathlib.Path, texto: str = "") -> pathlib.Path:
    """Crea ``path`` con ``texto`` (creando el directorio padre) y lo devuelve."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(texto, encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_el_completed_fallido_lleva_el_log_que_esta_corrida_escribio(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Caso positivo: el log creció durante la corrida y su prefijo quedó intacto."""
    mods = tmp_path / "mods"
    (mods / "DynDOLOD Output").mkdir(parents=True)
    log = _log(tmp_path / "tool" / "Logs" / "DynDOLOD_SSE_log.txt", "[00:01] sesión anterior\n")
    runner = _runner_con_firma_real(_mock_runner_with_output(mods), {"TexGen": log, "DynDOLOD": log})

    async def _pipeline_que_falla(**_kwargs: object) -> DynDOLODPipelineResult:
        with log.open("a", encoding="utf-8") as fh:
            fh.write("[00:10] Fatal: Can not create path\n")  # lo escribe ESTA corrida
        raise DynDOLODExecutionError("boom")

    runner.run_full_pipeline = AsyncMock(side_effect=_pipeline_que_falla)
    service._runner = runner

    resultado = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert resultado["success"] is False
    assert _eventos_publicados(mock_event_bus)[-1][1]["log_paths"] == (str(log),)


@pytest.mark.asyncio
async def test_un_error_inesperado_del_runner_no_adjunta_logs_de_herramienta(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """El hermano CON evidencia: el handler de `Exception` arma su `completed`, sin logs.

    El log CRECIÓ durante la corrida —el archivo es de esta corrida, y la firma de
    continuidad lo demuestra— y aun así NO se adjunta: la firma prueba que la
    herramienta escribió, no que su fallo sea lo que se está reportando. El runner
    murió con una excepción que no es de dominio (``result is None``), así que no
    hay evidencia de un fallo de herramienta y el contrato de ``log_paths`` —que
    los reserva para eso— no se activa. Adjuntarlo mandaría al operador a leer un
    log que no explica nada.
    """
    mods = tmp_path / "mods"
    (mods / "DynDOLOD Output").mkdir(parents=True)
    log = _log(tmp_path / "tool" / "Logs" / "DynDOLOD_SSE_log.txt", "[00:01] sesión anterior\n")
    runner = _runner_con_firma_real(_mock_runner_with_output(mods), {"TexGen": log, "DynDOLOD": log})

    async def _pipeline_que_explota(**_kwargs: object) -> DynDOLODPipelineResult:
        with log.open("a", encoding="utf-8") as fh:
            fh.write("[00:10] algo salió mal\n")
        raise ValueError("estado inesperado")

    runner.run_full_pipeline = AsyncMock(side_effect=_pipeline_que_explota)
    service._runner = runner

    resultado = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert resultado["success"] is False
    assert _eventos_publicados(mock_event_bus)[-1][1]["log_paths"] == ()


@pytest.mark.asyncio
async def test_el_completed_exitoso_no_adjunta_logs(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    mods = tmp_path / "mods"
    output_dir = mods / "DynDOLOD Output"
    output_dir.mkdir(parents=True)
    runner = _mock_runner_with_output(mods)

    async def _pipeline_ok(**_kwargs: object) -> DynDOLODPipelineResult:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "new.esp").write_text("NEW", encoding="utf-8")
        return _make_success_result(run_texgen=False)

    runner.run_full_pipeline = AsyncMock(side_effect=_pipeline_ok)
    runner.validate_dyndolod_output = AsyncMock(return_value=True)
    service._runner = runner

    resultado = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert resultado["success"] is True
    assert _eventos_publicados(mock_event_bus)[-1][1]["log_paths"] == ()


@pytest.mark.asyncio
async def test_sin_firma_previa_no_se_adjunta_ninguna_ruta(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """Sin firma de continuidad no hay con qué demostrar autoría: se omite, no se adivina."""
    log = _log(tmp_path / "DynDOLOD_SSE_log.txt", "[00:10] Fatal: boom\n")
    runner = MagicMock()  # doble sin `_firma_del_log` real
    runner._ruta_del_log = MagicMock(return_value=log)

    assert await service._rutas_de_log_de_esta_corrida(runner, run_texgen=False, firmas_previas={}) == ()


@pytest.mark.asyncio
async def test_un_log_ausente_o_vacio_no_se_adjunta(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """Un log que no está, o que existe vacío, no es evidencia de nada."""
    ausente = tmp_path / "no_existe_log.txt"
    vacio = _log(tmp_path / "vacio_log.txt")
    runner = _runner_con_firma_real(_mock_runner_with_output(tmp_path), {"TexGen": ausente, "DynDOLOD": vacio})
    firmas = await service._firmar_logs_previos(runner, run_texgen=True)

    assert await service._rutas_de_log_de_esta_corrida(runner, run_texgen=True, firmas_previas=firmas) == ()


@pytest.mark.asyncio
async def test_las_rutas_de_log_sin_texgen_no_consideran_el_log_de_texgen(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """Con ``run_texgen=False`` el log de TexGen ni se sondea, aunque haya crecido."""
    texgen = _log(tmp_path / "TexGen_SSE_log.txt")
    dyndolod = _log(tmp_path / "DynDOLOD_SSE_log.txt")
    runner = _runner_con_firma_real(MagicMock(), {"TexGen": texgen, "DynDOLOD": dyndolod})

    firmas = await service._firmar_logs_previos(runner, run_texgen=True)
    # Las DOS herramientas escriben durante la corrida.
    texgen.write_text("[00:47] TexGen completed successfully\n", encoding="utf-8")
    dyndolod.write_text("[00:10] Fatal: boom\n", encoding="utf-8")

    sin = await service._rutas_de_log_de_esta_corrida(runner, run_texgen=False, firmas_previas=firmas)
    con = await service._rutas_de_log_de_esta_corrida(runner, run_texgen=True, firmas_previas=firmas)

    assert sin == (str(dyndolod),)
    assert con == (str(texgen), str(dyndolod)), "orden estable: TexGen primero, DynDOLOD después"


def test_el_payload_completed_declara_log_paths_como_tupla_estricta() -> None:
    from pydantic import ValidationError

    from sky_claw.app.core.event_payloads import DynDOLODPipelineCompletedPayload

    base: dict[str, object] = {
        "preset": "Medium",
        "run_texgen": False,
        "success": False,
        "texgen_success": False,
        "dyndolod_success": False,
        "errors": ("boom",),
        "duration_seconds": 1.0,
        "rolled_back": False,
    }
    assert DynDOLODPipelineCompletedPayload(**base).log_paths == ()  # type: ignore[arg-type]
    con_logs = DynDOLODPipelineCompletedPayload(**base, log_paths=("a.txt",))  # type: ignore[arg-type]
    assert con_logs.to_log_dict()["log_paths"] == ("a.txt",)
    with pytest.raises(ValidationError):
        DynDOLODPipelineCompletedPayload(**base, log_paths=["a.txt"])  # type: ignore[arg-type]


def test_todo_handler_terminal_de_execute_publica_el_evento_completed() -> None:
    """ENUMERA los handlers del `try` externo de `execute`; no muestrea.

    Es el `try` cuyo cuerpo sostiene el `AsyncExitStack` del pipeline: sus
    `except` son los caminos de salida terminales (los otros handlers de
    `execute` viven en callbacks internos y no cierran el ciclo de vida). La
    propiedad es *todo `started` tiene su `completed`*: la rama
    `CancelledError` era la única que no cumplía, y quedaba invisible porque
    ningún ancla ENUMERABA los handlers por esta propiedad.
    """
    ejecutar = _metodo_execute_ast()
    externos = [
        nodo
        for nodo in ejecutar.body
        if isinstance(nodo, ast.Try)
        and any(
            isinstance(hijo, ast.AsyncWith) and any("AsyncExitStack" in ast.unparse(i.context_expr) for i in hijo.items)
            for hijo in ast.walk(ast.Module(body=nodo.body, type_ignores=[]))
        )
    ]
    assert len(externos) == 1, "debe existir exactamente UN try externo con el AsyncExitStack del pipeline"

    nombres = sorted(_nombre_de_excepcion(h) for h in externos[0].handlers)
    assert nombres == [
        "DynDOLODExecutionError, DynDOLODTimeoutError",
        "Exception",
        "LockAcquisitionError",
        "_ActionManifestError",
        "_CertificacionPreservadaError",
        "asyncio.CancelledError",
    ], f"el conjunto de caminos terminales cambió: {nombres}"

    publicadores = {"_publicar_evento_terminal"}
    sin_evento = [
        _nombre_de_excepcion(handler)
        for handler in externos[0].handlers
        if not any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in publicadores
            for n in ast.walk(handler)
        )
    ]
    assert sin_evento == [], f"handlers terminales que dejan `started` sin `completed`: {sin_evento}"


# -----------------------------------------------------------------------------
# Contrato E — procedencia: la firma de continuidad, no el `mtime`
# -----------------------------------------------------------------------------
#
# `mtime` sólo dice que el archivo se TOCÓ; no dice QUIÉN lo tocó. Los casos de
# abajo son exactamente los que un filtro por marca temporal deja pasar —un log
# ajeno con la marca cerca del inicio, o uno que un proceso externo modifica
# durante la corrida— y que la firma de continuidad (tamaño + digest del prefijo,
# la MISMA técnica que el runner usa para su post-check) rechaza.


@pytest.mark.asyncio
async def test_un_log_que_no_crecio_no_se_adjunta_aunque_le_toquen_el_mtime(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """EL caso que ``mtime`` no puede rechazar: el archivo se toca pero NO crece.

    Es el log de una corrida anterior —o el de un proceso ajeno— con la marca
    temporal dentro de la ventana: cualquier filtro por marca lo daría por bueno y
    mandaría al operador a leer evidencia de otro día. Sin bytes nuevos no hay
    nada que atribuirle a esta corrida.
    """
    log = _log(tmp_path / "DynDOLOD_SSE_log.txt", "[00:47] corrida ANTERIOR: completed\n")
    runner = _runner_con_firma_real(MagicMock(), {"TexGen": log, "DynDOLOD": log})
    firmas = await service._firmar_logs_previos(runner, run_texgen=False)

    log.touch()  # la marca temporal pasa a "ahora"; el contenido, ni un byte

    assert await service._rutas_de_log_de_esta_corrida(runner, run_texgen=False, firmas_previas=firmas) == ()


@pytest.mark.asyncio
async def test_un_log_reescrito_mas_grande_no_se_adjunta(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """Creció, pero el prefijo CAMBIÓ: no fue un append, y no se recorta lo no demostrado."""
    log = _log(tmp_path / "DynDOLOD_SSE_log.txt", "AAAA\n")
    runner = _runner_con_firma_real(MagicMock(), {"TexGen": log, "DynDOLOD": log})
    firmas = await service._firmar_logs_previos(runner, run_texgen=False)

    log.write_text("BBBBBBBBBBBB\n", encoding="utf-8")  # reescritura: más grande, prefijo distinto

    assert await service._rutas_de_log_de_esta_corrida(runner, run_texgen=False, firmas_previas=firmas) == ()


@pytest.mark.asyncio
async def test_un_log_truncado_durante_la_corrida_no_se_adjunta(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """Achicó: el prefijo previo ya no está, así que no hay ventana atribuible."""
    log = _log(tmp_path / "DynDOLOD_SSE_log.txt", "linea vieja\n")
    runner = _runner_con_firma_real(MagicMock(), {"TexGen": log, "DynDOLOD": log})
    firmas = await service._firmar_logs_previos(runner, run_texgen=False)

    log.write_text("x", encoding="utf-8")

    assert await service._rutas_de_log_de_esta_corrida(runner, run_texgen=False, firmas_previas=firmas) == ()


@pytest.mark.asyncio
async def test_el_log_que_no_existia_antes_es_de_esta_corrida(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """No había log: todo el archivo lo escribió esta corrida, sin frontera que demostrar."""
    log = tmp_path / "DynDOLOD_SSE_log.txt"
    runner = _runner_con_firma_real(MagicMock(), {"TexGen": log, "DynDOLOD": log})
    firmas = await service._firmar_logs_previos(runner, run_texgen=False)

    log.write_text("[00:10] Fatal: boom\n", encoding="utf-8")

    assert await service._rutas_de_log_de_esta_corrida(runner, run_texgen=False, firmas_previas=firmas) == (str(log),)


@pytest.mark.asyncio
async def test_un_fallo_de_sondeo_no_reemplaza_el_error_principal(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """La procedencia es best-effort: sondear mal NO puede cambiar qué error se propaga.

    El sondeo corre DENTRO del handler que está reportando el fallo original. Si
    levantara, el error real del pipeline quedaría enmascarado por un fallo de
    filesystem del helper de observabilidad — exactamente lo que el principio
    "la observabilidad no cambia el resultado real" prohíbe.
    """
    mods = tmp_path / "mods"
    (mods / "DynDOLOD Output").mkdir(parents=True)
    runner = _mock_runner_with_output(mods)
    runner._ruta_del_log = MagicMock(side_effect=OSError("el path se fue"))
    runner.run_full_pipeline = AsyncMock(side_effect=DynDOLODExecutionError("boom"))
    service._runner = runner

    resultado = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert resultado["errors"] == ["boom"], "el error reportado sigue siendo el del pipeline, no el del sondeo"
    assert _eventos_publicados(mock_event_bus)[-1][1]["log_paths"] == ()


# -----------------------------------------------------------------------------
# Contrato A — el ciclo se cierra aunque la cancelación llegue ANTES del try
# -----------------------------------------------------------------------------


def _esperas_entre_started_y_el_try_protegido() -> list[ast.Await]:
    """Los ``ast.Await`` de ``execute`` que viven entre el `started` y el try protegido.

    ENUMERA; no muestrea. El try protegido es el que sostiene el ``AsyncExitStack``
    del pipeline; el `started` es la publicación que abre el ciclo de vida. Todo lo
    que se pueda SUSPENDER en el medio —y por lo tanto cancelar— tiene que estar
    cerrado por un handler que publique el evento terminal, o el consumidor del bus
    queda viendo "corriendo" para siempre.
    """
    ejecutar = _metodo_execute_ast()
    inicio = next(
        i
        for i, nodo in enumerate(ejecutar.body)
        if isinstance(nodo, ast.Expr) and isinstance(nodo.value, ast.Await) and "_publish_started" in ast.unparse(nodo)
    )
    fin = next(
        i
        for i, nodo in enumerate(ejecutar.body)
        if isinstance(nodo, ast.Try)
        and any(
            isinstance(hijo, ast.AsyncWith)
            and any("AsyncExitStack" in ast.unparse(item.context_expr) for item in hijo.items)
            for hijo in ast.walk(ast.Module(body=nodo.body, type_ignores=[]))
        )
    )
    assert inicio < fin, "`_publish_started` debe publicarse antes del try protegido"
    return [n for nodo in ejecutar.body[inicio + 1 : fin] for n in ast.walk(nodo) if isinstance(n, ast.Await)]


def test_toda_espera_entre_started_y_el_try_protegido_cierra_el_ciclo() -> None:
    """ENUMERA los puntos de suspensión entre `started` y el try protegido.

    La propiedad es *todo `started` tiene su `completed`*. Un `await` cancelable es
    el ÚNICO modo de salir de esa región sin publicar el evento terminal —ahí no
    hay ningún `raise` propio—, y hasta T2 la región no tenía cinturón: una
    cancelación en el gate de resume dejaba al consumidor creyendo que la etapa
    seguía corriendo. El ancla recorre los `await` REALES del método, así que
    agregar uno nuevo sin cinturón la rompe: no hay caso escrito a mano que ataje
    al tercero.

    Las publicaciones del evento terminal se excluyen del universo: si el `publish`
    mismo se cancela, no hay garantía que reclamar (y el cinturón tampoco la
    inventaría).
    """
    publicadores = {"_publicar_evento_terminal"}
    esperas = [
        espera
        for espera in _esperas_entre_started_y_el_try_protegido()
        if not any(publicador in ast.unparse(espera.value) for publicador in publicadores)
    ]
    assert esperas, "no se detectaron esperas entre `started` y el try protegido: el ancla quedaría vacía"
    assert any("_consultar_resume" in ast.unparse(espera.value) for espera in esperas), (
        "el gate de resume dejó de estar entre `started` y el try protegido: revisar esta ancla"
    )

    ejecutar = _metodo_execute_ast()
    sin_cinturon = sorted(
        ast.unparse(espera.value)[:70]
        for espera in esperas
        if not any(
            isinstance(nodo, ast.Try)
            and nodo.lineno <= espera.lineno <= (nodo.end_lineno or nodo.lineno)
            and any(
                isinstance(llamada, ast.Call)
                and isinstance(llamada.func, ast.Attribute)
                and llamada.func.attr in publicadores
                for handler in nodo.handlers
                for llamada in ast.walk(handler)
            )
            for nodo in ast.walk(ejecutar)
        )
    )
    assert sin_cinturon == [], (
        f"esperas cancelables entre `started` y el try protegido sin un handler que publique el evento "
        f"terminal: {sin_cinturon}"
    )


@pytest.mark.asyncio
async def test_la_cancelacion_en_el_gate_de_resume_publica_el_evento_terminal(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """`started` ya se publicó y este `await` vive FUERA del try protegido.

    Antes del cinturón, la cancelación acá salía sin evento terminal: el consumidor
    del bus quedaba con el ciclo abierto para siempre.
    """
    mods = tmp_path / "mods"
    (mods / "DynDOLOD Output").mkdir(parents=True)
    service._runner = _mock_runner_with_output(mods)
    service._consultar_resume = AsyncMock(side_effect=asyncio.CancelledError)

    with pytest.raises(asyncio.CancelledError):
        await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    eventos = _eventos_publicados(mock_event_bus)
    assert [topic for topic, _ in eventos] == ["pipeline.dyndolod.started", "pipeline.dyndolod.completed"]
    assert eventos[-1][1]["success"] is False
    assert eventos[-1][1]["log_paths"] == ()


@pytest.mark.asyncio
async def test_un_fallo_del_gate_de_resume_publica_el_evento_terminal_y_propaga_lo_mismo(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """El hermano simétrico: un fallo inesperado del gate tampoco deja el ciclo abierto."""
    mods = tmp_path / "mods"
    (mods / "DynDOLOD Output").mkdir(parents=True)
    service._runner = _mock_runner_with_output(mods)
    service._consultar_resume = AsyncMock(side_effect=RuntimeError("la base no responde"))

    with pytest.raises(RuntimeError, match="la base no responde"):
        await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    eventos = _eventos_publicados(mock_event_bus)
    assert [topic for topic, _ in eventos] == ["pipeline.dyndolod.started", "pipeline.dyndolod.completed"]
    assert eventos[-1][1]["errors"] == ("la base no responde",)


# -----------------------------------------------------------------------------
# Contrato B — la publicación del evento terminal no debilita el cierre R3
# -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_una_segunda_cancelacion_durante_la_publicacion_conserva_el_cierre(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Cancelación original → cleanup → publicación del terminal → SEGUNDA cancelación.

    El orden se verifica con checkpoints causales (``asyncio.Event``), no con
    sleeps: cuando el bus queda bloqueado, el cierre transaccional YA corrió. La
    segunda cancelación se propaga —no se convierte en un evento de éxito— y el
    intento de publicar no reemplaza nada: ``best-effort`` no captura
    ``CancelledError``.
    """
    mods = tmp_path / "mods"
    (mods / "DynDOLOD Output").mkdir(parents=True)
    runner = _mock_runner_with_output(mods)
    runner.run_full_pipeline = AsyncMock(side_effect=asyncio.CancelledError)
    service._runner = runner

    cierre_terminado = asyncio.Event()
    publicando = asyncio.Event()
    bus_bloqueado = asyncio.Event()
    publicaciones: list[str] = []

    cerrar_original = service._cerrar_tx_tras_rollback

    async def _cerrar(*args: object, **kwargs: object) -> bool:
        resultado = await cerrar_original(*args, **kwargs)  # type: ignore[arg-type]
        cierre_terminado.set()
        return resultado

    service._cerrar_tx_tras_rollback = _cerrar  # type: ignore[method-assign]

    async def _publish(evento: object) -> None:
        publicaciones.append(getattr(evento, "topic", ""))
        if len(publicaciones) == 1:
            return  # `started` entra
        assert cierre_terminado.is_set(), "el evento terminal se intentó ANTES de cerrar la transacción"
        publicando.set()
        await bus_bloqueado.wait()  # el bus se queda colgado

    mock_event_bus.publish = AsyncMock(side_effect=_publish)

    tarea = asyncio.create_task(service.execute(preset="Medium", run_texgen=False, create_snapshot=True))
    await asyncio.wait_for(publicando.wait(), timeout=5)
    tarea.cancel()  # SEGUNDA cancelación, con el bus bloqueado

    with pytest.raises(asyncio.CancelledError):
        await tarea

    assert publicaciones == ["pipeline.dyndolod.started", "pipeline.dyndolod.completed"], (
        "no hay un tercer evento: la cancelación durante la publicación no fabrica un éxito"
    )


# -----------------------------------------------------------------------------
# Contrato C — el `rolled_back` del payload refleja el rollback REAL
# -----------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("rollback_real", "esperado"), [(True, True), (False, False)])
async def test_el_evento_de_cancelacion_reporta_el_rollback_real(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
    rollback_real: bool,
    esperado: bool,
) -> None:
    """El payload de cancelación no inventa un rollback: reporta el que ocurrió.

    El cierre transaccional se reemplaza por un doble porque lo que se ancla acá es
    el CALL SITE: el donor pasó de descartar el retorno de ``_cerrar_tx_tras_rollback``
    a usarlo. Una versión que volviera a descartarlo publicaría ``rolled_back=False``
    en los dos casos y este test la mata.
    """
    mods = tmp_path / "mods"
    (mods / "DynDOLOD Output").mkdir(parents=True)
    runner = _mock_runner_with_output(mods)
    runner.run_full_pipeline = AsyncMock(side_effect=asyncio.CancelledError)
    service._runner = runner
    service._cerrar_tx_tras_rollback = AsyncMock(return_value=rollback_real)  # type: ignore[method-assign]

    with pytest.raises(asyncio.CancelledError):
        await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    completed = _eventos_publicados(mock_event_bus)[-1][1]
    assert completed["rolled_back"] is esperado
    assert completed["success"] is False, "un rollback confirmado no convierte la cancelación en éxito"


@pytest.mark.asyncio
async def test_el_cierre_transaccional_se_ejecuta_antes_de_publicar_el_terminal(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """La observabilidad es POSTERIOR al cierre: el evento no puede interrumpir el cleanup."""
    mods = tmp_path / "mods"
    (mods / "DynDOLOD Output").mkdir(parents=True)
    runner = _mock_runner_with_output(mods)
    runner.run_full_pipeline = AsyncMock(side_effect=asyncio.CancelledError)
    service._runner = runner

    orden: list[str] = []
    cerrar_original = service._cerrar_tx_tras_rollback

    async def _cerrar(*args: object, **kwargs: object) -> bool:
        orden.append("cierre")
        return await cerrar_original(*args, **kwargs)  # type: ignore[arg-type]

    service._cerrar_tx_tras_rollback = _cerrar  # type: ignore[method-assign]

    async def _publish(evento: object) -> None:
        if getattr(evento, "topic", "") == "pipeline.dyndolod.completed":
            orden.append("completed")

    mock_event_bus.publish = AsyncMock(side_effect=_publish)

    with pytest.raises(asyncio.CancelledError):
        await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert orden == ["cierre", "completed"], f"el evento terminal debe publicarse DESPUÉS del cierre: {orden}"


# -----------------------------------------------------------------------------
# R1/R2 — el sondeo de logs no puede suprimir el evento terminal
# -----------------------------------------------------------------------------
#
# `_rutas_de_log_de_esta_corrida` sondea en un worker (`asyncio.to_thread`), y una
# cancelación durante ese await interrumpía el handler de error ANTES de que
# `_publish_completed` empezara. Python NO redirige las excepciones que nacen
# dentro de un `except` hacia sus handlers hermanos: la CancelledError salía del
# `except (DynDOLODExecutionError, ...)` sin pasar por el handler de cancelación, y
# el consumidor del bus quedaba viendo "corriendo" para siempre. La atribución se
# movió al unwind del `AsyncExitStack`, así que el handler ya no espera nada para
# publicar.


@pytest.mark.asyncio
async def test_un_sondeo_cancelado_no_suprime_el_evento_terminal(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Cancelación DURANTE el sondeo: el terminal se publica igual y la cancelación sube.

    Antes del fix, el `await` del sondeo vivía en la lista de argumentos de
    `_publish_completed`: la CancelledError se levantaba evaluando el argumento, el
    `publish` nunca se invocaba y el ciclo quedaba abierto. Acá el sondeo corre en
    el unwind y su cancelación no puede suprimir la publicación.
    """
    mods = tmp_path / "mods"
    (mods / "DynDOLOD Output").mkdir(parents=True)
    runner = _mock_runner_with_output(mods)
    runner.run_full_pipeline = AsyncMock(side_effect=DynDOLODExecutionError("boom"))
    service._runner = runner
    service._rutas_de_log_de_esta_corrida = AsyncMock(side_effect=asyncio.CancelledError)  # type: ignore[method-assign]

    with pytest.raises(asyncio.CancelledError):
        await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    eventos = _eventos_publicados(mock_event_bus)
    assert [topic for topic, _ in eventos] == ["pipeline.dyndolod.started", "pipeline.dyndolod.completed"], (
        "una cancelación durante el sondeo NO puede dejar el ciclo abierto"
    )
    assert eventos[-1][1]["log_paths"] == ()


# -----------------------------------------------------------------------------
# R3 — una sola intención de publicación terminal por ciclo
# -----------------------------------------------------------------------------
#
# `CoreEventBus.publish` crea una Task interna para `queue.put` y espera
# `asyncio.wait({publisher_task, dispatch_task})`. Una cancelación del caller puede
# aterrizar cuando el evento YA entró a la cola pero la confirmación no volvió: el
# desenlace es ambiguo. El handler de cancelación publicaba OTRO `completed` —dos
# terminales para el mismo ciclo, con distinto `rolled_back`—.


@pytest.mark.asyncio
async def test_una_cancelacion_durante_la_publicacion_del_exito_no_duplica_el_terminal(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """El bus admite el evento y RETIENE la confirmación; llega una cancelación.

    Debe observarse un máximo de UN evento terminal admitido. El bus de prueba
    encole (appendea) y se cuelgue en el primer `completed`: ése es exactamente el
    estado ambiguo —admitido, sin confirmar— en el que reintentar duplica.
    """
    mods = tmp_path / "mods"
    output_dir = mods / "DynDOLOD Output"
    output_dir.mkdir(parents=True)
    runner = _mock_runner_with_output(mods)

    async def _pipeline_ok(**_kwargs: object) -> DynDOLODPipelineResult:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "new.esp").write_text("NEW", encoding="utf-8")
        return _make_success_result(run_texgen=False)

    runner.run_full_pipeline = AsyncMock(side_effect=_pipeline_ok)
    runner.validate_dyndolod_output = AsyncMock(return_value=True)
    service._runner = runner

    publicaciones: list[str] = []
    publicando = asyncio.Event()
    bus_bloqueado = asyncio.Event()

    async def _publish(evento: object) -> None:
        topic = getattr(evento, "topic", "")
        publicaciones.append(topic)
        if topic == "pipeline.dyndolod.completed" and publicaciones.count(topic) == 1:
            publicando.set()
            await bus_bloqueado.wait()  # admisión sin confirmación

    mock_event_bus.publish = AsyncMock(side_effect=_publish)

    tarea = asyncio.create_task(service.execute(preset="Medium", run_texgen=False, create_snapshot=True))
    await asyncio.wait_for(publicando.wait(), timeout=5)
    tarea.cancel()

    with pytest.raises(asyncio.CancelledError):
        await tarea

    assert publicaciones == ["pipeline.dyndolod.started", "pipeline.dyndolod.completed"], (
        f"un máximo de UN evento terminal admitido por ciclo: {publicaciones}"
    )


@pytest.mark.asyncio
async def test_un_bus_caido_al_publicar_el_exito_no_convierte_la_corrida_en_fallo(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """La observabilidad NO puede modificar el resultado real de la operación.

    Un fallo del bus en la publicación del ÉXITO caía en el handler genérico y la
    corrida —que generó y commiteó los LODs— terminaba reportándose como fallida.
    """
    mods = tmp_path / "mods"
    output_dir = mods / "DynDOLOD Output"
    output_dir.mkdir(parents=True)
    runner = _mock_runner_with_output(mods)

    async def _pipeline_ok(**_kwargs: object) -> DynDOLODPipelineResult:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "new.esp").write_text("NEW", encoding="utf-8")
        return _make_success_result(run_texgen=False)

    runner.run_full_pipeline = AsyncMock(side_effect=_pipeline_ok)
    runner.validate_dyndolod_output = AsyncMock(return_value=True)
    service._runner = runner

    async def _publish(evento: object) -> None:
        if getattr(evento, "topic", "") == "pipeline.dyndolod.completed":
            raise RuntimeError("el bus se cayó")

    mock_event_bus.publish = AsyncMock(side_effect=_publish)

    resultado = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert resultado["success"] is True, "el bus caído no puede convertir un éxito en fallo"


@pytest.mark.asyncio
async def test_un_bus_caido_en_un_retorno_controlado_no_reemplaza_el_resultado(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Un fallo del bus no puede reemplazar un retorno controlado por una excepción."""
    service._ensure_runner = MagicMock(side_effect=DynDOLODExecutionError("no hay runner"))  # type: ignore[method-assign]
    mock_event_bus.publish = AsyncMock(side_effect=[None, RuntimeError("el bus se cayó")])

    with caplog.at_level(logging.WARNING, logger="SkyClaw.DynDOLODPipelineService"):
        resultado = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert resultado["success"] is False
    assert "no hay runner" in resultado["message"], "el retorno controlado sobrevive al bus caído"
    assert any(getattr(r, "operation_type", None) == "dyndolod_completed_no_publicado" for r in caplog.records), (
        "el fallo del bus se registra, no se oculta"
    )


# -----------------------------------------------------------------------------
# R4 — `rolled_back` no puede expresar "no queda nada que revertir"
# -----------------------------------------------------------------------------


def test_el_rolled_back_del_evento_exige_una_transaccion() -> None:
    """ENUMERA los desenlaces transaccionales; no muestrea uno.

    El caso que motivó el fix es el VACUO: ``_cerrar_tx_tras_rollback`` devuelve
    ``True`` sin transacción abierta —"no queda nada que revertir"— y el evento lo
    publicaba como "se revirtió". Los demás desenlaces se enumeran para que
    ninguno pueda colapsar en ``True`` por accidente.
    """
    from sky_claw.local.tools.dyndolod_service import _rolled_back_del_evento

    desenlaces: dict[str, tuple[int | None, bool]] = {
        "sin_transaccion": (None, True),
        "sin_transaccion_sin_confirmar": (None, False),
        "rollback_confirmado": (42, True),
        "rollback_incompleto": (42, False),
        "tx_pendiente": (42, False),
        "commit_durable": (42, False),
        "mutacion_preservada": (42, False),
    }

    assert {
        nombre: _rolled_back_del_evento(tx_id=tx_id, confirmado=confirmado)
        for nombre, (tx_id, confirmado) in desenlaces.items()
    } == {
        "sin_transaccion": False,
        "sin_transaccion_sin_confirmar": False,
        "rollback_confirmado": True,
        "rollback_incompleto": False,
        "tx_pendiente": False,
        "commit_durable": False,
        "mutacion_preservada": False,
    }


@pytest.mark.asyncio
async def test_la_cancelacion_durante_la_adquisicion_del_lock_no_reporta_rollback(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Cancelación ANTES de que nazca ``tx_id``: no hubo transacción ni mutación.

    `_cerrar_tx_tras_rollback(None, [], ...)` devuelve ``True`` por el caso vacuo,
    y el evento lo publicaba como "se revirtió" sobre una corrida que nunca abrió
    TX ni tocó un archivo. El runner se inyecta ya construido para llegar al lock:
    la cancelación tiene que caer en ``acquire_lock``, no antes del spawn.
    """
    mods = tmp_path / "mods"
    (mods / "DynDOLOD Output").mkdir(parents=True)
    service._runner = _mock_runner_with_output(mods)
    service._lock_manager.acquire_lock = AsyncMock(side_effect=asyncio.CancelledError)

    with pytest.raises(asyncio.CancelledError):
        await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    completed = _eventos_publicados(mock_event_bus)[-1][1]
    assert completed["rolled_back"] is False, "sin transacción no hubo rollback que reportar"
    assert completed["success"] is False


# -----------------------------------------------------------------------------
# R5 — la atribución se decide BAJO lease, no después de soltarla
# -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_la_atribucion_de_logs_no_acepta_el_log_de_otra_corrida(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """Corrida A no escribe el log; corrida B lo escribe DESPUÉS de soltar la lease.

    El hook de B es ``_cerrar_tx_tras_rollback``, que corre en el handler —o sea
    DESPUÉS del unwind del ``AsyncExitStack``, con las leases ya liberadas—: es el
    punto causal exacto en el que otra corrida pudo adquirir el ritual de etapa 9 y
    apendar al mismo archivo. Si la atribución se decidiera ahí, el prefijo viejo
    seguiría intacto, el archivo habría crecido y A publicaría el log de B como
    propio: la firma de continuidad demuestra el append, NO quién lo hizo.
    """
    mods = tmp_path / "mods"
    (mods / "DynDOLOD Output").mkdir(parents=True)
    log = tmp_path / "tool" / "Logs" / "DynDOLOD_SSE_log.txt"  # A: el log NO existe al firmar
    runner = _runner_con_firma_real(_mock_runner_with_output(mods), {"TexGen": log, "DynDOLOD": log})
    runner.run_full_pipeline = AsyncMock(side_effect=DynDOLODExecutionError("boom"))
    service._runner = runner

    cerrar_original = service._cerrar_tx_tras_rollback

    async def _cerrar(*args: object, **kwargs: object) -> bool:
        # La lease YA se soltó: acá escribe la corrida B.
        _log(log, "[00:10] corrida B: Fatal\n")
        return await cerrar_original(*args, **kwargs)  # type: ignore[arg-type]

    service._cerrar_tx_tras_rollback = _cerrar  # type: ignore[method-assign]

    resultado = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert resultado["success"] is False
    assert _eventos_publicados(mock_event_bus)[-1][1]["log_paths"] == (), (
        "la corrida A no escribió ese log: la ruta que aparece después de soltar la lease es de B"
    )


# -----------------------------------------------------------------------------
# R6 — la causa del fallo sale de la evidencia del runner, no del log nuevo
# -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_un_fallo_de_journal_posterior_al_runner_no_adjunta_logs_de_herramienta(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """El log CRECIÓ —la herramienta corrió y escribió—, pero el fallo es del journal.

    Adjuntarlo mandaría al operador a leer un log que no explica nada. La
    evidencia es el resultado REAL del runner (``success=True``): la corrida
    terminó bien y el fallo es POSTERIOR.
    """
    mods = tmp_path / "mods"
    output_dir = mods / "DynDOLOD Output"
    output_dir.mkdir(parents=True)
    log = _log(tmp_path / "tool" / "Logs" / "DynDOLOD_SSE_log.txt", "[00:01] sesión anterior\n")
    runner = _runner_con_firma_real(_mock_runner_with_output(mods), {"TexGen": log, "DynDOLOD": log})

    async def _pipeline_ok(**_kwargs: object) -> DynDOLODPipelineResult:
        with log.open("a", encoding="utf-8") as fh:
            fh.write("[00:10] DynDOLOD completed successfully\n")
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "new.esp").write_text("NEW", encoding="utf-8")
        return _make_success_result(run_texgen=False)

    runner.run_full_pipeline = AsyncMock(side_effect=_pipeline_ok)
    runner.validate_dyndolod_output = AsyncMock(return_value=True)
    service._runner = runner
    service._journal.commit_transaction = AsyncMock(side_effect=RuntimeError("journal caído"))

    resultado = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert resultado["success"] is False
    assert "journal caído" in resultado["message"]
    assert _eventos_publicados(mock_event_bus)[-1][1]["log_paths"] == (), (
        "el fallo es del journal: los logs de las herramientas no son la causa"
    )


@pytest.mark.asyncio
async def test_fallo_de_commit_restaura_la_salida_previa(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """H-3: el cierre SIN handoff commitea ANTES de confirmar los move-aside, así que un
    commit fallido revierte de verdad: el historial que diga «deshecha» no miente.

    Por eso no usa ``commitear_o_avisar``. Los dos cierres CON handoff confirman el disco
    primero y sí lo usan: ``test_dyndolod_handoff_durable.py``.
    """
    mods = tmp_path / "mods"
    output_dir = mods / "DynDOLOD Output"
    output_dir.mkdir(parents=True)
    (output_dir / "old.esp").write_text("OLD", encoding="utf-8")
    runner = _mock_runner_with_output(mods)

    async def _pipeline_ok(**_kwargs: object) -> DynDOLODPipelineResult:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "new.esp").write_text("NEW", encoding="utf-8")
        return _make_success_result(run_texgen=False)

    runner.run_full_pipeline = AsyncMock(side_effect=_pipeline_ok)
    runner.validate_dyndolod_output = AsyncMock(return_value=True)
    service._runner = runner
    service._journal.commit_transaction = AsyncMock(side_effect=RuntimeError("journal caído"))

    resultado = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert resultado["success"] is False
    # El fallo tiene que ser el del commit, con la salida nueva ya generada: si no, ``old.esp`` nunca se movió.
    runner.run_full_pipeline.assert_awaited_once()
    service._journal.commit_transaction.assert_awaited_once()
    assert {p.name: p.read_text(encoding="utf-8") for p in output_dir.iterdir()} == {"old.esp": "OLD"}, resultado


@pytest.mark.asyncio
async def test_un_fallo_antes_del_spawn_no_adjunta_log(
    service: DynDOLODPipelineService,
    mock_event_bus: AsyncMock,
    tmp_path: pathlib.Path,
) -> None:
    """El runner murió antes de escribir: no hay bytes nuevos que atribuir.

    La firma de continuidad ya lo rechaza —no creció—, y el contrato de
    ``log_paths`` no se activa: no hay un fallo de herramienta que explicar.
    """
    mods = tmp_path / "mods"
    (mods / "DynDOLOD Output").mkdir(parents=True)
    log = _log(tmp_path / "tool" / "Logs" / "DynDOLOD_SSE_log.txt", "[00:01] sesión anterior\n")
    runner = _runner_con_firma_real(_mock_runner_with_output(mods), {"TexGen": log, "DynDOLOD": log})
    runner.run_full_pipeline = AsyncMock(side_effect=DynDOLODExecutionError("el binario no arrancó"))
    service._runner = runner

    resultado = await service.execute(preset="Medium", run_texgen=False, create_snapshot=True)

    assert resultado["success"] is False
    assert _eventos_publicados(mock_event_bus)[-1][1]["log_paths"] == ()


# -----------------------------------------------------------------------------
# FASE 4 — el ancla de handlers no cubría las salidas tempranas
# -----------------------------------------------------------------------------
#
# El Test Oracle lo marcó: el ancla de handlers terminales inspecciona el `try`
# principal (el que sostiene el `AsyncExitStack`) y los gates PREVIOS al lock —el
# runner, el workspace, las rutas de config, el perfil MO2, el gate de resume—
# quedaban afuera. Todos publican, pero nada ENUMERABA esa familia.


def _salidas_tempranas_de_execute() -> list[ast.Return]:
    """Los ``return`` de ``execute`` posteriores a ``_publish_started`` y previos al try.

    ENUMERA; no muestrea. El ciclo empieza cuando se publica ``started``: desde
    ahí, toda salida SIN excepción tiene que cerrarlo con su ``completed``. Las
    salidas ANTERIORES —el modo preview y el preflight en rojo— no abrieron ciclo
    (nunca publicaron ``started``), así que quedan fuera por construcción y no
    cuentan como "sin cierre". Ninguna de estas salidas vive bajo el `try` cuyo
    cuerpo sostiene el ``AsyncExitStack``, así que el ancla de handlers terminales
    no las alcanza: por eso se enumeran aparte.
    """
    ejecutar = _metodo_execute_ast()
    fin = next(
        i
        for i, nodo in enumerate(ejecutar.body)
        if isinstance(nodo, ast.Try)
        and any(
            isinstance(hijo, ast.AsyncWith)
            and any("AsyncExitStack" in ast.unparse(item.context_expr) for item in hijo.items)
            for hijo in ast.walk(ast.Module(body=nodo.body, type_ignores=[]))
        )
    )
    inicio = next(
        i
        for i, nodo in enumerate(ejecutar.body[:fin])
        if any(
            isinstance(llamada, ast.Call)
            and isinstance(llamada.func, ast.Attribute)
            and llamada.func.attr == "_publish_started"
            for llamada in ast.walk(nodo)
        )
    )
    return [n for nodo in ejecutar.body[inicio + 1 : fin] for n in ast.walk(nodo) if isinstance(n, ast.Return)]


def _contenedor_mas_cercano(nodo: ast.AST, raiz: ast.AST) -> ast.AST | None:
    """La sentencia compuesta MÁS CERCANA que contiene a ``nodo``."""
    candidatos = [
        c
        for c in ast.walk(raiz)
        if isinstance(c, (ast.If, ast.Try, ast.For, ast.While, ast.With, ast.AsyncWith))
        and c.lineno <= nodo.lineno <= (c.end_lineno or c.lineno)
    ]
    if not candidatos:
        return None
    return min(candidatos, key=lambda c: (c.end_lineno or c.lineno) - c.lineno)


def _la_rama_publica(nodo: ast.Return, ejecutar: ast.AST, publicadores: set[str]) -> bool:
    """¿La rama MÁS CERCANA que contiene a ``nodo`` publica el evento terminal?"""
    contenedor = _contenedor_mas_cercano(nodo, ejecutar)
    if contenedor is None:
        return False
    return any(
        isinstance(llamada, ast.Call) and isinstance(llamada.func, ast.Attribute) and llamada.func.attr in publicadores
        for llamada in ast.walk(contenedor)
    )


def test_toda_salida_temprana_de_execute_publica_el_evento_terminal() -> None:
    """Cada ``return`` previo al try protegido vive en una rama que publica.

    La propiedad es *todo `started` tiene su `completed`*. Un `return` temprano
    sale del ciclo SIN excepción, así que el único cierre posible es una
    publicación explícita en su propia rama. El ancla enumera los `return` reales
    del método: agregar un gate nuevo sin publicación la rompe.
    """
    publicadores = {"_publicar_evento_terminal"}
    ejecutar = _metodo_execute_ast()
    salidas = _salidas_tempranas_de_execute()
    assert salidas, "no se detectaron salidas tempranas: el ancla quedaría vacía"

    sin_publicacion = sorted(
        f"linea {nodo.lineno}: {ast.unparse(nodo)[:70]}"
        for nodo in salidas
        if not _la_rama_publica(nodo, ejecutar, publicadores)
    )
    assert sin_publicacion == [], (
        f"salidas tempranas de `execute` que cierran el ciclo sin publicar el evento terminal: {sin_publicacion}"
    )


# ---------------------------------------------------------------------------
# #592 finding 2 — el mod anterior sobrevive al packaging, también sin snapshot
# ---------------------------------------------------------------------------
#
# El defecto vivía en `_empaquetar_sincrono` (runner), pero su consecuencia se
# decide en el SERVICIO: con `create_snapshot=True` el `DirectoryRollback` del
# servicio ya apartaba `mods/DynDOLOD Output` antes del run, así que el `rmtree`
# del packaging era un no-op y el backup estaba a salvo. Con
# `create_snapshot=False` —renuncia válida del operador— no había ninguna red.
# Por eso los tests de abajo corren el `execute` REAL con `create_snapshot=False`:
# son la mitad que el runner aislado no puede demostrar.


def _arbol_de(raiz: pathlib.Path) -> dict[str, bytes]:
    if not raiz.exists():
        return {}
    return {p.relative_to(raiz).as_posix(): p.read_bytes() for p in sorted(raiz.rglob("*")) if p.is_file()}


def _sin_espacio(monkeypatch: pytest.MonkeyPatch, libres: int = 1) -> None:
    monkeypatch.setattr(
        sky_claw.local.tools.dyndolod_runner.shutil,
        "disk_usage",
        lambda _p: types.SimpleNamespace(total=libres, used=0, free=libres),
    )


@pytest.mark.asyncio
async def test_592_f2_sin_snapshot_el_mod_previo_sobrevive_al_enospc(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1 de extremo a extremo: `create_snapshot=False` + ENOSPC ⇒ previo intacto.

    Es la reproducción del finding 2 sobre el camino real del servicio. Antes del
    fix, el `rmtree` del packaging borraba `mods/TexGen Output` y RECIÉN DESPUÉS
    medía el espacio: la corrida fallaba y el operador quedaba sin su generación
    anterior, sin backup y sin nada que el rollback del servicio pudiera
    restaurar (no había snapshot que restaurar).
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    texgen_staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    service._runner = runner

    mod_previo = config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME
    (mod_previo / "textures" / "terrain").mkdir(parents=True)
    (mod_previo / "textures" / "terrain" / "viejo.dds").write_bytes(b"VIEJO")
    (mod_previo / "meta.ini").write_bytes(b"[General]\nname=TexGen Output\n")
    antes = _arbol_de(mod_previo)
    assert antes, "el escenario exige un mod previo poblado"

    _sin_espacio(monkeypatch)
    fake = _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(
            tmp_path,
            "TexGen",
            lambda: _escribir_salida(texgen_staging, "nuevo.dds", b"NUEVO"),
        ),
    )
    with patch.object(runner, "_execute_process", fake):
        resultado = await service.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    assert resultado["success"] is False, "sin espacio el pipeline no puede reportar éxito"
    assert _arbol_de(mod_previo) == antes, "el mod previo se perdió al fallar por ENOSPC sin snapshot"
    residuos = sorted(p.name for p in config.mo2_mods_path.iterdir() if ".rollback-" in p.name)
    assert residuos == [], "un rechazo por capacidad no debe dejar residuo de move-aside"


@pytest.mark.asyncio
async def test_592_f2_con_snapshot_el_rollback_del_servicio_no_se_duplica(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P7 — `create_snapshot=True`: el protocolo del servicio queda intacto.

    Con snapshot, el servicio ya apartó el mod antes del run, así que la
    sustitución del packaging NO tiene nada que mover. Lo que se ancla acá es que
    los dos protocolos conviven: no aparece un segundo move-aside, y el rollback
    del servicio sigue devolviendo el mod previo byte-exacto cuando la corrida
    falla.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    texgen_staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    service._runner = runner

    mod_previo = config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME
    (mod_previo / "textures").mkdir(parents=True)
    (mod_previo / "textures" / "viejo.dds").write_bytes(b"VIEJO")
    (mod_previo / "meta.ini").write_bytes(b"[General]\nname=TexGen Output\n")
    antes = _arbol_de(mod_previo)

    _sin_espacio(monkeypatch)
    fake = _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(
            tmp_path,
            "TexGen",
            lambda: _escribir_salida(texgen_staging, "nuevo.dds", b"NUEVO"),
        ),
    )
    with patch.object(runner, "_execute_process", fake):
        resultado = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert resultado["success"] is False
    assert _arbol_de(mod_previo) == antes, "el rollback del servicio no devolvió el mod previo"
    residuos = sorted(p.name for p in config.mo2_mods_path.iterdir() if ".rollback-" in p.name)
    assert residuos == [], "los dos protocolos de rollback dejaron residuo: revisar doble move-aside"


@pytest.mark.asyncio
async def test_592_f2_el_servicio_cablea_el_veto_de_lease_al_packaging(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """P10 — el veto de lease llega al packaging, y es el MISMO del servicio.

    Sin este cableado, la sustitución restauraría su backup sobre la salida de un
    dueño concurrente cuando la lease ya se perdió: el hallazgo de Codex #399
    reintroducido en una superficie nueva. Se verifica sobre la llamada real, no
    sobre la intención del fix.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    texgen_staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    service._runner = runner

    # El empaquetado de TexGen ACÁ SÍ termina bien (el sujeto es el cableado del
    # veto, no el fallo), así que la corrida sigue hasta el preflight de la etapa
    # DynDOLOD. Sin `Data` física el servicio aborta antes de ese packaging y el
    # test pasaría por vacío (`vetos == []`) en vez de por el cableado.
    (config.game_path / "Data").mkdir()

    vetos: list[object] = []
    empaquetar_real = runner._package_output_as_mod

    async def _espiar(output_path, mod_name, *, preservar_directorio_raiz=False, veto_de_rollback=None):
        vetos.append(veto_de_rollback)
        return await empaquetar_real(
            output_path,
            mod_name,
            preservar_directorio_raiz=preservar_directorio_raiz,
            veto_de_rollback=veto_de_rollback,
        )

    fake = _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(
            tmp_path,
            "TexGen",
            lambda: _escribir_salida(texgen_staging, "nuevo.dds", b"NUEVO"),
        ),
    )
    with (
        patch.object(runner, "_execute_process", fake),
        patch.object(runner, "_package_output_as_mod", side_effect=_espiar),
    ):
        await service.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    assert vetos, "el packaging no llegó a invocarse"
    assert all(v is not None for v in vetos), (
        "el packaging recibió veto_de_rollback=None: restauraría sin consultar la lease"
    )
    assert all(callable(v) for v in vetos)


@pytest.mark.asyncio
async def test_592_f2_el_veto_cableado_llega_a_los_dos_packagings_y_es_el_predicado_vivo(
    service: DynDOLODPipelineService,
    tmp_path: pathlib.Path,
) -> None:
    """P10 — los DOS call sites de packaging reciben el predicado VIVO de lease.

    `test_592_f2_el_servicio_cablea_el_veto_de_lease_al_packaging` cubre el call
    site de TexGen; un `is not None` ahí NO prueba el de DynDOLOD, que es otra
    llamada de `run_full_pipeline`. Medido por mutación: borrar el
    `veto_de_rollback=` del call site de DynDOLOD dejaba la suite entera verde
    (M13, 0 tests nuevos en rojo). Por eso esta corrida llega hasta el SEGUNDO
    packaging (`run_texgen=True` con las dos herramientas completas).

    Y no alcanza con "recibió algo": se evalúa el veto capturado antes y después
    de perder la lease del workspace — `True` → `False`. Un veto constante, un
    `lambda: True` o `None` pasan el chequeo de identidad y fallan éste.
    """
    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None and config.data_dir is not None
    config.data_dir.mkdir()
    layout = config.output_layout
    ownership = _OwnershipFake()
    _servicio_con_workspace(service, runner, ownership=ownership)

    def _spawn_texgen() -> None:
        _escribir_salida(layout.texgen_root / "textures", "ONLY_TEXGEN.dds", b"ONLY_TEXGEN")
        _mirror_a_data(layout.texgen_root / "textures", config.data_dir)
        _apendear_log(tmp_path, "TexGen", _log_completo("TexGen"))

    def _spawn_dyndolod() -> None:
        _escribir_salida(layout.dyndolod_root, "DynDOLOD.esp", b"esp")
        _apendear_log(tmp_path, "DynDOLOD", _log_completo("DynDOLOD"))

    # (herramienta, veto con la lease viva, veto con la lease perdida)
    observado: list[tuple[str, object, object]] = []
    empaquetar_real = runner._package_output_as_mod

    async def _espiar(output_path, mod_name, *, preservar_directorio_raiz=False, veto_de_rollback=None):
        herramienta = "TexGen" if preservar_directorio_raiz else "DynDOLOD"
        if veto_de_rollback is None:
            observado.append((herramienta, None, None))
        else:
            antes = veto_de_rollback()
            ownership.lease_lost = True
            try:
                despues = veto_de_rollback()
            finally:
                ownership.lease_lost = False
            observado.append((herramienta, antes, despues))
        return await empaquetar_real(
            output_path,
            mod_name,
            preservar_directorio_raiz=preservar_directorio_raiz,
            veto_de_rollback=veto_de_rollback,
        )

    fake = _EjecucionFalsaPorTool({"TexGen": _spawn_texgen, "DynDOLOD": _spawn_dyndolod})
    with (
        patch.object(runner, "_execute_process", fake),
        patch.object(runner, "_package_output_as_mod", side_effect=_espiar),
    ):
        result = await service.execute(preset="Medium", run_texgen=True, create_snapshot=True)

    assert fake.tools == ["TexGen", "DynDOLOD"], result.get("errors")
    assert [h for h, _, _ in observado] == ["TexGen", "DynDOLOD"], (
        "la corrida tiene que llegar a los DOS call sites de packaging: el de TexGen "
        "y el de DynDOLOD son llamadas distintas y cablear una sola deja la otra "
        f"restaurando sin consultar la lease (observado={observado})"
    )
    for herramienta, antes, despues in observado:
        assert antes is True, f"el veto del packaging de {herramienta} no consulta la lease viva (devolvió {antes!r})"
        assert despues is False, (
            f"el veto del packaging de {herramienta} NO es el predicado de lease del servicio: "
            "con la lease perdida seguiría restaurando sobre la salida de un dueño concurrente "
            f"(devolvió {despues!r})"
        )


@pytest.mark.asyncio
async def test_592_f4_un_packaging_de_texgen_no_confirmado_no_habilita_el_spawn_de_dyndolod(
    service: DynDOLODPipelineService,
    mock_journal: AsyncMock,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F4 — un packaging NO CONFIRMADO no habilita la etapa que depende de él.

    El escenario es F4 en su forma más limpia: la copia termina bien y el mod
    nuevo queda completo en ``mods/``, pero el descarte del backup falla. F3 ya
    garantizaba que el backup SOBREVIVA; lo que faltaba era el CONTRATO — el
    runner logueaba "Mod empaquetado exitosamente" y devolvía ``mod_path``, así
    que el pipeline seguía como si el empaquetado estuviera confirmado. Una copia
    completa no demuestra una finalización autorizada.

    Se ancla la consecuencia de punta a punta sobre el camino REAL del servicio:

    * el packaging de TexGen sale por ``DynDOLODValidationError`` en vez de
      devolver un path;
    * el gate de prerrequisitos corta ANTES del spawn de DynDOLOD — no se gastan
      30+ min sobre un artifact no confirmado;
    * el journal NO commitea (U-11: nada de éxito sobre estado indeterminado);
    * el corte NO se marca ``needs_deployment``: no hay nada válido esperando una
      acción humana, y marcarlo haría que el servicio PRESERVARA una mutación de
      una corrida fallida;
    * el backup del mod previo sobrevive byte-exacto y localizable.

    La vía del VETO de lease —mismo ``finalization_completed=False``, otra
    causa— está anclada en
    ``test_592_f4_el_runner_no_declara_exito_si_la_finalizacion_no_se_confirmo``
    y en ``test_descarte_no_borra_el_backup_si_el_lease_se_pierde_en_el_cleanup``.
    Acá se usa la vía del ``OSError`` del descarte a propósito: así el sujeto es
    el CONTRATO y no el cableado de ownership del servicio.
    """
    import sky_claw.local.tools._dir_rollback as dir_rollback_mod

    config, runner = _runner_texgen(tmp_path)
    assert config.output_layout is not None
    texgen_staging = config.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME
    service._runner = runner

    # Sin `Data` física el servicio aborta en el preflight y el test pasaría por
    # vacío (nunca llegaría al packaging). El sujeto es el contrato del
    # empaquetado, no la configuración del workspace.
    (config.game_path / "Data").mkdir()

    mod_previo = config.mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME
    (mod_previo / "textures").mkdir(parents=True)
    (mod_previo / "textures" / "viejo.dds").write_bytes(b"VIEJO")
    (mod_previo / "meta.ini").write_bytes(b"[General]\nname=TexGen Output\n")
    antes = _arbol_de(mod_previo)
    assert antes, "el escenario exige un mod previo poblado"

    rmtree_real = dir_rollback_mod.rmtree_link_aware
    prefijo_del_residuo = f"{DynDOLODRunner.TEXGEN_MOD_NAME}.rollback-"

    def _rmtree_que_falla_solo_el_residuo_del_previo(ruta: object, **kwargs: object) -> object:
        # Falla SÓLO el descarte del backup del mod previo: el resto del teardown
        # (staging, rollbacks del servicio) tiene que seguir funcionando para que
        # el test mida el contrato y no un derrumbe lateral.
        if pathlib.Path(str(ruta)).name.startswith(prefijo_del_residuo):
            raise OSError("handle retenido por el indexador")
        return rmtree_real(ruta, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(dir_rollback_mod, "rmtree_link_aware", _rmtree_que_falla_solo_el_residuo_del_previo)

    fake = _EjecucionFalsa(
        return_code=0,
        al_ejecutar=_corrida_que_completa(
            tmp_path,
            "TexGen",
            lambda: _escribir_salida(texgen_staging, "nuevo.dds", b"NUEVO"),
        ),
    )
    run_dyndolod = AsyncMock()

    # El `DynDOLODPipelineResult` es el ÚNICO lugar donde `texgen_packaging_attempted`
    # y `needs_deployment` son observables: el service los consume pero no los
    # publica. Se captura el resultado real en vez de re-derivar la fórmula.
    pipeline_real = runner.run_full_pipeline
    capturado: list[object] = []

    async def _espiar_pipeline(**kwargs: object) -> object:
        res = await pipeline_real(**kwargs)  # type: ignore[arg-type]
        capturado.append(res)
        return res

    with (
        patch.object(runner, "_execute_process", fake),
        patch.object(runner, "run_full_pipeline", _espiar_pipeline),
        patch.object(runner, "run_dyndolod", run_dyndolod),
    ):
        resultado = await service.execute(preset="Medium", run_texgen=True, create_snapshot=False)

    assert len(capturado) == 1, "el pipeline tiene que haber corrido exactamente una vez"
    pipeline = capturado[0]

    # 1. NO se lanza DynDOLOD sobre un packaging no confirmado.
    run_dyndolod.assert_not_awaited()
    assert pipeline.dyndolod_result is None, "sin packaging confirmado no puede haber corrida de DynDOLOD"
    # 2. La corrida no declara éxito.
    assert resultado["success"] is False, resultado.get("message")
    assert pipeline.success is False
    # 3. El journal no commitea: nada de commits parciales sobre estado indeterminado.
    mock_journal.commit_transaction.assert_not_awaited()
    # 4. El corte no se disfraza de "falta una acción humana", y SÍ queda registrado
    #    que el empaquetado de TexGen se intentó (la evidencia que el service usa
    #    para distinguir "el artifact nunca se tocó" de "el reemplazo empezó").
    assert pipeline.needs_deployment is False, (
        "un packaging NO CONFIRMADO no es 'esperando despliegue': marcarlo haría que el service "
        "PRESERVARA la mutación de una corrida fallida"
    )
    assert "needs_deployment" not in resultado, resultado
    assert pipeline.texgen_packaging_attempted is True, (
        "el intento de empaquetado de TexGen tiene que quedar registrado aunque haya fallado"
    )
    # 5. El fallo nombra la causa: el empaquetado de TexGen y su finalización sin confirmar.
    errores = " | ".join(str(e) for e in resultado["errors"])
    assert "TexGen" in errores, errores
    assert "finaliz" in errores.lower() or "confirm" in errores.lower(), errores
    # 6. La última copia buena del mod previo sobrevive, íntegra y localizable.
    residuos = sorted(p for p in config.mo2_mods_path.iterdir() if p.name.startswith(prefijo_del_residuo))
    assert len(residuos) == 1, f"el backup del mod previo tiene que quedar localizable: {residuos}"
    assert _arbol_de(residuos[0]) == antes, "no puede haber pérdida: el backup sigue byte-exacto"
    # 7. Y el mod nuevo SÍ quedó completo: el fallo es del contrato de éxito, no de la copia.
    assert b"NUEVO" in _arbol_de(mod_previo).values(), _arbol_de(mod_previo)
