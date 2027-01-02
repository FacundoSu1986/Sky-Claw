"""Separar la salida de pasto del perfil sólo al comparar entradas de las etapas 5 a 7."""

from __future__ import annotations

import codecs
import os
import stat
from pathlib import Path

from sky_claw.app.security.links import link_kind_or_raise

Foto = dict[str, bytes | None]


def _directorio_de_mods(perfil: Path) -> Path | None:
    """Usar sólo la metadata de esta instancia. Nunca buscar otra instalación en la máquina."""
    from sky_claw.app.core.path_resolver import parsear_metadata_instancia_mo2
    from sky_claw.local.tools.stage_readiness import _leer_archivo

    raiz = perfil.parent.parent
    datos = _leer_archivo(raiz / "ModOrganizer.ini", obligatorio=False)
    if datos is None:
        return raiz / "mods"
    instancia = parsear_metadata_instancia_mo2(datos.decode("utf-8-sig"), raiz)
    return instancia.mods if instancia is not None and instancia.raiz_datos == raiz else None


def _solo_archivos_de_salida(carpeta: Path, permitidos: set[str]) -> bool:
    """Rechazar también archivos ajenos que el inventario de .cgid no lee y carpetas enlazadas."""
    directorios = {p.as_posix() for nombre in permitidos for p in Path(nombre).parents}
    vistos: set[str] = set()

    def recorrer(base: Path) -> bool:
        with os.scandir(base) as entradas:
            for entrada in entradas:
                ruta = Path(entrada.path)
                clave = ruta.relative_to(carpeta).as_posix().lower()
                if clave in vistos or link_kind_or_raise(ruta) is not None:
                    return False
                vistos.add(clave)
                modo = entrada.stat(follow_symlinks=False).st_mode
                if stat.S_ISDIR(modo):
                    if clave not in directorios or not recorrer(ruta):
                        return False
                elif not stat.S_ISREG(modo) or clave not in permitidos:
                    return False
        return True

    return recorrer(carpeta)


def _acreditada(mods: Path, perfil: str, nombre: str) -> bool:
    from sky_claw.local.mo2.grass_consumo import _INIS_DE_CONSUMO
    from sky_claw.local.tools import grass_publicacion as gp
    from sky_claw.local.tools.grass_ini import _inspeccionar_cadena_existente_sin_enlaces
    from sky_claw.local.tools.grass_manifiesto import NOMBRE_MANIFIESTO_GRASS, verificar_directorio_contra_manifiesto

    if not mods.is_absolute() or ".." in mods.parts:
        return False
    _inspeccionar_cadena_existente_sin_enlaces(mods)
    _inspeccionar_cadena_existente_sin_enlaces(gp.ruta_del_certificado(mods, perfil).parent)
    with os.scandir(mods) as entradas:
        candidatos = [Path(e.path) for e in entradas if e.name.lower() == nombre.lower()]
    if len(candidatos) != 1:
        return False
    carpeta = _inspeccionar_cadena_existente_sin_enlaces(candidatos[0])
    certificado = gp.leer_certificado(mods_dir=mods, perfil=perfil)
    manifiesto = certificado.manifiesto
    if certificado.perfil.lower() != perfil.lower() or not manifiesto.artefactos:
        return False
    permitidos = {
        "meta.ini",
        NOMBRE_MANIFIESTO_GRASS.lower(),
        *(f"skse/plugins/{ini.lower()}" for ini in _INIS_DE_CONSUMO),
        *(f"grass/{a.ruta_relativa.lower()}" for a in manifiesto.artefactos),
    }
    return (
        _solo_archivos_de_salida(carpeta, permitidos)
        and gp.leer_manifiesto_del_mod(carpeta) == manifiesto
        and verificar_directorio_contra_manifiesto(carpeta / "grass", manifiesto).integro
    )


