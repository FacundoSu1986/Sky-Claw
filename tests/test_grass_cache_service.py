"""Tests del ``GrassCacheService`` (PR-5 del plan grass cache).

Orquesta las Fases A→D del Stage 8 (NGIO) componiendo las piezas ya mergeadas
(``GrassAnalyzer`` PR-2, ``GrassProfileManager`` PR-3, ``GrassCacheRunner``
PR-4) bajo el lock distribuido, con journal por fase y eventos lifecycle.

Anclas del contrato:
- Todo retorno cumple ``success: bool`` + ``message: str`` (vacío en éxito;
  ``normalize_tool_result`` jamás cae en "error desconocido") — patrón
  ``test_tool_result_contract.py``.
- Guard Stage 5→8 NUEVO (§5.2 del SOP): sin constancia en el journal de que
  LOOT (Stage 5) completó, ``generate`` rechaza sin mutar nada.
- El lock cubre el ritual entero; ``teardown()`` corre SIEMPRE (éxito, fallo
  del runner, cancelación); el cache parcial se conserva (nunca se borra
  ``overwrite/Grass``).
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import logging
import os
import pathlib
import subprocess
import sys
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.db.journal import OperationJournal, OperationStatus, OperationType, TransactionStatus
from sky_claw.app.db.journal_contracts import GRASS_VERDICT_KIND, is_teardown_incomplete
from sky_claw.app.db.locks import LockAcquisitionError
from sky_claw.local.mo2.grass_profile import EvidenciaI2, GrassProfileError
from sky_claw.local.tools import grass_activacion as ga
from sky_claw.local.tools import grass_cache_service as gcs
from sky_claw.local.tools.bodyslide_journal import IdentidadDeProceso
from sky_claw.local.tools.grass_cache_runner import GrassCacheRunner, GrassCacheRunResult
from sky_claw.local.tools.grass_cache_service import (
    GenerateGrassCacheParams,
    GrassCacheService,
    GrassRuntimeDeps,
)
from sky_claw.local.tools.grass_manifiesto import EntradaArtefactoGrass
from sky_claw.local.tools.grass_preflight import ResultadoPreflightGrass
from sky_claw.local.tools.tool_result import normalize_tool_result
from sky_claw.local.xedit.grass_analyzer import (
    GrassWorldspace,
    GrassWorldspaceReport,
    ZeroBoundGrass,
    ZeroBoundReport,
)
from tests._loot_evidencia import (
    sembrar_sort_loot_commiteado,
    simular_loot_vigente,
    simular_loot_vigente_sin_frescura,
)


def _assert_error_de_contrato(result: dict[str, Any], fragmento: str) -> None:
    """El shape de error canónico: success False + message accionable."""
    assert result["success"] is False
    assert fragmento.lower() in result["message"].lower()
    assert normalize_tool_result(result)["message"] != "error desconocido"


def _resultado_runner(**overrides: Any) -> GrassCacheRunResult:
    base: dict[str, Any] = {
        "success": True,
        "message": "",
        "outcome": "completed",
        "crash_count": 3,
        "cgid_count": 120,
        "cache_size_mb": 45.5,
        "elapsed_s": 3600.0,
    }
    base.update(overrides)
    return GrassCacheRunResult(**base)


def _journal_con_loot_completado() -> AsyncMock:
    """Journal fake donde Stage 5 (LOOT) consta como completado Y commiteado.

    El marcador confiable es el FlightReport post-éxito (kind="flight_report",
    transaction_status="committed"): el ActionManifest pre-sort también queda
    COMPLETED aunque el sort falle (review Codex #291), así que una entry
    COMPLETED pelada NO alcanza.
    """
    journal = AsyncMock()
    simular_loot_vigente(journal)
    journal.begin_transaction.return_value = 77
    journal.begin_operation.return_value = 5
    return journal


def _lock_tx_fake() -> MagicMock:
    """SnapshotTransactionLock fake: async CM que no hace nada."""
    tx = MagicMock()
    tx.__aenter__ = AsyncMock(return_value=tx)
    tx.__aexit__ = AsyncMock(return_value=False)
    # I5: el servicio comprueba ownership con la primitiva real; el doble debe poder responderla.
    tx.assert_owned = AsyncMock(return_value=None)
    tx.rollback_completed = False
    return tx


def _evidencia_i2(*, gch: bool = False) -> EvidenciaI2:
    return EvidenciaI2(
        perfil_origen="Default",
        perfil_clon="SkyClaw-GrassCache",
        mods_excluidos=("SkyClaw - Grass Cache [Default]",),
        proveedores=(),
        gch_habilitado=gch,
        set_grass_load_create=1 if gch else None,
    )


def _servicio(
    tmp_path: pathlib.Path,
    *,
    journal: Any = None,
    runner_result: GrassCacheRunResult | None = None,
    lock_tx: Any = None,
    lock_txs: dict[str, Any] | None = None,
) -> tuple[GrassCacheService, dict[str, Any]]:
    """Servicio con TODAS las dependencias inyectadas y trackeadas.

    ``lock_tx`` inyecta el tx del recurso ``grass-cache``; ``lock_txs`` permite
    inyectar por recurso (p.ej. ``load-order``). La fábrica registra cada
    pedido de lock en ``colaboradores["llamadas_lock"]``.
    """
    game = tmp_path / "game"
    game.mkdir(exist_ok=True)
    (game / "SkyrimSE.exe").write_bytes(b"MZ")
    mo2_root = tmp_path / "mo2"
    (mo2_root / "overwrite").mkdir(parents=True, exist_ok=True)

    profile_manager = AsyncMock()
    profile_manager.install_root = mo2_root
    profile_manager.data_root = mo2_root
    profile_manager.mods_dir = mo2_root / "mods"
    profile_manager.config_mod_path = mo2_root / "mods" / "SkyClaw-GrassCache-Config"
    profile_manager.clone_profile = "SkyClaw-GrassCache"
    # El clon (LANZAMIENTO) y el perfil de ORIGEN (identidad del progreso)
    # son nombres distintos: el mock declara los dos.
    profile_manager.source_profile = "Default"
    profile_manager.data_root = mo2_root
    # teardown() ahora devuelve la lista de paths que no pudo borrar (§1.6).
    profile_manager.teardown.return_value = []
    # PR-D: el clon queda sin proveedores de grass/ y sin GCH (el caso con GCH se prueba aparte).
    profile_manager.excluir_proveedores_de_grass.return_value = _evidencia_i2()
    profile_manager.mundos_salteados_por_ngio.return_value = ()
    # El perfil del usuario existe siempre: es de donde salen el destino de los INIs y la huella del plan.
    perfil = mo2_root / "profiles" / "Default"
    perfil.mkdir(parents=True, exist_ok=True)
    for nombre, texto in (("modlist.txt", "+NGIO\n"), ("plugins.txt", "*Skyrim.esm\n"), ("loadorder.txt", "")):
        if not (perfil / nombre).exists():
            (perfil / nombre).write_bytes(texto.encode("utf-8"))

    runner = AsyncMock()
    runner.neutralizacion = None
    runner.run.return_value = runner_result if runner_result is not None else _resultado_runner()
    runner.terminalidad_integral = (runner.run.return_value.evidencia or {}).get("terminalidad", "terminado") not in (
        "vivo",
        "indeterminado",
    )
    runner_factory = MagicMock(return_value=runner)

    llamadas_lock: list[dict[str, Any]] = []

    def _fabrica_lock(**kwargs: Any) -> Any:
        llamadas_lock.append(kwargs)
        recurso = kwargs.get("resource_id")
        if lock_txs is not None and recurso in lock_txs:
            return lock_txs[recurso]
        if lock_tx is not None and recurso == "grass-cache":
            return lock_tx
        return _lock_tx_fake()

    event_bus = AsyncMock()
    colaboradores = {
        "profile_manager": profile_manager,
        "runner": runner,
        "runner_factory": runner_factory,
        "event_bus": event_bus,
        "llamadas_lock": llamadas_lock,
    }
    mo2 = AsyncMock()
    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        journal=journal,
        event_bus=event_bus,
        profile_manager=profile_manager,
        mo2=mo2,
        game_path=game,
        overwrite_grass_dir=mo2_root / "overwrite" / "Grass",
        runner_factory=runner_factory,
        lock_factory=_fabrica_lock,
        preflight_runner=lambda _ctx: ResultadoPreflightGrass(),
    )
    return service, colaboradores


async def test_consumo_delega_la_instancia_sin_inyectar_otra_raiz(tmp_path, monkeypatch):
    """El inventario de juego es del controlador. Panel, preflight y conmutación usan la misma instancia."""
    servicio, _ = _servicio(tmp_path)
    informe = ga.InformeEstadoGrass(ga.EstadoGrass.FRESCA, (), gch_habilitado=False, mod_habilitado=False)
    consulta = AsyncMock(return_value=informe)
    activar = AsyncMock(return_value={"success": True, "message": ""})
    desactivar = AsyncMock(return_value={"success": True, "message": ""})
    monkeypatch.setattr(ga, "estado_grass", consulta)
    monkeypatch.setattr(ga, "activar_grass_cache", activar)
    monkeypatch.setattr(ga, "desactivar_grass_cache", desactivar)
    monkeypatch.setattr(gcs, "listar_procesos", lambda: ())
    monkeypatch.setattr(gcs, "identidad_de_maquina", lambda: "prueba")

    assert (await servicio.estado())["success"]
    assert await servicio.motivo_para_no_conmutar(activar=True) is None
    assert await servicio.motivo_para_no_conmutar(activar=False) is None
    assert (await servicio.activar())["success"]
    assert (await servicio.desactivar())["success"]

    assert [consulta.await_count, activar.await_count, desactivar.await_count] == [2, 1, 1]
    for operacion in (consulta, activar, desactivar):
        for llamada in operacion.await_args_list:
            assert llamada.kwargs["mo2"] is servicio._mo2
            assert llamada.kwargs["perfil_mo2"] == servicio._profile_manager.source_profile
            assert "game_path" not in llamada.kwargs


@pytest.mark.parametrize("mod", [False, True])
@pytest.mark.parametrize("gch", [False, True])
async def test_el_estado_distingue_activar_de_desarmar_un_consumo_parcial(tmp_path, monkeypatch, mod, gch):
    """En R0 había GCH pero faltaba el mod. Con sólo el mod fresco debe poder completarse la activación."""
    servicio, _ = _servicio(tmp_path)
    estado = ga.EstadoGrass.CONSUMIDOR_SIN_CACHE if gch and not mod else ga.EstadoGrass.FRESCA
    informe = ga.InformeEstadoGrass(estado, (), gch_habilitado=gch, mod_habilitado=mod)
    monkeypatch.setattr(ga, "estado_grass", AsyncMock(return_value=informe))
    resultado = await servicio.estado()
    assert resultado["success"], resultado["message"]
    assert resultado["activa"] is (mod and gch)
    assert resultado["puede_desactivar"] is (mod or gch)
    assert resultado["puede_activar"] is not (mod and gch)
    assert resultado["gch_habilitado"] is gch
    assert resultado["mod_habilitado"] is mod


async def _servicio_con_loot_vigente(
    tmp_path: pathlib.Path, journal: OperationJournal, *, archivo: str = "loadorder.txt"
) -> tuple[GrassCacheService, dict[str, Any]]:
    """La evidencia del sort firma el perfil completo que consulta el guard de la etapa 8."""
    servicio, colaboradores = _servicio(tmp_path, journal=journal)
    await sembrar_sort_loot_commiteado(
        journal,
        tmp_path / "mo2" / "profiles" / "Default" / archivo,
        agent_id=GrassCacheService.LOOT_AGENT_ID,
    )
    return servicio, colaboradores


_PAYLOAD = {
    "worldspaces": ["Tamriel", "DLC2SolstheimWorld"],
    "conflicting_mods": ["ENB Helper"],
    # La cobertura USVFS no está demostrada (P0): el operador lo reconoce. Los
    # tests del HOLD lo apagan explícitamente.
    "ack_usvfs_no_verificado": True,
}


# ---------------------------------------------------------------------------
# analyze_prerequisites (Fase A — read-only, sin lock)
# ---------------------------------------------------------------------------


async def test_analyze_reporta_worldspaces_y_bounds(tmp_path: pathlib.Path) -> None:
    service, _ = _servicio(tmp_path)
    analyzer = AsyncMock()
    analyzer.list_grass_worldspaces.return_value = GrassWorldspaceReport(
        worldspaces=[GrassWorldspace(form_id="0000003C", editor_id="Tamriel", plugin="Skyrim.esm")],
        summary={"grass_worldspaces": 1, "land_scanned": 100, "ltex_grass": 5},
    )
    analyzer.detect_zero_bound_grass.return_value = ZeroBoundReport(
        findings=[], summary={"total_gras": 10, "zero_bounds": 0}
    )
    service._analyzer = analyzer
    service._vfs_broker = AsyncMock()
    service._xedit_runner_provider = lambda: MagicMock(xedit_path=tmp_path / "SSEEdit.exe")

    resultado = await service.analyze_prerequisites(["Skyrim.esm"])

    assert resultado["success"] is True
    assert resultado["message"] == ""
    assert resultado["editor_ids"] == ["Tamriel"]
    assert resultado["ready"] is True


async def test_analyze_con_zero_bounds_avisa_y_no_bloquea(tmp_path: pathlib.Path) -> None:
    """El Skyrim original trae ocho pastos así y NGIO los coloca: bloquear por eso no dejaba generar a NADIE."""
    service, _ = _servicio(tmp_path)
    analyzer = AsyncMock()
    analyzer.list_grass_worldspaces.return_value = GrassWorldspaceReport(
        worldspaces=[GrassWorldspace(form_id="0000003C", editor_id="Tamriel", plugin="Skyrim.esm")],
        summary={"grass_worldspaces": 1, "land_scanned": 100, "ltex_grass": 5},
    )
    analyzer.detect_zero_bound_grass.return_value = ZeroBoundReport(
        findings=[
            ZeroBoundGrass(
                form_id="0101A001",
                editor_id="Rota",
                winner_plugin="Broken.esp",
                origin_plugin="Broken.esp",
                reason="zeros",
            )
        ],
        summary={"total_gras": 10, "zero_bounds": 1},
    )
    service._analyzer = analyzer
    service._vfs_broker = AsyncMock()
    service._xedit_runner_provider = lambda: MagicMock(xedit_path=tmp_path / "SSEEdit.exe")

    resultado = await service.analyze_prerequisites(["Broken.esp"])

    assert resultado["success"] is True
    assert resultado["ready"] is True, resultado["motivos"]
    assert resultado["zero_bounds"]["findings"][0]["winner_plugin"] == "Broken.esp"
    assert any("Broken.esp" in aviso for aviso in resultado["avisos"])


def _servicio_con_analisis_automatico(tmp_path: pathlib.Path) -> tuple[GrassCacheService, dict[str, Any]]:
    servicio, colab = _servicio(tmp_path, journal=_journal_con_loot_completado())
    analizador = AsyncMock()
    analizador.list_grass_worldspaces.return_value = GrassWorldspaceReport(
        worldspaces=[
            GrassWorldspace(form_id="0000003C", editor_id="Tamriel", plugin="Skyrim.esm"),
            GrassWorldspace(form_id="0000003D", editor_id="WhiterunWorld", plugin="Skyrim.esm"),
        ],
        summary={"grass_worldspaces": 2, "land_scanned": 100, "ltex_grass": 5},
    )
    analizador.detect_zero_bound_grass.return_value = ZeroBoundReport(
        findings=[], summary={"total_gras": 10, "zero_bounds": 0}
    )
    servicio._analyzer = analizador
    servicio._vfs_broker = AsyncMock(admite_ngio=True)
    servicio._xedit_runner_provider = lambda: MagicMock(xedit_path=tmp_path / "SSEEdit.exe")
    pm = colab["profile_manager"]
    pm.mundos_salteados_por_ngio.return_value = ("Tamriel",)
    pm.autenticar_evidencia_i2.return_value = _autenticada_fake()
    colab["analizador"] = analizador
    return servicio, colab


async def test_la_generacion_automatica_usa_la_seleccion_y_conserva_los_avisos_del_analisis(
    tmp_path: pathlib.Path,
) -> None:
    from sky_claw.local.tools.grass_preparacion import PlanDeGeneracion

    servicio, colab = _servicio_con_analisis_automatico(tmp_path)
    plan = await servicio.preparar_generacion({})
    assert isinstance(plan, PlanDeGeneracion), plan
    assert plan.mundos == ("WhiterunWorld",)
    assert any("Tamriel" in texto for texto in plan.avisos)
    salida = await servicio.generate({}, plan=plan)
    assert salida["success"], salida
    assert any("Tamriel" in texto for texto in salida["avisos"])
    colab["analizador"].list_grass_worldspaces.assert_awaited_once()
    assert colab["profile_manager"].build_config_mod.await_args.args[0] == ["WhiterunWorld"]


@pytest.mark.parametrize("ruta", ["mods/NGIO/SKSE/Plugins/GrassControl.ini", "profiles/Default/SkyrimCustom.ini"])
async def test_no_se_reutiliza_un_plan_si_cambia_el_ini_mientras_el_operador_decide(
    tmp_path: pathlib.Path, ruta: str
) -> None:
    from sky_claw.local.tools.grass_preparacion import PlanDeGeneracion

    servicio, colab = _servicio_con_analisis_automatico(tmp_path)
    plan = await servicio.preparar_generacion({})
    assert isinstance(plan, PlanDeGeneracion), plan
    ini = tmp_path / "mo2" / ruta
    ini.parent.mkdir(parents=True, exist_ok=True)
    ini.write_bytes(b"[GrassConfig]\nSkip-pregenerate-world-spaces = WhiterunWorld\n")
    resultado = await servicio.generate({}, plan=plan)
    _assert_error_de_contrato(resultado, "perfil cambió")
    colab["runner_factory"].assert_not_called()
    assert colab["profile_manager"].create_clone_profile.await_count == 1  # Sólo el análisis


@pytest.mark.parametrize("entrada", ["diagnostico", "automatica", "explicita", "directa"])
async def test_una_sola_pasada_no_cubre_un_perfil_con_pasto_estacional(tmp_path: pathlib.Path, entrada: str) -> None:
    servicio, colab = _servicio_con_analisis_automatico(tmp_path)
    servicio._preflight_runner = lambda _ctx: ResultadoPreflightGrass(
        seasons_presente=True, plan_estacional=True, estaciones_plan=("WIN",)
    )
    if entrada == "diagnostico":
        res = await servicio.analyze_prerequisites(["Skyrim.esm"])
        assert res["ready"] is False
        assert "Seasons" in " ".join(res["motivos"])
    else:
        if entrada == "directa":
            res = await servicio.generate({"worldspaces": ["WhiterunWorld"]})
        else:
            res = await servicio.preparar_generacion(
                {} if entrada == "automatica" else {"worldspaces": ["WhiterunWorld"]}
            )
        assert isinstance(res, dict) and not res["success"] and "Seasons" in res["message"]
        colab["profile_manager"].create_clone_profile.assert_not_awaited()
    colab["runner_factory"].assert_not_called()


async def test_el_estado_no_ofrece_generar_sin_la_cobertura_del_broker(tmp_path: pathlib.Path) -> None:
    servicio, _ = _servicio(tmp_path, journal=_journal_con_loot_completado())
    assert "broker" in servicio._motivo_de_hold(tmp_path / "game").lower()
    res = await servicio.preparar_generacion({"worldspaces": ["WhiterunWorld"]})
    assert isinstance(res, dict) and not res["success"] and "broker" in res["message"].lower()


async def test_analyze_fallo_de_xedit_cumple_contrato(tmp_path: pathlib.Path) -> None:
    service, _ = _servicio(tmp_path)
    analyzer = AsyncMock()
    analyzer.list_grass_worldspaces.side_effect = RuntimeError("El análisis de xEdit falló (exit code 1).")
    service._analyzer = analyzer
    service._vfs_broker = AsyncMock()
    service._xedit_runner_provider = lambda: MagicMock(xedit_path=tmp_path / "SSEEdit.exe")

    resultado = await service.analyze_prerequisites(["Skyrim.esm"])

    _assert_error_de_contrato(resultado, "xEdit")


async def test_analyze_sin_runner_configurado_cumple_contrato(tmp_path: pathlib.Path) -> None:
    service, _ = _servicio(tmp_path)  # sin _xedit_runner_provider
    service._vfs_broker = AsyncMock()

    resultado = await service.analyze_prerequisites(["Skyrim.esm"])

    _assert_error_de_contrato(resultado, "xEdit")


# ---------------------------------------------------------------------------
# generate — guard Stage 5→8 (nuevo; §5.2 del SOP)
# ---------------------------------------------------------------------------


async def test_generate_sin_loot_completado_rechaza_sin_mutar(tmp_path: pathlib.Path) -> None:
    journal = _journal_con_loot_completado()
    journal.get_last_operation.side_effect = None  # el override de abajo manda
    journal.get_last_operation.return_value = None  # LOOT jamás corrió
    service, colab = _servicio(tmp_path, journal=journal)

    resultado = await service.generate(_PAYLOAD)

    _assert_error_de_contrato(resultado, "LOOT")
    colab["profile_manager"].create_clone_profile.assert_not_awaited()
    colab["runner_factory"].assert_not_called()


@pytest.mark.parametrize(
    "ultima",
    [
        None,  # LOOT jamás corrió
        MagicMock(metadata={"ritual_id": "loot-sort-9", "tool": "LOOT"}),  # manifiesto sin informe
    ],
)
async def test_rechazo_del_guard_deja_un_registro_estructurado(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, ultima: Any
) -> None:
    """El rechazo del guard 5→8 deja UN registro con ``pipeline_stage=8`` y ``tx_id=None``
    (paridad con el gemelo 5→6): las consultas por etapa no lo pierden."""
    journal = _journal_con_loot_completado()
    journal.get_last_operation.side_effect = None
    journal.get_last_operation.return_value = ultima
    service, _ = _servicio(tmp_path, journal=journal)

    with caplog.at_level(logging.WARNING, logger="sky_claw.local.tools.grass_cache_service"):
        resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is False
    registros = [r for r in caplog.records if "Guard Stage 5→8 rechazó" in r.getMessage()]
    assert len(registros) == 1
    assert getattr(registros[0], "pipeline_stage", None) == 8
    assert getattr(registros[0], "tx_id", "ausente") is None


async def test_generate_sin_journal_es_fail_closed(tmp_path: pathlib.Path) -> None:
    service, colab = _servicio(tmp_path, journal=None)

    resultado = await service.generate(_PAYLOAD)

    _assert_error_de_contrato(resultado, "journal")
    colab["profile_manager"].create_clone_profile.assert_not_awaited()


async def test_informe_legado_commiteado_de_la_misma_tx_no_libera_el_guard(tmp_path: pathlib.Path) -> None:
    """P0-C: COMMITTED + misma TX + SIN huella ⇒ MISSING y cero mutaciones."""
    journal = AsyncMock()
    simular_loot_vigente_sin_frescura(journal)
    service, colab = _servicio(tmp_path, journal=journal)

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is False
    assert "Guard Stage 5→8" in resultado["message"]
    assert "MISSING" in resultado["message"]
    colab["profile_manager"].create_clone_profile.assert_not_awaited()
    journal.begin_transaction.assert_not_awaited()


async def test_generate_force_stage_guard_es_inerte_y_no_saltea_el_guard(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """P0-C: el bypass quedó DESHABILITADO. Se avisa y el guard sigue fail-closed."""
    service, colab = _servicio(tmp_path, journal=None)

    with caplog.at_level(logging.WARNING, logger="sky_claw.local.tools.grass_cache_service"):
        resultado = await service.generate({**_PAYLOAD, "force_stage_guard": True})

    assert resultado["success"] is False
    assert "Guard Stage 5→8" in resultado["message"]
    registros = [r for r in caplog.records if "bypass" in r.getMessage() and "DESHABILITADO" in r.getMessage()]
    assert len(registros) == 1
    assert getattr(registros[0], "pipeline_stage", None) == 8
    assert "tx_id" in vars(registros[0])
    colab["profile_manager"].create_clone_profile.assert_not_awaited()


async def test_generate_force_stage_guard_no_rompe_un_guard_vigente(tmp_path: pathlib.Path) -> None:
    """Inerte ≠ bloqueante: con LOOT vigente y fresco el flag no altera el camino feliz."""
    service, _ = _servicio(tmp_path, journal=_journal_con_loot_completado())

    resultado = await service.generate({**_PAYLOAD, "force_stage_guard": True})

    assert resultado["success"] is True, resultado["message"]


async def test_generate_guard_rechaza_manifiesto_sin_flight_report(tmp_path: pathlib.Path) -> None:
    """Un ActionManifest pre-sort queda COMPLETED aunque el sort falle (la
    transacción se marca rolled-back, la operación no): el guard NO debe
    aceptarlo como prueba de Stage 5 — exige el FlightReport post-éxito
    (review Codex #291)."""
    journal = _journal_con_loot_completado()
    journal.get_last_operation.side_effect = None  # el override de abajo manda
    journal.get_last_operation.return_value = MagicMock(
        status=OperationStatus.COMPLETED,
        metadata={"ritual_id": "loot-sort-99", "tool": "LOOT"},  # manifiesto, sin kind
    )
    service, colab = _servicio(tmp_path, journal=journal)

    resultado = await service.generate(_PAYLOAD)

    _assert_error_de_contrato(resultado, "LOOT")
    colab["profile_manager"].create_clone_profile.assert_not_awaited()


async def test_generate_guard_rechaza_flight_report_no_commiteado(tmp_path: pathlib.Path) -> None:
    """Un FlightReport con transaction_status != committed (commit best-effort
    fallido) no alcanza: fail-closed, re-correr LOOT es barato."""
    journal = _journal_con_loot_completado()
    journal.get_last_operation.side_effect = None  # el override de abajo manda
    journal.get_last_operation.return_value = MagicMock(
        status=OperationStatus.COMPLETED,
        metadata={"kind": "flight_report", "transaction_status": "pending"},
    )
    service, colab = _servicio(tmp_path, journal=journal)

    resultado = await service.generate(_PAYLOAD)

    _assert_error_de_contrato(resultado, "LOOT")
    colab["profile_manager"].create_clone_profile.assert_not_awaited()


def _enlazar_directorio(origen: pathlib.Path, enlace: pathlib.Path) -> None:
    """Crea un enlace a directorio (junction en Windows, symlink en POSIX).

    Salta con motivo explícito si el entorno no permite crearlos. Si el
    enlace no diverge ``resolve()``, también salta: si no, el test pasaría
    en verde sin probar nada.
    """
    if os.name == "nt":
        rc = subprocess.run(f'mklink /J "{enlace}" "{origen}"', shell=True, capture_output=True).returncode
        if rc != 0:
            pytest.skip("mklink /J no disponible en este entorno Windows")
    else:
        try:
            os.symlink(origen, enlace, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"symlink a directorio no disponible: {exc}")
    if enlace.resolve() == enlace:
        pytest.skip("el enlace no diverge resolve(): el entorno lo neutraliza")


async def _journal_con_informe_commiteado(db_path: pathlib.Path, target: pathlib.Path) -> OperationJournal:
    """Journal real con manifiesto + FlightReport commiteado de LOOT bajo ``target``."""
    journal = OperationJournal(db_path)
    await journal.open()
    await sembrar_sort_loot_commiteado(journal, target, agent_id=GrassCacheService.LOOT_AGENT_ID)
    return journal


async def test_guard_rechaza_manifiesto_started_posterior_al_informe(tmp_path: pathlib.Path) -> None:
    """5→8: un sort posterior en curso (manifiesto STARTED sin completar)
    invalida el informe anterior — el guard mira TODA la actividad LOOT del
    perfil, no solo COMPLETED (paridad con el guard 5→6)."""
    perfil = tmp_path / "mo2" / "profiles" / "Default"
    target = perfil / "plugins.txt"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"*Skyrim.esm\n")
    journal = await _journal_con_informe_commiteado(tmp_path / "journal.db", target)
    try:
        tx_nueva = await journal.begin_transaction(description="loot_sort", agent_id=GrassCacheService.LOOT_AGENT_ID)
        await journal.begin_operation(
            GrassCacheService.LOOT_AGENT_ID,
            OperationType.FILE_MODIFY,
            str(target),
            transaction_id=tx_nueva,
            metadata={"kind": "action_manifest", "ritual_id": f"loot-sort-{tx_nueva}"},
        )
        # Sin complete_operation: el manifiesto queda STARTED (sort en curso).
        service, _ = _servicio(tmp_path, journal=journal)
        veredicto = await service._stage_guard(force=False, perfil=perfil)
    finally:
        await journal.close()

    assert veredicto is not None


async def test_guard_acepta_informe_con_perfil_bajo_enlace(tmp_path: pathlib.Path) -> None:
    """5→8: LOOT journaliza targets RESUELTOS (``mutation_targets``); si la
    instancia MO2 vive bajo un junction/symlink, el guard resuelve su raíz
    igual o rechaza un sort válido (falso rojo persistente, paridad C-10)."""
    fisico = tmp_path / "fisico"
    plugins = fisico / "profiles" / "Default" / "plugins.txt"
    plugins.parent.mkdir(parents=True)
    plugins.write_bytes(b"*Skyrim.esm\n")
    logico = tmp_path / "logico"
    _enlazar_directorio(fisico, logico)
    journal = await _journal_con_informe_commiteado(tmp_path / "journal.db", plugins.resolve())
    try:
        service, _ = _servicio(tmp_path, journal=journal)
        veredicto = await service._stage_guard(force=False, perfil=logico / "profiles" / "Default")
    finally:
        await journal.close()

    assert veredicto is None


async def test_guard_con_resolve_roto_falla_cerrado(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """5→8: si la resolución del perfil falla, el guard devuelve mensaje (no
    propaga la excepción): la resolución vive en boundary fail-closed."""
    resolve_orig = pathlib.Path.resolve

    def _resolve_quirurgico(self: pathlib.Path, strict: bool = False) -> pathlib.Path:
        if "profiles" in self.parts:
            raise OSError("resolve simulado roto")
        return resolve_orig(self, strict=strict)

    monkeypatch.setattr(pathlib.Path, "resolve", _resolve_quirurgico)
    service, _ = _servicio(tmp_path, journal=_journal_con_loot_completado())

    veredicto = await service._stage_guard(force=False, perfil=tmp_path / "mo2" / "profiles" / "Default")

    assert veredicto is not None


# ---------------------------------------------------------------------------
# generate — orquestación B→D
# ---------------------------------------------------------------------------


async def test_generate_happy_path_completo(tmp_path: pathlib.Path) -> None:
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is True
    assert resultado["message"] == ""
    assert resultado["outcome"] == "completed"
    assert resultado["cgid_count"] == 120
    # Fase B completa, en orden, sobre el clon.
    pm = colab["profile_manager"]
    pm.create_clone_profile.assert_awaited_once()
    pm.build_config_mod.assert_awaited_once()
    assert pm.build_config_mod.await_args.args[0] == ["Tamriel", "DLC2SolstheimWorld"]
    pm.disable_conflicting_mods.assert_awaited_once_with(["ENB Helper"])
    # Fase D: teardown SIEMPRE (el entorno se restaura también en éxito).
    pm.teardown.assert_awaited()
    # Journal: transacción committeada.
    journal.begin_transaction.assert_awaited_once()
    journal.commit_transaction.assert_awaited_once_with(77)
    # Eventos lifecycle.
    topics = [c.args[0].topic for c in colab["event_bus"].publish.await_args_list]
    assert "pipeline.grass_cache.started" in topics
    assert "pipeline.grass_cache.completed" in topics


def _apartado_abandonado(raiz: pathlib.Path, duenio: IdentidadDeProceso) -> pathlib.Path:
    """Lo que deja una activación que murió con ``overwrite/Grass`` apartado. Devuelve dónde estaba el ``.cgid``."""
    cgid = raiz / "overwrite" / "Grass" / "Tamrielx000y001.cgid"
    cgid.parent.mkdir(parents=True)
    cgid.write_bytes(b"pasto")
    manifiesto = MagicMock(
        artefactos=(
            EntradaArtefactoGrass(
                ruta_relativa=cgid.name.lower(), sha256=hashlib.sha256(b"pasto").hexdigest(), bytes=5
            ),
        )
    )
    apartado = ga.apartar_overwrite_grass(
        data_root=raiz,
        perfil="Default",
        manifiesto=manifiesto,
        run_id="0123456789abcdef0123456789abcdef",
        maquina="maquina-de-prueba",
        duenio=duenio,
        endurecer=lambda _ruta: None,
    )
    assert apartado is not None and not cgid.exists()
    return cgid


def _proceso_terminado() -> IdentidadDeProceso:
    hijo = subprocess.run(
        [sys.executable, "-c", "import psutil; p = psutil.Process(); print(p.pid, p.create_time())"],
        capture_output=True,
        text=True,
        check=True,
    )
    pid, creado = hijo.stdout.split()
    return IdentidadDeProceso(pid=int(pid), creado=float(creado))


async def test_generate_devuelve_antes_lo_que_dejo_apartado_una_activacion_muerta(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Devolverlo DESPUÉS de generar chocaría con los ``.cgid`` nuevos y el apartado quedaba en HOLD para siempre."""
    monkeypatch.setattr(gcs, "identidad_de_maquina", lambda: "maquina-de-prueba")
    service, _ = _servicio(tmp_path, journal=_journal_con_loot_completado())
    cgid = _apartado_abandonado(tmp_path / "mo2", _proceso_terminado())

    resultado = await service.generate(_PAYLOAD)

    assert ga.journals_de_apartado(tmp_path / "mo2") == []
    assert cgid.read_bytes() == b"pasto"
    # Y con el caché ya de vuelta, manda la regla de siempre: hay uno previo y nadie decidió qué hacer con él.
    _assert_error_de_contrato(resultado, "caché")


async def test_cancelar_al_recuperar_una_activacion_espera_al_hilo_sin_lanzar_el_clon(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No se libera la reserva mientras el hilo todavía está devolviendo los archivos de la caché."""
    import threading

    monkeypatch.setattr(gcs, "identidad_de_maquina", lambda: "maquina-de-prueba")
    servicio, colaboradores = _servicio(tmp_path, journal=_journal_con_loot_completado())
    cgid = _apartado_abandonado(tmp_path / "mo2", _proceso_terminado())
    inicio, continuar = threading.Event(), threading.Event()
    recuperar = gcs._apartados_sin_recuperar

    def _recuperar(raiz: pathlib.Path) -> list[str]:
        inicio.set()
        assert continuar.wait(timeout=30)
        return recuperar(raiz)

    monkeypatch.setattr(gcs, "_apartados_sin_recuperar", _recuperar)
    tarea = asyncio.create_task(servicio.generate(_PAYLOAD))
    try:
        assert await asyncio.to_thread(inicio.wait, 25)
        tarea.cancel()
        await asyncio.sleep(0.05)
        assert not tarea.done()
    finally:
        continuar.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(tarea, timeout=30)
    assert cgid.read_bytes() == b"pasto"
    assert ga.journals_de_apartado(tmp_path / "mo2") == []
    colaboradores["profile_manager"].create_clone_profile.assert_not_awaited()


async def test_generate_con_un_apartado_que_no_se_puede_recuperar_no_muta(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gcs, "identidad_de_maquina", lambda: "otra-maquina")
    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado())
    cgid = _apartado_abandonado(tmp_path / "mo2", _proceso_terminado())

    resultado = await service.generate(_PAYLOAD)

    _assert_error_de_contrato(resultado, "quedó a medias")
    assert not cgid.exists()
    colab["profile_manager"].create_clone_profile.assert_not_awaited()
    colab["profile_manager"].teardown.assert_not_awaited()


async def test_generate_payload_invalido_cumple_contrato(tmp_path: pathlib.Path) -> None:
    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado())

    resultado = await service.generate({"worldspaces": []})

    _assert_error_de_contrato(resultado, "worldspaces")
    colab["profile_manager"].create_clone_profile.assert_not_awaited()


async def test_generate_lock_ocupado_cumple_contrato(tmp_path: pathlib.Path) -> None:
    tx = _lock_tx_fake()
    tx.__aenter__ = AsyncMock(side_effect=LockAcquisitionError("grass-cache", "otro-agente"))
    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado(), lock_tx=tx)

    resultado = await service.generate(_PAYLOAD)

    _assert_error_de_contrato(resultado, "lock")
    colab["profile_manager"].create_clone_profile.assert_not_awaited()
    # Sin lock NO somos dueños del estado: teardown() acá borraría el clon/mod
    # del run ACTIVO que sí tiene el lock (review Codex #291).
    colab["profile_manager"].teardown.assert_not_awaited()


