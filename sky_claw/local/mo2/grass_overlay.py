"""Lector único del overlay de ``grass/``: qué caché de pasto ve el juego a través de MO2.

**Por qué existe (plan Grass Cache, PR-B, invariante I-4).** Cada pregunta sobre la caché se
contestaba leyendo ``<raíz>/Grass`` a mano, con dos defectos que el plan registró:

* **mayúsculas** (#13): NGIO crea ``Grass``, el rig tiene ``grass`` y el CI corre en Linux, donde
  ``Grass`` y ``grass`` son carpetas distintas. La carpeta se busca sin distinguir mayúsculas,
  igual que la extensión de cada artefacto y el nombre del mod.
* **estacionales** (#14): con Seasons of Skyrim, GCH 1.0.3 lee ``<celda>.WIN.cgid`` (y SPR, SUM,
  AUT) **sin** fallback al normal, y en modo normal lee solo ``<celda>.cgid``. Una caché solo
  estacional no es una caché normal y no puede pasar el guard de la etapa 8.

**El overlay.** Los proveedores de ``grass/`` son las carpetas que USVFS monta sobre
``Data/Grass``: la de cada mod habilitado en ``modlist.txt``, en prioridad creciente, y la del
``overwrite`` al final (MO2 la pone por encima de todo mod; «último gana»). El ``Data/Grass``
físico del juego y los BSA no se leen todavía (preflight, PR-C).

**Fail-closed.** Un ``modlist.txt`` malformado cuenta como «sin mods habilitados» y una carpeta
ilegible como vacía: «no lo pude leer» nunca es «hay caché».

Este módulo no importa ``vfs``; ``read_enabled_mods`` se importa al usarlo, para que el worker VFS
pueda importar :func:`carpeta_grass` sin arrastrar más dependencias.
"""

from __future__ import annotations

import enum
import os
import pathlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from sky_claw.local.mo2.grass_consumo import resolver_carpeta_de_mod

__all__ = [
    "Artefacto",
    "InventarioGrass",
    "ProveedorGrass",
    "carpeta_grass",
    "clasificar",
    "hay_cache_de_pasto_visible",
    "inventariar",
    "proveedores_de_grass",
]

#: Grafía con la que NGIO crea la carpeta (F0-E3): la ruta que va a existir si todavía no está.
CARPETA_GRASS = "Grass"

#: Sufijos de estación de GCH 1.0.3 (mapa 1 WIN, 2 SPR, 3 SUM, 4 AUT), en minúscula.
_ESTACIONES = ("win", "spr", "sum", "aut")


class Artefacto(enum.Enum):
    """Vocabulario cerrado de lo que NGIO/GCH dejan en ``grass/``."""

    NORMAL = "normal"  # <celda>.cgid — lo que GCH lee sin Seasons
    ESTACIONAL = "estacional"  # <celda>.WIN.cgid etc. — lo que GCH lee con Seasons
    DGID = "dgid"  # celdas sin pasto que NGIO marcó
    FAIL = "fail"  # contador de intentos de una celda que no terminó


#: Nombre de celda de NGIO, ``<Worldspace>x<X>y<Y>`` (``"Grass\\%sx%04dy%04d.cgid"``). Es la misma
#: forma que ``grass_cache_runner._WS_DE_ARTEFACTO``: NGIO ignora un ``.cgid`` sin coordenadas
#: parseables, así que un nombre que no la cumple no es caché (review #1125).
_CELDA = re.compile(r"^.+x-?\d+y-?\d+$", re.IGNORECASE)


def _estacion(nombre: str) -> str | None:
    """``"WIN"`` para ``x.WIN.cgid``; ``None`` si el ``.cgid`` es normal."""
    base = nombre[: -len(".cgid")]
    _, punto, sufijo = base.rpartition(".")
    if punto and sufijo.lower() in _ESTACIONES:
        return sufijo.upper()
    return None


def clasificar(nombre: str) -> Artefacto | None:
    """Tipo de artefacto por nombre, sin distinguir mayúsculas; ``None`` si no es de la caché.

    El tallo tiene que ser un nombre de celda de NGIO (sin el sufijo de estación, si lo hay):
    ``foo.cgid`` o ``<celda>.extra.cgid`` no son caché aunque terminen en ``.cgid``.
    """
    tallo, punto, extension = nombre.rpartition(".")
    if not punto:
        return None
    extension = extension.lower()
    if extension == "cgid":
        estacion = _estacion(nombre)
        celda = tallo[: -(len(estacion) + 1)] if estacion else tallo
        if not _CELDA.match(celda):
            return None
        return Artefacto.ESTACIONAL if estacion else Artefacto.NORMAL
    if not _CELDA.match(tallo):
        return None
    if extension == "dgid":
        return Artefacto.DGID
    if extension == "fail":
        return Artefacto.FAIL
    return None


def carpeta_grass(base: pathlib.Path) -> pathlib.Path:
    """La carpeta ``grass/`` de ``base`` con su grafía real, o ``base/Grass`` si no existe.

    ``base`` es el ``overwrite`` o la carpeta de un mod. Un archivo llamado ``grass`` no es la
    carpeta. Un error de lectura de ``base`` (distinto de «no existe») cae a la grafía de NGIO:
    quien lea después esa ruta ve el mismo error.
    """
    try:
        with os.scandir(base) as entradas:
            for entrada in entradas:
                if entrada.name.lower() == "grass" and entrada.is_dir(follow_symlinks=False):
                    return pathlib.Path(entrada.path)
    except OSError:
        pass
    return base / CARPETA_GRASS


