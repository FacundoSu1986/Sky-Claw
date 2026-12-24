"""Diálogo por cliente para preparar una copia nueva sin cambiar la sesión actual."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from nicegui import ui

from sky_claw.app.gui.task_tracking import create_tracked_task

if TYPE_CHECKING:
    from collections.abc import Callable

    from sky_claw.app.gui.controllers.copia_wb import Preparacion
    from sky_claw.local.mo2.wb315_preparacion import Plan

logger = logging.getLogger(__name__)


def boton_copia_wb(
    nueva: Callable[[], Preparacion],
    pestana: Callable[[], str | None],
    crear_dialogo: Callable[[], ui.dialog],
) -> None:
    """Se monta fuera de la grilla que se refresca al tomar el turno.

    Cada apertura captura ``tab_id`` y crea ``Preparacion`` síncronamente dentro
    del handler del cliente (antes de ``create_tracked_task``), y pide el modal
    a ``crear_dialogo`` para que nazca en el layout del cliente y sobreviva a
    ``main_page.refresh()``.
    """
    activo = False

    def abrir() -> None:
        nonlocal activo
        if activo:
            return
        tab = pestana()
        sesion = nueva()
        plan: Plan | None = None
        ocupado = False
        activo = True

        dialogo = crear_dialogo().props("persistent")

        def al_cerrar(_: object = None) -> None:
            nonlocal activo, plan
            sesion.cancelar()
            plan = None
            activo = False

        dialogo.on("hide", al_cerrar)

        def cerrar() -> None:
            if ocupado:
                return
            sesion.cancelar()
            dialogo.close()

        async def ejecutar(accion: str, tab_id: str | None) -> None:
            nonlocal ocupado, plan
            if ocupado:
                return
            ocupado = True
            cancelar.disable()
            revisar.disable()
            aprobar.disable()
            for campo in (origen, perfil, destino):
                campo.disable()
            try:
                if accion == "abrir":
                    cancelar.set_text("Cancelar")
                    campos.set_visibility(True)
                    revisar.set_visibility(True)
                    aprobar.set_visibility(False)
                    resumen.set_text("")
                    aviso.set_text("Buscando colecciones compatibles…")
                    opciones = await sesion.origenes(tab_id)
                    if not opciones or not sesion.destinos:
                        raise ValueError("No hay colecciones disponibles para copiar.")
                    origen.set_options(list(opciones), value=opciones[0])
                    destino.set_options(list(sesion.destinos), value=sesion.destinos[0])
                if accion in ("abrir", "origen"):
                    perfil.set_options([], value=None)
                    aviso.set_text("Leyendo perfiles…")
                    perfiles = await sesion.perfiles(tab_id, origen.value)
                    if not perfiles:
                        aviso.set_text("Este origen no tiene perfiles compatibles.")
                        return
                    perfil.set_options(list(perfiles), value=perfiles[0])
                    aviso.set_text("Revisá la selección antes de preparar la copia.")
                elif accion == "revisar":
                    aviso.set_text("Comprobando el perfil y calculando el espacio necesario…")
                    plan = await sesion.revisar(tab_id, origen.value, perfil.value, destino.value)
                    campos.set_visibility(False)
                    revisar.set_visibility(False)
                    resumen.set_text(
                        f"Origen · {plan.origen}\nPerfil · {plan.perfil}\nDestino · {plan.destino}\n{plan.raiz}\n\n"
                        f"{plan.mods} mods · {plan.activos} plugins activos · {plan.inactivos} inactivos\n"
                        f"{plan.bytes_totales:,} bytes\nHuella · {plan.huella}"
                    )
                    aviso.set_text("¿Aprobás crear esta copia y habilitar en ella el modo experimental de WB315?")
                    aprobar.set_visibility(True)
                    aprobar.enable()
                elif accion == "aprobar" and plan is not None:
                    actual, plan = plan, None
                    aprobar.set_visibility(False)
                    if (origen.value, perfil.value, destino.value) != (actual.origen, actual.perfil, actual.destino):
                        raise ValueError("Cambió la selección. Volvé a revisar la copia.")
                    aviso.set_text("Preparando y verificando la copia…")
                    raiz = await sesion.aprobar(tab_id, actual)
                    resumen.set_text(str(raiz))
                    aviso.set_text("Copia preparada y verificada. Abrí una sesión nueva para usarla.")
                    cancelar.set_text("Cerrar")
            except Exception as exc:
                sesion.cancelar()
                plan = None
                logger.warning("No se confirmó la preparación de la copia WB (%s)", type(exc).__name__)
                campos.set_visibility(False)
                revisar.set_visibility(False)
                aprobar.set_visibility(False)
                cancelar.set_text("Cerrar")
                aviso.set_text(
                    str(exc)
                    if isinstance(exc, ValueError) and str(exc)
                    else "No se pudo verificar la copia. Revisá el origen, el destino y el espacio disponible."
                )
            finally:
                ocupado = False
                cancelar.enable()
                if campos.visible:
                    for campo in (origen, perfil, destino):
                        campo.enable()
                    if perfil.value:
                        revisar.enable()

        def solicitar(accion: str) -> None:
            if ocupado:
                return
            if accion in ("origen", "revisar") and not campos.visible:
                return
            if accion == "aprobar" and (plan is None or not aprobar.visible):
                return
            create_tracked_task(ejecutar(accion, pestana()), name="gui-copia-wb-" + accion)

        with (
            dialogo,
            ui.card().style(
                "width:560px; max-width:94vw; background:#141a1d; color:#e8e2d4; border:1px solid #806a42; padding:24px;"
            ),
        ):
            ui.label("Copia de perfil · Wrye Bash").style("font:600 19px Cinzel,serif; color:#e7d6ad;")
            ui.label(
                "Se crea una copia nueva sin historial. La sesión actual no cambia. Construir el parche requiere otra aprobación. Esta operación no inicia programas ni activa parches."
            )
            with ui.column().classes("w-full") as campos:
                origen = (
                    ui.select([], label="Origen", on_change=lambda _: solicitar("origen"))
                    .props("outlined dark dense")
                    .classes("w-full")
                )
                perfil = ui.select([], label="Perfil").props("outlined dark dense").classes("w-full")
                destino = ui.select([], label="Destino").props("outlined dark dense").classes("w-full")
            resumen = ui.label().style("white-space:pre-wrap; overflow-wrap:anywhere; max-width:100%;")
            aviso = ui.label().props("role=status").style("color:#f0d9a8; overflow-wrap:anywhere; max-width:100%;")
            with ui.row().classes("w-full justify-end"):
                cancelar = ui.button("Cancelar", on_click=cerrar).props("flat no-caps color=white")
                revisar = ui.button("Revisar copia", on_click=lambda: solicitar("revisar")).props("no-caps")
                aprobar = ui.button("Aprobar copia", on_click=lambda: solicitar("aprobar")).props("no-caps")
                aprobar.set_visibility(False)

        dialogo.open()
        create_tracked_task(ejecutar("abrir", tab), name="gui-copia-wb-abrir")

    with ui.element("div").style("margin-bottom:16px;"):
        ui.button("Preparar copia de perfil", on_click=abrir).props("outline no-caps color=amber-3")