async def test_generate_toma_tambien_el_lock_de_load_order(tmp_path: pathlib.Path) -> None:
    """El ritual lee loadorder.txt durante horas: además del lock grass-cache
    debe tomar load-order para excluir un sort de LOOT concurrente (review
    Codex #291)."""
    import contextlib
    import sqlite3

    from sky_claw.app.db.load_order_coordination import LoadOrderCoordination

    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado())
    observados = []
    db = LoadOrderCoordination().db_path

    async def _run() -> GrassCacheRunResult:
        with contextlib.closing(sqlite3.connect(db)) as con:
            observados.extend(con.execute("SELECT agent FROM load_order_reservation"))
        return _resultado_runner()

    colab["runner"].run.side_effect = _run
    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is True, resultado["message"]
    assert observados == [(service.AGENT_ID,)]
    assert {c["resource_id"] for c in colab["llamadas_lock"]} == {"grass-cache"}


async def test_generate_load_order_ocupado_no_muta_ni_hace_teardown(tmp_path: pathlib.Path) -> None:
    """Si LOOT tiene la reserva, Grass aborta antes del clon o teardown."""
    from sky_claw.app.db.load_order_coordination import LoadOrderCoordination
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager

    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado())
    async with (
        LoadOrderCoordination() as coord,
        coord.transaccion(
            agent_id="loot-sorting-service", snapshot_manager=FileSnapshotManager(tmp_path / "snaps")
        ) as lo_tx,
    ):
        resultado = await service.generate(_PAYLOAD)
        lo_tx.acreditar_cierre()

    _assert_error_de_contrato(resultado, "reserva")
    colab["profile_manager"].create_clone_profile.assert_not_awaited()
    colab["profile_manager"].teardown.assert_not_awaited()


