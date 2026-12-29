"""Comprobación de la salida que efectivamente usaría el perfil activo de MO2."""

from __future__ import annotations

import os
import pathlib
import stat
from collections.abc import Sequence

from sky_claw.app.security.links import reject_unclassified_reparse_point
from sky_claw.local.mo2.ganadores import GanadoresError, _clave_de_mod, _coincidencias_de_mod, _es_carpeta_propia
from sky_claw.local.mo2.plugin_sources import implicit_official_masters
from sky_claw.local.mo2.vfs_attestation import parsear_modlist_bytes
from sky_claw.local.tools.output_targets import SYNTHESIS_MANAGED_MOD_NAME
from sky_claw.local.tools.synthesis_activacion import PLUGINS_DE_LOD, agrupar_salidas, splits_ajenos_al_lote
from sky_claw.local.tools.synthesis_recibo import verificar_recibos_synthesis
from sky_claw.local.tools.synthesis_runner import exigir_masters_disponibles, masters_de_salida


def _propia(carpeta: pathlib.Path) -> bool:
    """Una capa ilegible o enlazada impide afirmar que la copia de abajo es la ganadora."""
    try:
        return _es_carpeta_propia(carpeta, etiqueta=str(carpeta))
    except GanadoresError as exc:
        raise ValueError(str(exc)) from exc


def _ganadores(
    *,
    mods: Sequence[str],
    mods_dir: pathlib.Path | None,
    overwrite: pathlib.Path | None,
    data: pathlib.Path | None,
    buscados: set[str],
) -> tuple[dict[str, pathlib.Path], pathlib.Path | None]:
    """Sólo se inspeccionan raíces. Ningún nombre tomado del perfil o del ESP arma una ruta."""
    carpetas: dict[str, pathlib.Path] = {}
    if mods and mods_dir is None:
        raise ValueError("No se pudo resolver la carpeta de mods de MO2")
    if mods_dir is not None and _propia(mods_dir):
        for entry in mods_dir.iterdir():
            clave = _clave_de_mod(entry.name)
            if clave in carpetas:
                raise ValueError(f"Nombre de mod ambiguo: {entry.name}")
            carpetas[clave] = entry
    # parsear_modlist_bytes devuelve prioridad creciente. La primera copia visible gana.
    capas = [overwrite, *(carpetas.get(_clave_de_mod(mod)) for mod in reversed(mods)), data]
    ganadores: dict[str, pathlib.Path] = {}
    for capa in capas:
        if capa is None or not _propia(capa):
            continue
        vistos: set[str] = set()
        with os.scandir(capa) as entradas:
            for entrada in entradas:
                clave = entrada.name.lower()
                if clave not in buscados:
                    continue
                if clave in vistos:
                    raise ValueError(f"Plugin duplicado en {capa}: {entrada.name}")
                vistos.add(clave)
                if clave not in ganadores:
                    ganadores[clave] = pathlib.Path(entrada.path)
    return ganadores, carpetas.get(_clave_de_mod(SYNTHESIS_MANAGED_MOD_NAME))


def verificar_synthesis_activa(
    *,
    activos: Sequence[str],
    salidas: Sequence[str],
    perfil: pathlib.Path,
    captura: dict[str, bytes | None],
    mods_dir: pathlib.Path | None,
    overwrite: pathlib.Path | None,
    game: pathlib.Path | None,
    exigir_recibo: bool = False,
) -> None:
    """Verifica en la misma captura orden, archivos ganadores y masters, sin releer el perfil."""
    modlist = captura["modlist.txt"]
    if modlist is None:
        raise ValueError("No hay modlist.txt para resolver los archivos de Synthesis")
    mods = parsear_modlist_bytes(modlist)
    esperados = {nombre.lower(): nombre for nombre in salidas}
    obsoletos = splits_ajenos_al_lote(activos, salidas)
    if obsoletos:
        raise ValueError("Splits activos ajenos al lote actual: " + ", ".join(obsoletos))
    for grupo, miembros in agrupar_salidas(salidas).items():
        if [i for i, _ in miembros] != list(range(1, len(miembros) + 1)):
            raise ValueError(f"Faltan archivos en la secuencia de {grupo}.esp")
    data = game / "Data" if game is not None else None
    disponibles = {nombre.lower() for nombre in implicit_official_masters(data)} if data and _propia(data) else set()
    orden = [nombre.lower() for nombre in activos]
    if len(orden) != len(set(orden)):
        raise ValueError("El orden de carga contiene plugins activos duplicados")
    ganadores, raiz_administrada = _ganadores(
        mods=mods,
        mods_dir=mods_dir,
        overwrite=overwrite,
        data=data,
        buscados=set(orden) | disponibles,
    )
    disponibles.intersection_update(ganadores)
    exigir_administrado = bool(_coincidencias_de_mod(mods, SYNTHESIS_MANAGED_MOD_NAME))
    hay_lod = False
    for clave in orden:
        ruta = ganadores.get(clave)
        if clave in esperados:
            if ruta is None:
                raise FileNotFoundError(f"No hay copia visible de {esperados[clave]} en el perfil de MO2")
            if hay_lod:
                raise ValueError(f"{ruta.name} debe cargar antes de los plugins de LOD")
            if exigir_administrado and ruta.parent != raiz_administrada:
                raise ValueError(f"{ruta} tapa o sustituye la salida de {SYNTHESIS_MANAGED_MOD_NAME}")
            masters = masters_de_salida(ruta)
            exigir_masters_disponibles(ruta, masters, disponibles)
            for nombre in masters:
                master = ganadores[nombre.lower()]
                info = master.lstat()
                reject_unclassified_reparse_point(master, info)
                if not stat.S_ISREG(info.st_mode) or not info.st_size:
                    raise ValueError(f"El master de {ruta.name} no es un archivo regular con datos: {nombre}")
        if ruta is not None:
            disponibles.add(clave)
        hay_lod |= clave in PLUGINS_DE_LOD
    if not esperados.keys() <= disponibles:
        raise FileNotFoundError("Hay salidas de Synthesis sin activar en MO2")
    settings = os.environ.get("SYNTHESIS_PIPELINE_SETTINGS")
    verificar_recibos_synthesis(
        ganadores=ganadores,
        salidas=salidas,
        captura=captura,
        perfil=perfil,
        perfil_synthesis=os.environ.get("SYNTHESIS_PROFILE_IDENTIFIER") or perfil.name,
        settings=pathlib.Path(settings) if settings else None,
        raiz_administrada=raiz_administrada if raiz_administrada and _propia(raiz_administrada) else None,
        obligatorio=exigir_administrado or exigir_recibo,
    )
