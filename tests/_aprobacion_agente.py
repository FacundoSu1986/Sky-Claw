"""Doble del ``HITLGuard`` que aprueba todo, para los tests del registry LLM que prueban la corrida.

Desde ``aprobacion_corridas``, ``run_loot_sort``, ``run_pandora`` y ``run_bodyslide`` piden la aprobación
del operador y, sin guard, fallan cerradas. Los tests que prueban OTRA cosa de esas corridas (sandbox,
runner, parámetros) inyectan este doble; la aprobación en sí la prueba
``tests/test_aprobacion_corridas_agente.py``.
"""

from __future__ import annotations

from typing import Any

from sky_claw.app.security.hitl import Decision


class GuardQueAprueba:
    """Aprueba cada pedido y lo anota."""

    def __init__(self) -> None:
        self.pedidos: list[dict[str, Any]] = []

    async def request_approval(self, **kwargs: Any) -> Decision:
        self.pedidos.append(kwargs)
        return Decision.APPROVED