async def test_generate_teardown_corre_dentro_del_lock(tmp_path: pathlib.Path) -> None:
    """La Fase D restaura el entorno ANTES de liberar el lock: con el lock ya
    suelto, otro run podría clonar el perfil y este teardown se lo borraría
    (review Codex #291)."""
    orden: list[str] = []
    tx = _lock_tx_fake()

    async def _liberar(*_args: Any) -> bool:
        orden.append("lock_release")
        return False

    tx.__aexit__ = AsyncMock(side_effect=_liberar)
    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado(), lock_tx=tx)

    def _teardown() -> list[Any]:
        orden.append("teardown")
        return []

    colab["profile_manager"].teardown.side_effect = _teardown

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is True, resultado["message"]
    assert orden.index("teardown") < orden.index("lock_release")


async def test_generate_fallo_al_liberar_el_lock_invalida_el_exito(tmp_path: pathlib.Path) -> None:
    """Si __aexit__ del lock falla (lease perdido con el auto-renew), la
    exclusividad no estuvo garantizada: el run NO puede reportarse exitoso ni
    commitear el journal aunque el runner haya terminado bien (review Codex
    #291)."""
    tx = _lock_tx_fake()
    tx.__aexit__ = AsyncMock(side_effect=RuntimeError("lease del lock perdido durante el run"))
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal, lock_tx=tx)

    resultado = await service.generate(_PAYLOAD)

    _assert_error_de_contrato(resultado, "lease")
    journal.commit_transaction.assert_not_awaited()
    journal.mark_transaction_rolled_back.assert_awaited_once_with(77)
    colab["profile_manager"].teardown.assert_awaited()


async def test_generate_fallo_de_fase_b_hace_teardown_y_cumple_contrato(tmp_path: pathlib.Path) -> None:
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    colab["profile_manager"].build_config_mod.side_effect = GrassProfileError("el clon ya existe")

    resultado = await service.generate(_PAYLOAD)

    _assert_error_de_contrato(resultado, "clon")
    colab["profile_manager"].teardown.assert_awaited(), "rollback de Fase B = teardown"
    colab["runner_factory"].assert_not_called()
    journal.mark_transaction_rolled_back.assert_awaited_once_with(77)


async def test_generate_runner_fallido_conserva_cache_y_reporta(tmp_path: pathlib.Path) -> None:
    fallo = _resultado_runner(
        success=False,
        message="5 relanzamientos consecutivos sin ningún .cgid nuevo",
        outcome="stalled",
        stalled=True,
        cgid_count=12,
    )
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal, runner_result=fallo)

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is False
    assert resultado["outcome"] == "stalled"
    assert "sin ningún .cgid" in resultado["message"]
    assert normalize_tool_result(resultado)["message"] != "error desconocido"
    colab["profile_manager"].teardown.assert_awaited()
    journal.mark_transaction_rolled_back.assert_awaited_once_with(77)


async def test_generate_flag_sin_progreso_llega_al_contrato_y_al_journal(tmp_path: pathlib.Path) -> None:
    # El corte de relanzamiento (ronda 9) tiene que ser visible: outcome propio en el
    # resultado del tool, sin éxito, con teardown y la transacción del journal
    # marcada como fallida — no un "run raro" que se pierde en el journal.
    fallo = _resultado_runner(
        success=False,
        message="El flag de precache quedó SIN progreso y el caché parcial tiene 3 archivo(s)",
        outcome="flag_sin_progreso",
        cgid_count=3,
    )
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal, runner_result=fallo)

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is False
    assert resultado["outcome"] == "flag_sin_progreso"
    assert "SIN progreso" in resultado["message"]
    colab["profile_manager"].teardown.assert_awaited()
    journal.mark_transaction_rolled_back.assert_awaited_once_with(77)


async def test_generate_cancelacion_hace_teardown_y_propaga(tmp_path: pathlib.Path) -> None:
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    colab["runner"].run.side_effect = asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await service.generate(_PAYLOAD)

    colab["profile_manager"].teardown.assert_awaited()
    # La TX del journal no queda PENDING: rollback best-effort antes de
    # propagar la cancelación (review Codex #291).
    journal.mark_transaction_rolled_back.assert_awaited_once_with(77)
    eventos = [llamada.args[0] for llamada in colab["event_bus"].publish.await_args_list]
    assert [evento.topic for evento in eventos] == ["pipeline.grass_cache.started", "pipeline.grass_cache.completed"]
    assert eventos[-1].payload["success"] is False
    assert eventos[-1].payload["outcome"] == "cancelled"


async def test_generate_fallo_loguea_stage_8(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """SOP §5 regla 5: todo fallo de tool loguea el stage index del pipeline."""
    import logging

    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    colab["profile_manager"].build_config_mod.side_effect = GrassProfileError("el clon ya existe")

    with caplog.at_level(logging.WARNING, logger="sky_claw.local.tools.grass_cache_service"):
        await service.generate(_PAYLOAD)

    assert any("Stage 8" in registro.message for registro in caplog.records)


async def test_generate_keyboardinterrupt_cierra_journal_y_propaga(tmp_path: pathlib.Path) -> None:
    """§1.3: un BaseException que no es Exception (KeyboardInterrupt/SystemExit)
    NO debe saltear el cierre del journal — antes quedaba PENDING hasta el sweep
    de 24 h. Debe hacer teardown, marcar rolled-back y propagar."""
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    colab["runner"].run.side_effect = KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        await service.generate(_PAYLOAD)

    colab["profile_manager"].teardown.assert_awaited()
    journal.mark_transaction_rolled_back.assert_awaited_once_with(77)
    journal.commit_transaction.assert_not_awaited()


async def test_generate_cancelacion_en_cierre_final_del_journal_reintenta_rollback(
    tmp_path: pathlib.Path,
) -> None:
    """Auditoría hostil (V-1): el cierre final del journal corre DESPUÉS de
    soltar los locks, fuera del ``except`` de cancelación de arriba. Una
    cancelación exacta durante ese commit no debe dejar la TX sin intentar
    cerrarla: se reintenta un rollback best-effort antes de propagar — pero
    solo si la TX sigue PENDING de verdad (ver test de abajo)."""
    journal = _journal_con_loot_completado()
    journal.commit_transaction.side_effect = asyncio.CancelledError
    journal.get_transaction.return_value = MagicMock(status=TransactionStatus.PENDING)
    service, colab = _servicio(tmp_path, journal=journal)  # runner exitoso por default

    with pytest.raises(asyncio.CancelledError):
        await service.generate(_PAYLOAD)

    journal.commit_transaction.assert_awaited_once_with(77)
    journal.get_transaction.assert_awaited_once_with(77)
    journal.mark_transaction_rolled_back.assert_awaited_once_with(77)
    colab["profile_manager"].teardown.assert_awaited()


async def test_generate_cancelacion_post_commit_no_pisa_una_tx_ya_committed(
    tmp_path: pathlib.Path,
) -> None:
    """Review Codex (PR #317, P2): la cancelación del ``commit_transaction()``
    final puede llegar DESPUÉS de que el UPDATE ya corrió en la BD —
    ``mark_transaction_rolled_back`` no valida el estado, así que un reintento
    ciego sobre-escribiría un ritual exitoso a rolled_back. Si al reconsultar
    la TX ya consta COMMITTED, el reintento NO debe tocarla."""
    journal = _journal_con_loot_completado()
    journal.commit_transaction.side_effect = asyncio.CancelledError
    journal.get_transaction.return_value = MagicMock(status=TransactionStatus.COMMITTED)
    service, colab = _servicio(tmp_path, journal=journal)

    with pytest.raises(asyncio.CancelledError):
        await service.generate(_PAYLOAD)

    journal.get_transaction.assert_awaited_once_with(77)
    journal.mark_transaction_rolled_back.assert_not_awaited()
    colab["profile_manager"].teardown.assert_awaited()


async def test_journal_close_fallo_de_bd_se_loguea(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """Auditoría hostil (A-1): el cierre best-effort del journal no debe
    tragar un fallo de BD en silencio — sin log, un commit/rollback roto
    desincroniza el journal sin dejar rastro."""
    import logging

    journal = _journal_con_loot_completado()
    journal.commit_transaction.side_effect = RuntimeError("constraint violation")
    service, _ = _servicio(tmp_path, journal=journal)

    with caplog.at_level(logging.WARNING, logger="sky_claw.local.tools.grass_cache_service"):
        await service._journal_close(77, exito=True)

    assert any("journal" in registro.message.lower() for registro in caplog.records)


async def test_generate_expone_teardown_failures(tmp_path: pathlib.Path) -> None:
    """§1.6: si el teardown no pudo borrar el clon/mod, el resultado lo EXPONE
    (no se traga): el operador debe limpiar a mano o el próximo run fallará."""
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    trabado = tmp_path / "mo2" / "profiles" / "SkyClaw-GrassCache"
    colab["profile_manager"].teardown.return_value = [trabado]

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is False
    assert resultado["reserva_load_order_pendiente"] is True
    assert resultado["teardown_failures"] == [str(trabado)]


async def test_generate_sin_fallos_de_teardown_no_agrega_la_clave(tmp_path: pathlib.Path) -> None:
    """En el happy path (teardown limpio) el resultado NO trae teardown_failures."""
    service, _ = _servicio(tmp_path, journal=_journal_con_loot_completado())

    resultado = await service.generate(_PAYLOAD)

    assert "teardown_failures" not in resultado


# =============================================================================
# U-09 — el journal debe reflejar "producto OK, cleanup pendiente"
# =============================================================================


def _entradas_de_teardown(journal: AsyncMock) -> list[dict[str, Any]]:
    """Llamadas a ``begin_operation`` que marcan un teardown incompleto (U-09)."""
    return [
        llamada.kwargs
        for llamada in journal.begin_operation.await_args_list
        if is_teardown_incomplete(llamada.kwargs.get("metadata"))
    ]


def _entradas_de_veredicto(journal: AsyncMock) -> list[dict[str, Any]]:
    """Llamadas a ``begin_operation`` que registran el veredicto del precache (P1)."""
    return [
        llamada.kwargs
        for llamada in journal.begin_operation.await_args_list
        if llamada.kwargs.get("metadata", {}).get("kind") == GRASS_VERDICT_KIND
    ]


async def test_teardown_fallido_conserva_reserva_y_constancia_en_el_journal(tmp_path: pathlib.Path) -> None:
    """El caché existe pero los recursos del ritual siguen pendientes de recuperar."""
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    trabado = tmp_path / "mo2" / "profiles" / "SkyClaw-GrassCache"
    colab["profile_manager"].teardown.return_value = [trabado]

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is False
    assert resultado["reserva_load_order_pendiente"] is True
    journal.commit_transaction.assert_not_awaited()
    journal.mark_transaction_rolled_back.assert_not_awaited()

    # ...pero queda constancia del cleanup pendiente, en la MISMA TX.
    entradas = _entradas_de_teardown(journal)
    assert len(entradas) == 1, "falta la entrada de teardown incompleto en el journal"
    assert entradas[0]["transaction_id"] == 77
    assert entradas[0]["metadata"]["paths"] == [str(trabado)]
    # P1: la TX ahora registra DOS operaciones fallidas distintas — el teardown incompleto (U-09) y
    # el veredicto no certificado —, así que el conteo global ya no es 1. Cada una se identifica por
    # su `kind` (el filtro es el mismo mecanismo que usa el predicado de lectura).
    assert len(_entradas_de_veredicto(journal)) == 1, "falta la operación del veredicto"
    assert journal.fail_operation.await_count == 2


async def test_teardown_limpio_no_ensucia_el_journal(tmp_path: pathlib.Path) -> None:
    """Sin fallos de teardown no se registra ninguna entrada del marcador U-09."""
    journal = _journal_con_loot_completado()
    service, _ = _servicio(tmp_path, journal=journal)

    await service.generate(_PAYLOAD)

    assert _entradas_de_teardown(journal) == []
    journal.commit_transaction.assert_awaited_once_with(77)


async def test_teardown_incompleto_se_registra_aunque_el_ritual_falle(tmp_path: pathlib.Path) -> None:
    """U-09 (review Qodo): la constancia NO se condiciona a que el run haya salido bien.

    Se sugirió registrarla solo cuando ``exito`` es True, con el argumento de que
    en una TX revertida el marcador sería semánticamente inexacto. El marcador
    afirma "estos paths quedaron sin limpiar", no "el producto está OK": los
    residuos son igual de reales cuando el run falló, y ahí el dato le sirve MÁS
    al operador. Además ``result["teardown_failures"]`` tampoco se condiciona a
    ``exito`` (comportamiento previo a este PR), así que suprimir el journalizado
    dejaría al journal afirmando menos que el dict de retorno sobre el mismo run
    — exactamente la divergencia que U-09 viene a cerrar.
    """
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    colab["profile_manager"].build_config_mod.side_effect = GrassProfileError("el clon ya existe")
    trabado = tmp_path / "mo2" / "profiles" / "SkyClaw-GrassCache"
    colab["profile_manager"].teardown.return_value = [trabado]

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is False
    assert resultado["reserva_load_order_pendiente"] is True
    journal.mark_transaction_rolled_back.assert_not_awaited()
    # Los residuos quedan registrados en la transacción pendiente.
    entradas = _entradas_de_teardown(journal)
    assert len(entradas) == 1
    assert entradas[0]["transaction_id"] == 77, "el residuo debe colgar de la TX del ritual"
    assert entradas[0]["metadata"]["paths"] == [str(trabado)]
    # La operación queda FALLIDA (no pendiente): es lo que la vuelve legible como
    # "cleanup que no se completó" y no como un paso más del ritual.
    journal.fail_operation.assert_awaited_once_with(5, error=str(trabado))
    # Y el journal no dice menos que el dict de retorno.
    assert resultado["teardown_failures"] == [str(trabado)]


async def test_teardown_incompleto_queda_en_el_journal_real_pendiente(tmp_path: pathlib.Path) -> None:
    """La reserva y el residuo se conservan aunque la ejecución falle antes del runner."""
    from sky_claw.app.db.journal import OperationJournal

    journal = OperationJournal(tmp_path / "grass_journal.db")
    await journal.open()
    try:
        service, colab = await _servicio_con_loot_vigente(tmp_path, journal)
        colab["profile_manager"].build_config_mod.side_effect = GrassProfileError("el clon ya existe")
        trabado = tmp_path / "mo2" / "profiles" / "SkyClaw-GrassCache"
        colab["profile_manager"].teardown.return_value = [trabado]

        resultado = await service.generate(_PAYLOAD)
        assert resultado["success"] is False

        # La TX del ritual queda pendiente. Se busca por descripción y no por
        # "la más reciente": la TX sembrada de LOOT comparte el mismo segundo
        # (``datetime('now')``) y el desempate no sería determinista.
        transacciones = await journal.list_recent_transactions(limit=10)
        (ritual,) = [tx for tx in transacciones if "Grass precache" in tx.description]
        assert ritual.status == TransactionStatus.PENDING
        assert resultado["reserva_load_order_pendiente"] is True
        operaciones = await journal.get_operations_by_transaction(ritual.transaction_id)
        residuos = [op for op in operaciones if is_teardown_incomplete(op.metadata)]
        assert len(residuos) == 1, "la TX pendiente conserva la constancia del residuo"
        assert residuos[0].metadata["paths"] == [str(trabado)]
        assert residuos[0].status == OperationStatus.FAILED
    finally:
        await journal.close()


async def test_journalizar_el_teardown_incompleto_es_best_effort(tmp_path: pathlib.Path) -> None:
    """Un fallo del journal no oculta el teardown incompleto al llamador."""
    journal = _journal_con_loot_completado()
    journal.begin_operation.side_effect = OSError("journal caído")
    service, colab = _servicio(tmp_path, journal=journal)
    trabado = tmp_path / "mo2" / "profiles" / "SkyClaw-GrassCache"
    colab["profile_manager"].teardown.return_value = [trabado]

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is False
    assert resultado["reserva_load_order_pendiente"] is True
    assert resultado["teardown_failures"] == [str(trabado)]
    journal.commit_transaction.assert_not_awaited()


def test_contrato_flight_report_lectura_escritura() -> None:
    """§2.2: el helper de lectura (is_flight_report_committed) concuerda con lo
    que escribe el modelo FlightReport de LOOT — mismo kind y transaction_status."""
    from sky_claw.app.db.journal import TransactionStatus
    from sky_claw.app.db.journal_contracts import FLIGHT_REPORT_KIND, is_flight_report_committed
    from sky_claw.app.orchestrator.preview.manifest import FlightReport

    commiteado = FlightReport(transaction_status=TransactionStatus.COMMITTED.value).model_dump(mode="json")
    assert commiteado["kind"] == FLIGHT_REPORT_KIND
    assert is_flight_report_committed(commiteado) is True

    revertido = FlightReport(transaction_status=TransactionStatus.ROLLED_BACK.value).model_dump(mode="json")
    assert is_flight_report_committed(revertido) is False
    # Un ActionManifest (sin kind=flight_report) tampoco alcanza.
    assert is_flight_report_committed({"ritual_id": "loot-sort-1", "transaction_status": "committed"}) is False
    assert is_flight_report_committed(None) is False


def test_contrato_teardown_incompleto_lectura_escritura() -> None:
    """U-09: el marcador del teardown incompleto vive en el mismo módulo de
    contratos que el del FlightReport, por el mismo motivo — que el lado que
    escribe y el que lee no se desincronicen con strings sueltos."""
    from sky_claw.app.db.journal_contracts import TEARDOWN_INCOMPLETE_KIND

    assert is_teardown_incomplete({"kind": TEARDOWN_INCOMPLETE_KIND, "paths": ["/x/clon"]}) is True
    # Otro kind (p. ej. el FlightReport de LOOT en la misma TX) no lo confunde.
    assert is_teardown_incomplete({"kind": "flight_report", "transaction_status": "committed"}) is False
    assert is_teardown_incomplete({}) is False
    assert is_teardown_incomplete(None) is False
    assert is_teardown_incomplete("no-es-un-mapping") is False


async def test_generate_resuelve_deps_por_provider_lazy(tmp_path: pathlib.Path) -> None:
    """Las deps de Fases B/C pueden venir de un provider lazy (no solo concretas):
    se resuelven al ejecutar el ritual, tras la hidratación de entorno (Codex #301)."""
    game = tmp_path / "game"
    game.mkdir()
    (game / "SkyrimSE.exe").write_bytes(b"MZ")
    (tmp_path / "mo2" / "overwrite").mkdir(parents=True)

    profile_manager = AsyncMock()
    profile_manager.install_root = tmp_path / "mo2"
    profile_manager.data_root = tmp_path / "mo2"
    profile_manager.mods_dir = tmp_path / "mo2" / "mods"
    profile_manager.config_mod_path = tmp_path / "mo2" / "mods" / "SkyClaw-GrassCache-Config"
    profile_manager.clone_profile = "SkyClaw-GrassCache"
    # El clon (LANZAMIENTO) y el perfil de ORIGEN (identidad del progreso)
    # son nombres distintos: el mock declara los dos.
    profile_manager.source_profile = "Default"
    profile_manager.teardown.return_value = []
    profile_manager.excluir_proveedores_de_grass.return_value = _evidencia_i2()
    runner = AsyncMock()
    runner.neutralizacion = None
    runner.run.return_value = _resultado_runner()
    runner.terminalidad_integral = True
    llamadas = {"provider": 0}

    def _provider() -> GrassRuntimeDeps:
        llamadas["provider"] += 1
        return GrassRuntimeDeps(
            profile_manager=profile_manager,
            mo2=MagicMock(),
            game_path=game,
            overwrite_grass_dir=tmp_path / "mo2" / "overwrite" / "Grass",
        )

    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        journal=_journal_con_loot_completado(),
        event_bus=AsyncMock(),
        runner_factory=MagicMock(return_value=runner),
        lock_factory=lambda **_kw: _lock_tx_fake(),
        runtime_deps_provider=_provider,
        preflight_runner=lambda _ctx: ResultadoPreflightGrass(),
    )

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is True, resultado["message"]
    profile_manager.create_clone_profile.assert_awaited_once()
    assert llamadas["provider"] == 1


async def test_generate_provider_devuelve_none_es_error_de_contrato(tmp_path: pathlib.Path) -> None:
    """Si el entorno aún no está configurado, el provider devuelve None y el
    servicio responde con error de contrato accionable (sin deps concretas)."""
    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        journal=_journal_con_loot_completado(),
        event_bus=AsyncMock(),
        lock_factory=lambda **_kw: _lock_tx_fake(),
        runtime_deps_provider=lambda: None,
    )

    resultado = await service.generate(_PAYLOAD)

    _assert_error_de_contrato(resultado, "no configurada")


