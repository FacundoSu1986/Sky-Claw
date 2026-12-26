"""El diagnóstico del último crash con las carpetas y el perfil de esta sesión.

Es la única puerta para la ventana y para el chat: las dos llaman acá, así que contestan lo mismo. Mira el disco y es síncrona: desde el
event loop se llama con ``asyncio.to_thread``.
"""

from __future__ import annotations

import logging
import pathlib
from typing import Any, Final, Protocol

from sky_claw.local.crash_juego.correlacion import CarpetasDelPerfil
from sky_claw.local.crash_juego.diagnostico import DiagnosticoDeCrash
from sky_claw.local.crash_juego.fuentes import documentos_del_usuario
from sky_claw.local.crash_juego.modelos import MotivoInconcluso
from sky_claw.local.crash_juego.reglas import inconcluso
from sky_claw.local.crash_juego.servicio import diagnosticar_crash

__all__ = ["PATRON_DE_CRASH_ID", "RutasDeLaSesion", "diagnosticar_crash_de_la_sesion"]

logger = logging.getLogger(__name__)

#: La forma de ``DatosDelCrash.id``.
PATRON_DE_CRASH_ID: Final = r"^[0-9a-f]{12}$"
#: Qué falta → la línea de ``config.toml`` que lo dice, con las comillas que aceptan las barras de Windows.
_LINEA_DE_CONFIG: Final = {
    "Mod Organizer 2": r"mo2_root = '''D:\ruta\a\MO2'''",
    "Skyrim": r"skyrim_path = '''D:\ruta\a\Skyrim Special Edition'''",
}


class _Raices(Protocol):
    @property
    def data_root(self) -> pathlib.Path: ...
    @property
    def mods_dir(self) -> pathlib.Path: ...


class RutasDeLaSesion(Protocol):
    """Lo único que hace falta de ``PathResolutionService``."""

    def raices_de_instancia_mo2(self) -> _Raices: ...
    def get_skyrim_path(self) -> pathlib.Path | None: ...


def diagnosticar_crash_de_la_sesion(
    rutas: RutasDeLaSesion | None, *, perfil: str, crash_id: str | None = None
) -> dict[str, Any]:
    """``DiagnosticoDeCrash`` como JSON. No levanta y no escribe nada."""
    return _diagnosticar(rutas, perfil, crash_id).model_dump(mode="json")


def _diagnosticar(rutas: RutasDeLaSesion | None, perfil: str, crash_id: str | None) -> DiagnosticoDeCrash:
    if rutas is None:
        return _no_se_donde_esta("Mod Organizer 2")
    try:
        raices = rutas.raices_de_instancia_mo2()
        juego = rutas.get_skyrim_path()
    except (OSError, RuntimeError) as error:
        # El texto del error trae rutas, y las rutas traen el usuario de Windows.
        logger.warning("Diagnóstico de crash: no se pudo ubicar la instancia de MO2 (%s)", type(error).__name__)
        return _no_se_donde_esta("Mod Organizer 2")
    if juego is None:
        return _no_se_donde_esta("Skyrim")
    carpetas = CarpetasDelPerfil(
        perfil=raices.data_root / "profiles" / perfil,
        mods=raices.mods_dir,
        overwrite=raices.data_root / "overwrite",
        juego=juego,
    )
    return diagnosticar_crash(documentos=documentos_del_usuario(), carpetas=carpetas, crash_id=crash_id)


def _no_se_donde_esta(que: str) -> DiagnosticoDeCrash:
    texto = f"No sé en qué carpeta está {que}."
    guia = (
        f"Escribí {_LINEA_DE_CONFIG[que]} arriba de todo en ~/.sky_claw/config.toml, con tu carpeta.",
        "Reiniciá Sky-Claw y volvé a probar.",
    )
    return inconcluso(MotivoInconcluso.PERFIL_ILEGIBLE, texto).con(success=False, message=texto, guia=guia)
