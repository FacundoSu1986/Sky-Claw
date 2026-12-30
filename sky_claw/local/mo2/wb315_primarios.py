"""Cruce del perfil externo de WB315 con la declaración de primarios del juego."""

from __future__ import annotations

import codecs
import hashlib
import stat
from dataclasses import dataclass
from pathlib import Path

from sky_claw.local.loot.orden_perfil import OrdenPerfil
from sky_claw.local.loot.outcome import parse_load_order_bytes
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.vista_stock import validar_nombre
from sky_claw.local.mo2.plugin_sources import OFFICIAL_MASTERS, lineas_contenido_cc
from sky_claw.local.mo2.wb315_lista_ampliada import PRIMARIOS
from sky_claw.local.mo2.wb315_perfil import Orden
from sky_claw.local.mo2.wrye_bash_contract import _path
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME

_MAXIMO = 1024**2


def _leer(ruta: Path) -> bytes:
    ruta = _path(ruta)
    info = ruta.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAXIMO:
        raise ValueError("Se esperaba un archivo de selección pequeño y regular.")
    with ruta.open("rb") as f:
        datos = f.read(_MAXIMO + 1)
    if len(datos) != info.st_size:
        raise ValueError("Cambió el tamaño de un archivo de selección.")
    return datos


def _filas(datos: bytes) -> tuple[str, ...]:
    """Usar el mismo separador, BOM, comentarios y asteriscos que la pareja de LOOT."""
    filas = parse_load_order_bytes(datos.removeprefix(codecs.BOM_UTF8))
    try:
        datos.decode("utf-8")
        codificacion = "utf-8"
    except UnicodeDecodeError:
        codificacion = "cp1252"
    return tuple(("*" if activo else "") + nombre.decode(codificacion) for nombre, activo in filas)


def _implicitos(datos: bytes | None) -> frozenset[str]:
    # Los nombres oficiales admitidos en esta edición son ASCII. Una declaración
    # ambigua no equivale a Skyrim.ccc ausente, incluso si se listaron todos.
    vistos = {n.lower() for n in OFFICIAL_MASTERS}
    for linea in lineas_contenido_cc(datos or b""):
        clave = validar_nombre(linea.decode("ascii")).lower()
        if (
            clave in vistos
            or clave.startswith("#")
            or clave == BASHED_PATCH_NAME.lower()
            or not clave.endswith((".esm", ".esp", ".esl"))
        ):
            raise ValueError("Contenido primario ambiguo en Skyrim.ccc.")
        vistos.add(clave)
    return frozenset(vistos)


@dataclass(frozen=True, slots=True)
class SeleccionExterna:
    """Una sola captura para interpretar el orden y acreditar los bytes leídos."""

    completo: bytes
    plugins: bytes
    contenido: bytes | None

    def huellas(self) -> dict[str, str | None]:
        return {
            "loadorder.txt": hashlib.sha256(self.completo).hexdigest(),
            "plugins.txt": hashlib.sha256(self.plugins).hexdigest(),
            "skyrim.ccc": hashlib.sha256(self.contenido).hexdigest() if self.contenido is not None else None,
        }

    def orden(self) -> Orden:
        implicitos = _implicitos(self.contenido)
        OrdenPerfil.comprobar(self.completo, self.plugins, implicitos)
        filas = _filas(self.plugins)
        lista = Orden(_filas(self.completo), tuple(n for n in filas if not n.startswith("*")))
        if any(n.lower() in implicitos for n in lista.orden[len(PRIMARIOS) :]):
            raise ValueError("La instalación incluye otros primarios que el motor no admite.")
        # LOOT filtra primarios en ambos archivos. WB exige además que todo
        # primario explícito ocupe su posición y esté activo, con la misma grafía.
        presentes = set(filas)
        esperadas = tuple(
            fila
            for fila in lista.plugins(True)
            if fila.removeprefix("*").lower() not in implicitos or fila in presentes
        )
        if filas != esperadas:
            raise ValueError("Activación u orden de los primarios incompatibles con WB315.")
        return lista


def capturar(carpeta: Path, juego: Path) -> SeleccionExterna:
    declaracion = _path(juego / "Skyrim.ccc")
    try:
        declaracion.stat()
    except FileNotFoundError:
        contenido = None
    else:
        contenido = _leer(declaracion)
    return SeleccionExterna(_leer(carpeta / "loadorder.txt"), _leer(carpeta / "plugins.txt"), contenido)
