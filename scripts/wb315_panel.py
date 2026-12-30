"""Prepara e inicia el Panel de WB315 sobre una copia portable separada.

Ejecutar desde el checkout de Sky-Claw con python -B -m scripts.wb315_panel.
El instalador, el Panel y MO2 son tres lanzamientos explícitos del operador.
"""

from __future__ import annotations

import argparse
import configparser
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sky_claw.local.loot.masterlist_provision import MasterlistFetcher
    from sky_claw.local.mo2 import wb315_inicio as inicio


def _windows() -> bool:
    return sys.platform == "win32" and sys.maxsize > 2**32


def _ejecutar(lanzamiento: inicio.Lanzamiento) -> int:
    return subprocess.run(
        lanzamiento.comando, cwd=lanzamiento.directorio, env=lanzamiento.entorno, shell=False, check=False
    ).returncode


def _descarga() -> MasterlistFetcher:
    from sky_claw.app.security.network_gateway import NetworkGateway
    from sky_claw.local.loot.masterlist_provision import GatewayMasterlistFetcher

    return GatewayMasterlistFetcher(NetworkGateway())


def _opciones(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="accion", required=True)
    for accion, ayuda in (
        ("preparar", "Crear la sesión privada e instalar el puente sólo en la copia nueva."),
        ("panel", "Abrir el Panel de la sesión preparada."),
        ("mo2", "Abrir la copia de MO2 después del Panel."),
    ):
        p = sub.add_parser(accion, help=ayuda, allow_abbrev=False)
        p.add_argument("--copia", required=True, help="Carpeta exclusiva que contiene MO2, Skyrim SE y LOOT.")
        p.add_argument("--perfil", required=True, help="Nombre exacto del perfil guardado en la copia.")
        p.add_argument("--sky-claw", required=True, help="SkyClawApp.exe de esta revisión.")
        p.add_argument("--auxiliar", required=True, help="Directorio completo de SkyClawWB315LL.")
        if accion == "preparar":
            p.add_argument(
                "--confirmo-copia",
                action="store_true",
                required=True,
                help="Confirmo que esta copia es independiente y autorizo instalar el puente en ella.",
            )
            origen = p.add_mutually_exclusive_group(required=True)
            origen.add_argument("--listas", help="Carpeta de listas de LOOT provistas previamente por Sky-Claw.")
            origen.add_argument("--descargar-listas", action="store_true", help="Pedir sólo las dos listas oficiales.")
        if accion == "panel":
            p.add_argument("--navegador-manual", action="store_true", help="Abrir el navegador por separado.")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    # El paquete decide el aislamiento al importarse. La ayuda ni siquiera necesita importarlo.
    args = _opciones(argv)
    from sky_claw.app.security.path_validator import PathViolationError
    from sky_claw.local.loot.binary_version import LootBinaryVersionError
    from sky_claw.local.loot.masterlist_provision import LootMasterlistError
    from sky_claw.local.mo2 import wb315_inicio as inicio

    if not _windows():
        print("Se requiere Windows x64 para la sesión de WB315.", file=sys.stderr)
        return 2
    try:
        solicitud = inicio.Solicitud(args.copia, args.perfil, args.sky_claw, args.auxiliar)
        if args.accion == "preparar":
            inicio.preparar(
                solicitud,
                instalar=_ejecutar,
                listas=args.listas,
                descargar=_descarga() if args.descargar_listas else None,
            )
            print("Copia preparada. Abrí primero el Panel y después MO2 con los mismos argumentos.")
            print("Salida privada", Path(args.copia) / "WB315/salida")
            return 0
        return _ejecutar(inicio.abrir(solicitud, args.accion, manual=getattr(args, "navegador_manual", False)))
    except (
        OSError,
        ValueError,
        configparser.Error,
        LootMasterlistError,
        LootBinaryVersionError,
        PathViolationError,
    ) as exc:
        print(f"No se completó la operación de WB315. {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    os.environ["SKYCLAW_ISOLATED"] = "1"
    raise SystemExit(main())