async def test_generate_progreso_del_runner_se_publica_al_bus(tmp_path: pathlib.Path) -> None:
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)

    await service.generate(_PAYLOAD)

    # El runner recibió un on_progress inyectado (traducción callback→bus).
    kwargs = colab["runner_factory"].call_args.kwargs
    assert kwargs.get("on_progress") is not None
    from sky_claw.local.tools.grass_cache_runner import GrassCacheProgress

    await kwargs["on_progress"](
        GrassCacheProgress(phase="scanning", crash_count=1, cgid_count=5, cache_size_mb=1.0, elapsed_s=60.0)
    )
    topics = [c.args[0].topic for c in colab["event_bus"].publish.await_args_list]
    assert "pipeline.grass_cache.progress" in topics


# =============================================================================
# U-03 — Reconciliación de arranque: barrer PrecacheGrass.txt huérfano
# =============================================================================
#
# Muerte dura (SIGKILL/OOM/corte de luz) durante el precache: el `finally` del
# runner no corre, así que `PrecacheGrass.txt` queda junto a SkyrimSE.exe. La
# próxima vez que el usuario abra el juego, NGIO ve el flag y re-entra en modo
# precache (crash-loop 800x400). El hook de arranque lo barre — pero NUNCA si hay
# un ritual de grass EN CURSO (lock `grass-cache` vivo, posiblemente en otra
# instancia): ese flag es legítimo.


def _lock_info_vivo(offset_s: float) -> Any:
    """LockInfo de `grass-cache` cuyo vencimiento está a *offset_s* de ahora."""
    import time

    from sky_claw.app.db.locks import LockInfo
    from sky_claw.local.tools.grass_cache_service import GRASS_CACHE_RESOURCE_ID

    now = time.time()
    return LockInfo(
        resource_id=GRASS_CACHE_RESOURCE_ID,
        agent_id="grass-cache-service",
        acquired_at=now,
        expires_at=now + offset_s,
    )


def _lock_manager(info: Any = None, *, acquire_falla: bool = False) -> AsyncMock:
    """LockManager falso: ``get_lock_info``→*info*; ``acquire_lock`` opcionalmente falla.

    ``acquire_falla=True`` modela la intercalación del TOCTOU: otra instancia gana
    el lock entre el chequeo inicial y la adquisición, así que ``acquire_lock``
    lanza ``LockAcquisitionError``.
    """
    mgr = AsyncMock()
    mgr.get_lock_info = AsyncMock(return_value=info)
    if acquire_falla:
        mgr.acquire_lock = AsyncMock(side_effect=LockAcquisitionError("grass-cache", "otra-instancia", "ocupado"))
    else:
        from dataclasses import replace

        async def _adquirir(recurso: str, agente: str, *_args: Any, **_kwargs: Any) -> Any:
            lease = replace(_lock_info_vivo(30.0), resource_id=recurso, agent_id=agente)
            mgr.get_lock_info.return_value = lease
            return lease

        mgr.acquire_lock = AsyncMock(side_effect=_adquirir)
    mgr.release_lock = AsyncMock(return_value=True)
    return mgr


async def test_reconcilia_flag_huerfano_sin_lock_lo_borra(tmp_path: pathlib.Path) -> None:
    from sky_claw.local.tools.grass_cache_service import reconcile_orphan_precache_flag

    flag = tmp_path / "PrecacheGrass.txt"
    flag.write_bytes(b"")
    mgr = _lock_manager(None)  # sin lock → no hay ritual activo

    removed = await reconcile_orphan_precache_flag(tmp_path, mgr)

    assert removed is True
    assert not flag.exists(), "el flag huérfano debe borrarse cuando no hay ritual activo"
    # El borrado se hizo bajo el lock, adquirido y liberado (atómico, no un simple check).
    mgr.acquire_lock.assert_awaited_once()
    mgr.release_lock.assert_awaited_once()


async def test_p1_reconciliador_reserva_el_juego_mientras_borra_flag(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sky_claw.local.tools.grass_cache_fence import leer_fence, ruta_fence_juego
    from sky_claw.local.tools.grass_cache_service import GrassCacheService, reconcile_orphan_precache_flag

    estado = tmp_path / "estado"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))
    ruta = ruta_fence_juego(estado, tmp_path)
    flag = tmp_path / "PrecacheGrass.txt"
    flag.write_bytes("progreso huérfano".encode())
    unlink = pathlib.Path.unlink

    def _unlink(archivo: pathlib.Path, *args: Any, **kwargs: Any) -> None:
        if archivo == flag:
            assert leer_fence(ruta) is not None, "un segundo ritual podría adoptar este flag mientras se borra"
        unlink(archivo, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "unlink", _unlink)

    assert await reconcile_orphan_precache_flag(tmp_path, _lock_manager()) is True
    assert not flag.exists()
    assert leer_fence(ruta) is None


async def test_no_toca_flag_con_ritual_activo(tmp_path: pathlib.Path) -> None:
    from sky_claw.local.tools.grass_cache_service import reconcile_orphan_precache_flag

    flag = tmp_path / "PrecacheGrass.txt"
    flag.write_bytes(b"")
    mgr = _lock_manager(_lock_info_vivo(600.0))  # lock no expirado → ritual en curso

    removed = await reconcile_orphan_precache_flag(tmp_path, mgr)

    assert removed is False
    assert flag.exists(), "un flag de un ritual EN CURSO jamás debe borrarse"
    # Fast-path: ni siquiera intenta adquirir (evita el backoff ante un lock tomado).
    mgr.acquire_lock.assert_not_awaited()


async def test_race_ritual_gana_el_lock_no_borra(tmp_path: pathlib.Path) -> None:
    """TOCTOU: el chequeo inicial no ve lock, pero otra instancia lo adquiere antes
    del borrado. ``acquire_lock`` falla → NO se borra el flag legítimo del ritual."""
    from sky_claw.local.tools.grass_cache_service import reconcile_orphan_precache_flag

    flag = tmp_path / "PrecacheGrass.txt"
    flag.write_bytes(b"")
    # get_lock_info=None (al chequear no había lock) pero acquire_lock falla:
    # el ritual ganó la carrera entre el chequeo y la adquisición.
    mgr = _lock_manager(None, acquire_falla=True)

    removed = await reconcile_orphan_precache_flag(tmp_path, mgr)

    assert removed is False
    assert flag.exists(), "si el ritual ganó el lock, su flag no se borra pese al chequeo previo"
    mgr.acquire_lock.assert_awaited_once()
    mgr.release_lock.assert_not_awaited()  # nunca adquirimos → nada que liberar


async def test_lock_expirado_se_trata_como_huerfano(tmp_path: pathlib.Path) -> None:
    from sky_claw.local.tools.grass_cache_service import reconcile_orphan_precache_flag

    flag = tmp_path / "PrecacheGrass.txt"
    flag.write_bytes(b"")
    mgr = _lock_manager(_lock_info_vivo(-1.0))  # ya vencido → el dueño murió sin liberar

    removed = await reconcile_orphan_precache_flag(tmp_path, mgr)

    assert removed is True
    assert not flag.exists(), "un lock vencido no protege el flag: es huérfano"


async def test_sin_flag_es_noop(tmp_path: pathlib.Path) -> None:
    from sky_claw.local.tools.grass_cache_service import reconcile_orphan_precache_flag

    mgr = _lock_manager(None)

    removed = await reconcile_orphan_precache_flag(tmp_path, mgr)

    assert removed is False
    assert not (tmp_path / "PrecacheGrass.txt").exists()
    mgr.acquire_lock.assert_not_awaited()  # sin flag → ni consulta el lock


async def test_generate_captura_runtime_error_de_resolucion_de_raices() -> None:
    """GrassCacheService.generate convierte RuntimeError de resolución de raíces
    en resultado estructurado de error (GrassCacheServiceError -> success: False, message: ...)
    sin propagar excepción cruda.
    """

    def provider_con_error():
        raise RuntimeError("mod_directory declarado pero no disponible en disco")

    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        runtime_deps_provider=provider_con_error,
    )
    result = await service.generate({"worldspaces": ["Tamriel"], "force_stage_guard": True})
    assert result["success"] is False
    assert "Error resolviendo dependencias de MO2 para grass cache" in result["message"]
    assert "mod_directory declarado pero no disponible en disco" in result["message"]


# ---------------------------------------------------------------------------
# P0 SAFE CACHE (F-01) — el servicio no clona un perfil para un run inseguro
# ---------------------------------------------------------------------------


async def test_payload_rebuild_sin_aprobacion_cumple_contrato(tmp_path: pathlib.Path) -> None:
    # La aprobación se exige en el payload: no se le pide al operador que
    # apruebe algo que el runner va a rechazar de todos modos.
    service, colaboradores = _servicio(tmp_path, journal=_journal_con_loot_completado())

    resultado = await service.generate({**_PAYLOAD, "mode": "rebuild"})

    _assert_error_de_contrato(resultado, "rebuild")
    colaboradores["runner"].run.assert_not_awaited()
    colaboradores["profile_manager"].create_clone_profile.assert_not_awaited()


async def test_modo_invalido_cumple_contrato(tmp_path: pathlib.Path) -> None:
    service, _ = _servicio(tmp_path, journal=_journal_con_loot_completado())

    resultado = await service.generate({**_PAYLOAD, "mode": "destruir-todo"})

    _assert_error_de_contrato(resultado, "payload")


async def test_generate_no_clona_perfil_con_cache_preexistente_sin_decision(tmp_path: pathlib.Path) -> None:
    # El punto del guard: el rechazo ocurre ANTES de tocar el árbol MO2 (clonar
    # un perfil y crear el mod de config para un run condenado era trabajo inútil).
    service, colaboradores = _servicio(tmp_path, journal=_journal_con_loot_completado())
    grass = service._overwrite_grass_dir
    assert grass is not None
    grass.mkdir(parents=True)
    (grass / "previo.cgid").write_bytes(b"prec")

    resultado = await service.generate(dict(_PAYLOAD))

    _assert_error_de_contrato(resultado, "caché")
    colaboradores["profile_manager"].create_clone_profile.assert_not_awaited()
    colaboradores["runner"].run.assert_not_awaited()
    assert (grass / "previo.cgid").read_bytes() == b"prec", "el caché previo no se toca"


async def test_generate_rechaza_no_truncar_flag_con_progreso(tmp_path: pathlib.Path) -> None:
    service, colaboradores = _servicio(tmp_path, journal=_journal_con_loot_completado())
    flag = tmp_path / "game" / "PrecacheGrass.txt"
    progreso = "Tamriel\n-2,4\n"
    flag.write_bytes(progreso.encode("utf-8"))

    resultado = await service.generate(dict(_PAYLOAD))

    _assert_error_de_contrato(resultado, "progreso")
    colaboradores["runner"].run.assert_not_awaited()
    assert flag.read_text(encoding="utf-8") == progreso


async def test_el_modo_y_la_raiz_de_estado_viajan_al_runner(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, colaboradores = _servicio(tmp_path, journal=_journal_con_loot_completado())
    estado = tmp_path / "estado"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))
    (tmp_path / "game" / "PrecacheGrass.txt").write_bytes(b"Tamriel\n")

    resultado = await service.generate({**_PAYLOAD, "mode": "resume"})

    assert resultado["success"] is True
    config = colaboradores["runner_factory"].call_args.args[0]
    assert config.mode == "resume"
    assert config.backup_root == estado


async def test_rebuild_aprobado_respalda_antes_de_clonar(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, colaboradores = _servicio(tmp_path, journal=_journal_con_loot_completado())
    estado = tmp_path / "estado"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))
    grass = service._overwrite_grass_dir
    assert grass is not None
    grass.mkdir(parents=True)
    (grass / "previo.cgid").write_bytes(b"prec")

    resultado = await service.generate(
        {**_PAYLOAD, "mode": "rebuild", "rebuild_approval": "REBUILD", "ack_usvfs_no_verificado": True}
    )

    assert resultado["success"] is True
    respaldos = list((estado / "respaldo").iterdir())
    assert respaldos, "el respaldo queda verificado en la raíz de estado durable"
    assert (respaldos[0] / "previo.cgid").read_bytes() == b"prec"
    colaboradores["profile_manager"].create_clone_profile.assert_awaited()


async def test_fallo_del_guard_no_deja_transaccion_pendiente(tmp_path: pathlib.Path) -> None:
    # El rechazo de P0 no muta nada: el journal no registra una operación.
    journal = _journal_con_loot_completado()
    service, _ = _servicio(tmp_path, journal=journal)
    grass = service._overwrite_grass_dir
    assert grass is not None
    grass.mkdir(parents=True)
    (grass / "previo.cgid").write_bytes(b"prec")

    await service.generate(dict(_PAYLOAD))

    journal.begin_transaction.assert_not_awaited()


async def test_generate_rebuild_sin_ack_de_usvfs_queda_en_hold(tmp_path: pathlib.Path) -> None:
    # Sin cobertura USVFS demostrada, el servicio tampoco clona ni respalda.
    service, colaboradores = _servicio(tmp_path, journal=_journal_con_loot_completado())
    grass = service._overwrite_grass_dir
    assert grass is not None
    grass.mkdir(parents=True)
    (grass / "previo.cgid").write_bytes(b"prec")

    resultado = await service.generate(
        {**_PAYLOAD, "mode": "rebuild", "rebuild_approval": "REBUILD", "ack_usvfs_no_verificado": False}
    )

    _assert_error_de_contrato(resultado, "USVFS")
    colaboradores["profile_manager"].create_clone_profile.assert_not_awaited()
    colaboradores["runner"].run.assert_not_awaited()


async def test_flag_residual_llega_al_resultado_y_al_teardown(tmp_path: pathlib.Path) -> None:
    # Un flag que no se pudo borrar es limpieza incompleta: viaja en el
    # resultado (y por la misma vía que el teardown), nunca en silencio.
    runner_result = _resultado_runner(flag_residual=True, limpieza_errores=("archivo en uso",))
    service, _ = _servicio(tmp_path, journal=_journal_con_loot_completado(), runner_result=runner_result)

    resultado = await service.generate(dict(_PAYLOAD))

    # B1: un flag que quedó en disco deja al juego del usuario arrancando en
    # modo precache; eso NO es un éxito, aunque el ritual haya terminado.
    assert resultado["success"] is False
    assert resultado["flag_residual"] is True
    assert any("PrecacheGrass.txt residual" in fallo for fallo in resultado["teardown_failures"])
    assert any("archivo en uso" in fallo for fallo in resultado["teardown_failures"])


