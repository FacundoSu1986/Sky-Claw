"""Consola local de xEdit Bridge 1.6. Uso: python -m sky_claw.xedit_bridge --help.

Solo para el operador. El agente y el dispatcher no tienen una herramienta de consola.
Las rutas relativas de las opciones se interpretan desde la raíz del bridge.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from sky_claw.local.tools.xedit_bridge_client import BridgeError, InstalacionBridge, ejecutar_consola


def main() -> int:
    raiz = Path(os.environ.get("XEDIT_BRIDGE_ROOT", "").strip())
    if not raiz.is_absolute() or not (raiz / "bridge.py").is_file():
        print("Definí XEDIT_BRIDGE_ROOT con la ruta absoluta del bridge 1.6 que contiene bridge.py.", file=sys.stderr)
        return 2
    args = sys.argv[1:] or ["--help"]
    try:
        if args[0] == "setup" and not (raiz / "config.json").exists():
            if getattr(sys, "frozen", False):
                raise BridgeError("Ejecutá la preparación inicial desde Python, con -m sky_claw.xedit_bridge setup")
            instalacion = InstalacionBridge(Path(sys.executable), raiz.resolve())
        else:
            instalacion = InstalacionBridge.desde_raiz(raiz.resolve())
        return asyncio.run(ejecutar_consola(instalacion, args))
    except (OSError, ValueError, BridgeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
