"""BodySlide PR 4b1 — qué preset se le sugiere al operador (D-J2, D-K). Solo lecturas.

Brief: ``docs/design/specs/2026-12-06-bodyslide-pr4-brief.md`` §3.

Una sugerencia nunca es una elección: este módulo solo lee y marca, como mucho, un preset que ya está
en la lista verificada (D-J). Guardar sigue siendo una acción del operador por
``bodyslide_presets.guardar_preset_de_grupo``. ``tests/test_bodyslide_eleccion_de_preset.py`` congela
por AST que acá no haya operaciones de escritura.

Fuentes de las lecturas:

- ``SelectedPreset``: ``<AppDir>/BodySlide.xml``, hijo de ``<BodySlideConfig>`` (upstream v6.2.0,
  ``BodySlideAppBuild.cpp``; auditoría de PR 1). Es un valor único de BodySlide, no uno por grupo.
- OBody NG instala ``SKSE/Plugins/OBody.dll`` y AutoBody ``SKSE/Plugins/autoBodyAE.dll`` (validador de
  instalación de SynthEBD). Que esos mods pidan construir con :data:`PRESET_SIN_MORFOS` es la decisión
  D-K del brief: se sugiere y el operador confirma.
"""

from __future__ import annotations

import enum
import logging
import pathlib
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import defusedxml.ElementTree as DefusedElementTree
from defusedxml import DefusedXmlException

from sky_claw.local.mo2.ganadores import GanadoresDelPerfil

logger = logging.getLogger(__name__)

#: El preset sin morfos horneados que necesitan los distribuidores de cuerpos en tiempo de juego (D-K).
PRESET_SIN_MORFOS = "Zeroed Sliders"
#: El de HIMBO, según la guía de OBody NG (NO_VERIFICADO: Nexus no es accesible desde el entorno de CI).
PRESET_SIN_MORFOS_HIMBO = "HIMBO Zero for OBody"
#: Presets en cero que se reconocen, en orden de preferencia. Se sugiere el primero que esté verificado para
#: el grupo, sin mirar el nombre del grupo. Reconocer el nombre no prueba que los morfos estén en cero: por
#: eso es solo una sugerencia que el operador confirma.
PRESETS_SIN_MORFOS: tuple[str, ...] = (PRESET_SIN_MORFOS, PRESET_SIN_MORFOS_HIMBO)
#: Config de la app de BodySlide, junto al ejecutable (mismo ``AppDir`` que journalea el runner).
NOMBRE_DE_LA_CONFIG_DE_LA_APP = "BodySlide.xml"
#: Tope de lectura de ``BodySlide.xml``: el mismo que el journal acepta para una config de BodySlide.
TOPE_DE_BYTES_DE_LA_CONFIG = 4 * 1024 * 1024
#: Prefijo Data-relativo que se indexa para detectar los mods de cuerpo.
PREFIJO_DE_PLUGINS_SKSE = "SKSE/Plugins"


class PresetsNoLegiblesError(Exception):
    """La lista de presets verificados no se pudo calcular: no se ofrece una lista inventada."""


class ModDeCuerpo(enum.StrEnum):
    OBODY_NG = "OBody NG"
    AUTOBODY = "AutoBody"


#: Archivo que delata a cada mod de cuerpo en la vista del perfil (sin distinguir mayúsculas).
ARCHIVO_DE_CADA_MOD: dict[ModDeCuerpo, str] = {
    ModDeCuerpo.OBODY_NG: f"{PREFIJO_DE_PLUGINS_SKSE}/OBody.dll",
    ModDeCuerpo.AUTOBODY: f"{PREFIJO_DE_PLUGINS_SKSE}/autoBodyAE.dll",
}


class OrigenDeLaSugerencia(enum.StrEnum):
    GUARDADO = "guardado"
    MOD_DE_CUERPO = "mod_de_cuerpo"
    ULTIMO_DE_BODYSLIDE = "ultimo_de_bodyslide"
    NINGUNO = "ninguno"


@dataclass(frozen=True, slots=True)
class SugerenciaDePreset:
    """El preset que la vista muestra ya marcado (o ninguno) y de dónde sale."""

    preset: str | None
    origen: OrigenDeLaSugerencia


@dataclass(frozen=True, slots=True)
class EleccionDePreset:
    """Lo que necesita la vista de elección de un grupo: la lista, lo guardado y la sugerencia."""

    grupo: str
    verificados: tuple[str, ...]
    guardado: str | None
    sugerencia: SugerenciaDePreset