async def test_un_flag_alternativo_residual_invalida_el_exito(tmp_path: pathlib.Path) -> None:
    # El alternativo (`PrecacheGrass.txt.txt`) no lo escribe Sky-Claw y no se
    # borra, pero mientras exista NGIO puede abrirlo como flag de progreso: el
    # éxito del ritual no alcanza y el teardown lo declara.
    runner_result = _resultado_runner(
        flag_alternativo_residual=True,
        limpieza_errores=("Queda el flag ALTERNATIVO PrecacheGrass.txt.txt en disco",),
    )
    service, _ = _servicio(tmp_path, journal=_journal_con_loot_completado(), runner_result=runner_result)

    resultado = await service.generate(dict(_PAYLOAD))

    assert resultado["success"] is False
    assert resultado["flag_alternativo_residual"] is True
    assert any("alternativo residual" in fallo for fallo in resultado["teardown_failures"])
    assert any("ALTERNATIVO" in fallo for fallo in resultado["teardown_failures"])


async def test_generate_new_sin_ack_de_usvfs_queda_en_hold(tmp_path: pathlib.Path) -> None:
    # B5: NEW escribe el flag vacío; con la cobertura USVFS sin demostrar el
    # servicio tampoco clona el perfil ni lanza el runner.
    service, colaboradores = _servicio(tmp_path, journal=_journal_con_loot_completado())

    resultado = await service.generate({**_PAYLOAD, "ack_usvfs_no_verificado": False})

    _assert_error_de_contrato(resultado, "USVFS")
    colaboradores["profile_manager"].create_clone_profile.assert_not_awaited()
    colaboradores["runner"].run.assert_not_awaited()


async def test_progreso_perdido_no_declara_exito(tmp_path: pathlib.Path) -> None:
    # B4/B1: perder la evidencia de reanudación es una limpieza incompleta.
    runner_result = _resultado_runner(
        progreso_perdido=True, limpieza_errores=("No se pudo archivar el progreso: disco lleno",)
    )
    service, _ = _servicio(tmp_path, journal=_journal_con_loot_completado(), runner_result=runner_result)

    resultado = await service.generate(dict(_PAYLOAD))

    assert resultado["success"] is False
    assert resultado["progreso_perdido"] is True
    assert any("progreso" in fallo.lower() for fallo in resultado["teardown_failures"])


# ---------------------------------------------------------------------------
# Hallazgo de revisión: cancelación mientras el respaldo se prepara (locks vivos)
# ---------------------------------------------------------------------------


async def test_cancelacion_durante_el_preflight_no_abandona_el_respaldo(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `preparar_arranque` copia el respaldo en un HILO. Si la cancelación llega
    # mientras copia, el `to_thread` levanta CancelledError y el `async with`
    # suelta los DOS locks con el hilo todavía escribiendo: un reintento entraría
    # a los mismos caminos de respaldo/progreso en paralelo. La cancelación no
    # puede propagarse hasta que el hilo termine.
    import threading

    import sky_claw.local.tools.grass_cache_service as svc_mod

    en_copia = threading.Event()
    liberar = threading.Event()
    termino = threading.Event()

    def _preflight_lento(*args: Any, **kwargs: Any) -> Any:
        en_copia.set()
        liberar.wait(timeout=30)
        termino.set()
        return MagicMock()

    monkeypatch.setattr(svc_mod, "preparar_arranque", _preflight_lento)
    service, colaboradores = _servicio(tmp_path, journal=_journal_con_loot_completado())

    tarea = asyncio.ensure_future(service.generate(_PAYLOAD))
    try:
        assert await asyncio.to_thread(en_copia.wait, 25.0), "el preflight no llegó a empezar"
        tarea.cancel()
        await asyncio.sleep(0)
        assert not tarea.done(), "el caller salió antes de drenar la copia"
    finally:
        liberar.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(tarea, timeout=10)

    assert termino.is_set(), "la cancelación se propagó con el respaldo todavía en vuelo"
    colaboradores["profile_manager"].create_clone_profile.assert_not_awaited()
    assert colaboradores["llamadas_lock"], "los locks se pidieron antes del preflight"


async def test_cancelacion_al_anotar_el_teardown_incompleto_conserva_la_tx_pendiente(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Una cancelación en el journal no acredita el cierre de una reserva con flag residual."""
    journal = _journal_con_loot_completado()
    journal.get_transaction.return_value = MagicMock(status=TransactionStatus.PENDING)
    journal.commit_transaction.side_effect = None
    service, colab = _servicio(
        tmp_path,
        journal=journal,
        runner_result=_resultado_runner(success=False, flag_residual=True, limpieza_errores=("unlink bloqueado",)),
    )

    async def _anotacion_cancelada(*args: Any, **kwargs: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(service, "_journalizar_teardown_incompleto", _anotacion_cancelada)

    with pytest.raises(asyncio.CancelledError):
        await service.generate(_PAYLOAD)

    journal.mark_transaction_rolled_back.assert_not_awaited()
    journal.commit_transaction.assert_not_awaited()
    colab["profile_manager"].teardown.assert_not_awaited()  # el flag residual conserva el entorno


# ---------------------------------------------------------------------------
# F1: identidad del progreso = perfil de ORIGEN (no el nombre del clon)
# ---------------------------------------------------------------------------


def _arbol_mo2(tmp_path: pathlib.Path, perfiles: tuple[str, ...]) -> pathlib.Path:
    """Instancia MO2 sintética con los perfiles pedidos y ``overwrite/``."""
    root = tmp_path / "mo2"
    for perfil in perfiles:
        directorio = root / "profiles" / perfil
        directorio.mkdir(parents=True, exist_ok=True)
        (directorio / "modlist.txt").write_bytes(b"\xef\xbb\xbf+ModA\r\n")
        (directorio / "plugins.txt").write_bytes(b"\xef\xbb\xbf*Skyrim.esm\r\n")
        (directorio / "Skyrim.ini").write_bytes(b"[General]\r\n")
        (directorio / "settings.txt").write_bytes(b"[General]\r\n")
    (root / "mods").mkdir(exist_ok=True)
    (root / "overwrite").mkdir(exist_ok=True)
    return root


def test_build_runner_config_separa_lanzamiento_de_identidad_de_progreso(tmp_path: pathlib.Path) -> None:
    # El clon dedicado es CONSTANTE entre perfiles: si la identidad del progreso
    # sale del clon, dos perfiles de origen comparten evidencia. El camino
    # productivo (``_build_runner_config`` con un manager REAL) tiene que
    # declarar los dos nombres por separado.
    from sky_claw.app.security.path_validator import PathValidator
    from sky_claw.local.mo2.grass_profile import GrassProfileManager
    from sky_claw.local.tools.grass_cache_service import GenerateGrassCacheParams

    mo2 = _arbol_mo2(tmp_path, ("PerfilA",))
    manager = GrassProfileManager(mo2, PathValidator(roots=[mo2]), source_profile="PerfilA")
    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        game_path=mo2 / "game",
        overwrite_grass_dir=mo2 / "overwrite" / "Grass",
    )
    (mo2 / "game").mkdir()
    (mo2 / "game" / "SkyrimSE.exe").write_bytes(b"MZ")

    config = service._build_runner_config(GenerateGrassCacheParams(worldspaces=["Tamriel"]), manager)

    assert config.profile == "SkyClaw-GrassCache", "el LANZAMIENTO sigue usando el clon dedicado"
    assert config.progress_profile == "PerfilA", "la identidad del progreso es el perfil de ORIGEN"
    assert config.perfil_de_progreso == "PerfilA"


async def test_generate_transmite_el_perfil_de_origen_al_runner(tmp_path: pathlib.Path) -> None:
    # El servicio REAL (no una GrassCacheConfig armada a mano) es quien cablea la
    # identidad: se intercepta la construcción del runner y se mira la config.
    service, colaboradores = _servicio(tmp_path, journal=_journal_con_loot_completado())
    colaboradores["profile_manager"].source_profile = "PerfilA"

    await service.generate(_PAYLOAD)

    config = colaboradores["runner_factory"].call_args.args[0]
    assert config.profile == "SkyClaw-GrassCache"
    assert config.progress_profile == "PerfilA"
    assert config.perfil_de_progreso == "PerfilA"


async def test_dos_perfiles_de_origen_no_se_prestan_el_progreso(tmp_path: pathlib.Path) -> None:
    # Integración: el mismo servicio, dos perfiles de origen sobre la MISMA
    # instalación (mismo overwrite/Grass y mismo clon). El progreso que archiva
    # A no puede reanudar el run de B.
    from sky_claw.app.security.path_validator import PathValidator
    from sky_claw.local.mo2.grass_profile import GrassProfileManager
    from sky_claw.local.tools.grass_cache_safety import (
        GrassCacheSafetyError,
        archivar_progreso,
        inventariar_cache,
        preparar_arranque,
        ruta_del_flag,
    )

    mo2 = _arbol_mo2(tmp_path, ("PerfilA", "PerfilB"))
    grass = mo2 / "overwrite" / "Grass"
    grass.mkdir(parents=True)
    (grass / "Tamriel.cgid").write_bytes(b"celda-tamriel")
    juego = mo2 / "game"
    juego.mkdir()
    (juego / "SkyrimSE.exe").write_bytes(b"MZ")
    estado = tmp_path / "estado"

    manager_a = GrassProfileManager(mo2, PathValidator(roots=[mo2]), source_profile="PerfilA")
    manager_b = GrassProfileManager(mo2, PathValidator(roots=[mo2]), source_profile="PerfilB")
    servicio = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        game_path=juego,
        overwrite_grass_dir=grass,
    )
    config_a = servicio._build_runner_config(GenerateGrassCacheParams(worldspaces=["Tamriel"]), manager_a)
    config_b = servicio._build_runner_config(GenerateGrassCacheParams(worldspaces=["Tamriel"]), manager_b)
    assert config_a.perfil_de_progreso != config_b.perfil_de_progreso

    inventario = inventariar_cache(grass_dir=grass, flag_path=ruta_del_flag(juego))
    archivar_progreso(estado, inventario, b"Tamriel\n-2,4\n", grass_dir=grass, perfil=config_a.perfil_de_progreso)

    # A reanuda con SU propia evidencia.
    plan_a = preparar_arranque(
        modo="resume",
        game_path=juego,
        grass_dir=grass,
        raiz_estado=estado,
        perfil=config_a.perfil_de_progreso,
    )
    assert plan_a.accion == "restaurar"
    assert plan_a.contenido == b"Tamriel\n-2,4\n"

    # B no puede quedarse con el progreso de A.
    with pytest.raises(GrassCacheSafetyError) as excinfo:
        preparar_arranque(
            modo="resume",
            game_path=juego,
            grass_dir=grass,
            raiz_estado=estado,
            perfil=config_b.perfil_de_progreso,
        )
    assert excinfo.value.codigo == "progreso_de_otra_instalacion"


# ---------------------------------------------------------------------------
# P1 · propagación del veredicto (C5): servicio, journal y evento
# ---------------------------------------------------------------------------


async def test_p1_el_resultado_propaga_veredicto_alcance_y_evidencia(tmp_path: pathlib.Path) -> None:
    """C5: el veredicto llega al dict sin pérdida. `success` NO es certificación (D1)."""
    evidencia = {
        "worldspaces_solicitados": ["Tamriel"],
        "archivos_heredados": 12,
        "archivos_nuevos": 0,
        "terminalidad": "terminado",
        "completitud_de_celdas": "no_verificada",
    }
    runner_result = _resultado_runner(
        success=False,
        verdict="completed_unverified",
        certificado=False,
        verdict_razones=("archivos_heredados_sin_procedencia",),
        alcance_certificado="ninguno",
        evidencia=evidencia,
        limpieza_errores=("unlink falló",),
    )
    service, _ = _servicio(tmp_path, journal=_journal_con_loot_completado(), runner_result=runner_result)

    resultado = await service.generate(_PAYLOAD)

    assert resultado["verdict"] == "completed_unverified"
    assert resultado["certificado"] is False
    assert resultado["success"] is False
    assert resultado["verdict_razones"] == ["archivos_heredados_sin_procedencia"]
    assert resultado["alcance_certificado"] == "ninguno"
    assert resultado["evidencia"] == {**evidencia, "exito_operacional": False}
    # `limpieza_errores` se perdería en la capa de servicio; P1 la propaga.
    assert resultado["limpieza_errores"] == ["unlink falló"]


async def test_p1_success_true_con_certificado_false_no_se_reinterpreta(tmp_path: pathlib.Path) -> None:
    """El servicio NO re-deriva: propaga lo que decidió la política (una sola fuente)."""
    runner_result = _resultado_runner(
        success=True,
        verdict="completed_unverified",
        certificado=False,
        verdict_razones=("fallos_de_celda_atribuibles",),
    )
    service, _ = _servicio(tmp_path, journal=_journal_con_loot_completado(), runner_result=runner_result)

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is True
    assert resultado["certificado"] is False
    assert resultado["verdict"] == "completed_unverified"


async def test_p1_journal_registra_el_veredicto_certificado(tmp_path: pathlib.Path) -> None:
    journal = _journal_con_loot_completado()
    runner_result = _resultado_runner(
        verdict="completed_verified",
        certificado=True,
        alcance_certificado="corrida_completa",
        evidencia={"worldspaces_solicitados": ["Tamriel"], "overwrite_grass_dir": "/x/Grass"},
    )
    service, _ = _servicio(tmp_path, journal=journal, runner_result=runner_result)

    await service.generate(_PAYLOAD)

    entradas = _entradas_de_veredicto(journal)
    assert len(entradas) == 1
    metadata = entradas[0]["metadata"]
    assert metadata["kind"] == GRASS_VERDICT_KIND
    assert metadata["verdict"] == "completed_verified"
    assert metadata["certificado"] is True
    assert metadata["worldspaces"] == ["Tamriel"]
    # La metadata del veredicto NO siembra evidencia de artefactos (oráculo de recovery).
    assert "files_touched" not in metadata
    journal.complete_operation.assert_awaited_once_with(5)
    journal.fail_operation.assert_not_awaited()


async def test_p1_journal_registra_el_veredicto_no_certificado(tmp_path: pathlib.Path) -> None:
    journal = _journal_con_loot_completado()
    runner_result = _resultado_runner(
        success=True,
        verdict="completed_unverified",
        certificado=False,
        verdict_razones=("fallos_de_celda_historicos",),
        alcance_certificado="ninguno",
        evidencia={"worldspaces_solicitados": ["Tamriel"]},
    )
    service, _ = _servicio(tmp_path, journal=journal, runner_result=runner_result)

    resultado = await service.generate(_PAYLOAD)

    entradas = _entradas_de_veredicto(journal)
    assert len(entradas) == 1
    assert entradas[0]["metadata"]["certificado"] is False
    assert entradas[0]["metadata"]["razones"] == ["fallos_de_celda_historicos"]
    journal.fail_operation.assert_awaited_once()
    # La TX se commitea igual: el producto existe aunque no se certifique.
    journal.commit_transaction.assert_awaited_once_with(77)
    assert resultado["certificado"] is False


async def test_p1_el_evento_completed_lleva_el_veredicto(tmp_path: pathlib.Path) -> None:
    runner_result = _resultado_runner(
        verdict="completed_unverified",
        certificado=False,
        alcance_certificado="ninguno",
    )
    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado(), runner_result=runner_result)
    bus = colab["event_bus"]

    await service.generate(_PAYLOAD)

    payloads = [
        llamada.args[0].payload
        for llamada in bus.publish.await_args_list
        if getattr(llamada.args[0], "topic", None) == "pipeline.grass_cache.completed"
    ]
    assert payloads, "no se publicó pipeline.grass_cache.completed"
    assert payloads[-1]["verdict"] == "completed_unverified"
    assert payloads[-1]["certificado"] is False
    assert payloads[-1]["alcance_certificado"] == "ninguno"


# ---------------------------------------------------------------------------
# Revisión independiente: H6 — el servicio reconcilia la certificación
# ---------------------------------------------------------------------------


class _LockQuePierdeLaLease:
    """Async CM que simula perder la exclusividad al salir (después del runner)."""

    def __init__(self) -> None:
        self.rollback_completed = False

    async def __aenter__(self) -> _LockQuePierdeLaLease:
        return self

    # I5: el servicio ahora verifica ownership con la primitiva REAL antes de mutar. Este doble
    # pierde la lease al SALIR, no antes: debe responder `assert_owned` como el lock vigente.
    async def assert_owned(self, *, verify_db: bool = False) -> None:
        return None

    async def __aexit__(self, *_exc: object) -> bool:
        raise RuntimeError("lease perdido al liberar el lock")


async def test_h6_perdida_de_lease_invalida_la_certificacion(tmp_path: pathlib.Path) -> None:
    """H6: si la operación pierde exclusividad DESPUÉS del runner, no se publica certificación."""
    journal = _journal_con_loot_completado()
    runner_result = _resultado_runner(
        success=True,
        verdict="completed_verified",
        certificado=True,
        alcance_certificado="corrida_completa",
        evidencia={"worldspaces_solicitados": ["Tamriel"]},
    )
    service, colab = _servicio(
        tmp_path,
        journal=journal,
        runner_result=runner_result,
        lock_tx=_LockQuePierdeLaLease(),
        lock_txs={"load-order": _lock_tx_fake()},
    )

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is False
    assert resultado["certificado"] is False
    assert resultado["verdict"] == "completed_unverified"
    assert "operacion_invalidada" in resultado["verdict_razones"]
    assert resultado["alcance_certificado"] == "ninguno"
    # El journal registra el veredicto RECONCILIADO, no el del runner.
    entradas = _entradas_de_veredicto(journal)
    assert len(entradas) == 1
    assert entradas[0]["metadata"]["certificado"] is False
    assert "operacion_invalidada" in entradas[0]["metadata"]["razones"]
    # El evento tampoco publica certificación.
    payloads = [
        llamada.args[0].payload
        for llamada in colab["event_bus"].publish.await_args_list
        if getattr(llamada.args[0], "topic", None) == "pipeline.grass_cache.completed"
    ]
    assert payloads and payloads[-1]["certificado"] is False


async def test_h6_limpieza_incompleta_invalida_la_certificacion(tmp_path: pathlib.Path) -> None:
    """H6: un flag residual invalida la certificación aunque el runner haya certificado."""
    journal = _journal_con_loot_completado()
    runner_result = _resultado_runner(
        success=True,
        verdict="completed_verified",
        certificado=True,
        alcance_certificado="corrida_completa",
        flag_residual=True,
        limpieza_errores=("unlink falló",),
        evidencia={"worldspaces_solicitados": ["Tamriel"]},
    )
    service, _ = _servicio(tmp_path, journal=journal, runner_result=runner_result)

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is False
    assert resultado["certificado"] is False
    assert resultado["verdict"] == "completed_unverified"
    assert "limpieza_incompleta" in resultado["verdict_razones"]
    entradas = _entradas_de_veredicto(journal)
    assert entradas[0]["metadata"]["certificado"] is False


async def test_h6_certificacion_valida_se_mantiene(tmp_path: pathlib.Path) -> None:
    """Contraprueba: sin invalidación, la certificación sobrevive intacta."""
    journal = _journal_con_loot_completado()
    runner_result = _resultado_runner(
        success=True,
        verdict="completed_verified",
        certificado=True,
        alcance_certificado="corrida_completa",
        evidencia={"worldspaces_solicitados": ["Tamriel"]},
    )
    service, _ = _servicio(tmp_path, journal=journal, runner_result=runner_result)

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is True
    assert resultado["certificado"] is True
    assert resultado["verdict"] == "completed_verified"
    assert _entradas_de_veredicto(journal)[0]["metadata"]["certificado"] is True


async def test_h2_terminalidad_no_verificada_omite_el_teardown(tmp_path: pathlib.Path) -> None:
    """H2/H5: con el juego posiblemente vivo NO se destruye el clon/mod (se preserva y se reporta)."""
    journal = _journal_con_loot_completado()
    runner_result = _resultado_runner(
        success=False,
        verdict="unknown",
        certificado=False,
        verdict_razones=("terminalidad_no_verificada",),
        evidencia={"terminalidad": "vivo", "lanzamiento": "atribuido"},
    )
    service, colab = _servicio(tmp_path, journal=journal, runner_result=runner_result)

    resultado = await service.generate(_PAYLOAD)

    colab["profile_manager"].teardown.assert_not_awaited()
    assert any("teardown del clon/mod OMITIDO" in fallo for fallo in resultado["teardown_failures"])
    assert resultado["certificado"] is False
    journal.commit_transaction.assert_not_awaited()
    journal.mark_transaction_rolled_back.assert_not_awaited()
    assert resultado["reserva_load_order_pendiente"] is True


async def test_h2_terminalidad_demostrada_hace_teardown_normal(tmp_path: pathlib.Path) -> None:
    """Contraprueba: con terminalidad demostrada el teardown sigue ocurriendo."""
    journal = _journal_con_loot_completado()
    runner_result = _resultado_runner(
        success=True,
        verdict="completed_verified",
        certificado=True,
        alcance_certificado="corrida_completa",
        evidencia={"terminalidad": "terminado", "lanzamiento": "atribuido"},
    )
    service, colab = _servicio(tmp_path, journal=journal, runner_result=runner_result)

    await service.generate(_PAYLOAD)

    colab["profile_manager"].teardown.assert_awaited_once_with()


async def test_f2_dos_rituales_con_proceso_remanente_no_destruyen_el_clon_ajeno(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F2/F1: el segundo ritual se bloquea por el fence y NO destruye el clon del primero.

    Reproduce el defecto confirmado: un segundo ritual encontraba el clon preservado, fallaba en
    `create_clone_profile()` y ejecutaba el teardown desde el `finally` aunque nunca lo había creado.
    """
    import os

    import psutil

    from sky_claw.local.tools.grass_cache_fence import FenceScope, adquirir_fence

    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    # Estado del primer ritual: el clon quedó en disco y un proceso vive (fence persistente).
    estado = pathlib.Path(tmp_path) / "estado_f1"
    grass = tmp_path / "mo2" / "overwrite" / "Grass"
    scope = FenceScope.desde_config(game_path=tmp_path / "game", overwrite_grass_dir=grass)
    adquirido = adquirir_fence(
        estado,
        scope,
        run_id="primera-corrida",
        intento=1,
        lanzamiento="atribuido",
        pid=os.getpid(),  # proceso REAL y vivo (el propio test)
        create_time=psutil.Process().create_time(),
        modo="new",
        creado="2026-11-25T00:00:00",
    )
    assert adquirido.ok, adquirido.bloqueo
    ruta = adquirido.rutas[0]
    # El runner escribe el fence bajo SU `backup_root`; el servicio debe consultar el MISMO path.
    # El servicio deriva la raíz de estado de _raiz_de_estado; se fija a la del primer ritual.
    monkeypatch.setattr(type(service), "_raiz_de_estado", staticmethod(lambda: estado))

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is False
    assert "fence" in resultado["message"].lower() or "previo" in resultado["message"].lower()
    colab["profile_manager"].create_clone_profile.assert_not_awaited()
    colab["profile_manager"].teardown.assert_not_awaited()
    assert ruta.exists(), "el marcador del primer ritual se conserva"


async def test_f1_revalidacion_bajo_locks_bloquea_al_segundo_ritual(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F1 (contrato): el segundo ritual supera el chequeo previo y el fence aparece bajo los locks.

    Determinista: la primera consulta (antes de los locks) ve el camino libre; la segunda (ya con
    grass-cache + load-order tomados) encuentra un marcador activo. El servicio NO debe mutar nada.
    """
    import contextlib
    import sqlite3
    import time

    import sky_claw.local.tools.grass_cache_service as gcs
    from sky_claw.app.db.load_order_coordination import LoadOrderCoordination
    from sky_claw.app.db.locks import DistributedLockManager, SnapshotTransactionLock

    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    llamadas = {"n": 0}
    db = tmp_path / "locks.db"

    def _fence_aparece_entre_chequeos(*args: object, **kwargs: object) -> str | None:
        llamadas["n"] += 1
        if llamadas["n"] == 1:
            return None  # el chequeo previo pasa
        with contextlib.closing(sqlite3.connect(db)) as conexion:
            dueños = conexion.execute(
                "SELECT resource_id, agent_id FROM resource_locks WHERE expires_at > ?", (time.time(),)
            ).fetchall()
        assert set(dueños) == {("grass-cache", service.AGENT_ID)}
        with contextlib.closing(sqlite3.connect(LoadOrderCoordination().db_path)) as conexion:
            durable = conexion.execute(
                "SELECT resource_id, agent_id FROM resource_locks WHERE expires_at > ?", (time.time(),)
            ).fetchall()
            reserva = conexion.execute("SELECT agent FROM load_order_reservation").fetchall()
        assert durable == [("load-order", service.AGENT_ID)]
        assert reserva == [(service.AGENT_ID,)]
        return "Hay un ritual de grass previo SIN terminalidad demostrada (run_id=otro)"

    monkeypatch.setattr(gcs, "bloqueo_por_fence_scope", lambda *a, **k: _fence_aparece_entre_chequeos())

    manager = DistributedLockManager(db)
    await manager.initialize()
    try:
        service._lock_manager = manager
        service._lock_factory = SnapshotTransactionLock
        resultado = await service.generate(_PAYLOAD)
    finally:
        await manager.close()

    assert llamadas["n"] >= 2, "el fence se consulta también bajo los locks"
    assert resultado["success"] is False
    assert "previo SIN terminalidad" in resultado["message"]
    colab["profile_manager"].create_clone_profile.assert_not_awaited()
    colab["profile_manager"].teardown.assert_not_awaited()
    journal.commit_transaction.assert_not_awaited()


async def test_p1_excepcion_dura_con_proceso_relevante_vivo_preserva_perfil_config_y_fence(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1/C3: muerto el PID atribuido pero con el lanzador MO2 VIVO, no hay cierre integral.

    La excepción dura impide re-escanear: el kill sincrónico mata el juego atribuido, pero el
    lanzador sigue vivo. Certificar ``terminado`` por ese único PID autorizaría teardown
    destructivo, archivado estable sobre recursos activos y liberación del fence. El contrato
    exige ``indeterminado`` + perfil, configuración y fence conservados + sin archivado.
    """
    import sky_claw.local.tools.grass_cache_runner as gcr
    import sky_claw.local.tools.grass_cache_service as gcs
    from sky_claw.local.tools.grass_cache_fence import FenceScope, leer_fence, ruta_de_recurso
    from tests.test_grass_cache_runner import _MundoProcesos

    estado = tmp_path / "estado"
    monkeypatch.setattr(gcs.GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))

    mundo = _MundoProcesos()
    mundo.game_dir = tmp_path / "game"
    monkeypatch.setattr(gcr, "psutil", mundo)

    # Espía del archivado estable: tiene que correrse con archivar=False (o no correrse).
    real_neutralizar = gcr.neutralizar_flag
    archivar_flags: list[bool] = []

    def _espiar_neutralizar(**kwargs: Any) -> Any:
        archivar_flags.append(bool(kwargs.get("archivar")))
        return real_neutralizar(**kwargs)

    monkeypatch.setattr(gcr, "neutralizar_flag", _espiar_neutralizar)

    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)

    mo2 = AsyncMock()

    async def _launch(profile: str) -> dict[str, Any]:
        mundo.alta_juego(100, 1100)
        return {"pid": 100, "status": "launched", "profile": profile}

    mo2.launch_game.side_effect = _launch
    # El lanzador queda VIVO: close_game NO mata el árbol MO2 en este escenario.
    mo2.close_game.return_value = {"status": "closed", "killed_processes": []}
    service._mo2 = mo2

    runners: list[GrassCacheRunner] = []

    def _fabricar(config: Any, controlador: Any, **kwargs: Any) -> GrassCacheRunner:
        runner = GrassCacheRunner(config, controlador, **kwargs)

        async def _explotar(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("bug inesperado despues de atribuir")

        monkeypatch.setattr(runner, "_vigilar", _explotar)
        runners.append(runner)
        return runner

    service._runner_factory = _fabricar

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is False
    assert runners, "el servicio tiene que usar el runner REAL"
    runner = runners[0]
    assert 1100 not in mundo.vivos, "el PID atribuido murió"
    assert 100 in mundo.vivos, "el lanzador MO2 sigue vivo: ausencia integral NO demostrada"
    assert runner.terminalidad == "indeterminado", "la muerte de un PID no certifica el cierre"
    assert runner.terminalidad_integral is False
    assert archivar_flags, "la neutralización del flag tiene que haberse ejecutado"
    assert all(flag is False for flag in archivar_flags), "no se archiva un caché potencialmente activo"
    colab["profile_manager"].teardown.assert_not_awaited(), "sin cierre integral NO se destruye el clon/mod"

    # El fence se conserva ÍNTEGRO: ningún marcador propio fue liberado.
    scope = FenceScope.desde_config(
        game_path=tmp_path / "game",
        overwrite_grass_dir=tmp_path / "mo2" / "overwrite" / "Grass",
    )
    marcadores = [leer_fence(ruta_de_recurso(estado, rid)) for rid, _ in scope.recursos()]
    assert marcadores and all(m is not None for m in marcadores), "el fence se conserva íntegro"
    assert all(m.run_id == runner.fence_run_id for m in marcadores if m is not None)


@pytest.mark.parametrize("recurso", ["grass-cache", "load-order"])
@pytest.mark.parametrize("fase", ["preparar", "teardown"])
async def test_p1_perdida_de_lease_en_db_conserva_fence_y_frena_mutaciones(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, recurso: str, fase: str
) -> None:
    import contextlib
    import sqlite3

    import sky_claw.local.tools.grass_cache_service as gcs
    from sky_claw.app.db.load_order_coordination import LoadOrderCoordination
    from sky_claw.app.db.locks import DistributedLockManager, SnapshotTransactionLock
    from sky_claw.local.tools.grass_cache_fence import FenceScope, bloqueo_por_fence_scope

    estado = tmp_path / "estado"
    monkeypatch.setattr(gcs.GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    db = tmp_path / "locks.db"
    recurso_db = LoadOrderCoordination().db_path if recurso == "load-order" else db
    scope = FenceScope.desde_config(
        game_path=tmp_path / "game", overwrite_grass_dir=tmp_path / "mo2" / "overwrite" / "Grass"
    )
    fence_durante_preparacion: list[str | None] = []

    def _expirar() -> None:
        with contextlib.closing(sqlite3.connect(recurso_db)) as conexion, conexion:
            cursor = conexion.execute("UPDATE resource_locks SET expires_at = 0 WHERE resource_id = ?", (recurso,))
            assert cursor.rowcount == 1

    preparar = gcs.preparar_arranque

    def _preparar(**kwargs: Any) -> Any:
        fence_durante_preparacion.append(bloqueo_por_fence_scope(estado, scope))
        plan = preparar(**kwargs)
        if fase == "preparar":
            _expirar()
        return plan

    async def _run() -> GrassCacheRunResult:
        await asyncio.to_thread(_expirar)
        return _resultado_runner(verdict="completed_verified", certificado=True, alcance_certificado="corrida_completa")

    monkeypatch.setattr(gcs, "preparar_arranque", _preparar)
    colab["runner"].run.side_effect = _run
    lock_manager = DistributedLockManager(db)
    await lock_manager.initialize()
    try:
        service._lock_manager = lock_manager
        service._lock_factory = SnapshotTransactionLock
        resultado = await service.generate(_PAYLOAD)
    finally:
        await lock_manager.close()

    if fase == "preparar":
        colab["profile_manager"].create_clone_profile.assert_not_awaited()
        colab["runner"].run.assert_not_awaited()
    else:
        colab["runner"].run.assert_awaited_once()
    colab["profile_manager"].teardown.assert_not_awaited()
    assert fence_durante_preparacion and fence_durante_preparacion[0] is not None
    assert bloqueo_por_fence_scope(estado, scope) is not None
    assert resultado["success"] is False
    assert resultado.get("certificado") is not True


async def test_p1_reconciliador_no_borra_flag_con_fence_y_lease_expirado(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sky_claw.local.tools.grass_cache_fence import FenceScope, adquirir_fence
    from sky_claw.local.tools.grass_cache_service import GrassCacheService, reconcile_orphan_precache_flag

    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: tmp_path / "estado"))
    flag = tmp_path / "PrecacheGrass.txt"
    flag.write_bytes(b"cell_Tamriel_0_0\n")
    scope = FenceScope.desde_config(game_path=tmp_path, overwrite_grass_dir=tmp_path / "overwrite" / "Grass")
    assert adquirir_fence(
        tmp_path / "estado",
        scope,
        run_id="interrumpida",
        intento=0,
        lanzamiento="solicitado",
        pid=None,
        create_time=None,
        modo="new",
        creado="2026-11-28T00:00:00Z",
    ).ok
    mgr = _lock_manager(_lock_info_vivo(-1.0))

    assert await reconcile_orphan_precache_flag(tmp_path, mgr) is False
    assert flag.read_bytes() == b"cell_Tamriel_0_0\n"


async def test_p1_cancelar_adquisicion_drena_y_compensa_la_reserva_propia(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Event

    import sky_claw.local.tools.grass_cache_service as gcs

    estado = tmp_path / "estado"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))
    listo = asyncio.Event()
    retornar = Event()
    bucle = asyncio.get_running_loop()
    adquirir = gcs.adquirir_fence

    def _adquirir(*args: Any, **kwargs: Any) -> Any:
        reserva = adquirir(*args, **kwargs)
        bucle.call_soon_threadsafe(listo.set)
        assert retornar.wait(10), "la prueba debe soltar el resultado de la adquisición"
        return reserva

    monkeypatch.setattr(gcs, "adquirir_fence", _adquirir)
    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado())
    tarea = asyncio.create_task(service.generate(_PAYLOAD))
    try:
        await asyncio.wait_for(listo.wait(), timeout=10)
        assert list((estado / "fence").glob("*.json"))
        tarea.cancel()
        await asyncio.sleep(0)
        assert not tarea.done()
    finally:
        retornar.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(tarea, timeout=10)

    assert not list((estado / "fence").glob("*.json"))
    colab["profile_manager"].create_clone_profile.assert_not_awaited()
    colab["runner"].run.assert_not_awaited()


