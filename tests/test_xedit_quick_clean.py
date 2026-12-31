"""Tests del Follow-up B — "Limpiar Archivos" (SSEEdit QuickAutoClean).

Cubre el runner (construcción del comando ``-quickclean``) y el servicio
(``XEditPipelineService.quick_auto_clean``): detección de los DLC oficiales sucios
presentes, limpieza secuencial bajo ``SnapshotTransactionLock`` (snapshot para
rollback), serialización ante lock tomado y manejo de fallos.
"""

from __future__ import annotations

import logging
import re
import zlib
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.local.tools.xedit_service import (
    _OFFICIAL_DIRTY_MASTERS,
    CELDAS_MANUALES_DAWNGUARD,
    PASADAS_QAC_DAWNGUARD,
    XEDIT_CLEAN_RESOURCE_ID,
    XEditPipelineService,
    pasadas_qac_para,
)
from sky_claw.local.validators.preflight import (
    PreflightCheck,
    PreflightReport,
    PreflightStatus,
)
from sky_claw.local.xedit.runner import (
    ScriptExecutionResult,
    XEditRunner,
    XEditValidationError,
)

if TYPE_CHECKING:
    import pathlib


#: Raíz del repo: los anclas de abajo contrastan el código contra el SOP real.
_RAIZ_DEL_REPO = Path(__file__).resolve().parent.parent


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
async def lock_manager(tmp_path: pathlib.Path) -> DistributedLockManager:
    mgr = DistributedLockManager(
        tmp_path / "test_locks.db",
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
    return FileSnapshotManager(snapshot_dir=d)


def _ok_result() -> ScriptExecutionResult:
    return ScriptExecutionResult(success=True, exit_code=0, stdout="", stderr="", records_processed=3)


def _game_with_masters(tmp_path: pathlib.Path, masters: tuple[str, ...]) -> pathlib.Path:
    game = tmp_path / "Skyrim"
    data = game / "Data"
    data.mkdir(parents=True)
    for m in masters:
        (data / m).write_bytes(b"TES4")
    return game


class _FakePreflight:
    """Preflight inyectable: ``run()`` devuelve un reporte fijo (gate de T-16c·1)."""

    def __init__(self, report: PreflightReport) -> None:
        self._report = report
        self.ran = False

    async def run(self) -> PreflightReport:
        self.ran = True
        return self._report


def _make_service(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    game_path: pathlib.Path,
    runner: MagicMock,
    preflight: object | None = None,
) -> XEditPipelineService:
    resolver = MagicMock()
    resolver.get_skyrim_path = MagicMock(return_value=game_path)
    svc = XEditPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        journal=AsyncMock(),
        path_resolver=resolver,
        event_bus=AsyncMock(),
        preflight=preflight,  # type: ignore[arg-type]  # fake duck-typed en tests
    )
    svc._xedit_runner = runner  # inyectar runner — evita resolver el exe real
    return svc


# =============================================================================
# Runner: comando -quickclean
# =============================================================================


