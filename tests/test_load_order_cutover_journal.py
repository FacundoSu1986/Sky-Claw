"""El guard LOOT → Grass debe distinguir operaciones persistidas en el mismo segundo."""

from __future__ import annotations

from pathlib import Path

import pytest

from sky_claw.app.core.db_lifecycle import DatabaseLifecycleConfig, DatabaseLifecycleManager
from sky_claw.app.db.journal import OperationJournal, OperationStatus, OperationType
from sky_claw.local.tools.grass_cache_service import GrassCacheService
from tests.test_grass_cache_service import _PAYLOAD, _servicio


@pytest.mark.parametrize("con_lifecycle", [False, True], ids=["standalone", "lifecycle"])
@pytest.mark.parametrize("ultimo_sort_exitoso", [True, False], ids=["informe", "fallo-posterior"])
async def test_el_guard_loot_grass_lee_la_ultima_operacion_aunque_comparta_segundo(
    tmp_path: Path, con_lifecycle: bool, ultimo_sort_exitoso: bool
) -> None:
    lifecycle = (
        DatabaseLifecycleManager(config=DatabaseLifecycleConfig(enable_signal_handlers=False))
        if con_lifecycle
        else None
    )
    agente = GrassCacheService.LOOT_AGENT_ID
    objetivo = str(tmp_path / "mo2" / "profiles" / "Default" / "plugins.txt")
    try:
        async with OperationJournal(tmp_path / "journal.db", lifecycle=lifecycle) as journal:
            anterior = await journal.begin_transaction("LOOT exitoso", agent_id=agente)

            async def registrar(transaction_id: int, metadata: dict[str, str]) -> int:
                entrada = await journal.begin_operation(
                    agent_id=agente,
                    operation_type=OperationType.FILE_MODIFY,
                    target_path=objetivo,
                    transaction_id=transaction_id,
                    metadata=metadata,
                )
                await journal.complete_operation(entrada)
                return entrada

            # Manifiesto e informe comparten ``ritual_id``: la evidencia sólo vale si el
            # último manifiesto es de la misma TX que el informe (``evaluar_evidencia_loot``).
            manifiesto = {"tool": "LOOT", "ritual_id": f"loot-sort-{anterior}"}
            if ultimo_sort_exitoso:
                primero = await registrar(anterior, manifiesto)
            informe = await registrar(
                anterior,
                {"kind": "flight_report", "transaction_status": "committed", "ritual_id": f"loot-sort-{anterior}"},
            )
            await journal.commit_transaction(anterior)
            esperado = informe
            if not ultimo_sort_exitoso:
                fallida = await journal.begin_transaction("LOOT fallido", agent_id=agente)
                esperado = await registrar(fallida, manifiesto)
                await journal.mark_transaction_rolled_back(fallida)

            # Reproducimos el empate exacto de SQLite sin depender del segundo del host.
            assert journal._db is not None
            await journal._db.execute("UPDATE journal_entries SET timestamp = '2026-01-01 00:00:00'")
            await journal._db.commit()

            servicio, colaboradores = _servicio(tmp_path, journal=journal)
            resultado = await servicio.generate(_PAYLOAD)
            assert resultado["success"] is ultimo_sort_exitoso, resultado
            if ultimo_sort_exitoso:
                colaboradores["runner"].run.assert_awaited_once()
                assert [op.id for op in await journal.get_operations_by_transaction(anterior)] == [primero, informe]
            else:
                assert "LOOT" in resultado["message"]
                colaboradores["profile_manager"].create_clone_profile.assert_not_awaited()

            ultima = await journal.get_last_operation(agente, statuses=[OperationStatus.COMPLETED])
            assert ultima is not None and ultima.id == esperado
            assert [op.id for op in await journal.get_operations_by_agent(agente, limit=1)] == [esperado]
            assert [op.id for op in await journal.get_operations_by_path(objetivo, limit=1)] == [esperado]
    finally:
        if lifecycle is not None:
            await lifecycle.shutdown_all()