async def test_p1_excepcion_con_flag_residual_preserva_perfil_y_fence(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sky_claw.local.tools.grass_cache_safety import NeutralizacionFlag

    estado = tmp_path / "estado"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))
    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado())
    colab["runner"].run.side_effect = asyncio.CancelledError
    colab["runner"].neutralizacion = NeutralizacionFlag(borrado=False, archivado=False)

    with pytest.raises(asyncio.CancelledError):
        await service.generate(_PAYLOAD)

    colab["profile_manager"].teardown.assert_not_awaited()
    assert list((estado / "fence").glob("*.json"))


@pytest.mark.parametrize("lanzador_cierra", [False, True])
async def test_p1_ciclo_real_del_servicio_libera_solo_con_cierre_integral(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, lanzador_cierra: bool
) -> None:
    import dataclasses

    import sky_claw.local.tools.grass_cache_runner as gcr
    from sky_claw.app.db.locks import DistributedLockManager, SnapshotTransactionLock
    from sky_claw.local.tools.grass_cache_fence import exigir_fence_propio
    from tests.test_grass_cache_runner import _MundoProcesos

    estado = tmp_path / "estado"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))
    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado())
    mundo = _MundoProcesos()
    mundo.game_dir = tmp_path / "game"
    monkeypatch.setattr(gcr, "psutil", mundo)
    mo2 = AsyncMock()
    configs: list[gcr.GrassCacheConfig] = []
    artefacto = tmp_path / "mo2" / "overwrite" / "Grass" / "Tamrielx0000y0000.cgid"

    def _fabricar(cfg: gcr.GrassCacheConfig, controlador: Any, **kwargs: Any) -> GrassCacheRunner:
        configs.append(cfg)
        return GrassCacheRunner(dataclasses.replace(cfg, spawn_window_s=0.01, min_free_bytes=0), controlador, **kwargs)

    async def _launch(profile: str) -> dict[str, Any]:
        cfg = configs[-1]
        assert cfg.fence_scope is not None and cfg.fence_run_id is not None
        exigir_fence_propio(estado, cfg.fence_scope, cfg.fence_run_id)
        pid_mo2 = 100 + len(configs)
        mundo.vivos.add(pid_mo2)
        mundo.lanzadores.add(pid_mo2)
        if lanzador_cierra:
            mundo.alta_juego(pid_mo2, pid_mo2 + 1000)
            artefacto.parent.mkdir(exist_ok=True)
            artefacto.write_bytes(b"cgid")
            (cfg.game_path / "PrecacheGrass.txt").unlink()
        return {"pid": pid_mo2, "profile": profile}

    async def _close() -> None:
        if lanzador_cierra:
            mundo.cerrar_lanzadores()

    mo2.launch_game.side_effect = _launch
    mo2.close_game.side_effect = _close
    service._mo2 = mo2
    service._runner_factory = _fabricar
    payload = {**_PAYLOAD, "worldspaces": ["Tamriel"]}
    lock_manager = DistributedLockManager(tmp_path / "locks.db")
    await lock_manager.initialize()
    try:
        service._lock_manager = lock_manager
        service._lock_factory = SnapshotTransactionLock
        resultado = await service.generate(payload)

        assert resultado["success"] is lanzador_cierra
        assert resultado["evidencia"]["terminalidad_integral"] is lanzador_cierra
        if lanzador_cierra:
            assert resultado["certificado"] is True
            colab["profile_manager"].teardown.assert_awaited_once()
            assert not list((estado / "fence").glob("*.json"))
            artefacto.unlink()  # sólo el artefacto descartable de este test
            assert (await service.generate(payload))["success"] is True
            assert mo2.launch_game.await_count == 2
        else:
            cfg = configs[-1]
            assert cfg.fence_scope is not None and cfg.fence_run_id is not None
            exigir_fence_propio(estado, cfg.fence_scope, cfg.fence_run_id)
            colab["profile_manager"].teardown.assert_not_awaited()
            segundo = await service.generate(payload)
            _assert_error_de_contrato(segundo, "previo SIN cierre")
            mo2.launch_game.assert_awaited_once()
            colab["profile_manager"].create_clone_profile.assert_awaited_once()
    finally:
        await lock_manager.close()


