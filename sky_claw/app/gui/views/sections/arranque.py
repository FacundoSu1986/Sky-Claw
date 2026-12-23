"""Pantalla de arranque: las etapas mientras Sky-Claw abre y, si no pudo, por qué y cómo se arregla.

El marco (fondo y emblema) se dibuja una sola vez. Lo que cambia tiene su propio refreshable, así el fondo no parpadea
en cada etapa.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from html import escape
from typing import Any

from nicegui import ui

from sky_claw.app.gui.controllers.arranque_controller import (
    ETAPAS,
    EtapaDeArranque,
    FallaDeArranque,
    estado_del_arranque,
)
from sky_claw.app.gui.controllers.ritual_runner import STORE_KEY_RITUAL_FEEDBACK
from sky_claw.app.gui.gui_helpers import _FRAGMENTO
from sky_claw.app.gui.icons import (
    _ICON_ALERTA,
    _ICON_ETAPA_EN_CURSO,
    _ICON_ETAPA_LISTA,
    _ICON_ETAPA_PENDIENTE,
    _icon_emblema,
)
from sky_claw.app.gui.state import get_store

_FRASE = "Un orden de carga bien atado vale más que diez mods brillantes mal pertrechados."


def pantalla_de_arranque(*, on_cerrar: Callable[[], Any]) -> None:
    with ui.element("main").classes("sc-arranque"):
        contenido_del_arranque(on_cerrar=on_cerrar)
        # Va arriba por CSS (``order``): así el contenido puede ocultarlo cuando la ventana es baja.
        ui.html(_icon_emblema(tamano=112)).classes("sc-arranque-emblema")


@ui.refreshable
def contenido_del_arranque(*, on_cerrar: Callable[[], Any]) -> None:
    estado = estado_del_arranque(get_store())
    if estado.falla is None:
        ui.html(html_de_la_carga(estado.etapa)).style(_FRAGMENTO)
        return
    ui.html(html_de_la_falla(estado.falla)).style(_FRAGMENTO)
    with ui.element("div").classes("sc-arranque-botones"):
        _boton("Cerrar Sky-Claw", "gold", on_cerrar)
        for rotulo, copiado, texto in estado.falla.para_copiar:
            _boton_de_copiar(rotulo, copiado, texto)
    aviso_del_cierre()


@ui.refreshable
def aviso_del_cierre() -> None:
    """Qué contestó «Cerrar Sky-Claw». El menú lo dice en su pila de avisos, que acá todavía no existe."""
    aviso = get_store().get(STORE_KEY_RITUAL_FEEDBACK)
    if aviso:
        ui.html(escape(aviso["text"])).classes("sc-arranque-aviso").props('role="alert"')


def _boton_de_copiar(rotulo: str, copiado: str, texto: str) -> None:
    async def _copiar() -> None:
        # El navegador puede negar el portapapeles o no contestar: el botón dice qué pasó de verdad.
        pedido = f"navigator.clipboard.writeText({json.dumps(texto)}).then(() => true, () => false)"
        try:
            pudo = await ui.run_javascript(pedido)
        except TimeoutError:
            pudo = False
        etiqueta.content = copiado if pudo else "No se pudo copiar"

    etiqueta = _boton(rotulo, "ghost", _copiar)


def _boton(texto: str, variante: str, al_tocar: Callable[[], Any]) -> ui.html:
    """Botón del tema. Devuelve el rótulo, para poder cambiarlo."""
    boton = ui.element("button").classes(f"sc-btn sc-btn--{variante}").props('type="button"')
    boton.on("click", lambda _=None: al_tocar())
    with boton:
        return ui.html(texto)


def html_de_la_carga(actual: EtapaDeArranque) -> str:
    filas, tramos = [], []
    for etapa, texto in ETAPAS.items():
        if etapa < actual:
            clase, icono, estado = "lista", _ICON_ETAPA_LISTA, "listo"
        elif etapa == actual:
            clase, icono, estado = "actual", _ICON_ETAPA_EN_CURSO, "en curso"
        else:
            clase, icono, estado = "pendiente", _ICON_ETAPA_PENDIENTE, "pendiente"
        filas.append(
            f'<li class="sc-arranque-etapa sc-arranque-etapa--{clase}">{icono}'
            f'<span>{texto}<span class="sc-arranque-oculto">: {estado}</span></span></li>'
        )
        tramos.append(f'<span class="sc-arranque-tramo sc-arranque-tramo--{clase}"></span>')
    return (
        '<h1 class="sc-arranque-titulo sc-arranque-titulo--marca">Sky-Claw</h1>'
        f'<ol class="sc-arranque-etapas">{"".join(filas)}</ol>'
        f'<div class="sc-arranque-tramos" aria-hidden="true">{"".join(tramos)}</div>'
        f'<p class="sc-arranque-frase">{_FRASE}</p>'
    )


def html_de_la_falla(falla: FallaDeArranque) -> str:
    """Todo lo que viene de la falla se escapa: trae nombres de carpetas y de archivos."""
    que_hacer = f"<p>{escape(falla.que_hacer)}</p>"
    if falla.linea:
        pasos = (
            f"<p>Apretá Windows + R, pegá esto y dale Aceptar para abrir la configuración:</p>{_caja(falla.abrir_config)}"
            f"{que_hacer}{_caja(falla.linea)}"
            "<p>Guardá el archivo, cerrá Sky-Claw y volvé a abrirlo. "
            f"El detalle completo está en {escape(falla.registros)}</p>"
        )
    else:
        pasos = que_hacer + _caja(falla.registros)
    return (
        '<div class="sc-arranque-causa" role="alert"><h1 class="sc-arranque-titulo">Sky-Claw no pudo abrirse</h1>'
        f"<p>{_ICON_ALERTA}<span>{escape(falla.causa)}</span></p></div>"
        f'<div class="sc-arranque-pasos">{pasos}</div>'
    )


def _caja(texto: str) -> str:
    return f'<code class="sc-arranque-caja">{escape(texto)}</code>'
