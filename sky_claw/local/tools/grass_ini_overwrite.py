"""Pasa a su mod el INI que NGIO o Seasons crean en ``overwrite`` (PR-M de Grass Cache).

Ni NGIO ni Seasons traen su INI: la primera vez que se abre el juego lo crea la DLL y MO2 lo deja en ``overwrite``,
que tapa a TODOS los mods. Con uno ahí, el INI que Sky-Claw prepara para generar o para usar la caché no llega nunca
al juego, y el gate de sombra (I-3) rechaza la corrida. Le pasa a cualquiera que haya jugado una vez con NGIO.

**La propiedad:** *el contenido efectivo del INI es el mismo antes y después; sólo cambia la capa que lo provee.* Por
eso el movimiento es definitivo y no hay nada que restaurar: va al mod habilitado que ya provee ese INI o, si no hay
ninguno, al que trae la DLL que lo creó. Es lo mismo que haría a mano quien use MO2. Si un mod de Sky-Claw activo gana
sobre ese destino con otro contenido, vaciar ``overwrite`` lo destaparía: no se mueve nada y se pide desactivarlo.

El archivo de ``overwrite`` se borra recién con la copia verificada y sólo si no cambió mientras tanto. Una caída en
el medio deja dos copias iguales, y la próxima corrida termina el trabajo. Si el destino tenía OTRO contenido (ya
estaba tapado), se guarda al lado como ``<ini>.skyclaw-previo``.

Debe correr bajo el lock ``grass-cache``: lo toman la generación y la activación, que son quienes lo llaman.
"""

from __future__ import annotations

import logging
import os
import pathlib
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from sky_claw.local.mo2.grass_overlay import _resolver_sin_enlaces, mod_que_provee
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError
from sky_claw.local.tools.grass_ini import (
    GRASSCONTROL_REL,
    GrassIniError,
    _read_regular_file_beneath,
    escribir_archivo_atomico,
    verificar_sin_sombra_en_overwrite,
)
from sky_claw.local.tools.seasons_ini import SEASONS_INI_REL

if TYPE_CHECKING:
    from sky_claw.local.tools.grass_preparacion import PlanDeGeneracion

__all__ = ["DLL_QUE_CREA", "IniEnOverwrite", "asentar_ini", "asentar_si_hace_falta", "buscar_ini_en_overwrite"]

logger = logging.getLogger("SkyClaw.GrassIniOverwrite")

_PLUGINS: Final = pathlib.PurePosixPath("SKSE/Plugins")
#: Qué DLL crea cada INI si no lo encuentra.
DLL_QUE_CREA: Final[Mapping[pathlib.PurePosixPath, tuple[pathlib.PurePosixPath, ...]]] = MappingProxyType(
    {
        GRASSCONTROL_REL: (_PLUGINS / "NGIO-NG.dll", _PLUGINS / "GrassControl.dll"),
        SEASONS_INI_REL: (_PLUGINS / "po3_SeasonsOfSkyrim.dll",),
    }
)
#: Los mods que arma Sky-Claw no son del usuario: su INI se regenera y no puede ser el destino.
_PREFIJO_DE_SKYCLAW: Final = "skyclaw - grass"
_SUFIJO_DEL_PREVIO: Final = ".skyclaw-previo"


@dataclass(frozen=True, slots=True)
class IniEnOverwrite:
    """Un INI encontrado en ``overwrite`` y el mod al que corresponde pasarlo."""

    rel: pathlib.PurePosixPath
    origen: pathlib.Path
    destino: pathlib.Path
    mod: str
    datos: bytes
    previo: bytes | None

    def describir(self) -> str:
        return f"pasar {self.rel.name} de overwrite al mod '{self.mod}', sin cambiarle el contenido"


def _es_de_skyclaw(nombre: str) -> bool:
    return nombre.lower().startswith(_PREFIJO_DE_SKYCLAW)


def _leer(base: pathlib.Path, ruta: pathlib.Path) -> bytes:
    datos = _read_regular_file_beneath(
        base, pathlib.PurePosixPath(ruta.relative_to(base).as_posix()), allow_missing=False
    )
    assert datos is not None  # ``allow_missing=False`` lanza
    return datos


def buscar_ini_en_overwrite(
    rel: pathlib.PurePosixPath, *, modlist_txt: pathlib.Path, mods_dir: pathlib.Path, overwrite: pathlib.Path
) -> IniEnOverwrite | None:
    """El INI ``rel`` que está en ``overwrite`` y adónde iría. ``None`` si no hay ninguno. Sólo lectura.

    Raises:
        GrassIniError: no hay mod habilitado al que pasarlo, pasarlo cambiaría el INI que ve el juego, o algo de la
            cadena no se puede leer sin riesgo.
    """
    tapa: str | None = None
    try:
        origen = _resolver_sin_enlaces(overwrite, rel.parts)
        if origen is None:
            return None
        datos = _leer(overwrite, origen)
        previo: bytes | None = None
        elegido = mod_que_provee((rel,), modlist_txt=modlist_txt, mods_dir=mods_dir, omitir=_es_de_skyclaw)
        if elegido is not None:
            previo = _leer(mods_dir, elegido[1])
        else:
            elegido = mod_que_provee(
                DLL_QUE_CREA[rel], modlist_txt=modlist_txt, mods_dir=mods_dir, omitir=_es_de_skyclaw
            )
        if elegido is not None:
            tapa = _mod_propio_que_ganaria(rel, elegido[0], datos, modlist_txt=modlist_txt, mods_dir=mods_dir)
    except (OSError, ValueError, VfsAttestationError) as exc:
        raise GrassIniError(f"No se pudo revisar {rel.name} en overwrite: {exc}") from exc
    if elegido is None:
        raise GrassIniError(
            f"Hay un {rel.name} en overwrite que tapa al que prepara Sky-Claw, y ningún mod habilitado trae la DLL que "
            f"lo usa. En MO2, abrí «Overwrite» y pasá ese archivo a tu mod (o borralo si no lo cambiaste), y volvé a "
            "intentar."
        )
    mod, provee = elegido
    if tapa is not None:
        raise GrassIniError(
            f"Hay un {rel.name} en overwrite y el mod '{tapa}' está activo con otro: pasarlo a '{mod}' cambiaría los "
            f"ajustes que usa el juego. Desactivá la caché de pasto (o '{tapa}' en MO2) y volvé a intentar."
        )
    # El INI existente conserva su grafía; al lado de la DLL se crea con la de siempre.
    destino = provee if previo is not None else provee.with_name(rel.name)
    return IniEnOverwrite(rel, origen, destino, mod, datos, None if previo == datos else previo)