@dataclass(frozen=True, slots=True)
class InventarioGrass:
    """Cuántos artefactos REALES hay en una carpeta ``grass/``, por tipo.

    Un ``.cgid`` cuenta solo si es archivo regular (no enlace, no carpeta) y no vacío: un
    placeholder de una corrida fallida o un enlace colgado también se llaman ``*.cgid``.
    """

    normales: int = 0
    estacionales: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    dgid: int = 0
    fail: int = 0

    @property
    def tiene_cache_normal(self) -> bool:
        return self.normales > 0


def inventariar(carpeta: pathlib.Path) -> InventarioGrass:
    """Inventario de ``carpeta`` (una ``grass/`` ya resuelta). Ausente o ilegible ⇒ vacío."""
    normales = dgid = fail = 0
    estacionales: dict[str, int] = {}
    try:
        with os.scandir(carpeta) as entradas:
            for entrada in entradas:
                tipo = clasificar(entrada.name)
                if tipo is None or not entrada.is_file(follow_symlinks=False):
                    continue
                if tipo in (Artefacto.NORMAL, Artefacto.ESTACIONAL):
                    if entrada.stat(follow_symlinks=False).st_size <= 0:
                        continue
                    if tipo is Artefacto.NORMAL:
                        normales += 1
                    else:
                        estacion = _estacion(entrada.name) or ""
                        estacionales[estacion] = estacionales.get(estacion, 0) + 1
                elif tipo is Artefacto.DGID:
                    dgid += 1
                else:
                    fail += 1
    except OSError:
        return InventarioGrass()
    return InventarioGrass(normales=normales, estacionales=MappingProxyType(estacionales), dgid=dgid, fail=fail)


@dataclass(frozen=True, slots=True)
class ProveedorGrass:
    """Una carpeta ``grass/`` que USVFS monta sobre ``Data/Grass``."""

    origen: str  # "mod" | "overwrite"
    mod: str | None
    carpeta: pathlib.Path


def proveedores_de_grass(
    *,
    modlist_txt: pathlib.Path | None,
    mods_dir: pathlib.Path | None,
    overwrite_dir: pathlib.Path | None,
) -> tuple[ProveedorGrass, ...]:
    """Proveedores de ``grass/`` en prioridad creciente: mods habilitados y el ``overwrite`` al final.

    Solo aparecen los que tienen una carpeta ``grass/`` (con cualquier grafía).
    """
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, read_enabled_mods

    proveedores: list[ProveedorGrass] = []
    if modlist_txt is not None and mods_dir is not None:
        try:
            habilitados = read_enabled_mods(modlist_txt)
        except VfsAttestationError:
            habilitados = ()
        for nombre in habilitados:
            try:
                carpeta_mod = resolver_carpeta_de_mod(mods_dir, nombre)
            except OSError:
                continue
            if carpeta_mod is None:
                continue
            grass = carpeta_grass(carpeta_mod)
            if grass.is_dir():
                proveedores.append(ProveedorGrass(origen="mod", mod=nombre, carpeta=grass))
    if overwrite_dir is not None:
        grass = carpeta_grass(overwrite_dir)
        if grass.is_dir():
            proveedores.append(ProveedorGrass(origen="overwrite", mod=None, carpeta=grass))
    return tuple(proveedores)


def hay_cache_de_pasto_visible(
    *,
    modlist_txt: pathlib.Path | None,
    mods_dir: pathlib.Path | None,
    overwrite_dir: pathlib.Path | None,
) -> bool:
    """¿El overlay EXPONE al menos un ``.cgid`` NORMAL real?

    Es la única pregunta «¿hay caché de pasto visible?» del repo: la usan el guard de la etapa 8
    y la advertencia de Grass Cache Helper NG de ``setup_tools``, así las dos contestan lo mismo.
    Una caché solo estacional no cuenta.

    Se evalúa el GANADOR de cada ruta (review #1125): MO2 expone el archivo del proveedor de más
    prioridad, así que un ``.cgid`` vacío (o una carpeta con ese nombre) en un mod de más
    prioridad o en el ``overwrite`` tapa al válido de abajo. La ruta se compara sin mayúsculas.

    Se recorre de MAYOR a menor prioridad: la primera aparición de una ruta es su ganador. Un
    proveedor que no se puede leer puede tapar cualquier ruta de los de abajo, así que el
    recorrido se corta ahí (fail-closed); los ganadores ya decididos por encima de él siguen
    siendo ciertos, porque nada de menos prioridad los tapa (review #1125).
    """
    proveedores = proveedores_de_grass(modlist_txt=modlist_txt, mods_dir=mods_dir, overwrite_dir=overwrite_dir)
    ganadores: dict[str, bool] = {}
    for proveedor in reversed(proveedores):
        try:
            with os.scandir(proveedor.carpeta) as entradas:
                propios = {
                    entrada.name.lower(): (
                        entrada.is_file(follow_symlinks=False) and entrada.stat(follow_symlinks=False).st_size > 0
                    )
                    for entrada in entradas
                    if clasificar(entrada.name) is Artefacto.NORMAL
                }
        except OSError:
            break
        for ruta, valido in propios.items():
            ganadores.setdefault(ruta, valido)
    return any(ganadores.values())
