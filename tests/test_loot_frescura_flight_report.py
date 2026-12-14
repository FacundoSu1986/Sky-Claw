"""P0-C: el ``FlightReport`` commiteado de LOOT porta la huella del perfil.

La evidencia se captura DENTRO del lock (mismo dominio de serialización que
``before_order``/``after_order``) y se adjunta al informe post-vuelo. No se crea
ninguna operación nueva en el journal: el informe sigue siendo la última op de
SU transacción, que es la invariante de #1177.
"""

from __future__ import annotations

import pathlib
from unittest.mock import MagicMock

import pytest

from sky_claw.app.db.journal import OperationJournal, OperationStatus
from sky_claw.app.orchestrator.preview.action_manifest import build_action_manifest
from sky_claw.app.orchestrator.preview.manifest import FlightReport
from sky_claw.local.tools.loot_service import LootSortingService
from sky_claw.local.tools.stage_readiness import (
    ESQUEMA_HUELLA_PERFIL,
    StageReadinessState,
    evaluar_frescura_de_informe,
)


def _perfil(ruta: pathlib.Path) -> None:
    ruta.mkdir(parents=True, exist_ok=True)
    (ruta / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n")
    (ruta / "loadorder.txt").write_bytes(b"Skyrim.esm\nUpdate.esm\n")
    (ruta / "modlist.txt").write_bytes(b"+Base\n")


@pytest.mark.asyncio
async def test_el_informe_commiteado_porta_la_captura_autenticada(tmp_path: pathlib.Path) -> None:
    perfil = tmp_path / "profiles" / "P"
    _perfil(perfil)
    target = perfil / "plugins.txt"
    journal = OperationJournal(tmp_path / "journal.db")
    await journal.open()
    try:
        tx_id = await journal.begin_transaction(description="loot_sort", agent_id=LootSortingService.AGENT_ID)
        manifesto = build_action_manifest(
            ritual_id=f"loot-sort-{tx_id}",
            tool="LOOT",
            tool_version="test",
            target_files=[str(target)],
            snapshots=[],
            summary="Ordenar orden de carga con LOOT.",
        )
        await journal.persist_action_manifest(manifesto, agent_id=LootSortingService.AGENT_ID, transaction_id=tx_id)
        await journal.commit_transaction(tx_id)
        servicio = LootSortingService(snapshot_manager=MagicMock(), journal=journal)
        evidencia = servicio._capturar_evidencia_frescura([target])
        assert evidencia is not None
        await servicio._emit_flight_report(tx_id, evidencia_frescura=evidencia)

        entrada = await journal.get_last_operation(
            LootSortingService.AGENT_ID,
            statuses=[OperationStatus.COMPLETED],
            bajo_raiz=perfil,
        )
        assert entrada is not None
        metadata = entrada.metadata
        assert metadata["kind"] == "flight_report"
        assert metadata["transaction_status"] == "committed"
        assert metadata["files_touched"] == [str(target)]
        assert metadata["evidencia_frescura"] == evidencia
        assert metadata["evidencia_frescura"]["esquema"] == ESQUEMA_HUELLA_PERFIL
        # El informe y el manifiesto siguen siendo de la MISMA transacción.
        assert metadata["ritual_id"] == f"loot-sort-{tx_id}"
        assert evaluar_frescura_de_informe(metadata["evidencia_frescura"], perfil=perfil) is (
            StageReadinessState.COMMITTED_FRESH
        )
    finally:
        await journal.close()


def test_flight_report_legado_no_tiene_evidencia() -> None:
    """Compatibilidad de lectura: una fila vieja se valida con el campo en ``None``."""
    informe = FlightReport(transaction_status="committed", ritual_id="loot-sort-1")
    assert informe.evidencia_frescura is None
    assert "evidencia_frescura" in informe.model_dump(mode="json")


def test_sin_perfil_mo2_no_se_fabrica_evidencia(tmp_path: pathlib.Path) -> None:
    """Sin perfil MO2 verificable el informe queda legado ⇒ guards fail-closed."""
    servicio = LootSortingService(snapshot_manager=MagicMock(), journal=MagicMock())
    assert servicio._capturar_evidencia_frescura([tmp_path / "plugins.txt"]) is None


@pytest.mark.asyncio
async def test_cambio_real_del_perfil_tras_el_informe_es_stale(tmp_path: pathlib.Path) -> None:
    perfil = tmp_path / "profiles" / "P"
    _perfil(perfil)
    servicio = LootSortingService(snapshot_manager=MagicMock(), journal=MagicMock())
    evidencia = servicio._capturar_evidencia_frescura([perfil / "plugins.txt"])
    assert evidencia is not None
    (perfil / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n*Nuevo.esp\n")
    assert evaluar_frescura_de_informe(evidencia, perfil=perfil) is StageReadinessState.STALE
