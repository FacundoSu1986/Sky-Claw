"""Copia de las entradas efectivas de WB. MO2 y el controlador deben coincidir."""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sky_claw.local.mo2 import wb315_lista_ampliada as ampliada
from sky_claw.local.mo2.ganadores import _exigir_enabled
from sky_claw.local.mo2.vfs_attestation import read_enabled_mods
from sky_claw.local.mo2.wb315_lista_representativa import ListaSellada
from sky_claw.local.mo2.wb315_transaction import inventory
from sky_claw.local.mo2.wrye_bash_contract import _path, same_json
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME as PATCH_NAME


@dataclass(frozen=True, slots=True)
class Entrada:
    archivo: Path
    ruta: str
    sha256: str


def prioridad(mo: Path, lista: ListaSellada) -> str:
    perfil = mo / "profiles/WB315RC"

    def filas(ruta: str) -> tuple[str, ...]:
        texto = _path(perfil / ruta).read_text("utf-8-sig")
        return tuple(f for f in texto.splitlines() if f and not f.startswith("#"))

    if filas("loadorder.txt") != lista.orden or filas("plugins.txt") not in (lista.plugins(True), lista.plugins(False)):
        raise ValueError("orden, activación o testigo divergentes")
    activos = tuple(read_enabled_mods(_path(perfil / "modlist.txt")))
    for indice, esperado in ((1, "original"), (2, "prioridad")):
        mods = lista.mods[:indice] + ("RC6 G54 - Prioridad",) + lista.mods[indice:]
        if activos == mods and ampliada.filas_de_mods_validas(filas("modlist.txt"), mods=mods):
            return esperado
    raise ValueError("prioridad ajena a las dos variantes de la lista")


def habilitados(mo: Path, perfil: str) -> tuple[str, ...]:
    from sky_claw.local.mo2.wb315_perfil import carpeta

    return _exigir_enabled(read_enabled_mods(_path(carpeta(mo, perfil) / "modlist.txt")))


def resolver(
    mo: Path,
    data: Path,
    *,
    entregado: str | None = None,
    perfil: str = "WB315RC",
    solo_wb315: bool = False,
    inis_juego: Sequence[Path] = (),
) -> dict[str, Entrada]:
    """Incluye Data físico y las capas activas, de menor a mayor prioridad.

    Con ``solo_wb315=True`` delega a ``wb315_recursos`` para seleccionar solo
    plugins raíz, tablas ``Strings/``, ``<plugin>.ini`` y BSAs requeridos.
    """
    enabled = habilitados(mo, perfil)
    if inventory(mo / "overwrite") != ({} if entregado is None else {PATCH_NAME: entregado}):
        raise ValueError("Overwrite ocupado")
    mods_dir = mo / "mods"
    if solo_wb315:
        from sky_claw.local.mo2.wb315_recursos import seleccionar_recursos_wb315

        capas = [(nombre, mods_dir / nombre) for nombre in enabled]
        return seleccionar_recursos_wb315(data, capas, bsas_ini_paths=inis_juego).ganadores
    archivos: dict[str, Entrada] = {}
    for origen in (data, *(mods_dir / nombre for nombre in enabled)):
        capa: set[str] = set()
        for ruta, huella in inventory(origen, include_directories=False).items():
            if any(parte.lower().endswith(".mohidden") for parte in ruta.split("/")):
                continue
            if origen != data and ruta.lower() == "meta.ini":
                continue
            clave = ruta.lower()
            if clave in capa or clave == PATCH_NAME.lower() or not ruta:
                raise ValueError("entrada ambigua o parche anterior en la vista")
            capa.add(clave)
            archivos[clave] = Entrada(origen / ruta, ruta, huella)
    return archivos


def contrastar(
    fuentes: dict[str, Entrada],
    vista: dict[str, Any],
    activos: list[str],
    testigo: str | tuple[str, ...],
    *,
    perfil: str = "WB315RC",
) -> None:
    """Compara la vista del organizador, la del perfil y el orden confirmado por LOOT."""
    orden = {n.lower(): i for i, n in enumerate(activos)}
    inactivos = (testigo,) if isinstance(testigo, str) else testigo
    orden.update({n.lower(): -1 for n in inactivos})
    if len(orden) != len(activos) + len(inactivos) or set(orden) != {
        n for n in fuentes if n.endswith((".esp", ".esl", ".esm"))
    }:
        raise ValueError("lista incompleta de plugins")
    if (
        set(vista) != {"perfil", "archivos", "orden"}
        or vista["perfil"] != perfil
        or not same_json(vista["orden"], orden)
    ):
        raise ValueError("perfil, orden o activación distintos en MO2")
    rutas = vista["archivos"]
    if not isinstance(rutas, dict) or rutas.keys() != fuentes.keys():
        raise ValueError("selección incompleta en MO2")
    for clave, entrada in fuentes.items():
        real = rutas[clave]
        if not isinstance(real, str) or Path(real) != entrada.archivo or _path(real) != entrada.archivo:
            raise ValueError(f"ganador de MO2 distinto del perfil en {clave}")


def copiar(origen: Path, destino: Path, huella: str) -> None:
    _path(origen)
    _path(destino)
    destino.parent.mkdir(parents=True, exist_ok=True)
    with origen.open("rb") as src, destino.open("xb") as dst:
        shutil.copyfileobj(src, dst)
    with _path(destino).open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != huella:
            raise ValueError("cambio durante la copia de entradas")


def materializar(fuentes: dict[str, Entrada], destino: Path) -> None:
    _path(destino).mkdir()
    for entrada in fuentes.values():
        salida = destino / entrada.ruta
        if not _path(salida).is_relative_to(destino):
            raise ValueError("entrada fuera de la copia")
        copiar(entrada.archivo, salida, entrada.sha256)
