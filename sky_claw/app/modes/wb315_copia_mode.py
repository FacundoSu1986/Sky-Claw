"""``--mode wb315-copia``: el Sky-Claw que preparó una copia la abre cuando se lo pide el asistente.

Comprueba la copia entera, contesta en el archivo indicado y, si le pidieron el Panel, sigue en este mismo proceso como
la sesión privada. ``wb315_apertura`` describe el contrato y espera la respuesta.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import TYPE_CHECKING

from sky_claw.local.mo2 import wb315_inicio as inicio
from sky_claw.local.mo2 import wb315_perfil as perfiles
from sky_claw.local.mo2 import wb315_salida as salida
from sky_claw.local.mo2.wb315_apertura import Respuesta, publicar
from sky_claw.local.mo2.wb315_asistente import explicar
from sky_claw.local.mo2.wb315_recuperacion import reconciliar

if TYPE_CHECKING:
    from argparse import Namespace
    from pathlib import Path

logger = logging.getLogger(__name__)


def _solo_falta_completar(s: inicio.Solicitud, copia: Path) -> bool:
    """MO2 confirmó una activación, faltó registrarla y todo lo demás sigue igual."""
    try:
        clave = salida.clave_de(perfiles.carpeta(copia / "MO2", s.perfil), copia / "Skyrim SE")
        if salida.almacen_copia(copia / "MO2").pendiente_wb315(clave) is None:
            return False
        inicio.comprobar_sesion(s, reconciliar=True)
    except Exception:
        return False
    return True


def run_copia(args: Namespace) -> list[str] | None:
    """Devuelve los argumentos con los que este proceso sigue como GUI, o ``None`` si ya terminó."""
    copia, archivo = args.mo2_root.parent, args.wb315_resultado
    if args.command not in {"panel", "reconciliar"} or args.wb315_lectura is None:
        raise ValueError("wb315-copia requiere «panel» o «reconciliar» y --wb315-lectura.")
    if archivo is None or archivo.parent != copia / "WB315/control/temp":
        raise ValueError("wb315-copia sólo contesta en la carpeta privada de su copia.")
    solicitud = inicio.Solicitud(str(copia), args.profile, sys.executable, str(args.wb315_lectura[0]))
    sesion_gui = None
    try:
        inicio.exigir_proceso_privado(copia, args.profile)
        inicio.reponer_configuracion(solicitud)
        if args.command == "reconciliar":
            asyncio.run(reconciliar(solicitud))
        else:
            sesion_gui = list(inicio.abrir(solicitud, "panel").comando[1:])
            if args.wait_pid is not None:
                sesion_gui += ["--wait-pid", str(args.wait_pid)]
    except Exception as exc:
        logger.warning("La copia de WB315 no se pudo abrir", exc_info=True)
        publicar(archivo, Respuesta(False, explicar(exc), _solo_falta_completar(solicitud, copia)))
        raise SystemExit(1) from None
    publicar(archivo, Respuesta(True))
    return sesion_gui
