"""Una instancia de MO2 de mentira, con su carpeta de Skyrim, para los tests que miran un perfil en el disco."""

from __future__ import annotations

import pathlib

from sky_claw.local.crash_juego.correlacion import CarpetasDelPerfil, VistaDelPerfil


class InstanciaDeMO2:
    """``modlist`` va como en el disco: la primera línea es la de mayor prioridad."""

    def __init__(self, raiz: pathlib.Path) -> None:
        self.raiz = raiz
        self.carpetas = CarpetasDelPerfil(
            perfil=raiz / "mo2" / "profiles" / "Default",
            mods=raiz / "mo2" / "mods",
            overwrite=raiz / "mo2" / "overwrite",
            juego=raiz / "juego",
        )
        for carpeta in (self.carpetas.perfil, self.carpetas.mods, self.carpetas.overwrite):
            carpeta.mkdir(parents=True)
        self.poner(self.carpetas.juego, "SkyrimSE.exe", "Data/Skyrim.esm")
        self.modlist()
        self.plugins()

    def poner(self, carpeta: pathlib.Path, *archivos: str) -> None:
        for archivo in archivos:
            ruta = carpeta / archivo
            ruta.parent.mkdir(parents=True, exist_ok=True)
            ruta.write_bytes(b"x")

    def mod(self, nombre: str, *archivos: str) -> None:
        (self.carpetas.mods / nombre).mkdir()
        self.poner(self.carpetas.mods / nombre, *archivos)

    def modlist(self, *lineas: str) -> None:
        (self.carpetas.perfil / "modlist.txt").write_text("\n".join(("# MO2", *lineas, "")), encoding="utf-8")

    def plugins(self, *lineas: str) -> None:
        (self.carpetas.perfil / "plugins.txt").write_text("\n".join(("# MO2", *lineas, "")), encoding="cp1252")

    def vista(self) -> VistaDelPerfil:
        return VistaDelPerfil(self.carpetas)