def eleccion_como_dict(eleccion: EleccionDePreset) -> dict[str, Any]:
    """La forma en que las dos superficies (GUI y agente LLM) describen la elección de un grupo.

    Una sola función para las dos: si la GUI y el agente armaran el dict por su cuenta, un campo
    nuevo llegaría a una superficie y no a la otra.
    """
    return {
        "group": eleccion.grupo,
        "verificados": list(eleccion.verificados),
        "guardado": eleccion.guardado,
        "sugerencia": {"preset": eleccion.sugerencia.preset, "origen": eleccion.sugerencia.origen.value},
    }


def detectar_mods_de_cuerpo(ganadores: GanadoresDelPerfil) -> frozenset[ModDeCuerpo]:
    """Los mods de cuerpo que la vista del perfil provee (indexada con :data:`PREFIJO_DE_PLUGINS_SKSE`)."""
    return frozenset(mod for mod, ruta in ARCHIVO_DE_CADA_MOD.items() if ganadores.ganador(ruta) is not None)


def leer_preset_seleccionado(exe: pathlib.Path) -> str | None:
    """El ``SelectedPreset`` de ``BodySlide.xml`` junto a *exe*, o ``None`` si no hay uno inequívoco.

    Es solo una fuente de sugerencia: cualquier duda (archivo ausente, grande, ilegible, hostil, con
    otra raíz o con el valor repetido) da ``None`` y la vista muestra la lista sin marcar.
    """
    ruta = exe.parent / NOMBRE_DE_LA_CONFIG_DE_LA_APP
    try:
        with ruta.open("rb") as fh:
            contenido = fh.read(TOPE_DE_BYTES_DE_LA_CONFIG + 1)
    except OSError as exc:
        logger.debug("BodySlide.xml no se pudo leer (%s): sin sugerencia del último preset", exc)
        return None
    if len(contenido) > TOPE_DE_BYTES_DE_LA_CONFIG:
        logger.debug("BodySlide.xml supera el tope de lectura: sin sugerencia del último preset")
        return None
    try:
        # ``defusedxml``: la config la escribe otra aplicación y puede tocarla un mod.
        raiz: ET.Element = DefusedElementTree.fromstring(
            contenido, forbid_dtd=True, forbid_entities=True, forbid_external=True
        )
    except (ET.ParseError, DefusedXmlException, LookupError, ValueError) as exc:
        logger.debug("BodySlide.xml no es XML válido (%s): sin sugerencia del último preset", exc)
        return None
    if raiz.tag != "BodySlideConfig":
        return None
    nodos = raiz.findall("SelectedPreset")
    if len(nodos) != 1:
        return None
    valor = nodos[0].text or ""
    # Exacto: recortar convertiría un nombre con espacios en otro preset de la lista verificada.
    if not valor or valor != valor.strip():
        return None
    return valor


def sugerir_preset(
    *,
    verificados: Sequence[str],
    guardado: str | None,
    seleccionado: str | None,
    mods_de_cuerpo: frozenset[ModDeCuerpo],
) -> SugerenciaDePreset:
    """El preset que se muestra marcado, en este orden, y solo si está en *verificados*.

    1. El que el operador ya guardó para el grupo.
    2. El primero de :data:`PRESETS_SIN_MORFOS` que esté verificado, si el perfil tiene un mod de cuerpo
       (D-K): construir con otro preset sumaría sus morfos a los que el mod aplica en el juego.
    3. El último preset que usó BodySlide (D-J2).
    """
    if guardado is not None and guardado in verificados:
        return SugerenciaDePreset(preset=guardado, origen=OrigenDeLaSugerencia.GUARDADO)
    if mods_de_cuerpo:
        for en_cero in PRESETS_SIN_MORFOS:
            if en_cero in verificados:
                return SugerenciaDePreset(preset=en_cero, origen=OrigenDeLaSugerencia.MOD_DE_CUERPO)
    if seleccionado is not None and seleccionado in verificados:
        return SugerenciaDePreset(preset=seleccionado, origen=OrigenDeLaSugerencia.ULTIMO_DE_BODYSLIDE)
    return SugerenciaDePreset(preset=None, origen=OrigenDeLaSugerencia.NINGUNO)


__all__ = [
    "ARCHIVO_DE_CADA_MOD",
    "NOMBRE_DE_LA_CONFIG_DE_LA_APP",
    "PREFIJO_DE_PLUGINS_SKSE",
    "PRESETS_SIN_MORFOS",
    "PRESET_SIN_MORFOS",
    "PRESET_SIN_MORFOS_HIMBO",
    "EleccionDePreset",
    "ModDeCuerpo",
    "OrigenDeLaSugerencia",
    "PresetsNoLegiblesError",
    "SugerenciaDePreset",
    "detectar_mods_de_cuerpo",
    "leer_preset_seleccionado",
    "sugerir_preset",
]
