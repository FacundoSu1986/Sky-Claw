"""Evidencia de LOOT para tests de los guards 5→6/5→8, fiel al journal real.

Desde que los guards exigen que el informe commiteado y el último manifiesto LOOT
bajo el perfil sean de la MISMA transacción (``evaluar_evidencia_loot``), un
informe pelado —sin ``ritual_id`` ni manifiesto— ya no libera la etapa: no es un
estado que el ``LootSortingService`` real deje. Estas dos piezas modelan el
estado real en lugar de que cada test lo reinvente:

- ``simular_loot_vigente``: para journals fake (``AsyncMock``). Respeta el
  filtro ``excluir_kind`` de ``get_last_operation`` igual que el journal real.
- ``sembrar_sort_loot_commiteado``: para journals SQLite reales.
"""

from __future__ import annotations

import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from sky_claw.app.db.journal import OperationJournal, OperationStatus, OperationType
from sky_claw.app.db.journal_contracts import FLIGHT_REPORT_KIND, TX_STATUS_COMMITTED

AGENTE_LOOT = "loot-sorting-service"


def simular_loot_vigente(journal: AsyncMock, *, ritual_id: str = "loot-sort-1") -> AsyncMock:
    """Hace que ``journal`` muestre un sort LOOT commiteado y vigente.

    Sin ``excluir_kind`` la última op es el informe; con
    ``excluir_kind="flight_report"`` es el manifiesto de la MISMA transacción.
    """
    informe = MagicMock(
        status=OperationStatus.COMPLETED,
        metadata={"kind": FLIGHT_REPORT_KIND, "transaction_status": TX_STATUS_COMMITTED, "ritual_id": ritual_id},
    )
    manifiesto = MagicMock(status=OperationStatus.COMPLETED, metadata={"ritual_id": ritual_id, "tool": "LOOT"})

    async def _ultima(agent_id: str, statuses: Any = None, *, bajo_raiz: Any = None, excluir_kind: Any = None) -> Any:
        return manifiesto if excluir_kind == FLIGHT_REPORT_KIND else informe

    journal.get_last_operation.side_effect = _ultima
    return journal


async def sembrar_sort_loot_commiteado(
    journal: OperationJournal, target: pathlib.Path, *, agent_id: str = AGENTE_LOOT
) -> tuple[int, int, int]:
    """Journaliza manifiesto + informe commiteado de un sort LOOT sobre ``target``.

    Devuelve ``(transaction_id, id_manifiesto, id_informe)``.
    """
    tx_id = await journal.begin_transaction(description="loot_sort", agent_id=agent_id)
    ritual_id = f"loot-sort-{tx_id}"
    ids: list[int] = []
    for metadata in (
        {"ritual_id": ritual_id, "tool": "LOOT", "files_touched": [str(target)]},
        {
            "kind": FLIGHT_REPORT_KIND,
            "ritual_id": ritual_id,
            "transaction_status": TX_STATUS_COMMITTED,
            "files_touched": [str(target)],
        },
    ):
        op_id = await journal.begin_operation(
            agent_id, OperationType.FILE_MODIFY, str(target), transaction_id=tx_id, metadata=metadata
        )
        await journal.complete_operation(op_id)
        ids.append(op_id)
    await journal.commit_transaction(tx_id)
    return tx_id, ids[0], ids[1]
