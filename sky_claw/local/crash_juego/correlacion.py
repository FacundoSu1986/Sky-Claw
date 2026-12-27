"""De qué mod es cada cosa que nombra un crash log, según el perfil activo de Mod Organizer 2.

El log nombra DLL, plugins y archivos; el usuario instala mods. Tres propiedades:

- *El texto del log no arma rutas*: solo elige entre los nombres que ya están en el disco. Uno armado a propósito, como
  ``..\\..\\x.dll``, no encuentra nada.
- *«No lo tiene» no es «no lo pude mirar»*: un mod que no se pudo revisar se informa aparte.
- Los enlaces no se siguen.

Quién está activado y con qué prioridad lo dicen ``read_enabled_mods`` y ``read_enabled_plugins``, que ya usa el resto del repo.
Es síncrono: desde el event loop se llama con ``asyncio.to_thread``.
"""

from __future__ import annotations

import os
import pathlib
import re
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Final

from sky_claw.app.security.links import link_kind_and_identity_or_raise
from sky_claw.local.crash_juego.modelos import CrashLog, ObjetoDelJuego, PluginDelJuego, RutaDeArchivo
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, read_enabled_mods, read_enabled_plugins

__all__ = [
    "CambiosDelPerfil",
    "Capa",
    "CarpetasDelPerfil",
    "PerfilNoLeidoError",
    "Proveedor",
    "Ubicacion",
    "VistaDelPerfil",
    "plugin_de_form_id",
    "plugins_de_objeto",
]

#: Donde SKSE busca sus DLL. Las que están en una subcarpeta no las carga.
_CARPETA_DE_DLLS: Final = ("SKSE", "Plugins")
_CARPETA_DE_SCRIPTS: Final = "Scripts"

#: Primer byte de un FormID. Los objetos de los plugins light comparten uno; los que se crean durante la partida, otro.
_LIGHT: Final = 0xFE
_DE_LA_PARTIDA: Final = 0xFF

_NO_ASCII: Final = re.compile(r"[^\x00-\x7f]+")


class PerfilNoLeidoError(Exception):
    """No se puede afirmar nada del perfil. El mensaje es para el usuario y no nombra carpetas, que llevan su usuario de Windows."""


class Capa(StrEnum):
    """Dónde está un archivo. MO2 las superpone: ``overwrite`` tapa a los mods, y los mods a la carpeta del juego."""

    OVERWRITE = "overwrite"
    MOD = "mod"
    JUEGO = "juego"  #: La carpeta de Skyrim: lo que MO2 no maneja.


@dataclass(frozen=True, slots=True)
class Proveedor:
    capa: Capa
    #: Nombre del mod, solo si la capa es un mod. Lo elige un tercero: va por ``sanitize_for_prompt`` antes de llegar a un LLM.
    mod: str | None = None


@dataclass(frozen=True, slots=True)
class Ubicacion:
    """Quién tiene un archivo."""

    #: El primero es el que usa el juego. Los demás están tapados: si se apaga el primero, sigue el segundo.
    proveedores: tuple[Proveedor, ...]
    #: No se pudieron revisar. Si alguno también lo tiene, va entre los ``proveedores`` según su prioridad.
    sin_revisar: tuple[Proveedor, ...] = ()
    #: Mods que lo tienen y están desactivados. Solo se buscan si no lo tiene nadie más.
    apagados: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CambiosDelPerfil:
    """En qué difiere lo activado ahora de lo que el juego tenía cargado cuando se cerró."""

    ya_no_estan: tuple[str, ...]  #: Plugins y DLL de SKSE.
    nuevos: tuple[str, ...]  #: Solo plugins: que una DLL no figure en el log puede ser que SKSE la rechazó.


@dataclass(frozen=True, slots=True)
class CarpetasDelPerfil:
    """Dónde mirar. Lo decide quien llama, nunca el log ni el modelo."""

    perfil: pathlib.Path  #: ``profiles/<perfil>``, con ``modlist.txt`` y ``plugins.txt``.
    mods: pathlib.Path
    overwrite: pathlib.Path
    juego: pathlib.Path  #: La que tiene ``SkyrimSE.exe``.


