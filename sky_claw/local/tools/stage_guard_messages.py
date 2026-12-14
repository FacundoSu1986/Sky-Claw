"""Formato ÚNICO de las denegaciones de los guards del DAG (P0-C).

Conserva el código canónico que ya parsean tests, GUI y logs (``Stage 6
readiness``, ``Guard Stage 5→6``, ``Guard Stage 5→8``, ``la etapa 9 ...``) y le
agrega, sin reemplazarlo, el estado tipado, la detalle y la ACCIÓN concreta que
el operador o el Agente LLM deben ejecutar. Toda denegación con
``pipeline_stage`` lleva ``tx_id`` (ancla
``tests/test_etapas_previas_lods.py::test_todo_registro_con_etapa_de_la_strategy_lleva_tx_id``).
"""

from __future__ import annotations

import logging
from typing import Any

from sky_claw.local.tools.stage_readiness import StageReadinessState

__all__ = [
    "ACCION_POR_ETAPA",
    "formatear_denegacion",
    "registrar_denegacion",
]

#: Acción concreta por etapa, en español, para el usuario y para el Agente LLM.
ACCION_POR_ETAPA: dict[int, str] = {
    5: "Corré execute_loot_sorting hasta el éxito y esperá a que el sort termine.",
    6: "Regenerá el Bashed Patch con Wrye Bash y verificá la etapa asistida (fase 'verificar').",
    7: "Ejecutá Synthesis con los grupos activos y habilitá sus plugins en el perfil.",
    8: "Generá el precache de grass (NGIO) y confirmá el .cgid ganador del overlay.",
    9: "Completá las etapas 6 (Wrye Bash), 7 (Synthesis) y 8 (Grass Cache) antes de lanzar LODs.",
}


def formatear_denegacion(
    *,
    codigo: str,
    estado: StageReadinessState | str,
    detalle: str,
    accion: str,
) -> str:
    """``Codigo: ESTADO — detalle. Acción: ...`` — el prefijo canónico va primero."""
    valor = estado.value if isinstance(estado, StageReadinessState) else str(estado)
    return f"{codigo}: {valor} — {detalle}. Acción: {accion}"


def registrar_denegacion(
    logger: logging.Logger,
    *,
    codigo: str,
    estado: StageReadinessState | str,
    detalle: str,
    accion: str,
    pipeline_stage: int,
    tx_id: int | None = None,
    prefijo_log: str | None = None,
) -> str:
    """Devuelve el mensaje accionable y emite UN registro con correlación estructurada."""
    mensaje = formatear_denegacion(codigo=codigo, estado=estado, detalle=detalle, accion=accion)
    extra: dict[str, Any] = {"pipeline_stage": pipeline_stage, "tx_id": tx_id}
    texto = mensaje if prefijo_log is None or prefijo_log == codigo else f"{prefijo_log}: {mensaje}"
    logger.warning("%s", texto, extra=extra)
    return mensaje
