"""Diálogo por cliente para preparar una copia nueva sin cambiar la sesión actual."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from nicegui import ui

from sky_claw.app.gui.task_tracking import create_tracked_task

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from sky_claw.app.gui.controllers.copia_wb import Preparacion
    from sky_claw.local.mo2.wb315_preparacion import Plan

logger = logging.getLogger(__name__)


def boton_copia_wb(
    nueva: Callable[[], Preparacion],
    pestana: Callable[[], str | None],
    crear_dialogo: Callable[[str], ui.dialog],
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
        copia_lista: Path | None = None
        ocupado = False
        activo = True

        dialogo = crear_dialogo("Preparar copia de perfil").props("persistent")

        def al_cerrar(_: object = None) -> None:
            nonlocal activo, plan, copia_lista
            sesion.cancelar()
            plan = None
            copia_lista = None
            activo = False

        dialogo.on("hide", al_cerrar)

        def cerrar() -> None:
            if ocupado:
                return
            sesion.cancelar()
            dialogo.close()

        def alternar_alta() -> None:
            panel_alta.set_visibility(not panel_alta.visible)

        async def _recargar_listas(
            tab_id: str | None,
            *,
            preferir_origen: str | None = None,
            preferir_destino: str | None = None,
        ) -> None:
            opciones = await sesion.origenes(tab_id)
            destinos_ops = await sesion.destinos_disponibles(tab_id)
            sel_origen = preferir_origen if preferir_origen in opciones else (opciones[0] if opciones else None)
            sel_destino = (
                preferir_destino if preferir_destino in destinos_ops else (destinos_ops[0] if destinos_ops else None)
            )
            origen.set_options(list(opciones), value=sel_origen)
            destino.set_options(list(destinos_ops), value=sel_destino)
            perfil.set_options([], value=None)
            if sel_origen is None or not destinos_ops:
                aviso.set_text("Agregá una biblioteca MO2 y una carpeta de destino para continuar.")
                return
            perfiles = await sesion.perfiles(tab_id, sel_origen)
            if not perfiles:
                aviso.set_text("Este origen no tiene perfiles compatibles.")
                return
            perfil.set_options(list(perfiles), value=perfiles[0])
            aviso.set_text("Revisá la selección antes de preparar la copia.")

        async def ejecutar(accion: str, tab_id: str | None) -> None:
            nonlocal ocupado, plan, copia_lista
            if ocupado:
                return
            ocupado = True
            cancelar.disable()
            revisar.disable()
            aprobar.disable()
            abrir_copia.disable()
            btn_alta.disable()
            btn_reg_bib.disable()
            btn_reg_dest.disable()
            for campo in (origen, perfil, destino, bib_nombre, bib_ruta, dest_nombre, dest_ruta):
                campo.disable()
            try:
                if accion == "abrir":
                    cancelar.set_text("Cancelar")
                    campos.set_visibility(True)
                    revisar.set_visibility(True)
                    aprobar.set_visibility(False)
                    abrir_copia.set_visibility(False)
                    btn_alta.set_visibility(True)
                    resumen.set_text("")
                    aviso.set_text("Buscando colecciones compatibles…")
                    await _recargar_listas(tab_id)
                elif accion == "origen":
                    perfil.set_options([], value=None)
                    if not origen.value:
                        aviso.set_text("Seleccioná una biblioteca de origen.")
                        return
                    aviso.set_text("Leyendo perfiles…")
                    perfiles = await sesion.perfiles(tab_id, origen.value)
                    if not perfiles:
                        aviso.set_text("Este origen no tiene perfiles compatibles.")
                        return
                    perfil.set_options(list(perfiles), value=perfiles[0])
                    aviso.set_text("Revisá la selección antes de preparar la copia.")
                elif accion == "reg_bib":
                    aviso.set_text("Validando biblioteca MO2 (solo lectura)…")
                    etiqueta = await sesion.registrar_biblioteca(tab_id, bib_nombre.value or "", bib_ruta.value or "")
                    bib_nombre.value = ""
                    bib_ruta.value = ""
                    await _recargar_listas(tab_id, preferir_origen=etiqueta, preferir_destino=destino.value)
                    aviso.set_text(f"Biblioteca «{etiqueta}» registrada sin modificar el origen.")
                elif accion == "reg_dest":
                    aviso.set_text("Validando carpeta de destino…")
                    etiqueta = await sesion.registrar_destino(tab_id, dest_nombre.value or "", dest_ruta.value or "")
                    dest_nombre.value = ""
                    dest_ruta.value = ""
                    await _recargar_listas(tab_id, preferir_origen=origen.value, preferir_destino=etiqueta)
                    aviso.set_text(f"Destino «{etiqueta}» registrado.")
                elif accion == "revisar":
                    aviso.set_text("Comprobando el perfil y calculando el espacio necesario…")
                    plan = await sesion.revisar(tab_id, origen.value, perfil.value, destino.value)
                    campos.set_visibility(False)
                    panel_alta.set_visibility(False)
                    btn_alta.set_visibility(False)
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
                    copia_lista = raiz
                    resumen.set_text(str(raiz))
                    aviso.set_text("Copia preparada y verificada.")
                    abrir_copia.set_visibility(True)
                    abrir_copia.enable()
                    cancelar.set_text("Cerrar")
                elif accion == "abrir_sesion" and copia_lista is not None:
                    aviso.set_text("Iniciando la sesión aislada de la copia y cerrando esta ventana…")
                    await sesion.abrir_sesion(tab_id, copia_lista)
                    dialogo.close()
            except Exception as exc:
                if accion in ("reg_bib", "reg_dest"):
                    aviso.set_text(
                        str(exc) if isinstance(exc, ValueError) and str(exc) else "No se pudo registrar la ruta."
                    )
                else:
                    sesion.cancelar()
                    plan = None
                    copia_lista = None
                    logger.warning("No se confirmó la preparación de la copia WB (%s)", type(exc).__name__)
                    campos.set_visibility(False)
                    panel_alta.set_visibility(False)
                    btn_alta.set_visibility(False)
                    revisar.set_visibility(False)
                    aprobar.set_visibility(False)
                    abrir_copia.set_visibility(False)
                    cancelar.set_text("Cerrar")
                    aviso.set_text(
                        str(exc)
                        if isinstance(exc, ValueError) and str(exc)
                        else "No se pudo verificar la copia. Revisá el origen, el destino y el espacio disponible."
                    )
            finally:
                ocupado = False
                cancelar.enable()
                btn_alta.enable()
                btn_reg_bib.enable()
                btn_reg_dest.enable()
                if campos.visible:
                    for campo in (origen, perfil, destino, bib_nombre, bib_ruta, dest_nombre, dest_ruta):
                        campo.enable()
                    if perfil.value and destino.value:
                        revisar.enable()
                if abrir_copia.visible and copia_lista is not None:
                    abrir_copia.enable()

        def solicitar(accion: str) -> None:
            if ocupado:
                return
            if accion in ("origen", "revisar", "reg_bib", "reg_dest") and not campos.visible:
                return
            if accion == "aprobar" and (plan is None or not aprobar.visible):
                return
            if accion == "abrir_sesion" and (copia_lista is None or not abrir_copia.visible):
                return
            create_tracked_task(ejecutar(accion, pestana()), name="gui-copia-wb-" + accion)

        with (
            dialogo,
            ui.element("div")
            .classes("sc-placa sc-placa--modal")
            .style(
                "width:min(600px, 92vw); max-width:none; padding:22px 24px; color:#e8e2d4;"
                "display:flex; flex-direction:column; gap:16px;"
            ),
        ):
            ui.label("Copia de perfil · Wrye Bash").classes("sc-seccion-titulo")
            ui.label(
                "Se crea una copia nueva sin historial. La sesión actual no cambia. Construir el parche requiere otra aprobación. Esta operación no inicia programas ni activa parches."
            )
            with ui.column().classes("w-full") as campos:
                origen = (
                    ui.select([], label="Origen", on_change=lambda _: solicitar("origen"))
                    .props("outlined dark dense")
                    .classes("sc-campo w-full")
                )
                perfil = ui.select([], label="Perfil").props("outlined dark dense").classes("sc-campo w-full")
                destino = ui.select([], label="Destino").props("outlined dark dense").classes("sc-campo w-full")
            btn_alta = (
                ui.button("Agregar biblioteca o destino", on_click=alternar_alta)
                .classes("sc-btn sc-btn--ghost")
                .props("flat no-caps color=sc-tema text-color=sc-tema")
                .style("align-self:flex-start;")
            )
            with ui.column().classes("w-full") as panel_alta:
                bib_nombre = (
                    ui.input(label="Nombre de biblioteca").props("outlined dark dense").classes("sc-campo w-full")
                )
                bib_ruta = (
                    ui.input(label="Ruta de biblioteca MO2").props("outlined dark dense").classes("sc-campo w-full")
                )
                btn_reg_bib = (
                    ui.button("Agregar biblioteca", on_click=lambda: solicitar("reg_bib"))
                    .classes("sc-btn sc-btn--ghost")
                    .props("flat no-caps color=sc-tema text-color=sc-tema")
                )
                dest_nombre = (
                    ui.input(label="Nombre de destino").props("outlined dark dense").classes("sc-campo w-full")
                )
                dest_ruta = (
                    ui.input(label="Ruta de carpeta destino").props("outlined dark dense").classes("sc-campo w-full")
                )
                btn_reg_dest = (
                    ui.button("Agregar destino", on_click=lambda: solicitar("reg_dest"))
                    .classes("sc-btn sc-btn--ghost")
                    .props("flat no-caps color=sc-tema text-color=sc-tema")
                )
            panel_alta.set_visibility(False)
            resumen = ui.label().style("white-space:pre-wrap; overflow-wrap:anywhere; max-width:100%;")
            aviso = ui.label().props("role=status").style("color:#f0d9a8; overflow-wrap:anywhere; max-width:100%;")
            with ui.row().classes("w-full justify-end"):
                cancelar = (
                    ui.button("Cancelar", on_click=cerrar)
                    .classes("sc-btn sc-btn--ghost")
                    .props("flat no-caps color=sc-tema text-color=sc-tema")
                )
                revisar = (
                    ui.button("Revisar copia", on_click=lambda: solicitar("revisar"))
                    .classes("sc-btn sc-btn--gold")
                    .props("flat no-caps color=sc-tema text-color=sc-tema")
                )
                aprobar = (
                    ui.button("Aprobar copia", on_click=lambda: solicitar("aprobar"))
                    .classes("sc-btn sc-btn--gold")
                    .props("flat no-caps color=sc-tema text-color=sc-tema")
                )
                aprobar.set_visibility(False)
                abrir_copia = (
                    ui.button("Abrir sesión de la copia", on_click=lambda: solicitar("abrir_sesion"))
                    .classes("sc-btn sc-btn--gold")
                    .props("flat no-caps color=sc-tema text-color=sc-tema")
                )
                abrir_copia.set_visibility(False)

        dialogo.open()
        create_tracked_task(ejecutar("abrir", tab), name="gui-copia-wb-abrir")

    with ui.element("div").style("margin-bottom:16px;"):
        ui.button("Preparar copia de perfil", on_click=abrir).classes("sc-btn sc-btn--ghost").props(
            "flat no-caps color=sc-tema text-color=sc-tema"
        )
