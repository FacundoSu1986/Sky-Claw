"""Tarjeta del cofre de Skyrim en el Panel de la Forja."""

from __future__ import annotations

import logging
from functools import partial
from typing import TYPE_CHECKING

from nicegui import ui

from sky_claw.app.gui.gui_helpers import _FRAGMENTO
from sky_claw.app.gui.ornaments import medallon_html

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sky_claw.app.cofre import EstadoCofre

logger = logging.getLogger(__name__)

_ACCIONES = {
    "preparar": "Preparar el cofre",
    "sellar": "Sellar",
    "reanudar": "Reanudar el sellado",
    "completar": "Completar el sellado",
    "verificar": "Verificar el cofre",
}
#: Acciones que releen el juego antes de contestar.
_ACCIONES_LARGAS = ("preparar", "sellar", "verificar")
_CARPETAS = {
    "copia_skyrim": "Copia de Skyrim con SKSE",
    "carpeta_cofre": "Carpeta vacía para el cofre",
    "carpeta_arranque": "Carpeta vacía para arrancar con MO2",
    "carpeta_steam": "Skyrim en Steam",
    "instancia_mo2": "Instancia de MO2",
}
_SIN_LECTURA = "Sin confirmar"
#: Cada cuánto se consulta mientras hay un paso en marcha o esperando respuesta en Telegram.
_SEGUNDOS_ENTRE_CONSULTAS = 10.0


def _dato(etiqueta: str) -> ui.label:
    ui.label(etiqueta).style("color:#bcaa88; font-size:13.5px;")
    return ui.label(_SIN_LECTURA).style("color:#efe3c6; font-size:15px; overflow-wrap:anywhere;")


