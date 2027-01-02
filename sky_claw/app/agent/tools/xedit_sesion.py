"""Un solo ejecutor de diagnósticos por sesión, sin las operaciones de parcheo del orquestador."""

from __future__ import annotations

import os
import pathlib
from collections.abc import Callable
from typing import TYPE_CHECKING

from sky_claw.app.security.links import exigir_contencion_fisica, link_kind_or_raise
from sky_claw.app.security.path_validator import assert_safe_component
from sky_claw.config import SystemPaths
from sky_claw.local.discovery.registry import EXTERNAL_TOOL_REGISTRY

from .xedit_policy import XEDIT_AGENT_CANONICAL_SCRIPTS

if TYPE_CHECKING:
    from sky_claw.app.core.path_resolver import PathResolutionService
    from sky_claw.app.security.path_validator import PathValidator
    from sky_claw.local.xedit.runner import XEditRunner


class DiagnosticoNoDisponibleError(Exception):
    """El mensaje se puede mostrar en el chat sin revelar rutas locales."""


class ProveedorXEditLectura:
    """Lo llama el registro bajo su candado, en un hilo y después de validar la petición."""

    def __init__(
        self,
        *,
        resolver: PathResolutionService,
        validator: PathValidator,
        ruta_configurada: Callable[[], str],
    ) -> None:
        self._resolver = resolver
        self._validator = validator
        self._ruta_configurada = ruta_configurada
        self._clave: tuple[pathlib.Path, pathlib.Path] | None = None
        self._runner: XEditRunner | None = None

    def __call__(self, plugins: list[str]) -> XEditRunner:
        from sky_claw.local.xedit.runner import XEditRunner

        # El entorno del operador tiene precedencia incluso cuando falla. setup_tools
        # puede registrar el ejecutable después del arranque. Nunca ampliamos el sandbox.
        if os.environ.get("XEDIT_PATH"):
            exe = self._resolver.get_xedit_path()
        else:
            exe = self._resolver.validate_env_path(self._ruta_configurada(), "XEDIT_PATH")
        nombres = {nombre.casefold() for nombre in EXTERNAL_TOOL_REGISTRY["xedit"].exe_names}
        nombres.update(("sseedit64.exe", "xedit64.exe"))
        if exe is None or exe.name.casefold() not in nombres or not exe.is_file():
            raise DiagnosticoNoDisponibleError(
                "No hay un xEdit válido en las rutas permitidas. Usá setup_tools o indicá la ruta absoluta "
                "de SSEEdit en XEDIT_PATH antes de iniciar Sky-Claw."
            )
        juego = self._resolver.get_skyrim_path()
        if juego is None or not (juego / "Data").is_dir():
            raise DiagnosticoNoDisponibleError("Revisá la instalación seleccionada de Skyrim y su carpeta Data.")

        # Este runner usa -D:Data físico. No presentar una lista parcial como un perfil sin conflictos.
        data = exigir_contencion_fisica(juego, juego / "Data", exigir_existencia=True)
        for plugin in plugins:
            assert_safe_component(plugin, field="plugin")
            if plugin.startswith("-") or not plugin.lower().endswith((".esp", ".esm", ".esl")):
                raise DiagnosticoNoDisponibleError("Nombre de plugin inválido para xEdit.")
            archivo = data / plugin
            if link_kind_or_raise(archivo) or not archivo.is_file():
                raise DiagnosticoNoDisponibleError(
                    "xEdit no ve todos los plugins en Data. Este diagnóstico no incluye los mods virtuales de MO2."
                )

        # El staging escribe junto al ejecutable. Un enlace no puede redirigir la escritura.
        scripts = exigir_contencion_fisica(exe.parent, exe.parent / "Edit Scripts")
        for nombre in XEDIT_AGENT_CANONICAL_SCRIPTS:
            destino = scripts / nombre
            if link_kind_or_raise(destino) or (destino.exists() and destino.stat().st_nlink > 1):
                raise DiagnosticoNoDisponibleError("La carpeta de scripts de xEdit contiene enlaces no admitidos.")

        if self._runner is None or self._clave != (exe, juego):
            self._runner = XEditRunner(
                xedit_path=exe,
                game_path=juego,
                output_dir=SystemPaths.runtime_state_dir() / "xedit_chat",
                path_validator=self._validator,
                seleccion_privada=True,
            )
            self._clave = (exe, juego)
        return self._runner