async def test_h6_lease_perdida_antes_de_liberar_conserva_el_fence(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ambos leases se revisan tras el teardown y antes de retirar el fence."""
    import contextlib
    import sqlite3

    from sky_claw.app.db.load_order_coordination import LoadOrderCoordination
    from sky_claw.local.tools.grass_cache_fence import exigir_fence_propio

    estado = tmp_path / "estado_fence"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))
    service, colab = _servicio(
        tmp_path,
        journal=_journal_con_loot_completado(),
        runner_result=_resultado_runner(
            verdict="completed_verified",
            certificado=True,
            alcance_certificado="corrida_completa",
            evidencia={"terminalidad_integral": True, "terminalidad": "terminado"},
        ),
    )

    def _expirar_despues_del_teardown() -> list[str]:
        with contextlib.closing(sqlite3.connect(LoadOrderCoordination().db_path)) as conexion, conexion:
            cursor = conexion.execute("UPDATE resource_locks SET expires_at=0 WHERE resource_id='load-order'")
            assert cursor.rowcount == 1
        return []

    colab["profile_manager"].teardown.side_effect = _expirar_despues_del_teardown

    resultado = await service.generate(_PAYLOAD)

    colab["profile_manager"].teardown.assert_awaited_once()
    assert resultado["success"] is False
    assert resultado["certificado"] is False
    assert any("load-order" in fallo for fallo in resultado["teardown_failures"])
    config = colab["runner_factory"].call_args.args[0]
    exigir_fence_propio(estado, config.fence_scope, config.fence_run_id)


async def test_el_guard_no_acepta_el_sort_de_loot_de_otra_instalacion(tmp_path: pathlib.Path) -> None:
    """D-01: con el journal compartido, un sort commiteado en OTRA instalación no
    satisface el guard Stage 5→8 de ésta (el orden de carga propio no se ordenó)."""
    from sky_claw.app.db.journal import OperationJournal, OperationType

    journal = OperationJournal(tmp_path / "compartido.db")
    await journal.open()
    try:
        tx = await journal.begin_transaction("LOOT sort", agent_id=GrassCacheService.LOOT_AGENT_ID)
        op = await journal.begin_operation(
            agent_id=GrassCacheService.LOOT_AGENT_ID,
            operation_type=OperationType.FILE_MODIFY,
            target_path=str(tmp_path / "otra_mo2" / "profiles" / "Default" / "loadorder.txt"),
            transaction_id=tx,
            metadata={"kind": "flight_report", "transaction_status": TransactionStatus.COMMITTED.value},
        )
        await journal.complete_operation(op)
        await journal.commit_transaction(tx)

        service, _colab = _servicio(tmp_path, journal=journal)
        resultado = await service.generate(_PAYLOAD)

        assert resultado["success"] is False
        assert "Stage 5 (LOOT) no consta como completado" in resultado["message"]
    finally:
        await journal.close()


async def test_falla_del_ritual_con_tx_abierta_registra_su_tx_id(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """CodeRabbit #1183: con la transacción ya abierta (77) el registro de la falla
    lleva ESE ``tx_id``, no ``None``: es el registro que se busca al depurar."""
    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado())
    colab["runner"].run.side_effect = RuntimeError("el runner explotó")

    with caplog.at_level(logging.WARNING, logger="sky_claw.local.tools.grass_cache_service"):
        resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is False
    registros = [r for r in caplog.records if "el ritual de grass falló" in r.getMessage()]
    assert len(registros) == 1
    assert getattr(registros[0], "pipeline_stage", None) == 8
    assert getattr(registros[0], "tx_id", "ausente") == 77


def test_invalidar_la_certificacion_conserva_el_tx_id(caplog: pytest.LogCaptureFixture) -> None:
    resultado: dict[str, Any] = {
        "verdict": "completed",
        "certificado": True,
        "success": False,
        "verdict_razones": [],
        "alcance_certificado": "completo",
    }
    with caplog.at_level(logging.WARNING, logger="sky_claw.local.tools.grass_cache_service"):
        GrassCacheService._invalidar_certificacion(resultado, "operacion_invalidada", tx_id=77)

    (registro,) = [r for r in caplog.records if "Certificación invalidada" in r.getMessage()]
    assert getattr(registro, "pipeline_stage", None) == 8
    assert getattr(registro, "tx_id", "ausente") == 77


# ---------------------------------------------------------------------------
# PR-K (D-K1): certificado de publicación al terminar ``generate``
# ---------------------------------------------------------------------------


def _resultado_certificado(**extra: Any) -> GrassCacheRunResult:
    return _resultado_runner(
        success=True,
        verdict="completed_verified",
        certificado=True,
        alcance_certificado="corrida_completa",
        evidencia={"worldspaces_solicitados": ["Tamriel", "DLC2SolstheimWorld"]},
        **extra,
    )


def _sembrar_cache_certificable(tmp_path: pathlib.Path) -> pathlib.Path:
    """Árbol mínimo con lo que la certificación lee: caché, plugins del origen y modlist del clon."""
    mo2_root = tmp_path / "mo2"
    (mo2_root / "profiles" / "Default").mkdir(parents=True, exist_ok=True)
    (mo2_root / "profiles" / "Default" / "plugins.txt").write_bytes(b"*Skyrim.esm\n")
    (mo2_root / "profiles" / "SkyClaw-GrassCache").mkdir(parents=True, exist_ok=True)
    (mo2_root / "profiles" / "SkyClaw-GrassCache" / "modlist.txt").write_bytes(b"+SkyClaw-GrassCache-Config\n")
    return mo2_root


def _construir_config_mod_real(colab: dict[str, Any], mo2_root: pathlib.Path) -> None:
    """Lo que la corrida produce, en el orden real: ``build_config_mod`` escribe el ``GrassControl.ini``
    del clon y NGIO deja el caché en ``overwrite/Grass``. El servicio exige que ninguno de los dos
    exista antes (mod de config preexistente y caché previo en modo NEW fallan cerrado)."""
    from sky_claw.local.tools.grass_ini import DEFAULTS_GRASSCONTROL_2_3_1, renderizar_grasscontrol_ini

    async def _construir(*_a: Any, **_k: Any) -> None:
        ini = mo2_root / "mods" / "SkyClaw-GrassCache-Config" / "SKSE" / "Plugins" / "GrassControl.ini"
        ini.parent.mkdir(parents=True, exist_ok=True)
        ini.write_bytes(renderizar_grasscontrol_ini(DEFAULTS_GRASSCONTROL_2_3_1))
        grass = mo2_root / "overwrite" / "Grass"
        grass.mkdir(parents=True, exist_ok=True)
        (grass / "Tamrielx000y001.cgid").write_bytes(b"pasto")

    colab["profile_manager"].build_config_mod.side_effect = _construir


async def test_pr_k_una_corrida_certificada_deja_el_certificado_de_publicacion(tmp_path: pathlib.Path) -> None:
    from sky_claw.local.tools import grass_publicacion as gp

    mo2_root = _sembrar_cache_certificable(tmp_path)
    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado(), runner_result=_resultado_certificado())
    _construir_config_mod_real(colab, mo2_root)

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is True, resultado["message"]
    assert resultado["certificado"] is True
    ruta = gp.ruta_del_certificado(mo2_root / "mods", "Default")
    assert resultado["certificado_de_publicacion"] == str(ruta)
    certificado = gp.leer_certificado(mods_dir=mo2_root / "mods", perfil="Default")
    assert certificado.perfil == "Default"
    assert len(certificado.run_id) == 32
    assert [a.ruta_relativa for a in certificado.manifiesto.artefactos] == ["tamrielx000y001.cgid"]
    assert certificado.manifiesto.huella.plugins_y_orden == ("Skyrim.esm",)
    assert certificado.manifiesto.huella.alcance_w == ("dlc2solstheimworld", "tamriel")


@pytest.mark.parametrize(
    "runner_result",
    [
        pytest.param(_resultado_runner(), id="no-certificada"),
        pytest.param(
            _resultado_runner(verdict="completed_unverified", certificado=False, alcance_certificado="ninguno"),
            id="sin-verificar",
        ),
        pytest.param(_resultado_certificado(flag_residual=True, limpieza_errores=("x",)), id="limpieza-incompleta"),
    ],
)
async def test_pr_k_una_corrida_que_no_certifica_no_escribe_certificado(
    tmp_path: pathlib.Path, runner_result: GrassCacheRunResult
) -> None:
    from sky_claw.local.tools import grass_publicacion as gp

    mo2_root = _sembrar_cache_certificable(tmp_path)
    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado(), runner_result=runner_result)
    _construir_config_mod_real(colab, mo2_root)

    resultado = await service.generate(_PAYLOAD)

    assert resultado["certificado"] is False
    assert resultado.get("certificado_de_publicacion") is None
    assert not gp.ruta_del_certificado(mo2_root / "mods", "Default").exists()


async def test_pr_k_teardown_fallido_invalida_y_no_escribe_certificado(tmp_path: pathlib.Path) -> None:
    from sky_claw.local.tools import grass_publicacion as gp

    mo2_root = _sembrar_cache_certificable(tmp_path)
    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado(), runner_result=_resultado_certificado())
    _construir_config_mod_real(colab, mo2_root)
    colab["profile_manager"].teardown.return_value = [mo2_root / "mods" / "SkyClaw-GrassCache-Config"]

    resultado = await service.generate(_PAYLOAD)

    assert resultado["certificado"] is False
    assert not gp.ruta_del_certificado(mo2_root / "mods", "Default").exists()


async def test_pr_k_la_captura_corre_bajo_el_lock_antes_del_teardown_y_fuera_del_loop(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-K1 + guardarraíl 2: la captura ve el ``GrassControl.ini`` del clon (antes del teardown, bajo
    el lock) y el SHA-256 de los ``.cgid`` corre en un hilo, no en el event loop."""
    import threading

    from sky_claw.local.tools import grass_cache_service as servicio_mod

    mo2_root = _sembrar_cache_certificable(tmp_path)
    orden: list[str] = []
    tx = _lock_tx_fake()

    async def _entrar() -> Any:
        orden.append("lock-in")
        return tx

    async def _salir(*_a: Any) -> bool:
        orden.append("lock-out")
        return False

    tx.__aenter__ = AsyncMock(side_effect=_entrar)
    tx.__aexit__ = AsyncMock(side_effect=_salir)
    service, colab = _servicio(
        tmp_path, journal=_journal_con_loot_completado(), runner_result=_resultado_certificado(), lock_tx=tx
    )
    _construir_config_mod_real(colab, mo2_root)
    hilo_del_loop = threading.get_ident()
    original = servicio_mod.capturar_manifiesto

    def _captura(**kwargs: Any) -> Any:
        orden.append("captura")
        assert threading.get_ident() != hilo_del_loop
        return original(**kwargs)

    async def _teardown(**_kw: Any) -> list[pathlib.Path]:
        orden.append("teardown")
        return []

    monkeypatch.setattr(servicio_mod, "capturar_manifiesto", _captura)
    colab["profile_manager"].teardown.side_effect = _teardown

    resultado = await service.generate(_PAYLOAD)

    assert resultado["certificado_de_publicacion"], resultado
    assert orden.index("lock-in") < orden.index("captura") < orden.index("teardown") < orden.index("lock-out")


async def test_pr_k_cancelar_durante_el_certificado_publica_el_evento_terminal(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review CodeRabbit #1209: todo ``started`` tiene su ``completed``. Una cancelación mientras se
    escribe el certificado (después de cerrar el journal) también publica el cierre como ``cancelled``."""
    import threading

    from sky_claw.local.tools import grass_cache_service as servicio_mod

    mo2_root = _sembrar_cache_certificable(tmp_path)
    entro, soltar = threading.Event(), threading.Event()
    original = servicio_mod.escribir_certificado

    def _lento(**kwargs: Any) -> Any:
        entro.set()
        soltar.wait(10)
        return original(**kwargs)

    monkeypatch.setattr(servicio_mod, "escribir_certificado", _lento)
    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado(), runner_result=_resultado_certificado())
    _construir_config_mod_real(colab, mo2_root)

    tarea = asyncio.ensure_future(service.generate(_PAYLOAD))
    assert await asyncio.to_thread(entro.wait, 10)
    tarea.cancel()
    await asyncio.sleep(0.05)
    soltar.set()
    with pytest.raises(asyncio.CancelledError):
        await tarea

    eventos = [llamada.args[0] for llamada in colab["event_bus"].publish.await_args_list]
    assert [evento.topic for evento in eventos] == ["pipeline.grass_cache.started", "pipeline.grass_cache.completed"]
    assert eventos[-1].payload["success"] is False
    assert eventos[-1].payload["outcome"] == "cancelled"


async def test_pr_k_un_fallo_al_certificar_no_tumba_el_ritual(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Best-effort: el caché quedó generado y certificado; solo falta la constancia para publicar."""
    from sky_claw.local.tools import grass_cache_service as servicio_mod
    from sky_claw.local.tools import grass_publicacion as gp

    mo2_root = _sembrar_cache_certificable(tmp_path)

    def _roto(**_kw: Any) -> Any:
        raise gp.CertificadoGrassError("disco lleno")

    monkeypatch.setattr(servicio_mod, "escribir_certificado", _roto)
    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado(), runner_result=_resultado_certificado())
    _construir_config_mod_real(colab, mo2_root)

    with caplog.at_level(logging.WARNING, logger="sky_claw.local.tools.grass_cache_service"):
        resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is True
    assert resultado["certificado"] is True
    assert resultado["certificado_de_publicacion"] is None
    assert "disco lleno" in resultado["certificado_de_publicacion_error"]
    assert not gp.ruta_del_certificado(mo2_root / "mods", "Default").exists()
    assert any("certificado de publicación" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------------------
# PR-D — clon sin proveedores de grass/ (invariante I-2)
# ---------------------------------------------------------------------------


async def test_generate_excluye_proveedores_entre_el_clon_y_el_mod_de_config(tmp_path: pathlib.Path) -> None:
    """Orden obligatorio: clonar → conflictivos → excluir (y verificar I-2) → mod de config.

    Los ``conflicting_mods`` se apagan ANTES de excluir: la tabla I-2 y el ``SetGrassLoadCreate`` se
    leen sobre el modlist con el que corre NGIO (revisión de #1222).
    """
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    pm = colab["profile_manager"]
    orden: list[str] = []
    for metodo in (
        "create_clone_profile",
        "excluir_proveedores_de_grass",
        "build_config_mod",
        "disable_conflicting_mods",
    ):
        original = getattr(pm, metodo).return_value

        def _registrar(*_a: Any, _m: str = metodo, _r: Any = original, **_k: Any) -> Any:
            orden.append(_m)
            return _r

        getattr(pm, metodo).side_effect = _registrar

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is True, resultado["message"]
    assert orden == [
        "create_clone_profile",
        "disable_conflicting_mods",
        "excluir_proveedores_de_grass",
        "build_config_mod",
    ]
    pm.excluir_proveedores_de_grass.assert_awaited_once_with(game_path=tmp_path / "game")


async def test_generate_con_un_proveedor_bloqueante_no_arranca_y_hace_teardown(tmp_path: pathlib.Path) -> None:
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    pm = colab["profile_manager"]
    pm.excluir_proveedores_de_grass.side_effect = GrassProfileError("'Paisaje' trae una carpeta 'grass/' híbrida")

    resultado = await service.generate(_PAYLOAD)

    _assert_error_de_contrato(resultado, "Paisaje")
    pm.build_config_mod.assert_not_awaited()
    colab["runner_factory"].assert_not_called()
    pm.teardown.assert_awaited()
    journal.mark_transaction_rolled_back.assert_awaited_once_with(77)


async def test_generate_con_gch_y_sin_broker_bloquea(tmp_path: pathlib.Path) -> None:
    """Trampa 5: con GCH en el clon hace falta el broker (cwd = raíz del juego) o la corrida sale vacía."""
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    pm = colab["profile_manager"]
    pm.excluir_proveedores_de_grass.return_value = _evidencia_i2(gch=True)

    resultado = await service.generate(_PAYLOAD)

    _assert_error_de_contrato(resultado, "broker")
    pm.build_config_mod.assert_not_awaited()
    colab["runner_factory"].assert_not_called()
    pm.teardown.assert_awaited()


async def test_generate_con_gch_y_con_broker_sigue(tmp_path: pathlib.Path) -> None:
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    service._vfs_broker = AsyncMock(admite_ngio=True)
    colab["profile_manager"].excluir_proveedores_de_grass.return_value = _evidencia_i2(gch=True)
    colab["profile_manager"].autenticar_evidencia_i2.return_value = _autenticada_fake(gch=True)

    resultado = await service.generate(_PAYLOAD)

    assert resultado["success"] is True, resultado["message"]
    assert colab["runner_factory"].call_args.kwargs["vfs_broker"] is service._vfs_broker


def _funciones_externas(nodo: ast.AST) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Funciones no anidadas en otra función (de módulo o métodos de clase), en un solo recorrido.

    No desciende dentro de una función: lo anidado cuenta como parte de la externa. El
    recorrido es lineal en el tamaño del árbol (la versión cuadrática agotaba el timeout de
    120 s en Windows).
    """
    for hijo in ast.iter_child_nodes(nodo):
        if isinstance(hijo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield hijo
        else:
            yield from _funciones_externas(hijo)


def _metodos_que_clonan(arbol: ast.Module) -> dict[str, bool]:
    """Por cada función de nivel superior o método que clona: ¿excluye proveedores de grass/?"""
    resultado: dict[str, bool] = {}
    for funcion in _funciones_externas(arbol):
        atributos = {n.attr for n in ast.walk(funcion) if isinstance(n, ast.Attribute)}
        if "create_clone_profile" in atributos and funcion.name != "create_clone_profile":
            resultado[funcion.name] = "excluir_proveedores_de_grass" in atributos
    return resultado


def test_censo_de_los_que_clonan_el_perfil_y_su_exclusion() -> None:
    """El análisis del perfil y la generación excluyen los mismos proveedores de caché.

    Un clonador nuevo rompe el ancla hasta comprobar qué vista del perfil necesita.
    """
    raiz = pathlib.Path(__file__).resolve().parent.parent
    censo: dict[str, dict[str, bool]] = {}
    for ruta in sorted([*(raiz / "sky_claw").rglob("*.py"), *(raiz / "scripts").rglob("*.py")]):
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        if metodos := _metodos_que_clonan(arbol):
            censo[ruta.relative_to(raiz).as_posix()] = metodos
    assert censo == {
        # xEdit debe analizar la misma vista de los mundos que va a usar NGIO en el clon.
        "sky_claw/local/tools/grass_cache_service.py": {"analyze_prerequisites": True, "generate": True},
        # El ensayo aislado de PR-I sólo verifica xEdit, sin preparar una generación.
        "scripts/qa/grass_pr_i_rig_smoke.py": {"_ejecutar_smoke": False},
    }


# ---------------------------------------------------------------------------
# PR-E: doble puerta brokered, integridad post-corrida de [P] y log #1228 #1
# ---------------------------------------------------------------------------


def _autenticada_fake(
    *,
    gch: bool = False,
    mods_excluidos: tuple[str, ...] = ("SkyClaw - Grass Cache [Default]",),
    modlist_bytes: bytes = b"+SkyClaw-GrassCache-Config\n",
) -> Any:
    from sky_claw.local.mo2.grass_profile import EvidenciaI2Autenticada
    from sky_claw.local.mo2.vfs_attestation import digest_seccion_modlist

    return EvidenciaI2Autenticada(
        perfil_origen="Default",
        perfil_clon="SkyClaw-GrassCache",
        mods_excluidos=mods_excluidos,
        proveedores=(),
        gch_habilitado=gch,
        set_grass_load_create=1 if gch else None,
        modlist_bytes=modlist_bytes,
        modlist_digest=digest_seccion_modlist(modlist_bytes),
        broker_activo=True,
    )


async def test_generate_new_con_broker_y_sin_ack_usa_doble_puerta_y_evidencia(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    estado = tmp_path / "estado"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))
    service._vfs_broker = AsyncMock(admite_ngio=True)
    pm = colab["profile_manager"]
    pm.autenticar_evidencia_i2.return_value = _autenticada_fake()

    resultado = await service.generate({**_PAYLOAD, "ack_usvfs_no_verificado": False})

    assert resultado["success"] is True, resultado["message"]
    pm.autenticar_evidencia_i2.assert_awaited_once()
    cfg = colab["runner_factory"].call_args.args[0]
    assert cfg.evidencia_usvfs is not None
    assert cfg.evidencia_usvfs.broker_activo is True


async def test_generate_bloquea_si_reverificacion_post_brokered_falla(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M10: si I-2 falla tras preparar_modlist_brokered, no se lanza el runner."""
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    estado = tmp_path / "estado"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))
    service._vfs_broker = AsyncMock(admite_ngio=True)
    pm = colab["profile_manager"]
    pm.autenticar_evidencia_i2.side_effect = GrassProfileError("modlist post-brokered reintrodujo proveedor")

    resultado = await service.generate({**_PAYLOAD, "ack_usvfs_no_verificado": False})

    _assert_error_de_contrato(resultado, "post-brokered")
    colab["runner_factory"].assert_not_called()
    pm.teardown.assert_awaited()