@pytest.mark.asyncio
async def test_runner_quick_auto_clean_builds_quickclean_command(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    xedit = tmp_path / "SSEEdit.exe"
    xedit.touch()
    game = tmp_path / "Skyrim"
    game.mkdir()
    runner = XEditRunner(xedit_path=xedit, game_path=game)

    captured: dict[str, object] = {}

    async def fake_run_capture(args: list[str], timeout: float | None = None, cwd: str | None = None):
        captured["args"] = args
        (game / "Data").mkdir()
        (game / "Data/Update.esm").write_bytes(b"TES4")
        _registro_qac(args).write_text(_informe_qac("Update.esm", b"TES4"), encoding="utf-8")
        return (b"", b"", 0)

    monkeypatch.setattr("sky_claw.local.xedit.runner.run_capture", fake_run_capture)

    res = await runner.quick_auto_clean("Update.esm")

    assert res.success is True
    assert res.exit_code == 0
    args = captured["args"]
    assert args[0] == str(xedit)
    # El flag real de QuickAutoClean es -quickautoclean (no el inexistente -quickclean),
    # y -autoexit es obligatorio para que el proceso headless cierre y no cuelgue.
    assert "-quickautoclean" in args
    assert "-autoexit" in args
    assert "-autoload" in args
    assert "-quickclean" not in args
    # -D: apunta al directorio Data real (donde viven los masters oficiales).
    assert f"-D:{game / 'Data'}" in args
    # Un único plugin posicional (regla SOP: un plugin por invocación de QAC).
    # No se exige que sea el último argumento: -R:<log> (review PR #632) va al
    # final y xEdit busca los switches en cualquier posición.
    assert [a for a in args[1:] if not a.startswith("-")] == ["Update.esm"]


@pytest.mark.asyncio
async def test_runner_quick_auto_clean_exit_cero_con_error_parseado_falla(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    xedit = tmp_path / "SSEEdit.exe"
    xedit.touch()
    game = tmp_path / "Skyrim"
    game.mkdir()
    runner = XEditRunner(xedit_path=xedit, game_path=game)

    async def fake_run_capture(
        _args: list[str],
        **_kwargs: object,
    ) -> tuple[bytes, bytes, int]:
        return b"Error: fallo al guardar Update.esm\n", b"", 0

    monkeypatch.setattr("sky_claw.local.xedit.runner.run_capture", fake_run_capture)

    result = await runner.quick_auto_clean("Update.esm")

    assert result.exit_code == 0
    assert result.errors == ["fallo al guardar Update.esm"]
    assert result.success is False


@pytest.mark.asyncio
async def test_runner_quick_auto_clean_nonzero_registra_stderr(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    xedit = tmp_path / "SSEEdit.exe"
    xedit.touch()
    game = tmp_path / "Skyrim"
    game.mkdir()
    runner = XEditRunner(xedit_path=xedit, game_path=game)

    async def fake_run_capture(
        _args: list[str],
        **_kwargs: object,
    ) -> tuple[bytes, bytes, int]:
        return b"", b"Fatal: archivo bloqueado\n", 5

    monkeypatch.setattr("sky_claw.local.xedit.runner.run_capture", fake_run_capture)
    with caplog.at_level(logging.ERROR, logger="sky_claw.local.xedit.runner"):
        result = await runner.quick_auto_clean("Update.esm")

    assert result.success is False
    record = next(item for item in caplog.records if getattr(item, "event", "") == "external_process_failed")
    assert record.operation == "xedit_quick_auto_clean"
    assert record.exit_code == 5
    assert record.stderr == "Fatal: archivo bloqueado\n"
    assert record.pipeline_stage == 1


@pytest.mark.asyncio
async def test_runner_quick_auto_clean_rejects_bad_plugin_name(tmp_path: pathlib.Path) -> None:
    xedit = tmp_path / "SSEEdit.exe"
    xedit.touch()
    game = tmp_path / "Skyrim"
    game.mkdir()
    runner = XEditRunner(xedit_path=xedit, game_path=game)

    with pytest.raises(XEditValidationError):
        await runner.quick_auto_clean("evil & rm -rf /.esm")


# =============================================================================
# Servicio: quick_auto_clean
# =============================================================================


@pytest.mark.asyncio
async def test_cleans_existing_official_masters_sequentially(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    game = _game_with_masters(tmp_path, ("Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm"))
    runner = MagicMock()
    runner.quick_auto_clean = AsyncMock(return_value=_ok_result())
    svc = _make_service(lock_manager, snapshot_manager, game, runner)

    result = await svc.quick_auto_clean()

    assert result["success"] is True
    assert set(result["cleaned"]) == {"Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm"}
    # SOP: Dawnguard corre DOS pasadas; el resto, una. Enumerar la secuencia
    # (no solo el count) para que un reorder o un skip de Dawnguard rompa el ancla.
    assert [c.args[0] for c in runner.quick_auto_clean.await_args_list] == [
        "Update.esm",
        "Dawnguard.esm",
        "Dawnguard.esm",
        "HearthFires.esm",
        "Dragonborn.esm",
    ]


@pytest.mark.asyncio
async def test_skips_masters_not_present(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    game = _game_with_masters(tmp_path, ("Update.esm",))  # solo uno presente
    runner = MagicMock()
    runner.quick_auto_clean = AsyncMock(return_value=_ok_result())
    svc = _make_service(lock_manager, snapshot_manager, game, runner)

    result = await svc.quick_auto_clean()

    assert result["success"] is True
    assert result["cleaned"] == ["Update.esm"]
    runner.quick_auto_clean.assert_awaited_once_with("Update.esm")


@pytest.mark.asyncio
async def test_no_masters_present_is_success_with_empty_cleaned(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    game = _game_with_masters(tmp_path, ())  # Data vacío
    runner = MagicMock()
    runner.quick_auto_clean = AsyncMock(return_value=_ok_result())
    svc = _make_service(lock_manager, snapshot_manager, game, runner)

    result = await svc.quick_auto_clean()

    assert result["success"] is True
    assert result["cleaned"] == []
    runner.quick_auto_clean.assert_not_awaited()


@pytest.mark.asyncio
async def test_holds_clean_lock_during_run_and_releases_after(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    game = _game_with_masters(tmp_path, ("Update.esm",))
    seen: dict[str, object] = {}

    async def on_clean(plugin: str) -> ScriptExecutionResult:
        seen["info"] = await lock_manager.get_lock_info(XEDIT_CLEAN_RESOURCE_ID)
        return _ok_result()

    runner = MagicMock()
    runner.quick_auto_clean = AsyncMock(side_effect=on_clean)
    svc = _make_service(lock_manager, snapshot_manager, game, runner)

    await svc.quick_auto_clean()

    assert seen["info"] is not None
    # Lock liberado al salir del context transaccional.
    assert await lock_manager.get_lock_info(XEDIT_CLEAN_RESOURCE_ID) is None


@pytest.mark.asyncio
async def test_serializes_when_clean_lock_already_held(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    await lock_manager.acquire_lock(XEDIT_CLEAN_RESOURCE_ID, "other-runner", ttl=30.0)
    game = _game_with_masters(tmp_path, ("Update.esm",))
    runner = MagicMock()
    runner.quick_auto_clean = AsyncMock(return_value=_ok_result())
    svc = _make_service(lock_manager, snapshot_manager, game, runner)

    result = await svc.quick_auto_clean()

    assert result["success"] is False
    assert "lock" in result["logs"].lower()
    runner.quick_auto_clean.assert_not_awaited()


@pytest.mark.asyncio
async def test_runner_failure_rolls_back_and_reports_error(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    game = _game_with_masters(tmp_path, ("Update.esm", "Dawnguard.esm"))
    runner = MagicMock()
    # El primero falla (exit != 0) → debe abortar y hacer rollback.
    runner.quick_auto_clean = AsyncMock(
        return_value=ScriptExecutionResult(success=False, exit_code=2, stdout="", stderr="boom", records_processed=0)
    )
    svc = _make_service(lock_manager, snapshot_manager, game, runner)

    result = await svc.quick_auto_clean()

    assert result["success"] is False
    assert await lock_manager.get_lock_info(XEDIT_CLEAN_RESOURCE_ID) is None  # lock liberado


@pytest.mark.asyncio
async def test_missing_game_path_returns_error_without_locking(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager
) -> None:
    resolver = MagicMock()
    resolver.get_skyrim_path = MagicMock(return_value=None)
    runner = MagicMock()
    runner.quick_auto_clean = AsyncMock()
    svc = XEditPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        journal=AsyncMock(),
        path_resolver=resolver,
        event_bus=AsyncMock(),
    )
    svc._xedit_runner = runner

    result = await svc.quick_auto_clean()

    assert result["success"] is False
    runner.quick_auto_clean.assert_not_awaited()
    assert await lock_manager.get_lock_info(XEDIT_CLEAN_RESOURCE_ID) is None


def test_pasadas_qac_congela_el_special_case_de_dawnguard() -> None:
    """SOP regla 8: Dawnguard tiene dos pasadas; ningún otro master oficial sucio."""
    assert PASADAS_QAC_DAWNGUARD == 2
    assert pasadas_qac_para("Dawnguard.esm") == 2
    assert pasadas_qac_para("dawnguard.esm") == 2
    otros = [m for m in _OFFICIAL_DIRTY_MASTERS if m.casefold() != "dawnguard.esm"]
    assert otros, "el censo de masters oficiales no puede quedar vacío"
    assert {pasadas_qac_para(m) for m in otros} == {1}


@pytest.mark.asyncio
async def test_segunda_pasada_de_dawnguard_fallida_aborta(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Si la segunda pasada de Dawnguard falla, no se reporta success ni se sigue."""
    game = _game_with_masters(tmp_path, ("Dawnguard.esm", "HearthFires.esm"))
    llamadas: list[str] = []

    async def on_clean(plugin: str) -> ScriptExecutionResult:
        llamadas.append(plugin)
        if plugin == "Dawnguard.esm" and llamadas.count("Dawnguard.esm") == 2:
            return ScriptExecutionResult(success=False, exit_code=2, stdout="", stderr="boom", records_processed=0)
        return _ok_result()

    runner = MagicMock()
    runner.quick_auto_clean = AsyncMock(side_effect=on_clean)
    svc = _make_service(lock_manager, snapshot_manager, game, runner)

    result = await svc.quick_auto_clean()

    assert result["success"] is False
    assert llamadas == ["Dawnguard.esm", "Dawnguard.esm"]
    runner.quick_auto_clean.assert_awaited()


# =============================================================================
# Deuda manual del SOP §2.1: las dos pasadas automáticas NO cierran Dawnguard
# =============================================================================


def test_las_celdas_manuales_de_dawnguard_coinciden_con_el_sop() -> None:
    """El resultado cita celdas del SOP: si la constante y el SOP divergen, el
    operador limpia a mano celdas que no son las pendientes."""
    sop = (_RAIZ_DEL_REPO / "sky_claw" / "local" / "AGENTS.md").read_text(encoding="utf-8")

    assert set(re.findall(r"CELL ([0-9A-Fa-f]{8})", sop)) == set(CELDAS_MANUALES_DAWNGUARD)
    assert [linea for linea in sop.splitlines() if "Dawnguard" in linea and "TWICE" in linea], (
        "el SOP debe declarar las DOS pasadas automáticas de Dawnguard (la deuda manual las sigue)"
    )


@pytest.mark.asyncio
async def test_exito_de_dawnguard_declara_la_deuda_manual_del_sop(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Dos pasadas automáticas NO cierran Dawnguard.

    Antes el resultado era ``success=True`` + ``cleaned=['Dawnguard.esm']`` y el
    operador daba el master por limpio mientras las tres celdas del SOP seguían
    sucias. El contrato exige ``message`` vacío en éxito, así que la deuda viaja
    como campo estructurado (y además en ``logs``, que es lo que lee un humano).
    """
    game = _game_with_masters(tmp_path, ("Dawnguard.esm",))
    runner = MagicMock()
    runner.quick_auto_clean = AsyncMock(return_value=_ok_result())
    svc = _make_service(lock_manager, snapshot_manager, game, runner)

    result = await svc.quick_auto_clean()

    assert result["success"] is True
    assert result["message"] == ""
    assert result["cleaned"] == ["Dawnguard.esm"]
    assert result["manual_pending"] == [
        {
            "master": "Dawnguard.esm",
            "accion": "Limpieza manual de celdas (SOP local/AGENTS.md §2.1)",
            "cells": list(CELDAS_MANUALES_DAWNGUARD),
        }
    ]
    for celda in CELDAS_MANUALES_DAWNGUARD:
        assert celda in result["logs"]


@pytest.mark.asyncio
async def test_exito_sin_dawnguard_no_declara_deuda_manual(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """La deuda manual es específica de Dawnguard: declararla para un master que
    se cierra en una pasada convertiría el aviso en ruido permanente."""
    game = _game_with_masters(tmp_path, ("Update.esm", "HearthFires.esm"))
    runner = MagicMock()
    runner.quick_auto_clean = AsyncMock(return_value=_ok_result())
    svc = _make_service(lock_manager, snapshot_manager, game, runner)

    result = await svc.quick_auto_clean()

    assert result["success"] is True
    assert "manual_pending" not in result
    assert "logs" not in result


# =============================================================================
# T-16c·1: gate de preflight en quick_auto_clean
# =============================================================================


def _permissions_report(status: PreflightStatus, summary: str) -> PreflightReport:
    """Reporte con un solo check de permisos en el estado pedido."""
    return PreflightReport(
        status=status,
        checks=(PreflightCheck(name="write_permissions", status=status, summary=summary, details=()),),
    )


@pytest.mark.asyncio
async def test_preflight_red_blocks_clean_without_locking_and_surfaces_report(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    # Un preflight ROJO (p. ej. Data sin permisos) frena la limpieza ANTES de
    # tocar nada: no invoca el runner, no toma el lock, y surface el semáforo.
    game = _game_with_masters(tmp_path, ("Update.esm",))
    runner = MagicMock()
    runner.quick_auto_clean = AsyncMock(return_value=_ok_result())
    red = _permissions_report(PreflightStatus.RED, "Data sin permisos de escritura.")
    svc = _make_service(lock_manager, snapshot_manager, game, runner, preflight=_FakePreflight(red))

    result = await svc.quick_auto_clean()

    assert result["success"] is False
    assert result["reason"] == "PreflightBlocked"
    assert result["preflight"]["status"] == "red"
    runner.quick_auto_clean.assert_not_awaited()
    assert await lock_manager.get_lock_info(XEDIT_CLEAN_RESOURCE_ID) is None


@pytest.mark.asyncio
async def test_preflight_yellow_cleans_and_surfaces_report(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    # Amarillo advierte pero no bloquea: la limpieza corre y el reporte se surface.
    game = _game_with_masters(tmp_path, ("Update.esm",))
    runner = MagicMock()
    runner.quick_auto_clean = AsyncMock(return_value=_ok_result())
    yellow = _permissions_report(PreflightStatus.YELLOW, "Escritura verificada con advertencias.")
    svc = _make_service(lock_manager, snapshot_manager, game, runner, preflight=_FakePreflight(yellow))

    result = await svc.quick_auto_clean()

    assert result["success"] is True
    assert result["cleaned"] == ["Update.esm"]
    assert result["preflight"]["status"] == "yellow"
    runner.quick_auto_clean.assert_awaited_once_with("Update.esm")


@pytest.mark.asyncio
async def test_preflight_yellow_surfaced_even_when_clean_fails(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    # Review Codex #288 (P2): un preflight amarillo se surface incluso si la
    # limpieza falla después (el runner devuelve error → rollback), en vez de
    # perderse el warning ya computado en el path de error.
    game = _game_with_masters(tmp_path, ("Update.esm",))
    runner = MagicMock()
    runner.quick_auto_clean = AsyncMock(
        return_value=ScriptExecutionResult(success=False, exit_code=2, stdout="", stderr="boom", records_processed=0)
    )
    yellow = _permissions_report(PreflightStatus.YELLOW, "Escritura verificada con advertencias.")
    svc = _make_service(lock_manager, snapshot_manager, game, runner, preflight=_FakePreflight(yellow))

    result = await svc.quick_auto_clean()

    assert result["success"] is False  # la limpieza falló y se hizo rollback
    assert result["preflight"]["status"] == "yellow"  # pero el warning se surface igual


@pytest.mark.asyncio
async def test_preflight_green_does_not_attach_report(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    # Verde no ensucia el result con el reporte (mismo criterio que loot_service).
    game = _game_with_masters(tmp_path, ("Update.esm",))
    runner = MagicMock()
    runner.quick_auto_clean = AsyncMock(return_value=_ok_result())
    green = _permissions_report(PreflightStatus.GREEN, "Escritura verificada en 1 ruta(s).")
    svc = _make_service(lock_manager, snapshot_manager, game, runner, preflight=_FakePreflight(green))

    result = await svc.quick_auto_clean()

    assert result["success"] is True
    assert "preflight" not in result


@pytest.mark.asyncio
async def test_preflight_builds_permissions_over_data_and_no_loot_version(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    # Smoke de construcción (sin inyectar): el preflight de xEdit prueba escritura
    # sobre Data y NO cablea la versión de LOOT (irrelevante para limpiar DLCs).
    game = _game_with_masters(tmp_path, ("Update.esm",))
    runner = MagicMock()
    runner.quick_auto_clean = AsyncMock(return_value=_ok_result())
    svc = _make_service(lock_manager, snapshot_manager, game, runner)  # sin preflight → lo construye

    preflight = svc._ensure_preflight()
    assert preflight is not None
    report = await preflight.run()
    names = {c.name for c in report.checks}
    assert "write_permissions" in names
    assert "loot_version" not in names  # xEdit no mide la versión de LOOT
    # Data de tmp es escribible → el sensor de permisos no bloquea.
    assert report.blocks_mutations is False


def _informe_qac(nombre: str, datos: bytes, *, nav: int = 0) -> str:
    """Estructura de los dos informes observados en SSEEdit 4.1.5f con -R."""
    crc = f"{zlib.crc32(datos):08X}"
    fila = (
        f"    dirty:\n      - <<: *reqManualFix\n        crc: 0x{crc}\n        nav: {nav}"
        if nav
        else f"    clean:\n      - crc: 0x{crc}"
    )
    return (
        "SSEEdit 4.1.5f (Quick Auto Clean) [Auto Load] [Auto Exit]\n"
        f"[00:02] Background Loader: [{nombre}] File loaded (CRC32:{crc})\n"
        f"LOOT Masterlist Entries\n\n  - name: '{nombre}'\n{fila}\n"
        "[00:00] Quick Clean mode finished.\n[01:23] Background Loader: finished\n"
    )


def _registro_qac(args: list[str]) -> Path:
    (ruta,) = [Path(a[3:]) for a in args if a.startswith("-R:")]
    return ruta


@pytest.mark.parametrize("nombre", _OFFICIAL_DIRTY_MASTERS)
@pytest.mark.parametrize(
    "caso",
    [
        "ausente",
        "vacio",
        "truncado",
        "otro",
        "otra_salida",
        "fatal",
        "ambiguo",
        "sin_archivo",
        "sin_crc",
        "crc_final_truncado",
        "sin_estado",
        "entrada_incompleta",
        "sin_nav_dirty",
        "nav_ilegible",
        "nav_ambiguo",
        "itm_pendiente",
        "udr_pendiente",
        "solo_stdout",
    ],
)
async def test_qac_no_acepta_exit_cero_sin_prueba_de_esa_pasada(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    nombre: str,
    caso: str,
) -> None:
    game = _game_with_masters(tmp_path, () if caso == "sin_archivo" else (nombre,))
    exe = tmp_path / "SSEEdit.exe"
    exe.touch()
    informe = _informe_qac(nombre, b"TES4")

    async def lanzar(args: list[str], **kwargs: object) -> tuple[bytes, bytes, int]:
        registro = _registro_qac(args)
        if caso == "solo_stdout":
            return informe.encode(), b"", 0
        if caso != "ausente":
            texto = {
                "vacio": "   \n",
                "truncado": informe.split("Quick Clean mode finished.")[0],
                "otro": _informe_qac("Otro.esm", b"TES4"),
                "otra_salida": _informe_qac(nombre, b"otra version"),
                "fatal": informe + "[00:01] Fatal: no se pudo guardar\n",
                "ambiguo": informe + _informe_qac("Otro.esm", b"TES4"),
                "sin_crc": informe.replace("crc:", "ausente:"),
                "crc_final_truncado": informe.replace("[00:00]", "      - crc: 0x1234\n[00:00]"),
                "sin_estado": informe.replace("clean:", "nota:"),
                "entrada_incompleta": informe.replace("[00:00]", "      - <<: *reqManualFix\n[00:00]"),
                "sin_nav_dirty": informe.replace("clean:", "dirty:"),
                "nav_ilegible": _informe_qac(nombre, b"TES4", nav=4).replace("nav: 4", "nav: ?"),
                "nav_ambiguo": _informe_qac(nombre, b"TES4", nav=4).replace("nav: 4", "nav: 0\n        nav: 4"),
                "itm_pendiente": _informe_qac(nombre, b"TES4", nav=4).replace("nav: 4", "itm: 7\n        nav: 4"),
                "udr_pendiente": _informe_qac(nombre, b"TES4", nav=4).replace("nav: 4", "udr: 8\n        nav: 4"),
                "sin_archivo": informe,
            }[caso]
            registro.write_text(texto, encoding="utf-8")
        return b"", b"", 0

    monkeypatch.setattr("sky_claw.local.xedit.runner.run_capture", lanzar)
    resultado = await XEditRunner(exe, game).quick_auto_clean(nombre)
    assert resultado.exit_code == 0
    assert not resultado.success and resultado.errors


@pytest.mark.parametrize("aislado", [False, True])
@pytest.mark.parametrize("timeout", [None, 17, 120])
async def test_qac_da_tiempo_a_la_limpieza_y_respeta_el_limite_explicito(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, aislado: bool, timeout: int | None
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SKYCLAW_ISOLATED", "1" if aislado else "0")
    game = _game_with_masters(tmp_path, ("Update.esm",))
    exe = tmp_path / "SSEEdit.exe"
    exe.touch()
    opciones = {} if timeout is None else {"timeout": timeout}
    runner = XEditRunner(exe, game, output_dir=Path("salida"), **opciones)
    assert runner._timeout == (120 if timeout is None else timeout)

    async def lanzar(args: list[str], **kwargs: object) -> tuple[bytes, bytes, int]:
        assert kwargs["timeout"] == (900 if timeout is None else timeout)
        assert _registro_qac(args).is_absolute()
        rutas = [a for a in args if a.startswith(("-P:", "-M:", "-I:", "-G:"))]
        if aislado:
            assert {a[:3] for a in rutas} == {"-P:", "-M:", "-I:", "-G:"}
            assert all(Path(a[3:]).is_relative_to(tmp_path / "salida" / "perfil_qac") for a in rutas)
        else:
            assert rutas == []
        _registro_qac(args).write_text(_informe_qac("Update.esm", b"TES4"), encoding="utf-8")
        return b"", b"", 0

    monkeypatch.setattr("sky_claw.local.xedit.runner.run_capture", lanzar)
    assert (await runner.quick_auto_clean("Update.esm")).success


async def test_qac_sin_log_tras_reescritura_aborta_y_restaura_el_master(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
) -> None:
    game = _game_with_masters(tmp_path, ("Update.esm",))
    master = game / "Data/Update.esm"
    exe = tmp_path / "SSEEdit.exe"
    exe.touch()

    async def lanzar(args: list[str], **kwargs: object) -> tuple[bytes, bytes, int]:
        master.write_bytes(b"incompleto")
        return b"", b"", 0

    monkeypatch.setattr("sky_claw.local.xedit.runner.run_capture", lanzar)
    svc = _make_service(lock_manager, snapshot_manager, game, XEditRunner(exe, game))
    r = await svc.quick_auto_clean()
    assert not r["success"] and r["rolled_back"] and r["cleaned"] == []
    assert "Update.esm" in r["message"] and "informe" in r["message"].lower()
    assert master.read_bytes() == b"TES4"
    assert await lock_manager.get_lock_info(XEDIT_CLEAN_RESOURCE_ID) is None


async def test_qac_expone_las_mallas_pendientes_junto_a_las_celdas_de_dawnguard(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
) -> None:
    game = _game_with_masters(tmp_path, ("Update.esm", "Dawnguard.esm"))
    exe = tmp_path / "SSEEdit.exe"
    exe.touch()

    async def lanzar(args: list[str], **kwargs: object) -> tuple[bytes, bytes, int]:
        (nombre,) = [a for a in args[1:] if not a.startswith("-")]
        texto = _informe_qac(nombre, b"TES4", nav=3 if nombre == "Update.esm" else 59)
        if nombre == "Dawnguard.esm":
            aviso = "<Warning: Plugin contains 8 deleted references which can not be undeleted>\n"
            previo = "      - <<: *reqManualFix\n        crc: 0x11223344\n        itm: 7\n        nav: 59\n"
            texto = aviso * 2 + texto.replace("    dirty:\n", "    dirty:\n" + previo)
        _registro_qac(args).write_text(texto, encoding="utf-8")
        return b"", b"", 0

    monkeypatch.setattr("sky_claw.local.xedit.runner.run_capture", lanzar)
    servicio = _make_service(lock_manager, snapshot_manager, game, XEditRunner(exe, game))
    r = await servicio.quick_auto_clean()
    assert r["success"] and r["message"] == ""
    assert r["navmeshes_pendientes"] == {"Update.esm": 3, "Dawnguard.esm": 59}
    assert r["referencias_eliminadas_pendientes"] == {"Dawnguard.esm": 8}
    assert r["logs"].count("8 referencias eliminadas") == 1
    assert "Update.esm" in r["logs"] and "3 NavMeshes" in r["logs"]
    assert "00016BCF" in r["logs"] and r["manual_pending"][0]["master"] == "Dawnguard.esm"
