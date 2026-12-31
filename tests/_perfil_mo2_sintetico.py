"""Perfil MO2 sintético, del tamaño que haga falta, sin Skyrim ni MO2 instalados.

Existe para anticipar en CI los defectos que solo aparecen con listas grandes: hasta ahora los
perfiles de los tests tenían un puñado de plugins y los rigs reales documentados son chicos, así que
un límite mal contado o un nombre de plugin legal pero raro no se veía hasta que lo sufría un usuario.

Qué es real y qué no:

* Los plugins traen un header TES4 bien formado (``HEDR`` + ``MAST``) con sus flags verdaderos; el
  cuerpo está vacío porque ningún sensor del preflight lo abre.
* El árbol es el de MO2 portable: ``mods/<mod>/<plugin>``, ``overwrite``, ``profiles/<perfil>`` con
  ``modlist.txt`` / ``plugins.txt`` / ``loadorder.txt``, y ``Data`` del juego con los masters oficiales.
* ``plugins.txt`` **no** lista los masters oficiales, igual que MO2: el motor los carga siempre.
* NO reproduce la USVFS ni los tiempos de LOOT, xEdit o DynDOLOD: eso sigue siendo del rig real.
"""

from __future__ import annotations

import pathlib
import struct
from dataclasses import dataclass

from sky_claw.app.core.path_resolver import PathResolutionService
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.mo2.plugin_sources import OFFICIAL_MASTERS

PERFIL = "Default"
_FLAG_MASTER = 0x00000001
_FLAG_LIGHT = 0x00000200

#: Nombres legales en Windows y frecuentes en listas reales, que una regex ASCII estrecha rechaza.
NOMBRES_RAROS: tuple[str, ...] = (
    "Bashed Patch, 0.esp",
    "Autor's Patch.esp",
    "Mod (Parche).esp",
    "Armas & Armaduras.esp",
    "[Autor] Armadura.esp",
    "Mod+Extra.esp",
    "Ciudad Ñandú.esp",
    "MAYUSCULAS.ESP",
)


@dataclass(frozen=True)
class PerfilSintetico:
    """Rutas y contenido del perfil armado."""

    raiz: pathlib.Path
    game: pathlib.Path
    mo2: pathlib.Path
    plugins: tuple[str, ...]

    @property
    def dir_perfil(self) -> pathlib.Path:
        return self.mo2 / "profiles" / PERFIL

    @property
    def mods(self) -> pathlib.Path:
        return self.mo2 / "mods"

    def resolver(self) -> PathResolutionService:
        """El ``PathResolutionService`` de producción sobre este árbol (requiere ``SKYRIM_PATH``)."""
        return PathResolutionService(
            path_validator=PathValidator(roots=[self.raiz]),
            profile_name=PERFIL,
            mo2_install_dir=self.mo2,
        )

    def reescribir_plugins_txt(self, plugins: tuple[str, ...]) -> None:
        """Reemplaza ``plugins.txt`` y ``loadorder.txt`` sin tocar los archivos de plugin."""
        self.dir_perfil.joinpath("plugins.txt").write_text("".join(f"*{p}\n" for p in plugins), encoding="utf-8")
        self.dir_perfil.joinpath("loadorder.txt").write_text(
            "".join(f"{p}\n" for p in (*OFFICIAL_MASTERS, *plugins)), encoding="utf-8"
        )

    def agregar_mod(
        self,
        nombre: str,
        plugins: tuple[str, ...],
        *,
        habilitado: bool,
        light: bool = False,
        masters: tuple[str, ...] | None = None,
        form_version: int = 44,
    ) -> None:
        """Suma una carpeta de mod con copias de *plugins*, con la prioridad MÁS ALTA de la lista.

        MO2 escribe ``modlist.txt`` de mayor a menor prioridad: la primera línea es la que gana.
        *masters* y *form_version* van a :func:`escribir_plugin`.
        """
        carpeta = self.mods / nombre
        carpeta.mkdir()
        for plugin in plugins:
            escribir_plugin(carpeta / plugin, light=light, masters=masters, form_version=form_version)
        modlist = self.dir_perfil / "modlist.txt"
        previo = modlist.read_text(encoding="utf-8")
        modlist.write_text(f"{'+' if habilitado else '-'}{nombre}\n{previo}", encoding="utf-8")


