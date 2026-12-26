"""Portabilidad de WB315 para una copia física dedicada. GPL-3.0-or-later.

Edición G58 del 24-12-2026. Sin raíces exclusivas de laboratorio: valida la
estructura canónica auto-anclada, UUID v4, portable.json, ausencia de Steam y
el propio ejecutable congelado dentro del paquete de la misma copia.
"""
from pathlib import Path
import json
import os
import re
import sys
import stat
import uuid

from ll315.safety import regular

EDICION = "wb315-perfiles-v2"
_CARPETAS_SISTEMA = frozenset({"windows", "program files", "program files (x86)", "programdata", "system volume information", "$recycle.bin"})


def _no_sistema(path):
    partes = [p.lower() for p in path.parts[1:]]
    if not partes or partes[0] in _CARPETAS_SISTEMA:
        raise ValueError("destino en raíz de unidad o carpeta del sistema")
    if any(":" in p or p in {".", ".."} or p.endswith((".", " ")) for p in partes):
        raise ValueError("segmento de ruta no canónico")


def ubicacion(path, tipo):
    if not isinstance(path, Path):
        path = Path(path)
    if not path.is_absolute() or ".." in path.parts or ":" in str(path)[2:]:
        raise ValueError("destino no absoluto o no canónico")
    if tipo == "run":
        if len(path.parts) < 6 or path.parts[-3] != "runs" or path.parts[-1] != "snapshot":
            raise ValueError("directorio de ejecución ajeno")
        root = path.parents[2]
        ident = path.parts[-2]
    elif tipo == "overwrite":
        if len(path.parts) < 7 or path.parts[-4] != "runs" or path.parts[-2:] != ("snapshot", "out"):
            raise ValueError("salida ajena a la copia")
        root = path.parents[3]
        ident = path.parts[-3]
    else:
        raise ValueError("destino no reconocido")
    _no_sistema(root.parent)
    if not root.name.startswith("wb315-"):
        raise ValueError("nombre de copia no canónico")
    parsed = uuid.UUID(ident)
    if str(parsed) != ident or parsed.version != 4:
        raise ValueError("identificador no canónico")
    if root.name != "wb315-" + ident:
        raise ValueError("identidad de la copia distinta de la instancia")
    return root, ident


def pareja(run, output, ident, profile):
    root, esperado = ubicacion(run, "run")
    if (root, esperado) != ubicacion(output, "overwrite") or esperado != ident:
        raise ValueError("otra instancia")
    # El nombre es identidad de la copia. No forma parte de la ruta de salida.
    if (
        not isinstance(profile, str)
        or not 1 <= len(profile) <= 240
        or profile != profile.strip()
        or profile.endswith(".")
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', profile)
        or re.fullmatch(
            r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])",
            profile.split(".", 1)[0].rstrip().upper(),
        )
    ):
        raise ValueError("perfil no canónico")


def _exigir_portable_json(root, ident):
    pj = root / "portable.json"
    regular(pj)
    info = pj.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 16384:
        raise ValueError("falta portable.json regular")
    datos = json.loads(pj.read_text(encoding="utf-8"))
    if (
        not isinstance(datos, dict)
        or datos.get("run_id") != ident
        or datos.get("edition") != EDICION
        or not isinstance(datos.get("manifest_sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", datos["manifest_sha256"])
    ):
        raise ValueError("portable.json ajeno a esta copia o edición")


def comprobar(path, tipo):
    root, ident = ubicacion(path, tipo)
    regular(path)
    for part in (path, *path.parents):
        if part.exists() and part.is_file() and part.stat().st_nlink != 1:
            raise ValueError("enlace duro")
    if not path.is_dir() or path.resolve() != path:
        raise ValueError("carpeta ausente o redirigida")
    _exigir_portable_json(root, ident)
    imagen = root / "candidate/gpl/SkyClawWB315LL/SkyClawWB315LL.exe"
    regular(imagen)
    if not getattr(sys, "frozen", False) or Path(sys.executable) != imagen or imagen.stat().st_nlink != 1:
        raise ValueError("se exige el auxiliar congelado de esta misma instalación")
    game = root / "runs" / ident / "snapshot/game"
    regular(game)
    if not game.is_dir() or any(os.path.lexists(game / x) for x in ("steam_api.dll", "steam_api64.dll")):
        raise ValueError("se exige copia sin Steam")
    portable = root / "instances" / ident / "mo2/portable.txt"
    regular(portable)
    info = portable.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("se exige MO2 portable")
    return path
