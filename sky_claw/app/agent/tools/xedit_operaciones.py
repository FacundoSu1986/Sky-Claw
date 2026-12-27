"""Exposición LLM de las operaciones xEdit, con aprobación explícita para las escrituras."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from sky_claw.app.xedit_trabajos import pagina
from sky_claw.local.tools.xedit_bridge_catalogo import CON_APROBACION, Parametros

if TYPE_CHECKING:
    from sky_claw.app.agent.tools.xedit_bridge_tools import GestorDeAdmisionesNativas
    from sky_claw.app.security.hitl import HITLGuard
    from sky_claw.local.tools.xedit_bridge_service import XEditBridgeService


def esquema(modelo: type[Parametros]) -> dict[str, Any]:
    """Expandir los tipos anidados antes de quitar $defs para los proveedores LLM."""
    from sky_claw.app.agent.tools.schemas import _clean_schema

    schema = modelo.model_json_schema()

    def expandir(dato: Any) -> Any:
        if isinstance(dato, dict):
            if "$ref" in dato:
                return expandir(schema["$defs"][dato["$ref"].split("/")[-1]])
            return {k: expandir(v) for k, v in dato.items() if k != "$defs"}
        if isinstance(dato, list):
            return [expandir(v) for v in dato]
        return dato

    return _clean_schema(expandir(schema))


async def operar_xedit(
    nombre: str,
    servicio: Callable[[], XEditBridgeService | None],
    hitl: HITLGuard | None,
    gestor: GestorDeAdmisionesNativas | None,
    **payload: Any,
) -> str:
    from sky_claw.app.orchestrator.tool_strategies.middleware import HitlGateMiddleware
    from sky_claw.app.orchestrator.tool_strategies.xedit_bridge import OperacionXEdit

    service = servicio()
    if service is None or gestor is None:
        return pagina(
            {
                "success": False,
                "message": "xEdit Bridge no disponible en esta sesión, verificá XEDIT_BRIDGE_ROOT y el gestor de trabajos",
            }
        )
    trabajos = gestor.operaciones
    if nombre == "xedit_job":
        return pagina(await trabajos.consultar(payload.get("job_id")), payload.get("offset", 0))
    estrategia = OperacionXEdit(nombre, service, trabajos)

    async def ejecutar() -> dict[str, Any]:
        if nombre in CON_APROBACION:
            # El agente no tiene middleware HITL global. Compartimos la preparación y el gate
            # explícitamente para que valide y consuma el mismo permiso que el orquestador.
            return await HitlGateMiddleware(hitl)(estrategia, payload, lambda: estrategia.ejecutar_autorizada(payload))
        return await estrategia.ejecutar_autorizada(payload)

    return pagina(await trabajos.iniciar(nombre, ejecutar))
