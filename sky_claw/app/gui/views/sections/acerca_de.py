"""Tarjeta «Acerca de Sky-Claw» de Ajustes: versión, derechos, garantía y acceso a las licencias."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from nicegui import ui

from sky_claw import __version__
from sky_claw.app.gui.idioma import texto
from sky_claw.avisos_legales import AVISO_LEGAL, DOCUMENTOS_VISIBLES, URL_CODIGO

if TYPE_CHECKING:
    from collections.abc import Callable

_TEXTO = "color:#d7c9ac; font-size:15px; line-height:1.4; overflow-wrap:anywhere;"


def crear_tarjeta_acerca_de(abrir_documento: Callable[[str], None]) -> None:
    """Muestra los avisos legales, sin título: lo pone Ajustes, como en sus otras placas. ``abrir_documento`` recibe la clave de ``DOCUMENTOS_VISIBLES``."""
    ui.label(texto("legal.version", version=__version__)).style(_TEXTO)
    for linea in AVISO_LEGAL:
        ui.label(linea).style(_TEXTO)
    with ui.row().classes("gap-2 items-center"):
        for documento in DOCUMENTOS_VISIBLES:
            (
                ui.button(texto("legal." + documento), on_click=partial(abrir_documento, documento))
                .classes("sc-btn sc-btn--ghost")
                .props("flat no-caps color=sc-tema text-color=sc-tema")
            )
        ui.link(texto("legal.codigo"), URL_CODIGO, new_tab=True).style("color:#ecd9a8; font-size:15px;")