def crear_tarjeta_cofre(
    consultar: Callable[[], Awaitable[EstadoCofre]] | None,
    solicitar: Callable[[str], Awaitable[str]] | None,
    configurar: Callable[..., Awaitable[str]] | None = None,
) -> None:
    """Presenta hechos del cofre y envía la intención del clic al coordinador."""
    estado: EstadoCofre | None = None
    ocupado = False
    detalles_abiertos = False
    botones: dict[str, ui.button] = {}

    def actualizar_botones() -> None:
        nonlocal detalles_abiertos
        se_puede_abrir = estado is not None and "abrir" in estado.acciones
        if not se_puede_abrir:
            detalles_abiertos = False
        abrir.set_visibility(se_puede_abrir)
        abrir.set_enabled(not ocupado)
        abrir.text = "Cerrar detalles" if detalles_abiertos else "Volver a abrir"
        abrir.props(f"aria-expanded={str(detalles_abiertos).lower()}")
        detalles.set_visibility(detalles_abiertos and not ocupado)
        refrescar.set_enabled(not ocupado)
        formulario.set_visibility(configurar is not None and estado is not None and estado.puede_configurar)
        guardar.set_enabled(not ocupado)
        for accion, boton in botones.items():
            boton.set_visibility(solicitar is not None and estado is not None and accion in estado.acciones)
            boton.set_enabled(not ocupado)

    async def leer_estado() -> None:
        nonlocal estado
        try:
            estado = await consultar() if consultar is not None else None
        except Exception:
            logger.exception("Falló la consulta del estado del cofre")
            estado = None
        if estado is None:
            titulo.text = "No se pudo consultar el cofre."
            detalle.text = ""
            version.text = ruta.text = steam.text = ruta_guardada.text = _SIN_LECTURA
            actualizacion.text = revision.text = ""
            return
        if estado.aviso:
            aviso.text = estado.aviso
        titulo.text = estado.estado
        detalle.text = estado.detalle
        revision.text = estado.revision
        version.text = estado.version_cofre or _SIN_LECTURA
        ruta.text = estado.ruta_mo2 or _SIN_LECTURA
        ruta_guardada.text = estado.ruta_copia or _SIN_LECTURA
        steam.text = estado.version_steam or _SIN_LECTURA
        actualizacion.text = {
            True: "Steam ya actualizó su copia.",
            False: "Steam conserva la versión guardada.",
            None: "Todavía no se pudo comparar con Steam.",
        }[estado.steam_actualizado]

    async def actualizar() -> None:
        nonlocal ocupado
        if ocupado:
            return
        ocupado = True
        # El resultado de la última acción no describe lo que se está por leer.
        aviso.text = ""
        actualizar_botones()
        try:
            await leer_estado()
        finally:
            ocupado = False
            actualizar_botones()

    async def seguir() -> None:
        """Consulta sola mientras hay algo en marcha, y una vez más al terminar."""
        nonlocal ocupado
        if ocupado or estado is None or not estado.en_curso:
            return
        ocupado = True
        try:
            await leer_estado()
        finally:
            ocupado = False
            actualizar_botones()

    async def pedir(operacion: Callable[[], Awaitable[str]]) -> None:
        nonlocal ocupado
        if ocupado:
            return
        ocupado = True
        actualizar_botones()
        try:
            try:
                aviso.text = await operacion()
            except Exception:
                logger.exception("Falló la solicitud de una acción del cofre")
                aviso.text = "No se pudo solicitar el paso. Revisá el estado del cofre."
            await leer_estado()
        finally:
            ocupado = False
            actualizar_botones()

    async def enviar(accion: str) -> None:
        if solicitar is not None and estado is not None and accion in estado.acciones:
            if not ocupado and accion in _ACCIONES_LARGAS:
                aviso.text = "Releyendo Skyrim. Puede tardar varios minutos."
            await pedir(partial(solicitar, accion))

    async def abrir_detalles() -> None:
        nonlocal detalles_abiertos
        if ocupado or estado is None or "abrir" not in estado.acciones:
            return
        detalles_abiertos = not detalles_abiertos
        if detalles_abiertos:
            await actualizar()
        else:
            actualizar_botones()

    async def guardar_carpetas() -> None:
        if ocupado or configurar is None or estado is None or not estado.puede_configurar:
            return
        rutas = {clave: str(campo.value or "").strip() for clave, campo in campos.items()}
        if not all(rutas.values()):
            aviso.text = "Completá las cinco carpetas."
            return
        await pedir(partial(configurar, **rutas))

    with ui.element("section").classes("sc-placa sc-cofre").props('aria-label="Guardar en el cofre"'):
        ui.html(medallon_html("cofre", lado=84)).style(_FRAGMENTO)
        with ui.column().classes("gap-1"):
            ui.label("Guardar en el cofre").props("role=heading aria-level=2").style(
                "font-family:'Cinzel',serif; font-weight:700; font-size:18px; color:#ecd9a8;"
            )
            ui.label(
                "Steam puede actualizar Skyrim. Con el cofre sellado, MO2 sigue usando la versión guardada."
            ).style("color:#d7c9ac; font-size:15.5px; line-height:1.4;")
            with ui.column().classes("gap-0").props("role=status"):
                titulo = ui.label("Consultando el cofre…" if consultar is not None else "Cofre sin configurar").style(
                    "font-family:'Cinzel',serif; font-size:14px; color:#ecd9a8;"
                )
                detalle = ui.label("").style("color:#d7c9ac; font-size:15px; overflow-wrap:anywhere;")
                aviso = ui.label("").style("color:#d7c9ac; font-size:15px;")
        with ui.element("div").classes("sc-cofre-datos"):
            version = _dato("Versión en el cofre")
            ruta = _dato("MO2 arranca desde")
            steam = _dato("Versión de Steam")
        with ui.element("div").classes("sc-cofre-resto"):
            with (
                ui.column()
                .classes("gap-0")
                .style("border-inline-start:1px solid #c8a86a; padding-inline-start:12px;") as detalles
            ):
                ruta_guardada = _dato("Ruta de la copia guardada")
            actualizacion = ui.label("").style("color:#d7c9ac; font-size:15px;")
            revision = ui.label("").style("color:#d7c9ac; font-size:15px;")
            with ui.column().classes("w-full gap-3") as formulario:
                ui.label(
                    "Indicá las rutas completas a las cinco carpetas. La instancia de MO2 contiene ModOrganizer.ini. "
                    "Por ahora tiene que arrancar Skyrim desde una carpeta separada de Steam."
                ).style("color:#d7c9ac; font-size:15px;")
                with ui.element("div").style(
                    "display:grid; width:100%; gap:12px; "
                    "grid-template-columns:repeat(auto-fit,minmax(min(100%,16rem),1fr));"
                ):
                    campos = {
                        clave: ui.input(etiqueta).props("dense outlined dark").classes("sc-campo min-w-0")
                        for clave, etiqueta in _CARPETAS.items()
                    }
                guardar = (
                    ui.button("Usar estas carpetas", on_click=guardar_carpetas)
                    .classes("sc-btn sc-btn--gold")
                    .props("flat no-caps color=sc-tema text-color=sc-tema")
                )
            with ui.row().classes("gap-2 items-center"):
                for accion, texto in _ACCIONES.items():
                    botones[accion] = (
                        ui.button(texto, on_click=partial(enviar, accion))
                        .classes("sc-btn sc-btn--ghost" if accion == "verificar" else "sc-btn sc-btn--gold")
                        .props("flat no-caps color=sc-tema text-color=sc-tema")
                    )
                abrir = (
                    ui.button("Volver a abrir", on_click=abrir_detalles)
                    .classes("sc-btn sc-btn--gold")
                    .props("flat no-caps color=sc-tema text-color=sc-tema")
                )
                refrescar = (
                    ui.button("Actualizar estado", on_click=actualizar)
                    .classes("sc-btn sc-btn--ghost")
                    .props("flat no-caps color=sc-tema text-color=sc-tema")
                )
        actualizar_botones()
        refrescar.set_visibility(consultar is not None)
        if consultar is not None:
            ui.timer(_SEGUNDOS_ENTRE_CONSULTAS, seguir)
            ui.timer(0, actualizar, once=True)
