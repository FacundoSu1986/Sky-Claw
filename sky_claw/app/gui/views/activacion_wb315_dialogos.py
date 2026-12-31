"""Diálogos privados de WB315. Los datos sólo se renderizan como texto en la conexión dueña."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

from nicegui import ui

from sky_claw.app.gui.views.forge_dashboard import _TARJETA_MODAL, _dialogo_fuera_de_paneles

if TYPE_CHECKING:
    from sky_claw.app.gui.controllers.activacion_wb315_panel import Ventana
    from sky_claw.local.mo2.wb315_activacion import VistaPrevia


def _dato(etiqueta: str, valor: object) -> None:
    with ui.column().classes("gap-0 w-full"):
        ui.label(etiqueta).classes("text-caption text-grey-5")
        ui.label(str(valor)).classes("text-body2 w-full").style("overflow-wrap:anywhere")


async def confirmar(vista: VistaPrevia, ventana: Ventana) -> bool:
    if not ventana.has_socket_connection:
        return False
    with ventana.cliente:
        with (
            _dialogo_fuera_de_paneles("Activar Bashed Patch") as dialogo,
            ui.column().classes(_TARJETA_MODAL).style("width:620px; max-width:92vw; padding:22px 24px; gap:8px;"),
        ):
            ui.label("Activar Bashed Patch").classes("text-h6")
            ui.label(
                "El cálculo ya terminó y el parche está inactivo. Esta autorización sólo vale para esta copia y esta corrida."
            ).classes("text-body2")
            _dato("Copia portable", vista.copia)
            _dato("Perfil de MO2", vista.perfil)
            _dato("Corrida de WB315", vista.corrida)
            _dato("SHA-256 verificado", vista.sha256)
            _dato("Destino administrado", vista.destino)
            ui.label(
                f"Se creará y habilitará el mod {vista.destino.parent.name}. MO2 activará {vista.destino.name} al final del orden, después de {vista.ultimo}. Se conservará el orden de las demás entradas y el archivo privado."
            )
            ui.label(
                "Se guardará un respaldo. Synthesis y Skyrim permanecerán cerrados. Si vence el plazo de tres minutos, volvé a verificar."
            ).classes("text-caption")

            def aceptar() -> None:
                dialogo.submit(ui.context.client is ventana.cliente and ventana.has_socket_connection)

            with ui.row().classes("justify-end w-full"):
                ui.button("Cancelar", on_click=lambda: dialogo.submit(False)).props(
                    "flat no-caps autofocus color=sc-tema text-color=sc-tema"
                ).classes("sc-btn sc-btn--ghost")
                ui.button("Activar Bashed Patch", on_click=aceptar).props(
                    "no-caps color=sc-tema text-color=sc-tema"
                ).classes("sc-btn sc-btn--gold")
        try:
            async with asyncio.timeout(max(0, vista.vence - time.monotonic())):
                return (await dialogo) is True and ventana.has_socket_connection
        except TimeoutError:
            return False
        finally:
            if not dialogo.is_deleted and dialogo.value:
                dialogo.close()


def mostrar_control(ventana: Ventana, activa: dict[str, Any], entrada: dict[str, Any]) -> None:
    with ventana.cliente:
        with (
            _dialogo_fuera_de_paneles("Comprobación del Bashed Patch") as dialogo,
            ui.column().classes(_TARJETA_MODAL).style("width:620px; max-width:92vw; padding:22px 24px; gap:8px;"),
        ):
            ui.label("Comprobación del Bashed Patch").classes("text-h6")
            ui.label(activa["message"])
            if activa.get("success") is True:
                _dato("Perfil", activa["perfil"])
                _dato("Corrida", activa["run_id"])
                _dato("Archivo efectivo en MO2", activa["ganador"])
                _dato("SHA-256", activa["sha256"])
                _dato("Generación del recibo", activa["generacion"])
                _dato(
                    "Transacciones de LOOT, cálculo y activación",
                    f"{activa['tx_loot']} · {activa['tx_calculo']} · {activa['tx_activacion']}",
                )
                _dato("Etapa 5 · LOOT", activa["etapa5"])
                if activa["salidas"]:
                    _dato("Salidas de etapas siguientes reconocidas", ", ".join(activa["salidas"]))
                if activa["pendientes"]:
                    ui.label(
                        f"La lista de MO2 está desactualizada para {', '.join(activa['pendientes'])}. "
                        "Pulsá F5 en MO2. Si aparece sin marcar, marcalo. Después volvé a comprobar."
                    )
            if entrada:
                _dato("Etapa 6 · Entrada de Synthesis", entrada.get("etapa6", "Sin verificar"))
                if entrada.get("success") is True:
                    _dato(
                        "Perfil y grupos de Synthesis",
                        entrada["perfil_synthesis"] + " · " + ", ".join(entrada["grupos"]),
                    )
                ui.label(entrada["message"])
                if "ejecutable_disponible" in entrada:
                    ui.label(
                        "Ejecutable de Synthesis localizado."
                        if entrada["ejecutable_disponible"]
                        else "Ejecutable de Synthesis sin configurar o ausente."
                    )
            ui.label("Sólo lectura. No se ejecutó Synthesis.").classes("text-caption")
            ui.button("Cerrar", on_click=dialogo.close).props("no-caps color=sc-tema text-color=sc-tema").classes(
                "sc-btn sc-btn--ghost"
            )
        dialogo.open()
