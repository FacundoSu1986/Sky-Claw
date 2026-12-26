"""Tool de la ventana para saber por qué se cerró Skyrim. Solo lee: va sin ``HitlGateMiddleware``.

Es la hermana de la tool homónima del chat (``agent/tools/crash_tools.py``): las dos llaman a ``diagnosticar_crash_de_la_sesion``.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from sky_claw.local.crash_juego.sesion import PATRON_DE_CRASH_ID, diagnosticar_crash_de_la_sesion

if TYPE_CHECKING:
    from sky_claw.local.crash_juego.sesion import RutasDeLaSesion


class DiagnosticarCrashStrategy:
    name = "diagnosticar_crash"

    def __init__(self, *, rutas: RutasDeLaSesion | None, default_profile_getter: Callable[[], str]) -> None:
        self._rutas = rutas
        self._default_profile_getter = default_profile_getter

    async def execute(self, payload_dict: dict[str, Any]) -> dict[str, Any]:
        crash_id = payload_dict.get("crash_id")
        valido = crash_id is None or (isinstance(crash_id, str) and re.fullmatch(PATRON_DE_CRASH_ID, crash_id))
        if not valido or set(payload_dict) - {"crash_id"}:
            return {"success": False, "message": "El pedido de diagnóstico no es válido: solo acepta 'crash_id'."}
        return await asyncio.to_thread(
            diagnosticar_crash_de_la_sesion,
            self._rutas,
            perfil=self._default_profile_getter(),
            crash_id=crash_id,
        )
