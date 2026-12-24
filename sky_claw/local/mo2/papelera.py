"""Papelera de mods desinstalados: apartar un mod de MO2 sin borrarlo, y poder devolverlo.

**La propiedad del mecanismo:** *desinstalar un mod nunca lo borra; lo aparta con un rename,
después de dejar escrita la ficha con lo que hace falta para devolverlo.*

Cada mod apartado es una carpeta propia en ``<padre de mods>/.skyclaw/papelera/<carpeta de mods>/<fecha>-<id>/``:

- ``mod/``: la carpeta del mod, entera y sin tocar;
- ``ficha.json``: su nombre y, por perfil, si estaba activo y qué mods tenía por encima.

**Por qué ahí.** Es el mismo volumen que ``mods/``, así que mover es un rename O(1) y atómico: el mod
se mueve entero o no se mueve. No va DENTRO de ``mods/`` porque MO2 suma al modlist toda carpeta que
aparezca ahí (mismo criterio que el staging de BodySlide y el caché de pasto).

**Una por carpeta de mods.** Dos instancias pueden tenerlas en el mismo lugar (``Mods/A`` y ``Mods/B``): con una
papelera en común, restaurar en una devolvía el mod de la otra. El nombre alcanza —dos hermanas no lo
repiten— y, a diferencia de una ruta absoluta, sigue valiendo si se mueve la instancia entera.

**La ficha dura hasta usarse entera.** Si el mod volvió a ``mods/`` pero un perfil no se dejó escribir, la
entrada queda solo con su ficha (``ModApartado.solo_perfiles``): restaurar de nuevo completa lo que falta.

**Este módulo nunca borra un árbol.** Solo quita su propia ficha y la carpeta de la entrada cuando ya
quedó vacía (``rmdir`` falla si no lo está). Vaciar la papelera es del operador: borrar la carpeta.

Acá vive solo el disco. Quién toma el candado, qué perfiles se editan y si MO2 o el juego están
abiertos lo decide ``MO2Controller`` (``desinstalar_mod``/``restaurar_mod``).
"""

from __future__ import annotations

import logging
import os
import pathlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal

import pydantic

from sky_claw.app.security.file_permissions import restrict_to_owner
from sky_claw.app.security.links import exigir_contencion_fisica, link_kind_or_raise, path_present
from sky_claw.app.security.path_validator import PathViolationError, assert_safe_component

logger = logging.getLogger(__name__)

_NOMBRE_DE_LA_RAIZ: Final[str] = ".skyclaw"
_NOMBRE_DE_LA_PAPELERA: Final[str] = "papelera"
NOMBRE_DEL_CONTENIDO: Final[str] = "mod"
NOMBRE_DE_LA_FICHA: Final[str] = "ficha.json"


class PapeleraError(Exception):
    """No se pudo apartar o devolver un mod. El mensaje es para el operador."""


class EntradaEnPerfil(pydantic.BaseModel):
    """Cómo figuraba el mod en un perfil antes de apartarlo."""

    model_config = pydantic.ConfigDict(strict=True, extra="forbid", frozen=True)

    perfil: str
    #: ``+Nombre`` o ``-Nombre``, con la grafía que tenía el ``modlist.txt``.
    linea: str = pydantic.Field(pattern=r"^[+-][^\r\n]+$")
    #: Los mods de mayor prioridad, en orden físico: el último es el vecino de arriba.
    encima: tuple[str, ...] = ()


class Ficha(pydantic.BaseModel):
    """Lo que hace falta para devolver el mod exactamente como estaba."""

    model_config = pydantic.ConfigDict(strict=True, extra="forbid", frozen=True)

    version: Literal[1] = 1
    mod: str
    #: Con zona: una sola fecha sin ella no se puede ordenar contra las demás y rompía la lista entera.
    desinstalado_en: pydantic.AwareDatetime
    perfiles: tuple[EntradaEnPerfil, ...] = ()


@dataclass(frozen=True, slots=True)
class ModApartado:
    """Una entrada de la papelera que se puede devolver."""

    carpeta: pathlib.Path
    ficha: Ficha
    #: El mod ya volvió a ``mods/`` y falta reponerlo en algún perfil: queda la ficha, sin contenido.
    solo_perfiles: bool = False

    @property
    def contenido(self) -> pathlib.Path:
        return self.carpeta / NOMBRE_DEL_CONTENIDO


def raiz_de_papelera(mods_dir: pathlib.Path) -> pathlib.Path:
    """La papelera de esa carpeta de mods. ``mods/`` en la raíz de un disco no tiene hermana: se rechaza."""
    if mods_dir.parent == mods_dir:
        raise PapeleraError(f"La carpeta de mods '{mods_dir}' es la raíz de un disco: no hay dónde poner la papelera.")
    return mods_dir.parent / _NOMBRE_DE_LA_RAIZ / _NOMBRE_DE_LA_PAPELERA / mods_dir.name


def _asegurar_raiz(mods_dir: pathlib.Path) -> pathlib.Path:
    """Crea (o verifica, sin seguir enlaces) la papelera. ``OSError`` si algún componente es un enlace."""
    raiz = raiz_de_papelera(mods_dir)
    for carpeta in (raiz.parent.parent, raiz.parent, raiz):
        exigir_contencion_fisica(mods_dir.parent, carpeta)
        try:
            carpeta.mkdir()
        except FileExistsError:
            pass
        else:
            try:
                restrict_to_owner(carpeta)
            except Exception as exc:
                # Defensa extra, no requisito: el mod ya vivía en ``mods/`` sin estos permisos.
                logger.warning("No se pudieron restringir los permisos de '%s': %s", carpeta, exc)
        exigir_contencion_fisica(mods_dir.parent, carpeta, exigir_existencia=True)
    return raiz


