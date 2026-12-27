"""Estrategia del catálogo xEdit 1.6. El gate guarda el permiso en su propia invocación."""

from __future__ import annotations

from typing import Any

from sky_claw.app.orchestrator.tool_strategies.base import ResultadoAntesDeAprobarError
from sky_claw.app.orchestrator.tool_strategies.middleware import MAX_APPROVAL_DETAIL_LENGTH, hitl_invocation_state
from sky_claw.app.xedit_trabajos import TrabajosBridge
from sky_claw.local.tools.xedit_bridge_catalogo import CATALOGO, CON_APROBACION
from sky_claw.local.tools.xedit_bridge_client import BridgeError
from sky_claw.local.tools.xedit_bridge_service import PermisoBridge, XEditBridgeService, texto_una_linea


class OperacionXEdit:
    def __init__(self, nombre: str, service: XEditBridgeService, trabajos: TrabajosBridge) -> None:
        self.name = nombre
        self.service = service
        self.trabajos = trabajos

    def _argumentos(self, payload: dict[str, Any]) -> dict[str, Any]:
        return CATALOGO[self.name][0].model_validate(payload, strict=True).argumentos()

    async def prepare_for_approval(self, payload_dict: dict[str, Any]) -> None:
        scope = hitl_invocation_state()
        if scope is None:
            raise ValueError("falta el pedido de aprobación")
        try:
            permiso = await self.service.preparar_operacion(self.name, self._argumentos(payload_dict))
            if len(permiso.detalle) > MAX_APPROVAL_DETAIL_LENGTH:
                raise BridgeError("el detalle del pedido no se puede mostrar íntegro")
        except (ValueError, OSError, BridgeError) as exc:
            raise ResultadoAntesDeAprobarError({"success": False, "message": texto_una_linea(exc)}) from exc
        scope["xedit.permiso"] = permiso

    def describe_for_approval(self, payload_dict: dict[str, Any]) -> str:
        permiso = (hitl_invocation_state() or {}).get("xedit.permiso")
        if not isinstance(permiso, PermisoBridge):
            raise ValueError("falta la preparación del pedido de xEdit")
        return permiso.detalle

    async def ejecutar_autorizada(self, payload: dict[str, Any]) -> dict[str, Any]:
        permiso = None
        if self.name in CON_APROBACION:
            permiso = (hitl_invocation_state() or {}).pop("xedit.permiso", None)
            if not isinstance(permiso, PermisoBridge):
                return {"success": False, "message": "falta aprobación para la operación de xEdit"}
        return await self.service.operar(self.name, self._argumentos(payload), permiso)

    async def execute(self, payload_dict: dict[str, Any]) -> dict[str, Any]:
        args = self._argumentos(payload_dict)
        if self.name == "xedit_job":
            return await self.trabajos.consultar(args.get("job_id"))
        return await self.trabajos.iniciar(self.name, lambda: self.ejecutar_autorizada(payload_dict))

    async def drain_pendientes(self) -> None:
        if self.name == "xedit_job":
            await self.trabajos.cerrar()