class VistaDelPerfil:
    """Lo que ve el juego a través de MO2. Vale para un diagnóstico: mira cada carpeta una sola vez y no se entera si después cambia."""

    def __init__(self, carpetas: CarpetasDelPerfil) -> None:
        self._perfil = carpetas.perfil
        self._juego = carpetas.juego
        self._listados: dict[pathlib.Path, Mapping[str, str] | None] = {}
        self._sin_revisar: set[Proveedor] = set()
        self._scripts_de_skse: Ubicacion | None = None
        try:
            # De menor a mayor prioridad.
            activos = read_enabled_mods(carpetas.perfil / "modlist.txt")
        except VfsAttestationError:
            raise PerfilNoLeidoError("No pude leer la lista de mods del perfil de MO2.") from None
        mods = self._listar(carpetas.mods)
        if mods is None:
            raise PerfilNoLeidoError("No pude abrir la carpeta de mods de MO2.")
        if self._listar(carpetas.juego / "Data") is None:
            raise PerfilNoLeidoError("No pude abrir la carpeta Data de Skyrim.")

        # Uno activado sin carpeta no aporta nada: MO2 también lo saltea.
        presentes = [real for nombre in reversed(activos) if (real := mods.get(nombre.lower())) is not None]
        self._capas = (
            (Proveedor(Capa.OVERWRITE), carpetas.overwrite),
            *((Proveedor(Capa.MOD, nombre), carpetas.mods / nombre) for nombre in presentes),
            (Proveedor(Capa.JUEGO), carpetas.juego / "Data"),
        )
        self._mods = [(nombre, carpetas.mods / nombre) for nombre in sorted(mods.values())]

    @property
    def sin_revisar(self) -> tuple[Proveedor, ...]:
        """Dónde no se pudo mirar en alguna de las búsquedas hechas hasta ahora."""
        return tuple(proveedor for proveedor, _ in self._capas if proveedor in self._sin_revisar)

    def ubicar_plugin(self, nombre: str) -> Ubicacion:
        return self._ubicar((nombre,))

    def ubicar_archivo(self, ruta: RutaDeArchivo) -> Ubicacion | None:
        """Una malla o textura suelta. ``None`` si la ruta es un pedazo: no alcanza para buscarla. No mira dentro de los ``.bsa``."""
        return self._ubicar(tuple(ruta.ruta.split("/"))) if ruta.exacta else None

    def ubicar_script(self, nombre: str) -> Ubicacion | None:
        """Un script suelto; ``None`` si también lo trae el juego o SKSE: son los que usan todos los demás. No mira dentro de los ``.bsa``."""
        if self._scripts_de_skse is None:
            # Muchos los instalan como un mod más: lo delata ``skse.pex``.
            self._scripts_de_skse = self._ubicar((_CARPETA_DE_SCRIPTS, "skse.pex"))
        ubicacion, skse = self._ubicar((_CARPETA_DE_SCRIPTS, f"{nombre}.pex")), self._scripts_de_skse
        de_todos = {Proveedor(Capa.JUEGO), *skse.proveedores}
        es_de_todos = not de_todos.isdisjoint(ubicacion.proveedores)
        return None if es_de_todos or not set(skse.apagados).isdisjoint(ubicacion.apagados) else ubicacion

    def ubicar_modulo(self, nombre: str) -> Ubicacion:
        """Una DLL de SKSE o, si no hay ninguna con ese nombre, lo que esté junto a ``SkyrimSE.exe``: el propio juego o ENB."""
        ubicacion = self._ubicar((*_CARPETA_DE_DLLS, nombre))
        junto_al_juego = self._tiene(self._juego, (nombre,))
        if ubicacion.proveedores or junto_al_juego is False:
            return ubicacion
        juego = Proveedor(Capa.JUEGO)
        if junto_al_juego is None:
            self._sin_revisar.add(juego)
            return replace(ubicacion, sin_revisar=(*ubicacion.sin_revisar, juego))
        return Ubicacion(proveedores=(juego,), sin_revisar=ubicacion.sin_revisar)

    def cambios_desde(self, crash: CrashLog) -> CambiosDelPerfil:
        """Compara lo que el juego cargaría ahora con lo que tenía cargado cuando se cerró.

        De los plugins, carga los activados que están en el disco. Los masters oficiales y los que declara ``Skyrim.ccc`` están
        siempre activados, aunque MO2 no los escriba en ``plugins.txt``. Si se cerró antes de cargar ninguno, o el log no los
        lista, no hay con qué comparar. De las DLL de SKSE solo dice cuáles ya no están.
        """
        try:
            if "plugins.txt" not in (self._listar(self._perfil) or {}):
                raise VfsAttestationError("el perfil no tiene plugins.txt")
            activos = read_enabled_plugins(self._perfil / "plugins.txt", game_data_dir=self._juego / "Data")
        except VfsAttestationError:
            raise PerfilNoLeidoError("No pude leer la lista de plugins del perfil de MO2.") from None
        capas = [self._listar(raiz) for _, raiz in self._capas]
        en_el_disco = {nombre for capa in capas for nombre in capa or ()}
        # Si no se pudo mirar en todos lados, o el nombre se guardó en otro idioma, no se sabe si falta: no es un cambio.
        de_ahora = {
            _comparable(nombre)
            for nombre in activos
            if nombre.lower() in en_el_disco or None in capas or not nombre.isascii()
        }
        plugins = crash.plugins or ()
        del_crash = {_comparable(plugin.nombre) for plugin in plugins}
        return CambiosDelPerfil(
            ya_no_estan=(
                *(plugin.nombre for plugin in plugins if _comparable(plugin.nombre) not in de_ahora),
                *(dll.nombre for dll in crash.dlls_de_skse or () if self._ya_no_esta(dll.nombre)),
            ),
            nuevos=tuple(
                nombre
                for nombre in activos
                if del_crash and _comparable(nombre) not in del_crash and nombre.lower() in en_el_disco
            ),
        )

    def dlls_sin_anotar(self, crash: CrashLog) -> tuple[str, ...]:
        """Las DLL de mods que el juego tenía cargadas y el log no llegó a listar: si hay alguna, le falta el final."""
        donde = [(dll, self._ubicar((*_CARPETA_DE_DLLS, dll))) for dll in crash.sin_anotar]
        return tuple(dll for dll, ubicacion in donde if ubicacion.proveedores or ubicacion.apagados)

    def _ya_no_esta(self, dll: str) -> bool:
        ubicacion = self.ubicar_modulo(dll)
        # De un nombre que el log no pudo escribir bien no se sabe si está.
        return not ubicacion.proveedores and not ubicacion.sin_revisar and "?" not in _comparable(dll)

    def _ubicar(self, partes: tuple[str, ...]) -> Ubicacion:
        proveedores: list[Proveedor] = []
        sin_revisar: list[Proveedor] = []
        for proveedor, raiz in self._capas:
            lo_tiene = self._tiene(raiz, partes)
            if lo_tiene:
                proveedores.append(proveedor)
            elif lo_tiene is None:
                sin_revisar.append(proveedor)
        self._sin_revisar.update(sin_revisar)
        # Si no lo tiene ninguno activado, el que lo tenga está apagado.
        apagados = () if proveedores else tuple(mod for mod, raiz in self._mods if self._tiene(raiz, partes))
        return Ubicacion(tuple(proveedores), tuple(sin_revisar), apagados)

    def _tiene(self, raiz: pathlib.Path, partes: tuple[str, ...]) -> bool | None:
        """¿Hay un archivo común en *raiz*/*partes*, sin distinguir mayúsculas? ``None`` si no se pudo mirar."""
        actual = raiz
        for parte in partes:
            contenido = self._listar(actual)
            if contenido is None:
                return None
            real = contenido.get(parte.lower())
            if real is None:
                return False
            actual /= real
        try:
            tipo, info = link_kind_and_identity_or_raise(actual)
        except OSError:
            return None
        return None if info is None or tipo is not None else stat.S_ISREG(info.st_mode)

    def _listar(self, carpeta: pathlib.Path) -> Mapping[str, str] | None:
        if carpeta not in self._listados:
            self._listados[carpeta] = _listar(carpeta)
        return self._listados[carpeta]