def crear_entrada(mods_dir: pathlib.Path, ficha: Ficha) -> ModApartado:
    """Crea la entrada con su ficha en disco y SIN contenido: el caller mueve el mod después.

    Raises:
        PapeleraError: la papelera no se puede usar; no queda ninguna entrada a medias.
    """
    try:
        raiz = _asegurar_raiz(mods_dir)
        carpeta = raiz / f"{ficha.desinstalado_en:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}"
        carpeta.mkdir()
    except OSError as exc:
        raise PapeleraError(f"No pude preparar la papelera, así que no desinstalé nada: {exc}") from exc
    apartado = ModApartado(carpeta=carpeta, ficha=ficha)
    try:
        with (carpeta / NOMBRE_DE_LA_FICHA).open("xb") as archivo:
            archivo.write(ficha.model_dump_json(indent=2).encode("utf-8"))
            archivo.flush()
            os.fsync(archivo.fileno())
    except OSError as exc:
        quitar_entrada_vacia(apartado)
        raise PapeleraError(f"No pude anotar el mod en la papelera, así que no desinstalé nada: {exc}") from exc
    return apartado


def quitar_entrada_vacia(apartado: ModApartado) -> None:
    """Quita la ficha y la carpeta de una entrada SIN contenido. Con contenido no toca nada."""
    if path_present(apartado.contenido):
        return
    try:
        (apartado.carpeta / NOMBRE_DE_LA_FICHA).unlink(missing_ok=True)
        apartado.carpeta.rmdir()
    except OSError as exc:
        logger.warning("Quedó una entrada vacía en la papelera ('%s'): %s", apartado.carpeta, exc)


def _leer_entrada(carpeta: pathlib.Path, mods_dir: pathlib.Path) -> ModApartado | None:
    """La entrada de ``carpeta``, o ``None`` si no hay nada que devolver: ni el mod, ni perfiles de uno instalado.

    ``OSError``/``ValueError`` si no es confiable.
    """
    contenido, ruta_ficha = carpeta / NOMBRE_DEL_CONTENIDO, carpeta / NOMBRE_DE_LA_FICHA
    for ruta in (carpeta, contenido, ruta_ficha):
        if link_kind_or_raise(ruta) is not None:
            raise OSError(f"'{ruta}' es un enlace")
    ficha = Ficha.model_validate_json(ruta_ficha.read_bytes())
    # El nombre vuelve a componer una ruta: un archivo del disco no elige dónde se escribe.
    assert_safe_component(ficha.mod, field="mod")
    solo_perfiles = not contenido.is_dir()
    if solo_perfiles and not (mods_dir / ficha.mod).is_dir():
        return None
    return ModApartado(carpeta=carpeta, ficha=ficha, solo_perfiles=solo_perfiles)


def listar(mods_dir: pathlib.Path) -> list[ModApartado]:
    """Los mods que se pueden devolver, del último desinstalado al primero.

    Una entrada ilegible se saltea con un aviso en el log y queda en disco: nunca se borra sola.
    """
    raiz = raiz_de_papelera(mods_dir)
    if not path_present(raiz):
        return []
    apartados: list[ModApartado] = []
    try:
        exigir_contencion_fisica(mods_dir.parent, raiz, exigir_existencia=True)
        carpetas = sorted(raiz.iterdir())
    except OSError as exc:
        raise PapeleraError(f"No pude leer la papelera '{raiz}': {exc}") from exc
    for carpeta in carpetas:
        try:
            apartado = _leer_entrada(carpeta, mods_dir)
        except (OSError, ValueError, PathViolationError) as exc:
            logger.warning("Se saltea una entrada ilegible de la papelera ('%s'): %s", carpeta, exc)
            continue
        if apartado is not None:
            apartados.append(apartado)
    return sorted(apartados, key=lambda a: (a.ficha.desinstalado_en, a.carpeta.name), reverse=True)


def buscar_ultimo(mods_dir: pathlib.Path, coincide: Callable[[str], bool], *, pedido: str) -> ModApartado:
    """El último mod apartado cuyo nombre ``coincide``.

    Raises:
        PapeleraError: no está; el mensaje dice qué hay.
    """
    apartados = listar(mods_dir)
    for apartado in apartados:
        if coincide(apartado.ficha.mod):
            return apartado
    if not apartados:
        raise PapeleraError(f"No encontré '{pedido}' en la papelera: está vacía.")
    nombres = list(dict.fromkeys(a.ficha.mod for a in apartados))
    raise PapeleraError(f"No encontré '{pedido}' en la papelera. Hay: {resumir(nombres)}.")


def resumir(nombres: list[str] | tuple[str, ...], maximo: int = 5) -> str:
    """``a, b, c y 4 más``: listas legibles en un aviso de Telegram o un modal."""
    visibles = ", ".join(nombres[:maximo])
    return visibles if len(nombres) <= maximo else f"{visibles} y {len(nombres) - maximo} más"


__all__ = [
    "NOMBRE_DEL_CONTENIDO",
    "NOMBRE_DE_LA_FICHA",
    "EntradaEnPerfil",
    "Ficha",
    "ModApartado",
    "PapeleraError",
    "buscar_ultimo",
    "crear_entrada",
    "listar",
    "quitar_entrada_vacia",
    "raiz_de_papelera",
    "resumir",
]
