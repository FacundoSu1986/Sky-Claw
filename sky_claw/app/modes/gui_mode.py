"""GUI mode entry point — boots the NiceGUI Forge interface."""

from __future__ import annotations

import argparse
import logging

from sky_claw.app.gui._bootloader import (
    _gui_logic_loop,
    _gui_mod_update_loop,
    run_nicegui,
)
from sky_claw.config import gui_sin_navegador

__all__ = ["_gui_logic_loop", "_gui_mod_update_loop", "run_gui_mode"]

logger = logging.getLogger(__name__)


def run_gui_mode(args: argparse.Namespace) -> None:
    wait_pid = getattr(args, "wait_pid", None)
    if isinstance(wait_pid, int) and wait_pid > 0:
        from sky_claw.local.mo2.wb315_sesion import esperar_salida_padre

        logger.info("Traspaso de sesión: esperando cierre del proceso padre %d y puertos libres.", wait_pid)
        esperar_salida_padre(wait_pid)

    # exit_on_last_client: el .exe se compila con console=False y la ventana es otro
    # proceso (Edge, Chrome o el navegador por defecto), así que cerrarla no le
    # manda NADA a éste. Sin el watchdog, app.on_shutdown nunca corre y el
    # proceso queda vivo reteniendo 8080/8765 → WinError 10048 al reabrir.
    #
    # Rig MVP 2026-12-07 (P7, P8): con SKY_CLAW_GUI_NO_BROWSER=1 no hay ventana propia que cerrar, así que tampoco
    # hay watchdog: lo apagaba a los 90 s o tras una consulta HTTP de un agente. El proceso lo cierra quien lo lanzó.
    sin_navegador = gui_sin_navegador()
    if sin_navegador:
        logger.warning(
            "SKY_CLAW_GUI_NO_BROWSER=1: no se abre la ventana ni se arma el watchdog de cierre. "
            "Abrí http://localhost:8080 a mano; el proceso lo cierra quien lo lanzó."
        )
    run_nicegui(args, port=8080, title="Sky-Claw", show=not sin_navegador, exit_on_last_client=not sin_navegador)