def plugin_de_form_id(plugins: Iterable[PluginDelJuego], form_id: int) -> str | None:
    """El plugin que creó el objeto, o ``None`` si se creó durante la partida o el número no es de ninguno de *plugins*."""
    indice = form_id >> 24
    if indice == _DE_LA_PARTIDA:
        return None
    light = indice == _LIGHT
    if light:
        indice = form_id >> 12 & 0xFFF
    return next((plugin.nombre for plugin in plugins if (plugin.light, plugin.indice) == (light, indice)), None)


def plugins_de_objeto(crash: CrashLog, objeto: ObjetoDelJuego) -> tuple[str, ...]:
    """Los plugins que tocan un objeto, del que lo crea al que gana. El log puede nombrar solo al último: al primero lo dice el FormID."""
    creador = None if objeto.form_id is None else plugin_de_form_id(crash.plugins or (), objeto.form_id)
    if creador is None or creador.lower() in {nombre.lower() for nombre in objeto.plugins}:
        return objeto.plugins
    return (creador, *objeto.plugins)


def _listar(carpeta: pathlib.Path) -> dict[str, str] | None:
    """Nombre en minúsculas → nombre real; ``None`` si no se pudo mirar o es un enlace.

    Que no exista es no poder mirar: lo que se busca acá figuraba en un listado o lo declaró la configuración.
    """
    try:
        tipo, info = link_kind_and_identity_or_raise(carpeta)
        if info is None or tipo is not None:
            return None
        if not stat.S_ISDIR(info.st_mode):
            return {}
        with os.scandir(carpeta) as entradas:
            return {entrada.name.lower(): entrada.name for entrada in entradas}
    except OSError:
        return None


def _comparable(nombre: str) -> str:
    """Para comparar nombres que el log y ``plugins.txt`` guardan distinto, según el idioma de Windows."""
    return _NO_ASCII.sub("?", nombre.lower())