def escribir_plugin(
    ruta: pathlib.Path,
    *,
    light: bool = False,
    master: bool = False,
    masters: tuple[str, ...] | None = None,
    form_version: int = 44,
    descripcion: str = "",
) -> None:
    """Plugin con header TES4 válido y los flags pedidos.

    Args:
        masters: Los que declara. Sin pasarlos, los oficiales (o ninguno si es *master*).
        form_version: 44 es Skyrim SE; 43, un plugin de LE sin portear.
    """
    if masters is None:
        masters = () if master else OFFICIAL_MASTERS
    datos = b"HEDR" + struct.pack("<H", 12) + struct.pack("<fiI", 1.7, 0, 0x800)
    if descripcion:
        texto = descripcion.encode("cp1252") + b"\x00"
        datos += b"SNAM" + struct.pack("<H", len(texto)) + texto
    for nombre in masters:
        zstring = nombre.encode("cp1252") + b"\x00"
        datos += b"MAST" + struct.pack("<H", len(zstring)) + zstring
        datos += b"DATA" + struct.pack("<H", 8) + b"\x00" * 8
    flags = (_FLAG_LIGHT if light else 0) | (_FLAG_MASTER if master else 0)
    ruta.write_bytes(b"TES4" + struct.pack("<IIIIHH", len(datos), flags, 0, 0, form_version, 0) + datos)


def sembrar_synthesis(carpeta: pathlib.Path) -> None:
    """Salida válida sin masters para aislar las pruebas del perfil de la presencia del juego."""
    escribir_plugin(
        carpeta / "Synthesis.esp",
        masters=(),
        descripcion="Parche de Synthesis de prueba para el perfil temporal de MO2.",
    )


def crear_perfil(
    raiz: pathlib.Path,
    *,
    full: int = 0,
    espfe: int = 0,
    esl: int = 0,
    sin_plugin: int = 0,
    con_nombres_raros: bool = False,
) -> PerfilSintetico:
    """Arma el perfil bajo *raiz*. Los totales son EXACTOS y no incluyen a los masters oficiales.

    Args:
        full: ``.esp`` que ocupan un slot del pool de 254.
        espfe: ``.esp`` con el flag light: parecen full por la extensión y no lo son.
        esl: ``.esl``.
        sin_plugin: mods de solo assets (la mayoría en una lista real).
        con_nombres_raros: reemplaza los primeros ESPFE por :data:`NOMBRES_RAROS`.
    """
    game, mo2 = raiz / "Skyrim", raiz / "MO2"
    (game / "Data").mkdir(parents=True)
    for oficial in OFFICIAL_MASTERS:
        escribir_plugin(game / "Data" / oficial, master=True)
    (mo2 / "overwrite").mkdir(parents=True)

    nombres_espfe = [f"Parche ligero {i:04d} - Compat.esp" for i in range(espfe)]
    if con_nombres_raros:
        if espfe < len(NOMBRES_RAROS):
            raise ValueError(f"hacen falta al menos {len(NOMBRES_RAROS)} ESPFE para los nombres raros")
        nombres_espfe[: len(NOMBRES_RAROS)] = NOMBRES_RAROS
    plugins = [
        *((f"Contenido {i:04d}.esp", False) for i in range(full)),
        *((nombre, True) for nombre in nombres_espfe),
        *((f"Ligero {i:04d}.esl", True) for i in range(esl)),
    ]

    carpetas: list[str] = []
    for i, (nombre, light) in enumerate(plugins):
        carpetas.append(f"Mod {i:04d}")
        carpeta = mo2 / "mods" / carpetas[-1]
        carpeta.mkdir(parents=True)
        escribir_plugin(carpeta / nombre, light=light)
    for i in range(sin_plugin):
        carpetas.append(f"Assets {i:04d}")
        (mo2 / "mods" / carpetas[-1]).mkdir(parents=True)

    perfil = PerfilSintetico(raiz=raiz, game=game, mo2=mo2, plugins=tuple(nombre for nombre, _ in plugins))
    perfil.dir_perfil.mkdir(parents=True)
    perfil.dir_perfil.joinpath("modlist.txt").write_text("".join(f"+{c}\n" for c in carpetas), encoding="utf-8")
    perfil.reescribir_plugins_txt(perfil.plugins)
    return perfil