def _sin_fila(foto: Foto, nombre: str, *, conservar_activa: bool) -> Foto:
    datos = foto.get("modlist.txt")
    if not datos:
        return foto
    filas = datos.removeprefix(codecs.BOM_UTF8).splitlines(keepends=True)
    indice = None
    for i, fila in enumerate(filas):
        linea = fila.decode("utf-8").strip()
        mod = linea[1:].strip() if linea[:1] in ("+", "-", "*") else linea
        # lower distingue las carpetas de MO2 que casefold confundiría (Straße y Strasse).
        if mod.lower() != nombre.lower():
            continue
        if indice is not None or linea[0] not in "+-" or (conservar_activa and linea[0] == "+"):
            raise ValueError("La fila de la caché es ambigua o ya era una fuente de WB315")
        indice = i
    if indice is None:
        return foto
    del filas[indice]
    return {**foto, "modlist.txt": b"".join(filas)}


def _sin_consumidor(mods: Path, fotos: tuple[Foto, ...]) -> tuple[Foto, ...]:
    """La activación de la caché también puede encender su consumidor en el perfil.

    El guard de Synthesis no excluye todas las salidas de LOD. Para reconocer esta
    transición concreta, la DLL tiene que estar sola con su INI y la metadata de MO2.
    """
    from sky_claw.local.mo2.grass_consumo import GCH_DLL_REL, contiene_grass_cache_helper
    from sky_claw.local.tools.gch_ini import GCH_INI_REL
    from sky_claw.local.tools.grass_ini import _inspeccionar_cadena_existente_sin_enlaces
    from sky_claw.local.tools_installer import GRASS_CACHE_HELPER_MOD_NAME

    nombre = GRASS_CACHE_HELPER_MOD_NAME
    sin_helper = tuple(_sin_fila(f, nombre, conservar_activa=False) for f in fotos)
    if sin_helper[0] is fotos[0]:
        return fotos
    with os.scandir(mods) as entradas:
        candidatos = [Path(e.path) for e in entradas if e.name.lower() == nombre.lower()]
    if len(candidatos) != 1:
        raise ValueError("El consumidor de la caché no es único")
    carpeta = _inspeccionar_cadena_existente_sin_enlaces(candidatos[0])
    permitidos = {"meta.ini", GCH_INI_REL.as_posix().lower(), "/".join(GCH_DLL_REL).lower()}
    if not _solo_archivos_de_salida(carpeta, permitidos) or not contiene_grass_cache_helper(carpeta):
        raise ValueError("El consumidor de la caché es incompleto o aporta otras entradas")
    return sin_helper


def capturas_sin_cache_propia(
    perfil: Path, actual: Foto, *anteriores: Foto, mods_dir: object = None, wb315: bool = False
) -> tuple[Foto, ...]:
    """Proyectar la misma salida en ambas fotos. La evidencia original se autentica por separado.

    Una carpeta de WB315 que ya estaba activa al construir era una fuente. Su fila queda bajo
    igualdad estricta. Sin prueba suficiente se conservan las fotos sin ninguna exclusión nueva.
    """
    originales = (actual, *anteriores)
    if not actual.get("modlist.txt") or perfil.parent.name.lower() != "profiles" or not perfil.is_absolute():
        return originales
    from sky_claw.local.tools import grass_publicacion as gp

    try:
        nombre = gp.nombre_del_mod(perfil.name)
        viva = _sin_fila(actual, nombre, conservar_activa=False)
        if viva is actual:
            return originales
        previas = tuple(_sin_fila(f, nombre, conservar_activa=wb315) for f in anteriores)
        mods = mods_dir if mods_dir is not None else _directorio_de_mods(perfil)
        # Sólo None permite deducir el directorio portable. MODS_DIR_UNAVAILABLE
        # conserva la comparación estricta aun si existe una carpeta vecina válida.
        if isinstance(mods, Path) and _acreditada(mods, perfil.name, nombre):
            fotos = (viva, *previas)
            # WB315 comprueba su propio inventario sobre la lista de fuentes.
            return fotos if wb315 else _sin_consumidor(mods, fotos)
    except (OSError, ValueError, RuntimeError, gp.CertificadoGrassError):
        pass
    return originales
