"""Comando «construir el Bashed Patch sin intervención» (``headless_experimental``): una definición para toda superficie.

**La propiedad.** El build headless es lo único de la etapa 6 que muta, así que ninguna superficie lo lanza sin que
el operador lo apruebe, y todas le muestran el mismo texto. Lo exige el punto único de enrutado
(``WryeBashPipelineService.ejecutar_fase_asistida``): una superficie que no pase su canal falla cerrada. La vía
asistida, que es la predeterminada, no pregunta: la construcción la hace el propio operador en Wrye Bash.
Ancla: ``tests/test_stage6_aprobacion_headless.py`` (enumera las superficies).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Final

from sky_claw.app.comandos.ordenar_loot import TextoDeAprobacion
from sky_claw.app.security.hitl import Decision, new_hitl_request_id

if TYPE_CHECKING:
    from sky_claw.app.security.hitl import HITLGuard

logger = logging.getLogger(__name__)

NOMBRE: Final = "generate_bashed_patch"


def texto_de_aprobacion(perfil: str) -> TextoDeAprobacion:
    """Lo que ve el operador, igual venga el pedido de la GUI o del agente."""
    from sky_claw.local.mo2.wb315_calculo_lectura import presentacion

    lectura = presentacion.get()
    if lectura is not None and lectura.perfil == perfil:
        return TextoDeAprobacion(
            motivo=f"Construir el Bashed Patch del perfil {perfil!r} sin intervención (experimental)",
            detalle=(
                f"MO2 tiene {lectura.mods} mods y {lectura.plugins} plugins activos. "
                "Sky-Claw comprobará el orden de LOOT y usará WB315 sólo para las listas niveladas. "
                "El parche quedará inactivo en la salida privada, fuera del perfil y del juego. "
                f"Referencia de la solicitud {lectura.referencia}."
            ),
        )
    return TextoDeAprobacion(
        motivo=f"Construir el Bashed Patch del perfil {perfil!r} sin intervención (experimental)",
        detalle=(
            f"Perfil: {perfil!r}  |  Sky-Claw abre MO2 y Wrye Bash y escribe el parche; antes guarda una copia para "
            "poder volver atrás. El parche queda inactivo: activarlo es un paso aparte. Puede tardar varios minutos."
        ),
    )


def aprobador_de_la_gui(guard: HITLGuard | None) -> Callable[[str], Awaitable[str | None]]:
    """Canal de la GUI y del supervisor. Mismo trato que el resto de los Rituales: «Modo local» lo auto-aprueba."""

    async def aprobar(perfil: str) -> str | None:
        if guard is None:
            return "no hay canal de aprobación configurado."
        texto = texto_de_aprobacion(perfil)
        try:
            decision = await guard.request_approval(
                request_id=new_hitl_request_id("etapa6-headless"),
                reason=texto.motivo,
                detail=texto.detalle,
                category="tool_execution",
            )
        except Exception:  # canal humano: cualquier fallo es «no aprobado»
            logger.exception("El pedido de aprobación del build headless de la etapa 6 falló")
            return "no se pudo pedir la aprobación del operador."
        if decision is Decision.APPROVED:
            return None
        return "nadie respondió a tiempo." if decision is Decision.TIMEOUT else "el operador no lo aprobó."

    return aprobar
