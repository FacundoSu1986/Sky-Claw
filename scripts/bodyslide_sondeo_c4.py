"""Sondeo C4 de BodySlide (brief §13.2): dónde quedan físicamente sus archivos bajo USVFS.

Responde la pregunta que D3 y D4 dan por sentada: cuando MO2 lanza BodySlide, ¿en qué carpeta
física quedan ``Config.xml``, ``BodySlide.xml``, ``BuildSelection.xml`` y ``Log_BS.txt``
después de que BodySlide los lee y escribe? ¿Y adónde van las mallas si el overwrite se fuerza a
un mod scratch?

Uso, en el rig y con MO2 **cerrado** (el script no lanza nada ni escribe salvo su JSON)::

    python -I scripts/bodyslide_sondeo_c4.py captura --mo2 G:/SkyClaw_Rigs/BodySlide_Rig/mo2 \
        --mod-bodyslide "BodySlide and Outfit Studio" --mod-scratch "Sky-Claw BodySlide Scratch" \
        --salida corrida1_antes.json
    # ... abrir MO2, correr BodySlide, cerrar MO2 ...
    python -I scripts/bodyslide_sondeo_c4.py captura ... --salida corrida1_despues.json
    python -I scripts/bodyslide_sondeo_c4.py comparar corrida1_antes.json corrida1_despues.json \
        --salida corrida1_cambios.json

Solo usa la biblioteca estándar: corre con ``python -I`` sin instalar el proyecto. Una salida
que ya existe no se pisa (es evidencia).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import sys
from collections.abc import Sequence
from typing import Any

#: Los tres archivos que journalea Sky-Claw más el log que BodySlide escribe en cada corrida.
ARCHIVOS: tuple[str, ...] = ("Config.xml", "BodySlide.xml", "BuildSelection.xml", "Log_BS.txt")
SUBCARPETA = pathlib.PurePosixPath("CalienteTools/BodySlide")
EXTENSIONES_DE_MALLA = (".nif", ".tri")
_BLOQUE = 1024 * 1024


class SondeoError(Exception):
    """El sondeo no se puede tomar: no se escribió nada."""


def _sha256(ruta: pathlib.Path) -> str:
    hasher = hashlib.sha256()
    with ruta.open("rb") as archivo:
        while bloque := archivo.read(_BLOQUE):
            hasher.update(bloque)
    return hasher.hexdigest()


def _estado(ruta: pathlib.Path) -> dict[str, Any]:
    if not ruta.is_file():
        return {"existe": False, "sha256": None, "bytes": None}
    return {"existe": True, "sha256": _sha256(ruta), "bytes": ruta.stat().st_size}


def _capa(raiz: pathlib.Path) -> dict[str, dict[str, Any]]:
    carpeta = raiz / SUBCARPETA
    return {nombre: _estado(carpeta / nombre) for nombre in ARCHIVOS}


def _mallas(raiz: pathlib.Path) -> list[str]:
    if not raiz.is_dir():
        return []
    return sorted(
        ruta.relative_to(raiz).as_posix()
        for ruta in raiz.rglob("*")
        if ruta.is_file() and ruta.suffix.casefold() in EXTENSIONES_DE_MALLA
    )


def _inventario(raiz: pathlib.Path) -> dict[str, str]:
    """Todo archivo de la capa con su hash: BodySlide puede escribir fuera de su subcarpeta (review #1051)."""
    if not raiz.is_dir():
        return {}
    return {ruta.relative_to(raiz).as_posix(): _sha256(ruta) for ruta in sorted(raiz.rglob("*")) if ruta.is_file()}


def capturar(
    mo2: pathlib.Path, *, mod_bodyslide: str, mod_scratch: str, staging: pathlib.Path | None = None
) -> dict[str, Any]:
    """Foto de los archivos de BodySlide en cada capa candidata y de las mallas fuera de lugar.

    Raises:
        SondeoError: falta la carpeta de MO2, su ``mods/`` o el mod de BodySlide.
    """
    mods = mo2 / "mods"
    if not mods.is_dir():
        raise SondeoError(f"la carpeta de mods de MO2 no existe: '{mods}'")
    if not (mods / mod_bodyslide).is_dir():
        raise SondeoError(f"el mod de BodySlide no existe: '{mods / mod_bodyslide}'")
    overwrite = mo2 / "overwrite"
    scratch = mods / mod_scratch
    otros: dict[str, dict[str, str]] = {}
    for mod in sorted(p for p in mods.iterdir() if p.is_dir() and p.name not in {mod_bodyslide, mod_scratch}):
        aportados = {
            nombre: _sha256(mod / SUBCARPETA / nombre) for nombre in ARCHIVOS if (mod / SUBCARPETA / nombre).is_file()
        }
        if aportados:
            otros[mod.name] = aportados
    mallas = {"overwrite": _mallas(overwrite), "scratch": _mallas(scratch)}
    if staging is not None:
        mallas["staging"] = _mallas(staging)
    return {
        "archivos": list(ARCHIVOS),
        "capas": {
            "mod_bodyslide": _capa(mods / mod_bodyslide),
            "overwrite": _capa(overwrite),
            "scratch": _capa(scratch),
        },
        "otros_mods": otros,
        "inventario": {
            "mod_bodyslide": _inventario(mods / mod_bodyslide),
            "overwrite": _inventario(overwrite),
            "scratch": _inventario(scratch),
        },
        "mallas": mallas,
    }


def _cambio(antes: dict[str, Any], despues: dict[str, Any]) -> str | None:
    if antes["existe"] and not despues["existe"]:
        return "borrado"
    if not antes["existe"] and despues["existe"]:
        return "creado"
    if antes["existe"] and antes["sha256"] != despues["sha256"]:
        return "modificado"
    return None


def _comparar_otros_mods(antes: dict[str, Any], despues: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Cambios en mods ajenos: la condición de la regla de parada del preregistro (review Codex #1051)."""
    cambios: dict[str, dict[str, str]] = {}
    for mod in sorted(set(antes["otros_mods"]) | set(despues["otros_mods"])):
        previos = antes["otros_mods"].get(mod, {})
        actuales = despues["otros_mods"].get(mod, {})
        for nombre in ARCHIVOS:
            if nombre in previos and nombre not in actuales:
                cambio = "borrado"
            elif nombre not in previos and nombre in actuales:
                cambio = "creado"
            elif nombre in previos and previos[nombre] != actuales[nombre]:
                cambio = "modificado"
            else:
                continue
            cambios.setdefault(mod, {})[nombre] = cambio
    return cambios


def comparar(antes: dict[str, Any], despues: dict[str, Any]) -> dict[str, Any]:
    """Qué archivo cambió en qué capa, y qué mallas aparecieron en el overwrite o el scratch."""
    archivos: dict[str, dict[str, str]] = {}
    for capa, estados in despues["capas"].items():
        for nombre, estado in estados.items():
            cambio = _cambio(antes["capas"][capa][nombre], estado)
            if cambio is not None:
                archivos.setdefault(capa, {})[nombre] = cambio
    mallas = {
        capa: sorted(set(despues["mallas"][capa]) - set(antes["mallas"].get(capa, [])))
        for capa in despues["mallas"]
        if capa in antes["mallas"]
    }
    inventario: dict[str, dict[str, str]] = {}
    for capa, actuales in despues["inventario"].items():
        previos = antes["inventario"].get(capa, {})
        for ruta in sorted(set(previos) | set(actuales)):
            if ruta not in actuales:
                inventario.setdefault(capa, {})[ruta] = "borrado"
            elif ruta not in previos:
                inventario.setdefault(capa, {})[ruta] = "creado"
            elif previos[ruta] != actuales[ruta]:
                inventario.setdefault(capa, {})[ruta] = "modificado"
    return {
        "archivos": archivos,
        "otros_mods": _comparar_otros_mods(antes, despues),
        "inventario": inventario,
        "mallas_nuevas": mallas,
    }


def _escribir(salida: pathlib.Path, datos: dict[str, Any]) -> None:
    try:
        with salida.open("x", encoding="utf-8") as archivo:
            json.dump(datos, archivo, ensure_ascii=False, indent=2, sort_keys=True)
            archivo.write("\n")
    except FileExistsError as exc:
        raise SondeoError(f"la salida ya existe y es evidencia, no se pisa: '{salida}'") from exc


def _leer(ruta: pathlib.Path) -> dict[str, Any]:
    datos: dict[str, Any] = json.loads(ruta.read_text(encoding="utf-8"))
    return datos


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="accion", required=True)
    captura = sub.add_parser("captura", help="foto de los archivos de BodySlide en cada capa")
    captura.add_argument("--mo2", type=pathlib.Path, required=True, help="carpeta raíz de MO2 portable del rig")
    captura.add_argument("--mod-bodyslide", required=True, help="nombre del mod que instala BodySlide")
    captura.add_argument("--mod-scratch", required=True, help="nombre del mod scratch")
    captura.add_argument("--staging", type=pathlib.Path, help="carpeta del -t de la corrida (lista sus mallas)")
    captura.add_argument("--salida", type=pathlib.Path, required=True)
    comparacion = sub.add_parser("comparar", help="diferencias entre dos capturas")
    comparacion.add_argument("antes", type=pathlib.Path)
    comparacion.add_argument("despues", type=pathlib.Path)
    comparacion.add_argument("--salida", type=pathlib.Path, required=True)
    args = parser.parse_args(argv)
    if args.accion == "captura":
        datos = capturar(args.mo2, mod_bodyslide=args.mod_bodyslide, mod_scratch=args.mod_scratch, staging=args.staging)
    else:
        datos = comparar(_leer(args.antes), _leer(args.despues))
    _escribir(args.salida, datos)
    print(json.dumps(datos, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SondeoError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
