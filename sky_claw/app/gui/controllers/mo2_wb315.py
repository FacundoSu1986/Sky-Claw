"""El Panel privado de una copia de WB315: sus Ajustes y «Abrir MO2 de esta copia».

El puente se conecta con el Panel que ya está abierto, así que el organizador se abre después y desde acá. No usa el
MO2 habitual de la persona ni su configuración.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sky_claw.app.gui.controllers.ritual_runner import (
    STORE_KEY_RITUAL_FEEDBACK,
    soltar_single_flight_de_rituales,
    tomar_single_flight_de_rituales,
)
from sky_claw.local.mo2 import wb315_apertura as apertura
from sky_claw.local.mo2.vfs_broker import VfsBrokerError
from sky_claw.local.mo2.wb315_asistente import explicar
from sky_claw.local.mo2.wb315_transaction import fenced_io

if TYPE_CHECKING:
    from sky_claw.app.gui.state.reactive_store import ReactiveStore

logger = logging.getLogger(__name__)

_ESPERA_DEL_PUENTE = 0.2


def copia_de_este_panel(app_context: Any) -> Path | None:
    """La copia que atiende este Panel. ``None`` en el Panel habitual y en las copias armadas con otra receta."""
    organizador = getattr(app_context, "mo2_install_dir", None)
    if getattr(app_context, "auxiliar_lectura_wb315", None) is None or not isinstance(organizador, Path):
        return None
    copia = organizador.parent
    return copia if organizador.name == "MO2" and (copia / "WB315/sesion.json").is_file() else None


def ajustes_de_este_panel(app_context: Any, config: Path) -> Path:
    """Dónde leen y guardan los Ajustes. En una copia es un archivo que vale hasta cerrar su Panel.

    El comprobante acredita ``config`` y activar un parche exige que no haya cambiado, ni siquiera el tema.
    """
    if copia_de_este_panel(app_context) is None:
        return config
    propio = config.with_name("config.sesion.toml")
    propio.write_bytes(config.read_bytes())
    return propio


async def _puente_conectado(broker: Any) -> bool:
    if broker is None:
        return False
    try:
        await broker.wait_until_ready(timeout=_ESPERA_DEL_PUENTE)
    except VfsBrokerError:
        return False
    return True


async def abrir_mo2(app_context: Any, store: ReactiveStore) -> None:
    def avisar(texto: str, tipo: str) -> None:
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": texto, "type": tipo})

    if (copia := copia_de_este_panel(app_context)) is None:
        avisar("Este Panel no pertenece a una copia de WB315.", "warning")
        return
    if not tomar_single_flight_de_rituales(store, "abrir_mo2_wb315"):
        avisar("Hay otra operación en curso. Esperá a que termine.", "warning")
        return
    try:
        if await _puente_conectado(app_context.vfs_broker):
            avisar("El MO2 de esta copia ya está abierto. Si no lo ves, buscalo en la barra de tareas.", "info")
            return
        avisar("Comprobando la copia para abrir su MO2. Puede tardar unos minutos.", "info")
        await fenced_io(apertura.abrir_mo2, copia, app_context.mo2_profile, app_context.auxiliar_lectura_wb315)
    except Exception as exc:
        logger.warning("No se abrió el MO2 de la copia (%s)", type(exc).__name__, exc_info=True)
        avisar(f"No se abrió MO2. {explicar(exc)}", "negative")
    else:
        avisar(
            "El MO2 de esta copia se está abriendo. Si no lo ves, buscalo en la barra de tareas. Esperá a que cargue tu "
            "perfil antes de ordenar con LOOT. Si aparece el de siempre, cerralo y volvé a intentar.",
            "positive",
        )
    finally:
        soltar_single_flight_de_rituales(store)
