"""Controles de dictado y lectura. Cada ventana conserva sus propios permisos y su borrador."""

from __future__ import annotations

import asyncio
import json

from nicegui import ui
from nicegui.events import GenericEventArguments

from sky_claw.app.gui.controllers import voz

LEER = "leer_respuestas_en_espanol"
BORRADOR = "borrador_del_chat"


def cambiar_lectura(evento: GenericEventArguments) -> None:
    evento.client.storage[LEER] = evento.args is True


async def dictar(evento: GenericEventArguments) -> None:
    """El audio viaja por la conexión de la GUI local. El resultado nunca dispara el envío."""
    numero = evento.args
    if type(numero) is not int or not 0 < numero <= 2**31:
        return
    cliente = evento.client
    texto, aviso = "", ""
    try:
        if not await voz.preparado():
            raise voz.VozError(voz.FALTA_MOTOR)
        # También se acota la espera de reconexión previa al timeout propio de NiceGUI.
        async with asyncio.timeout(65):
            audio = await cliente.run_javascript(f"window.skyClawVoz?.grabar({numero}, {voz.SEGUNDOS})", timeout=60)
        if audio is None:  # El operador canceló o el navegador ya mostró el error de captura.
            return
        texto = await voz.transcribir(audio)
    except TimeoutError:
        aviso = "El micrófono no respondió a tiempo. Revisá el permiso y volvé a intentar."
    except voz.VozError as exc:
        aviso = str(exc)
    preparar = aviso == voz.FALTA_MOTOR
    cliente.run_javascript(
        f"window.skyClawVoz?.finalizar({numero}, {json.dumps(texto)}, {json.dumps(aviso)}, {json.dumps(preparar)})"
    )


def controles_de_voz() -> None:
    with ui.element("div").classes("sc-voz"):
        microfono = (
            ui.element("button")
            .classes("sc-btn sc-btn--ghost sc-voz-microfono")
            .props('type="button" title="Dictar en español con Whisper local" aria-pressed="false"')
        )
        microfono.on("click", dictar, js_handler="() => window.skyClawVoz.pulsar(emit)")
        with microfono:
            ui.icon("mic", size="18px").props('aria-hidden="true"')
            ui.label("Dictar").classes("sc-voz-accion")
        lectura = (
            ui.element("button")
            .classes("sc-btn sc-btn--ghost sc-voz-lectura")
            .props('type="button" title="Leer las respuestas nuevas en español" aria-pressed="false"')
        )
        lectura.on("click", cambiar_lectura, js_handler="() => window.skyClawVoz.alternar(emit)")
        with lectura:
            ui.icon("volume_off", size="18px").props('aria-hidden="true"')
            ui.label("Leer respuestas")
        ui.element("div").classes("sc-voz-estado").props('role="status" aria-live="polite" aria-atomic="true"')
        with (
            ui.element("a")
            .classes("sc-voz-preparar")
            .props('hidden href="/assets/PrepararVoz.ps1" download="PrepararVoz.ps1"')
        ):
            ui.label("Descargar el instalador de Whisper para Windows")