def _mod_propio_que_ganaria(
    rel: pathlib.PurePosixPath, destino: str, datos: bytes, *, modlist_txt: pathlib.Path, mods_dir: pathlib.Path
) -> str | None:
    """El mod de Sky-Claw que, sin el INI de ``overwrite``, le daría al juego otro contenido que ``destino``."""
    gana = mod_que_provee(
        (rel, *DLL_QUE_CREA[rel]),  # ``destino`` puede no tener el INI todavía: también cuenta por su DLL
        modlist_txt=modlist_txt,
        mods_dir=mods_dir,
        omitir=lambda nombre: nombre != destino and not _es_de_skyclaw(nombre),
    )
    if gana is None or gana[0] == destino or _leer(mods_dir, gana[1]) == datos:
        return None
    return gana[0]


def asentar_si_hace_falta(
    rel: pathlib.PurePosixPath,
    *,
    modlist_txt: pathlib.Path,
    mods_dir: pathlib.Path,
    overwrite: pathlib.Path,
    plan: PlanDeGeneracion | None = None,
) -> list[str]:
    """El aviso aprobado cubre exactamente el archivo, el mod y los bytes revisados, incluida la ausencia."""
    ini = buscar_ini_en_overwrite(rel, modlist_txt=modlist_txt, mods_dir=mods_dir, overwrite=overwrite)
    if plan is not None and ini != plan.ini_en_overwrite:
        raise GrassIniError(f"Cambió {rel.name} desde la aprobación. Volvé a revisar el perfil.")
    return [] if ini is None else [asentar_ini(ini, mods_dir=mods_dir, overwrite=overwrite)]


def _guardar_previo(destino: pathlib.Path, previo: bytes) -> pathlib.Path:
    """Guarda lo que había en el destino sin pisar un ``.skyclaw-previo`` anterior con otro contenido."""
    numero = 0
    while True:
        copia = destino.with_name(f"{destino.name}{_SUFIJO_DEL_PREVIO}{f'-{numero}' if numero else ''}")
        try:
            with open(copia, "xb") as archivo:
                archivo.write(previo)
                archivo.flush()
                os.fsync(archivo.fileno())
            return copia
        except FileExistsError:
            # Una copia compartida por enlace duro puede cambiar al escribir el otro nombre.
            if _leer(destino.parent, copia) == previo and copia.lstat().st_nlink == 1:
                return copia
            numero += 1


def asentar_ini(ini: IniEnOverwrite, *, mods_dir: pathlib.Path, overwrite: pathlib.Path) -> str:
    """Hace el movimiento descripto por ``ini`` y devuelve el aviso para el resultado.

    Raises:
        GrassIniError: falló la copia o el archivo cambió mientras tanto. ``overwrite`` conserva el suyo.
    """
    try:
        # Volver a leer AMBOS extremos antes de tocar el mod. La comprobación posterior sigue siendo necesaria.
        if _leer(overwrite, ini.origen) != ini.datos:
            raise GrassIniError(f"{ini.rel.name} cambió en overwrite. Volvé a revisar el perfil.")
        rel_destino = pathlib.PurePosixPath(ini.destino.relative_to(mods_dir).as_posix())
        actual = _read_regular_file_beneath(mods_dir, rel_destino, allow_missing=True)
        if actual != ini.previo and not (ini.previo is None and actual == ini.datos):
            raise GrassIniError(f"{ini.rel.name} cambió en '{ini.mod}'. Volvé a revisar el perfil.")
        verificar_sin_sombra_en_overwrite(
            overwrite.parent, mods_dir / ini.mod, (ini.rel,), esperados={ini.rel: ini.datos}
        )
        detalle = ""
        if ini.previo is not None:
            copia = _guardar_previo(ini.destino, ini.previo)
            detalle = f" El que tenía ese mod no se estaba usando: quedó guardado como '{copia.name}'."
        if actual != ini.datos:
            escribir_archivo_atomico(ini.destino, ini.datos)
        if _leer(mods_dir, ini.destino) != ini.datos:
            raise GrassIniError(f"La copia de {ini.rel.name} en '{ini.mod}' no quedó igual al original.")
        if _leer(overwrite, ini.origen) != ini.datos:
            raise GrassIniError(f"{ini.rel.name} cambió en overwrite mientras se pasaba a '{ini.mod}'.")
        os.unlink(ini.origen)
    except (OSError, ValueError) as exc:
        raise GrassIniError(f"No se pudo pasar {ini.rel.name} de overwrite a '{ini.mod}': {exc}") from exc
    logger.info("Grass Cache: %s pasó de overwrite al mod '%s'.", ini.rel.name, ini.mod)
    return (
        f"{ini.rel.name} estaba en overwrite, donde tapa a todos los mods: Sky-Claw lo pasó al mod '{ini.mod}' sin "
        f"cambiarle nada.{detalle}"
    )
