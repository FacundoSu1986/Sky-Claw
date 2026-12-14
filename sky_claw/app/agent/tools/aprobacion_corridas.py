"""Aprobación humana de las corridas que el agente LLM lanza sobre el juego: LOOT, Pandora y BodySlide.

**La propiedad.** Cuando el agente LLM (Telegram, ``/api/chat``, CLI) corre una de las herramientas de
:data:`HERRAMIENTAS_CON_APROBACION_DE_CORRIDA`, la corrida solo arranca si el operador la aprueba. Sin
``HITLGuard`` no arranca (fail-closed), igual que ``install_mod_from_archive``. Un modelo puede llamar
una tool porque se lo pidió un texto que leyó (un mod, un log, una página), no el operador: el lock
serializa las corridas, pero no es una autorización humana.

**Dónde se pide.** El pedido va DESPUÉS de las precondiciones de la tool (runner configurado, gestores
de protección) y ANTES de tomar el lock o mutar nada: no se le pide al operador aprobar algo que la tool
va a rechazar igual (mismo criterio que la instalación de mods, review Codex #1150 P19).

**El plazo del router.** El round de tools corta cada llamada a ``DEFAULT_TOOL_ROUND_TIMEOUT`` (120 s)
CANCELÁNDOLA. LOOT y Pandora corren dentro del round, así que su pedido usa
:data:`PLAZO_APROBACION_EN_ROUND_S`, que vence antes: una aprobación que no llega termina en un rechazo
legible ("no se aprobó a tiempo"), nunca en una cancelación muda. BodySlide ya corre como trabajo en
segundo plano y pide la aprobación dentro del trabajo, con el plazo normal del guard.

**Categoría.** ``tool_execution``, la misma que la instalación de mods y la admisión del xEdit Bridge:
la GUI la muestra como modal Aprobar/Denegar y, sin GUI, viaja por el canal remoto del guard (Telegram).
La GUI la auto-aprueba solo dentro de un Ritual con «Modo local» (ContextVar de esa task); un pedido del
agente no corre en esa task, así que el operador siempre lo ve.

La GUI no pasa por acá: sus Rituales ya tienen el ``HitlGateMiddleware``. Este módulo es de la capa del
agente y no se le pide dos veces lo mismo al operador.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sky_claw.app.security.hitl import Decision, new_hitl_request_id
from sky_claw.app.security.sanitize import sanitize_for_prompt

logger = logging.getLogger(__name__)

#: Las tools del registry LLM que piden aprobación humana antes de correr. Congelado por igualdad
#: literal en ``tests/test_aprobacion_corridas_agente.py``: sumar una tool acá sin su receta de
#: comportamiento rompe el ancla.
HERRAMIENTAS_CON_APROBACION_DE_CORRIDA: frozenset[str] = frozenset({"run_loot_sort", "run_pandora", "run_bodyslide"})

#: Plazo del pedido para las corridas que viven dentro del round del router (LOOT, Pandora). Vence
#: antes que ``DEFAULT_TOOL_ROUND_TIMEOUT`` y deja margen para la corrida; un test lo ancla.
PLAZO_APROBACION_EN_ROUND_S = 60.0

#: Lo que la tool espera antes de correr: ``None`` si el operador aprobó, o el JSON de rechazo que la
#: tool devuelve tal cual (contrato ``success``/``message``, con ``status="denied"``).
Aprobador = Callable[[], Awaitable[str | None]]


def _rechazo(mensaje: str) -> str:
    return json.dumps({"success": False, "status": "denied", "message": sanitize_for_prompt(mensaje, max_length=512)})


def crear_aprobador(
    hitl: Any | None,
    *,
    herramienta: str,
    motivo: str,
    detalle: str,
    plazo: float | None,
) -> Aprobador:
    """Arma el aprobador de una corrida: pide la decisión del operador y traduce el resultado.

    ``hitl`` es el ``HITLGuard`` del registry; ``None`` falla cerrado. ``plazo`` es el override por
    solicitud del guard (``None`` = su plazo global). Solo ``APPROVED`` deja correr: un rechazo, un
    plazo vencido o un fallo del canal devuelven el JSON de rechazo.
    """

    async def _aprobar() -> str | None:
        if hitl is None:
            return _rechazo(
                f"{herramienta} no se ejecutó: requiere la aprobación del operador y no hay canal de aprobación configurado."
            )
        try:
            decision = await hitl.request_approval(
                request_id=new_hitl_request_id("agente-corrida"),
                reason=motivo,
                detail=detalle,
                category="tool_execution",
                timeout=plazo,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # frontera deliberada: JSON para el LLM, nunca propagar crudo
            logger.exception("Aprobación de %s: el pedido al operador falló", herramienta)
            return _rechazo(f"{herramienta} no se ejecutó: no se pudo pedir la aprobación del operador ({exc}).")
        if decision is Decision.APPROVED:
            return None
        if decision is Decision.TIMEOUT:
            return _rechazo(
                f"{herramienta} no se ejecutó: el operador no respondió a tiempo. Si lo quiere, que lo pida de nuevo."
            )
        return _rechazo(f"{herramienta} no se ejecutó: el operador no lo aprobó.")

    return _aprobar


__all__ = [
    "HERRAMIENTAS_CON_APROBACION_DE_CORRIDA",
    "PLAZO_APROBACION_EN_ROUND_S",
    "Aprobador",
    "crear_aprobador",
]
