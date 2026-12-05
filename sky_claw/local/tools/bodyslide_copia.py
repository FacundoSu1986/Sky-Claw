"""Copia fija del catálogo de BodySlide — lo que BodySlide lee es lo que se certifica (PR 3b-2a).

Brief ``docs/design/specs/2026-12-04-bodyslide-pr3-brief.md`` §3 D-D: comparar huellas al principio y
al final de la corrida no alcanza, porque un cambio que se revierte (A→B→A) puede conservar bytes,
tamaño y ``mtime`` si el original vuelve con un ``rename``. **Decisión del propietario:** BodySlide
lee una copia de las tres carpetas del catálogo tomada antes del spawn, y el catálogo y su
procedencia se calculan sobre esa copia.

Cómo la lee BodySlide (ousnius/BodySlide-and-Outfit-Studio @ 99103c3b, v6.2.0):

* ``ProjectUtil::GetProjectPath`` (``src/utils/ProjectUtil.cpp``) usa ``Config["ProjectPath"]`` **si
  la carpeta existe**; si no, cae en silencio a ``AppDir``. La copia la crea el servicio y el
  sembrador de ``Config.xml`` exige que exista antes de escribirla (``bodyslide_config``).
* Desde ``ProjectPath`` lee ``SliderSets`` (``BodySlideAppOutfits.cpp:263``), ``SliderGroups``,
  ``SliderPresets`` y ``ShapeData`` (``SetBaseDataPath(<ProjectPath>/ShapeData)``,
  ``BodySlideAppBuild.cpp:994``): las mallas base y los datos de sliders de cada outfit viven en
  ``ShapeData/<DataFolder>``. Por eso la copia lleva también esas carpetas (decisión del propietario:
  copia completa, no enlaces). ``SliderCategories`` no se copia: solo filtra la GUI.

La copia se arma desde la vista resuelta de MO2 (``ganadores.indexar_ganadores`` con prefijo
``CalienteTools/BodySlide``), nunca desde una carpeta física. ``ShapeData`` no entra en la
procedencia (D-A cubre las tres carpetas del catálogo): se copia para que el build funcione, no para
certificarlo.
"""

from __future__ import annotations

import dataclasses
import pathlib
import shutil
from dataclasses import dataclass
from typing import Final

from sky_claw.local.mo2.ganadores import GanadorDeRuta, GanadoresDelPerfil
from sky_claw.local.tools.bodyslide_catalogo import (
    RAIZ_VIRTUAL_DE_BODYSLIDE,
    TOPE_DE_BYTES_POR_DEFECTO,
    Catalogo,
    construir_catalogo,
)

__all__ = ["CARPETAS_DEL_CATALOGO", "CopiaError", "CopiaFija", "tomar_copia_fija"]

#: Las carpetas que cubre la procedencia (D-A) y que BodySlide lee desde ``ProjectPath``.
CARPETAS_DEL_CATALOGO: Final[tuple[str, ...]] = ("SliderSets", "SliderGroups", "SliderPresets")

_CARPETA_DE_DATOS: Final = "ShapeData"


class CopiaError(Exception):
    """La copia no se pudo armar entera: la corrida no se lanza."""


@dataclass(frozen=True, slots=True)
class CopiaFija:
    """La carpeta que BodySlide usa como ``ProjectPath`` y el catálogo calculado sobre ella."""

    raiz: pathlib.Path
    catalogo: Catalogo
    carpetas_de_datos: tuple[str, ...]


def tomar_copia_fija(
    ganadores: GanadoresDelPerfil,
    destino: pathlib.Path,
    grupo: str,
    *,
    raiz_virtual: str = RAIZ_VIRTUAL_DE_BODYSLIDE,
    tope_de_bytes: int = TOPE_DE_BYTES_POR_DEFECTO,
) -> CopiaFija:
    """Copia el catálogo y el ``ShapeData`` de *grupo* a *destino*, que tiene que ser nuevo.

    Args:
        ganadores: índice del perfil indexado con ``prefijo=raiz_virtual``.
        destino: carpeta nueva (su padre existe); será el ``ProjectPath`` de BodySlide.
        grupo: el grupo que se construye con ``-g``.

    Raises:
        CopiaError: el destino ya existe, una carpeta de ``ShapeData`` no está en el perfil o la
            copia falla a mitad.
        CatalogoError: el catálogo de la copia es inválido o el grupo no se puede construir.
    """
    raiz = raiz_virtual.replace("\\", "/").strip("/")
    try:
        destino.mkdir()
    except FileExistsError:
        raise CopiaError(f"la carpeta de la copia ya existe: '{destino}'") from None
    except OSError as exc:
        raise CopiaError(f"no se pudo crear la copia '{destino}': {exc}") from exc

    copiados: dict[str, GanadorDeRuta] = {}
    for carpeta in CARPETAS_DEL_CATALOGO:
        for ganador in ganadores.bajo(f"{raiz}/{carpeta}"):
            copiados[ganador.ruta_virtual.lower()] = _copiar(ganador, raiz, destino)
    # Lo que se certifica se lee de la copia: el mismo índice, con cada archivo apuntando a su copia.
    catalogo = construir_catalogo(GanadoresDelPerfil(copiados), raiz_virtual=raiz, tope_de_bytes=tope_de_bytes)
    carpetas = catalogo.carpetas_de_datos(grupo)
    # Una carpeta puede contener a otra (``A`` y ``A/B``, review Codex #1092): cada archivo se copia una
    # vez, y ``_copiar`` sigue fallando ante un destino que aparezca sin que esta función lo haya escrito.
    copiados_de_datos: set[str] = set()
    for carpeta in carpetas:
        archivos = ganadores.bajo(f"{raiz}/{_CARPETA_DE_DATOS}/{carpeta}")
        if not archivos:
            raise CopiaError(f"el grupo '{grupo}' lee {_CARPETA_DE_DATOS}/{carpeta}, que ningún mod habilitado provee")
        for ganador in archivos:
            clave = ganador.ruta_virtual.lower()
            if clave not in copiados_de_datos:
                copiados_de_datos.add(clave)
                _copiar(ganador, raiz, destino)
    return CopiaFija(raiz=destino, catalogo=catalogo, carpetas_de_datos=carpetas)


def _copiar(ganador: GanadorDeRuta, raiz: str, destino: pathlib.Path) -> GanadorDeRuta:
    """Copia el archivo ganador a ``destino/<ruta bajo la raíz>``; nunca pisa uno existente."""
    relativa = ganador.ruta_virtual[len(raiz) + 1 :]
    copia = destino.joinpath(*relativa.split("/"))
    try:
        copia.parent.mkdir(parents=True, exist_ok=True)
        with ganador.archivo.open("rb") as origen, copia.open("xb") as salida:
            shutil.copyfileobj(origen, salida)
    except OSError as exc:
        raise CopiaError(f"no se pudo copiar {ganador.ruta_virtual} ({ganador.capa}): {exc}") from exc
    return dataclasses.replace(ganador, archivo=copia)
