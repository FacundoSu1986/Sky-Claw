"""Cuánto puede esperar una tool del agente la aprobación del operador DENTRO del round del router.

LOOT y Pandora corren dentro del round de tools, que el router corta a ``DEFAULT_TOOL_ROUND_TIMEOUT``
CANCELANDO la llamada. Su pedido de aprobación vence a :data:`PLAZO_APROBACION_EN_ROUND_S`, y el router
les suma ese mismo plazo al presupuesto del round (``presupuesto_del_round``): la espera de la
aprobación no le come tiempo a la corrida. Sin esa suma, aprobar tarde dejaba a LOOT con menos tiempo
que su propio runner (120 s) y el router podía cancelarlo a mitad.

Módulo liviano a propósito: lo leen el router y ``aprobacion_corridas`` sin importarse entre sí.
"""

from __future__ import annotations

#: Plazo del pedido de aprobación de las tools que esperan dentro del round del router.
PLAZO_APROBACION_EN_ROUND_S = 60.0

#: Las tools que piden aprobación DENTRO del round (BodySlide pregunta en su trabajo en segundo plano y no
#: está). Congelado por igualdad en ``tests/test_aprobacion_corridas_agente.py`` contra las recetas.
HERRAMIENTAS_QUE_ESPERAN_APROBACION_EN_EL_ROUND: frozenset[str] = frozenset({"run_loot_sort", "run_pandora"})

__all__ = ["HERRAMIENTAS_QUE_ESPERAN_APROBACION_EN_EL_ROUND", "PLAZO_APROBACION_EN_ROUND_S"]
