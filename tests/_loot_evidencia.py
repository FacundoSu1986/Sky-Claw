"""Evidencia de LOOT para tests de los guards 5→6/5→8, fiel al journal real.

Desde que los guards exigen que el informe commiteado y el último manifiesto LOOT
bajo el perfil sean de la MISMA transacción (``evaluar_evidencia_loot``), un
informe pelado —sin ``ritual_id`` ni manifiesto— ya no libera la etapa: no es un
estado que el ``LootSortingService`` real deje. Estas dos piezas modelan el
estado real en lugar de que cada test lo reinvente:

- ``simular_loot_vigente``: para journals fake (``AsyncMock``). Respeta el
  filtro ``excluir_kind`` de ``get_last_operation`` igual que el journal real.
- ``sembrar_sort_loot_commiteado``: para journals SQLite reales.

P0-C: el informe además porta ``evidencia_frescura`` (captura autenticada del
perfil, esquema ``skyclaw/dag/perfil/v1``). Sin ella los guards fallan cerrados,
así que los fixtures POSITIVOS emiten huella real. La evidencia se calcula una
sola vez, en el momento en que el informe «se emitió»: mutar el perfil después
sigue produciendo ``STALE``.
"""

from __future__ import annotations

import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from sky_claw.app.db.journal import OperationJournal, OperationStatus, OperationType
from sky_claw.app.db.journal_contracts import FLIGHT_REPORT_KIND, TX_STATUS_COMMITTED
from sky_claw.local.tools.stage_readiness import capturar_perfil, construir_evidencia_frescura

AGENTE_LOOT = "loot-sorting-service"


def _sembrar_perfil_minimo(perfil: pathlib.Path) -> None:
    """Modela el perfil que LOOT acaba de ordenar (LF explícitos, sin CRLF)."""
    plugins = perfil / "plugins.txt"
    if plugins.is_file():
        return
    perfil.mkdir(parents=True, exist_ok=True)
    plugins.write_bytes(b"*Skyrim.esm\n")


def evidencia_para_perfil(perfil: pathlib.Path) -> dict[str, Any] | None:
    """Captura autenticada de ``perfil``; ``None`` si no es un perfil observable."""
    if not isinstance(perfil, pathlib.Path):
        return None
    try:
        _sembrar_perfil_minimo(perfil)
        return construir_evidencia_frescura(capturar_perfil(perfil))
    except (OSError, ValueError, TypeError, RuntimeError):
        return None


def simular_loot_vigente(
    journal: AsyncMock, *, ritual_id: str = "loot-sort-1", perfil: pathlib.Path | None = None
) -> AsyncMock:
    """Hace que ``journal`` muestre un sort LOOT commiteado, vigente y fresco.

    Sin ``excluir_kind`` la última op es el informe; con
    ``excluir_kind="flight_report"`` es el manifiesto de la MISMA transacción.
    La evidencia se deriva del perfil consultado (``bajo_raiz``) la primera vez.
    """
    informe = MagicMock(
        status=OperationStatus.COMPLETED,
        metadata={"kind": FLIGHT_REPORT_KIND, "transaction_status": TX_STATUS_COMMITTED, "ritual_id": ritual_id},
        transaction_id=1,
    )
    manifiesto = MagicMock(status=OperationStatus.COMPLETED, metadata={"ritual_id": ritual_id, "tool": "LOOT"})
    cache: dict[str, dict[str, Any] | None] = {}

    async def _ultima(agent_id: str, statuses: Any = None, *, bajo_raiz: Any = None, excluir_kind: Any = None) -> Any:
        if excluir_kind != FLIGHT_REPORT_KIND:
            if "evidencia" not in cache:
                raiz = perfil if perfil is not None else bajo_raiz
                cache["evidencia"] = evidencia_para_perfil(raiz) if isinstance(raiz, pathlib.Path) else None
            if cache["evidencia"] is not None:
                informe.metadata = {**informe.metadata, "evidencia_frescura": cache["evidencia"]}
        return manifiesto if excluir_kind == FLIGHT_REPORT_KIND else informe

    journal.get_last_operation.side_effect = _ultima
    return journal


def simular_loot_vigente_sin_frescura(journal: AsyncMock, *, ritual_id: str = "loot-sort-1") -> AsyncMock:
    """Informe LEGADO: COMMITTED y de la misma TX, pero sin huella (fail-closed)."""
    informe = MagicMock(
        status=OperationStatus.COMPLETED,
        metadata={"kind": FLIGHT_REPORT_KIND, "transaction_status": TX_STATUS_COMMITTED, "ritual_id": ritual_id},
        transaction_id=1,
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

    Devuelve ``(transaction_id, id_manifiesto, id_informe)``. El informe porta
    la evidencia de frescura del perfil, como el ``LootSortingService`` real.
    """
    tx_id = await journal.begin_transaction(description="loot_sort", agent_id=agent_id)
    ritual_id = f"loot-sort-{tx_id}"
    evidencia = evidencia_para_perfil(target.parent)
    metadatos: list[dict[str, Any]] = [
        {"ritual_id": ritual_id, "tool": "LOOT", "files_touched": [str(target)]},
        {
            "kind": FLIGHT_REPORT_KIND,
            "ritual_id": ritual_id,
            "transaction_status": TX_STATUS_COMMITTED,
            "files_touched": [str(target)],
            **({"evidencia_frescura": evidencia} if evidencia is not None else {}),
        },
    ]
    ids: list[int] = []
    for metadata in metadatos:
        op_id = await journal.begin_operation(
            agent_id, OperationType.FILE_MODIFY, str(target), transaction_id=tx_id, metadata=metadata
        )
        await journal.complete_operation(op_id)
        ids.append(op_id)
    await journal.commit_transaction(tx_id)
    return tx_id, ids[0], ids[1]
