"""«¿Por qué se cerró Skyrim?»: el informe del último crash, en el Panel.

Lo que se lee primero es para quien no sabe de logs: qué pasó, qué tan seguro es y qué probar. Los datos del log quedan en un desplegable
cerrado. Los nombres de mods y archivos los eligió otro: van siempre con ``ui.label``, que escapa.
"""

from __future__ import annotations

from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any, Final

from nicegui import ui

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["crear_informe_de_crash", "detalle_tecnico"]

_CONFIANZA: Final = {
    "HIGH": "Hay pruebas además del registro del crash.",
    "MEDIUM": "Es lo más probable.",
    "LOW": "Es solo una pista: puede no ser esto.",
}
_MENOR: Final = "padding:7px 14px; font-size:11.5px;"


def _cuando(fecha: str | None) -> str:
    return f"{datetime.fromisoformat(fecha):%d/%m/%Y %H:%M}" if fecha else "sin fecha"


def detalle_tecnico(resultado: dict[str, Any]) -> list[str]:
    """Para pasarle a quien sepa leerlo, o para pedir ayuda en un foro."""
    lineas = []
    if crash := resultado.get("crash"):
        lineas.append(f"Archivo: {crash['archivo']} ({crash['logger']}, Skyrim {crash['version_del_juego']})")
        if crash["excepcion"]:
            lineas.append(f"Error: {crash['excepcion']}")
        if crash["donde"]:
            lineas.append(f"Falló en: {crash['donde']}")
        if crash["repeticiones"] > 1:
            lineas.append(f"De los últimos crashes, {crash['repeticiones']} fallaron en el mismo lugar.")
    for sospechoso in resultado.get("sospechosos", ()):
        en = f", de «{sospechoso['mod']}»" if sospechoso["mod"] else ""
        lineas.append(f"Señalado: {sospechoso['nombre']}{en}")
    for evidencia in resultado.get("evidencia", ()):
        linea = f" (línea {evidencia['linea']})" if evidencia["linea"] else ""
        lineas.append(f"{evidencia['texto']}{linea}")
    return lineas


def crear_informe_de_crash(
    entrada: dict[str, Any] | None,
    *,
    on_diagnosticar: Callable[[str | None], Any] | None,
    on_cerrar: Callable[[], Any],
) -> None:
    """*entrada* es la de esta pestaña: ``{"resultado": None}`` mientras se está mirando, y ``None`` si no se pidió nada."""
    mirando = entrada is not None and entrada["resultado"] is None
    resultado = entrada["resultado"] if entrada else None
    with (
        ui.element("section")
        .classes("sc-pergamino")
        .props('aria-label="¿Por qué se cerró Skyrim?" aria-live="polite"')
        .style("margin-bottom:28px; padding:20px 30px; overflow-wrap:anywhere;")
    ):
        ui.label("¿POR QUÉ SE CERRÓ SKYRIM?").classes("sc-guia-titulo")
        if mirando:
            ui.label("Leyendo el registro del último crash y tus mods…").classes("sc-guia-texto")
        elif resultado is None:
            ui.label("Si el juego se cerró solo, busco qué mod pudo ser. Solo miro: no cambio nada.").classes(
                "sc-guia-texto"
            )
        else:
            _resultado(resultado, on_diagnosticar)
        with ui.row().classes("gap-2").style("margin-top:12px;"):
            if on_diagnosticar is not None:
                averiguar = (
                    ui.button("Volver a mirar" if resultado else "Averiguar", on_click=partial(on_diagnosticar, None))
                    .classes("sc-btn sc-btn--ghost" if resultado else "sc-btn sc-btn--gold")
                    .props("flat no-caps color=sc-tema text-color=sc-tema")
                    .style(_MENOR)
                )
                averiguar.set_enabled(not mirando)
            if resultado is not None:
                (
                    ui.button("Cerrar informe", on_click=on_cerrar)
                    .classes("sc-btn sc-btn--ghost")
                    .props("flat no-caps color=sc-tema text-color=sc-tema")
                    .style(_MENOR)
                )


def _resultado(resultado: dict[str, Any], on_diagnosticar: Callable[[str | None], Any] | None) -> None:
    crash = resultado.get("crash")
    if crash:
        ui.label(f"Crash del {_cuando(crash['fecha'])}").classes("sc-guia-nota")
    ui.label(resultado.get("resumen") or f"No se pudo hacer el diagnóstico. {resultado['message']}").classes(
        "sc-guia-texto"
    )
    if seguro := _CONFIANZA.get(resultado.get("confianza", "")):
        ui.label(seguro).classes("sc-guia-nota")
    if guia := resultado.get("guia"):
        ui.label("Qué podés probar").classes("sc-guia-nota").style("margin-top:10px; color:#f3d596;")
        for numero, paso in enumerate(guia, start=1):
            ui.label(f"{numero}. {paso}").classes("sc-guia-texto")
    if detalle := detalle_tecnico(resultado):
        with ui.element("details").style("margin-top:10px;"):
            with ui.element("summary").style("cursor:pointer;"):
                ui.label("Ver detalle técnico").classes("sc-guia-nota").style(
                    "display:inline; text-decoration:underline;"
                )
            for linea in detalle:
                ui.label(linea).classes("sc-guia-nota")
    otros = resultado.get("otros_crashes")
    if otros and on_diagnosticar is not None:
        ui.label("Otros crashes").classes("sc-guia-nota").style("margin-top:10px; color:#f3d596;")
        with ui.row().classes("gap-2"):
            for otro in otros:
                (
                    ui.button(_cuando(otro["fecha"]), on_click=partial(on_diagnosticar, otro["id"]))
                    .classes("sc-btn sc-btn--ghost")
                    .props("flat no-caps color=sc-tema text-color=sc-tema")
                    .style(_MENOR)
                )