@pytest.mark.parametrize("salida", ["completed", "cancelled", "timeout", "excepcion"])
async def test_integridad_post_corrida_de_p_invalida_y_persiste_hold(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, salida: str
) -> None:
    """M5: cualquier alteración/borrado en [P] invalida certificación y persiste hold_usvfs_incidente.json."""
    from sky_claw.local.tools.grass_cache_safety import ruta_hold_usvfs_incidente

    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    estado = tmp_path / "estado"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))

    mod_p = tmp_path / "mo2" / "mods" / "SkyClaw - Grass Cache [Default]"
    cgid = mod_p / "grass" / "Tamrielx0000y0000.cgid"
    cgid.parent.mkdir(parents=True)
    cgid.write_bytes(b"INTACTO")

    async def _run_alterando() -> GrassCacheRunResult:
        cgid.write_bytes(b"ALTERADO")
        if salida == "excepcion":
            raise RuntimeError("boom runner")
        return _resultado_runner(
            success=(salida == "completed"),
            outcome=salida,  # type: ignore[arg-type]
            verdict="completed_verified" if salida == "completed" else salida,  # type: ignore[arg-type]
            certificado=(salida == "completed"),
            alcance_certificado="corrida_completa" if salida == "completed" else "ninguno",
        )

    colab["runner"].run.side_effect = _run_alterando

    resultado = await service.generate(dict(_PAYLOAD))

    assert resultado["success"] is False
    assert resultado.get("certificado") is not True
    assert resultado.get("certificado_de_publicacion") is None
    assert ruta_hold_usvfs_incidente(estado).is_file()
    if salida == "completed":
        assert "integridad_proveedor_excluido_violada" in resultado.get("verdict_razones", [])

    # Una corrida posterior queda bloqueada por el HOLD persistido.
    journal2 = _journal_con_loot_completado()
    service2, colab2 = _servicio(tmp_path, journal=journal2)
    resultado2 = await service2.generate(dict(_PAYLOAD))
    _assert_error_de_contrato(resultado2, "hold")
    colab2["profile_manager"].create_clone_profile.assert_not_awaited()


async def test_integridad_vigila_los_mods_apagados_por_conflicting_mods(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un mod de ``conflicting_mods`` se apaga antes de I-2 y no figura en su evidencia: igual hay que protegerlo."""
    from sky_claw.local.tools.grass_cache_safety import ruta_hold_usvfs_incidente

    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    estado = tmp_path / "estado"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))
    evidencia = colab["profile_manager"].excluir_proveedores_de_grass.return_value
    assert "Pasto Ajeno" not in evidencia.mods_excluidos

    cgid = tmp_path / "mo2" / "mods" / "Pasto Ajeno" / "grass" / "Tamrielx0000y0000.cgid"
    cgid.parent.mkdir(parents=True)
    cgid.write_bytes(b"INTACTO")

    async def _run_borrando() -> GrassCacheRunResult:
        cgid.unlink()
        return _resultado_runner()

    colab["runner"].run.side_effect = _run_borrando

    resultado = await service.generate({**_PAYLOAD, "conflicting_mods": ["Pasto Ajeno"]})

    assert resultado["success"] is False
    assert resultado.get("certificado") is not True
    assert "Pasto Ajeno" in ruta_hold_usvfs_incidente(estado).read_text(encoding="utf-8")


async def test_falla_i2_loguea_incidente_antes_del_teardown(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Issue #1228 ítem 1: el WARNING de stage 8 se emite antes de limpiar el clon en finally."""
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    pm = colab["profile_manager"]
    eventos: list[str] = []

    class _Grabador(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if getattr(record, "pipeline_stage", None) == 8 and "I-2/GCH" in record.getMessage():
                eventos.append("log_incidente")

    handler = _Grabador()
    logging.getLogger("sky_claw.local.tools.grass_cache_service").addHandler(handler)
    try:
        pm.excluir_proveedores_de_grass.side_effect = GrassProfileError("híbrido bloqueante")

        async def _teardown() -> list[pathlib.Path]:
            eventos.append("teardown")
            return []

        pm.teardown.side_effect = _teardown

        with caplog.at_level(logging.WARNING, logger="sky_claw.local.tools.grass_cache_service"):
            resultado = await service.generate(_PAYLOAD)
    finally:
        logging.getLogger("sky_claw.local.tools.grass_cache_service").removeHandler(handler)

    _assert_error_de_contrato(resultado, "híbrido")
    assert eventos == ["log_incidente", "teardown"]


async def test_integridad_post_corrida_detecta_junction_en_p(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-E4 NTFS: una junction aparecida en [P]/grass post-corrida se detecta link-safe y activa HOLD."""
    from sky_claw.local.tools.grass_cache_safety import ruta_hold_usvfs_incidente
    from tests._symlink_guard import crear_junction

    if os.name != "nt":
        pytest.skip("Solo Windows/NTFS soporta junctions.")

    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    estado = tmp_path / "estado"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))

    mod_p = tmp_path / "mo2" / "mods" / "SkyClaw - Grass Cache [Default]"
    grass_p = mod_p / "grass"
    grass_p.mkdir(parents=True)
    (grass_p / "Tamrielx0000y0000.cgid").write_bytes(b"INTACTO")
    externo = tmp_path / "externo"
    externo.mkdir()
    (externo / "Tamrielx0000y0000.cgid").write_bytes(b"INTACTO")

    async def _run_con_junction() -> GrassCacheRunResult:
        import shutil

        shutil.rmtree(grass_p)
        motivo = crear_junction(grass_p, externo)
        assert motivo is None, motivo
        return _resultado_runner(
            success=True,
            outcome="completed",
            verdict="completed_verified",
            certificado=True,
            alcance_certificado="corrida_completa",
        )

    colab["runner"].run.side_effect = _run_con_junction

    resultado = await service.generate(dict(_PAYLOAD))

    assert resultado["success"] is False
    assert resultado.get("certificado") is not True
    assert "integridad_proveedor_excluido_violada" in resultado.get("verdict_razones", [])
    assert ruta_hold_usvfs_incidente(estado).is_file()


async def test_cancelacion_durante_verificacion_post_corrida_persiste_hold(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1 (M11): CancelledError durante el hashing post-corrida drena y persiste el HOLD antes de propagar."""
    import threading

    import sky_claw.local.tools.grass_cache_service as svc_mod
    from sky_claw.local.tools.grass_cache_safety import ruta_hold_usvfs_incidente

    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    estado = tmp_path / "estado"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))

    mod_p = tmp_path / "mo2" / "mods" / "SkyClaw - Grass Cache [Default]"
    (mod_p / "grass").mkdir(parents=True)
    cgid = mod_p / "grass" / "Tamrielx0000y0000.cgid"
    cgid.write_bytes(b"INTACTO")

    async def _run_muta() -> GrassCacheRunResult:
        cgid.write_bytes(b"MUTADO!")
        return _resultado_runner(
            success=True,
            outcome="completed",
            verdict="completed_verified",
            certificado=True,
            alcance_certificado="corrida_completa",
        )

    colab["runner"].run.side_effect = _run_muta

    en_verificacion = threading.Event()
    liberar = threading.Event()
    real_verificar = svc_mod._verificar_snapshot_proveedores_excluidos

    def _verificar_lento(mods_dir: pathlib.Path, snap: dict[str, dict[str, tuple[int, str]]]) -> dict[str, Any] | None:
        en_verificacion.set()
        liberar.wait(timeout=5.0)
        return real_verificar(mods_dir, snap)

    monkeypatch.setattr(svc_mod, "_verificar_snapshot_proveedores_excluidos", _verificar_lento)

    tarea = asyncio.create_task(service.generate(dict(_PAYLOAD)))
    while not en_verificacion.is_set():
        await asyncio.sleep(0.01)
    tarea.cancel()
    await asyncio.sleep(0.05)
    liberar.set()

    with pytest.raises(asyncio.CancelledError):
        await tarea

    assert ruta_hold_usvfs_incidente(estado).is_file(), "el HOLD debe persistir aunque entre CancelledError"


@pytest.mark.parametrize("camino", ["post_corrida", "post_excepcion"])
async def test_fallo_enospc_al_persistir_hold_bloquea_siguiente_arranque_en_memoria(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    camino: str,
) -> None:
    """#2 (M12): si registrar_hold_usvfs_incidente falla (ENOSPC), no se silencia y el cerrojo en memoria bloquea."""
    import errno

    import sky_claw.local.tools.grass_cache_service as svc_mod
    from sky_claw.local.tools.grass_cache_safety import (
        GrassCacheSafetyError,
        exigir_sin_hold_usvfs_incidente,
        limpiar_holds_usvfs_en_memoria,
    )

    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    estado = tmp_path / "estado_enospc"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))

    mod_p = tmp_path / "mo2" / "mods" / "SkyClaw - Grass Cache [Default]"
    (mod_p / "grass").mkdir(parents=True)
    cgid = mod_p / "grass" / "Tamrielx0000y0000.cgid"
    cgid.write_bytes(b"INTACTO")

    async def _run_efecto() -> GrassCacheRunResult:
        cgid.write_bytes(b"ALTERADO")
        if camino == "post_excepcion":
            raise RuntimeError("fallo durante corrida")
        return _resultado_runner(
            success=True,
            outcome="completed",
            verdict="completed_verified",
            certificado=True,
            alcance_certificado="corrida_completa",
        )

    colab["runner"].run.side_effect = _run_efecto

    def _enospc(*args: Any, **kwargs: Any) -> pathlib.Path:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(svc_mod, "registrar_hold_usvfs_incidente", _enospc)

    try:
        with caplog.at_level(logging.CRITICAL, logger="sky_claw.local.tools.grass_cache_service"):
            resultado = await service.generate(dict(_PAYLOAD))

        assert resultado["success"] is False
        assert resultado.get("certificado") is not True
        if camino == "post_corrida":
            assert "integridad_proveedor_excluido_violada" in resultado.get("verdict_razones", [])
        else:
            assert "hold" in resultado["message"].lower() or "integridad" in resultado["message"].lower()
        assert any(r.levelno == logging.CRITICAL for r in caplog.records)

        with pytest.raises(GrassCacheSafetyError) as exc_mem:
            exigir_sin_hold_usvfs_incidente(estado)
        assert exc_mem.value.codigo == "usvfs_incidente_integridad"
    finally:
        limpiar_holds_usvfs_en_memoria(estado)


async def test_cancelacion_durante_verificacion_post_excepcion_ejecuta_teardown(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#3 (M13): CancelledError durante verificación post-excepción NO salta la limpieza consciente de terminalidad."""
    import threading

    import sky_claw.local.tools.grass_cache_service as svc_mod

    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    estado = tmp_path / "estado_c3"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))

    mod_p = tmp_path / "mo2" / "mods" / "SkyClaw - Grass Cache [Default]"
    (mod_p / "grass").mkdir(parents=True)
    (mod_p / "grass" / "Tamrielx0000y0000.cgid").write_bytes(b"INTACTO")

    async def _run_falla() -> GrassCacheRunResult:
        colab["runner"].terminalidad_integral = True
        raise RuntimeError("boom runner")

    colab["runner"].run.side_effect = _run_falla
    colab["runner"].terminalidad_integral = True
    colab["runner"].neutralizacion = None

    en_verificacion = threading.Event()
    liberar = threading.Event()
    real_verificar = svc_mod._verificar_snapshot_proveedores_excluidos

    def _verificar_lento(mods_dir: pathlib.Path, snap: dict[str, dict[str, tuple[int, str]]]) -> dict[str, Any] | None:
        en_verificacion.set()
        liberar.wait(timeout=5.0)
        return real_verificar(mods_dir, snap)

    monkeypatch.setattr(svc_mod, "_verificar_snapshot_proveedores_excluidos", _verificar_lento)

    tarea = asyncio.create_task(service.generate(dict(_PAYLOAD)))
    while not en_verificacion.is_set():
        await asyncio.sleep(0.01)
    tarea.cancel()
    await asyncio.sleep(0.05)
    liberar.set()

    with pytest.raises(asyncio.CancelledError):
        await tarea

    colab["profile_manager"].teardown.assert_awaited_once()


async def test_falla_i2_emite_un_solo_log_estructurado_stage_8(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """#4 (M14): SOP §5 regla 5 — una sola emisión pipeline_stage=8 por incidente I-2/GCH."""
    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    colab["profile_manager"].excluir_proveedores_de_grass.side_effect = GrassProfileError("híbrido bloqueante")

    with caplog.at_level(logging.WARNING, logger="sky_claw.local.tools.grass_cache_service"):
        resultado = await service.generate(dict(_PAYLOAD))

    _assert_error_de_contrato(resultado, "híbrido")
    registros_stage8 = [r for r in caplog.records if getattr(r, "pipeline_stage", None) == 8]
    assert len(registros_stage8) == 1, f"se esperaba 1 log stage=8, hubo {len(registros_stage8)}: {registros_stage8}"


async def test_lectura_previa_fallida_no_deja_hold_y_el_reintento_genera(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Sin lanzamiento no hay incidente: un archivo tomado por otro programa pide reintentar, no un HOLD manual."""
    import sky_claw.local.tools.grass_cache_service as svc_mod
    from sky_claw.local.tools.grass_cache_safety import exigir_sin_hold_usvfs_incidente, ruta_hold_usvfs_incidente

    journal = _journal_con_loot_completado()
    service, colab = _servicio(tmp_path, journal=journal)
    estado = tmp_path / "estado"
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado))
    mod_p = tmp_path / "mo2" / "mods" / "SkyClaw - Grass Cache [Default]"
    (mod_p / "grass").mkdir(parents=True)
    (mod_p / "grass" / "Tamrielx0000y0000.cgid").write_bytes(b"INTACTO")

    def _archivo_tomado(ruta: pathlib.Path) -> tuple[int, str]:
        raise PermissionError(13, "usado por otro proceso", str(ruta))

    with (
        monkeypatch.context() as m,
        caplog.at_level(logging.WARNING, logger="sky_claw.local.tools.grass_cache_service"),
    ):
        m.setattr(svc_mod, "_sha256_archivo_link_safe", _archivo_tomado)
        primero = await service.generate(dict(_PAYLOAD))

    _assert_error_de_contrato(primero, "volvé a intentar")
    assert mod_p.name in primero["message"]
    assert "incidente_seguridad_usvfs" not in primero
    colab["runner_factory"].assert_not_called()
    colab["profile_manager"].teardown.assert_awaited()
    assert not ruta_hold_usvfs_incidente(estado).exists()
    exigir_sin_hold_usvfs_incidente(estado)
    assert len([r for r in caplog.records if getattr(r, "pipeline_stage", None) == 8]) == 1

    segundo = await service.generate(dict(_PAYLOAD))

    assert segundo["success"] is True, segundo["message"]
