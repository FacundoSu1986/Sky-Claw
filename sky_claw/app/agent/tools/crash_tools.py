"""Tool del chat para saber por qué se cerró Skyrim. Solo lee: no pide permiso.

Es la hermana de ``DiagnosticarCrashStrategy``, la de la ventana: las dos llaman a ``diagnosticar_crash_de_la_sesion``.

Los nombres de mods, plugins y archivos los eligió otro, así que todo texto pasa por ``sanitize_for_prompt``. El router corta por el final
lo que pasa de ``MAX_TOOL_RESULT_CHARS`` y rompería el JSON: acá se recorta antes, y se pierde el detalle, nunca el veredicto.
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import TYPE_CHECKING, Any, Final

from sky_claw.app.security.sanitize import sanitize_for_prompt
from sky_claw.local.crash_juego.sesion import diagnosticar_crash_de_la_sesion

if TYPE_CHECKING:
    from sky_claw.local.crash_juego.sesion import RutasDeLaSesion

__all__ = ["PRESUPUESTO_DE_CARACTERES", "diagnosticar_crash"]

PRESUPUESTO_DE_CARACTERES: Final = 3_800
#: Largo de un nombre; el de una frase es el doble. El segundo es para nombres larguísimos: así entran igual, cortados.
_LARGOS: Final = (200, 80)
_FRASES: Final = frozenset({"message", "resumen", "guia", "texto"})
_TOPE_DE_OTROS_MODS: Final = 5


async def diagnosticar_crash(rutas: RutasDeLaSesion | None, crash_id: str | None = None, *, perfil: str) -> str:
    resultado = await asyncio.to_thread(diagnosticar_crash_de_la_sesion, rutas, perfil=perfil, crash_id=crash_id)
    return _para_el_modelo(resultado)


def _para_el_modelo(resultado: dict[str, Any]) -> str:
    sin_acortar = _sanear(resultado, sys.maxsize)
    # De lo que primero se pierde a lo último: a los sospechosos, antes que perderlos, se les acorta el nombre.
    for largo, recortables in zip(
        _LARGOS, (("otros_crashes", "evidencia"), ("otros_crashes", "evidencia", "sospechosos")), strict=True
    ):
        saneado = _sanear(resultado, largo)
        texto = _recortar(_ordenar(saneado, truncado=saneado != sin_acortar), recortables)
        if len(texto) <= PRESUPUESTO_DE_CARACTERES:
            break
    return texto


def _ordenar(resultado: dict[str, Any], *, truncado: bool) -> dict[str, Any]:
    """Avisa del recorte al lado del veredicto, para que el modelo lo lea antes que el detalle."""
    respuesta: dict[str, Any] = {}
    for clave, valor in resultado.items():
        respuesta[clave] = valor
        if clave == "resumen":
            respuesta["truncado"] = truncado
    return respuesta


def _recortar(respuesta: dict[str, Any], recortables: tuple[str, ...]) -> str:
    for sospechoso in respuesta["sospechosos"]:
        if len(sospechoso["tambien_en"]) > _TOPE_DE_OTROS_MODS:
            del sospechoso["tambien_en"][_TOPE_DE_OTROS_MODS:]
            respuesta["truncado"] = True
    texto = json.dumps(respuesta, ensure_ascii=False)
    for clave in recortables:
        while respuesta[clave] and len(texto) > PRESUPUESTO_DE_CARACTERES:
            respuesta[clave].pop()
            respuesta["truncado"] = True
            texto = json.dumps(respuesta, ensure_ascii=False)
    return texto


def _sanear(valor: Any, largo: int, clave: str = "") -> Any:
    if isinstance(valor, str):
        return sanitize_for_prompt(valor, max_length=largo * 2 if clave in _FRASES else largo)
    if isinstance(valor, list):
        return [_sanear(item, largo, clave) for item in valor]
    if isinstance(valor, dict):
        return {nombre: _sanear(item, largo, nombre) for nombre, item in valor.items()}
    return valor
