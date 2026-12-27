"""Trabajos xEdit por sesión. El servidor conserva su stdin hasta el último xedit_job."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from sky_claw.local.tools.xedit_bridge_catalogo import Trabajo
from sky_claw.local.tools.xedit_bridge_client import BridgeError
from sky_claw.local.tools.xedit_bridge_service import texto_una_linea

ESPERA_S = 35.0
PRESUPUESTO = 3500


def _json(datos: dict[str, Any]) -> str:
    return json.dumps(datos, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def pagina(resultado: dict[str, Any], offset: int = 0) -> str:
    """Devuelve JSON completo o un fragmento paginable dentro del presupuesto del router."""
    texto = _json(resultado)
    if not offset and len(texto) <= PRESUPUESTO:
        return texto
    if offset >= len(texto) or "job_id" not in resultado:
        return _json({"success": False, "message": "página de xEdit inexistente"})
    # Cota también después de escapar comillas y barras del JSON interior.
    parte = texto[offset : offset + 2900]
    while parte:
        fin = offset + len(parte)
        entrega = _json(
            {
                "success": resultado["success"],
                "message": texto_una_linea(resultado["message"], 180),
                "job_id": resultado["job_id"],
                "offset": offset,
                "next_offset": fin if fin < len(texto) else None,
                **({"aprobado": resultado["aprobado"]} if "aprobado" in resultado else {}),
                "untrusted_json_fragment": parte,
            }
        )
        if len(entrega) <= PRESUPUESTO:
            return entrega
        parte = parte[: len(parte) // 2]
    raise ValueError("no se pudo paginar el resultado de xEdit")


class TrabajosBridge:
    """Un solo trabajo vivo por sesión, con cinco resultados consultables sin relanzar el motor."""

    def __init__(self) -> None:
        self._tareas: dict[str, asyncio.Task[dict[str, Any]]] = {}
        self._cerrado = False

    async def iniciar(self, nombre: str, ejecutar: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
        if self._cerrado:
            return {"success": False, "message": "la sesión de xEdit está cerrada"}
        for clave, tarea in self._tareas.items():
            if not tarea.done():
                return {"success": False, "message": "hay otro trabajo en curso, consultá xedit_job", "job_id": clave}
        clave = uuid4().hex[:16]

        async def correr() -> dict[str, Any]:
            try:
                resultado = await ejecutar()
                if "success" not in resultado:
                    return {
                        "success": False,
                        "message": texto_una_linea(resultado.get("reason", "operación rechazada")),
                    }
                return resultado
            except (BridgeError, ValueError, OSError, RuntimeError) as exc:
                return {"success": False, "message": texto_una_linea(exc)}

        if len(self._tareas) >= 5:
            self._tareas.pop(next(iter(self._tareas)))
        tarea = asyncio.create_task(correr(), name=nombre)
        self._tareas[clave] = tarea
        try:
            return await self.consultar(clave)
        except asyncio.CancelledError:
            tarea.cancel()
            await asyncio.gather(tarea, return_exceptions=True)
            raise

    def _clave(self, job_id: str | None) -> str:
        return job_id if job_id is not None else next(reversed(self._tareas), "")

    def es_sondeo_activo(self, argumentos: dict[str, Any]) -> bool:
        """Solo esperar una tarea viva de esta sesión es progreso para el detector de bucles."""
        try:
            pedido = Trabajo.model_validate(argumentos, strict=True)
        except ValueError:
            return False
        if pedido.offset or self._cerrado:
            return False
        tarea = self._tareas.get(self._clave(pedido.job_id))
        return tarea is not None and not tarea.done() and not tarea.cancelling()

    async def consultar(self, job_id: str | None = None) -> dict[str, Any]:
        clave = self._clave(job_id)
        tarea = self._tareas.get(clave)
        if tarea is None:
            return {"success": False, "message": "trabajo de xEdit inexistente en esta sesión"}
        await asyncio.wait({tarea}, timeout=ESPERA_S)
        if not tarea.done():
            return {
                "success": True,
                "message": "",
                "status": "running",
                "job_id": clave,
                "tool": tarea.get_name(),
                "next": "Consultá xedit_job con este job_id. No repitas la operación.",
            }
        if tarea.cancelled():
            return {"success": False, "message": "trabajo de xEdit cancelado"}
        return {**tarea.result(), "job_id": clave}

    async def cerrar(self) -> None:
        self._cerrado = True
        for tarea in self._tareas.values():
            if not tarea.done():
                tarea.cancel()
        await asyncio.gather(*self._tareas.values(), return_exceptions=True)
