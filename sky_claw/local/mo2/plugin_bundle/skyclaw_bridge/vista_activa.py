"""Consulta opcional de WB315 sobre el health del bridge. Sólo lee la API de MO2.

No abre archivos ni solicita cambios de perfil, lanzamientos o cierre de la interfaz.
El cliente y el plugin comparan el mismo inventario mediante una huella efímera.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import vista_stock
from .runtime import PROTOCOL_VERSION

_RAIZ = (".esp", ".esl", ".esm", ".bsa", ".ini")
_TABLAS = (".strings", ".dlstrings", ".ilstrings")


def _lotes(rutas: list[str]) -> list[list[str]]:
    lotes = vista_stock.paginas(rutas)
    for ruta in rutas:
        partes = ruta.split("/")
        nombre = vista_stock.validar_nombre(partes[-1])
        if len(partes) == 1 and nombre.lower().endswith(_RAIZ):
            continue
        if len(partes) == 2 and partes[0].lower() == "strings" and nombre.lower().endswith(_TABLAS):
            continue
        raise ValueError("Nombre virtual ajeno a WB315")
    return lotes


def _identidad(valor: object) -> str:
    if not isinstance(valor, str) or not re.fullmatch("[0-9a-f]{32}", valor):
        raise ValueError("Identidad de consulta no válida")
    return valor


def consulta(ident: str, perfil: str, rutas: list[str]) -> dict[str, Any]:
    """No se transmiten rutas físicas ni opciones de lanzamiento."""
    _lotes(rutas)
    return {
        "protocol_version": PROTOCOL_VERSION,
        "type": "health",
        "wb315": {"id": _identidad(ident), "perfil": vista_stock.validar_nombre(perfil), "rutas": rutas.copy()},
    }


def _ruta(valor: str | Path) -> str:
    ruta = Path(valor)
    if not ruta.is_absolute() or ".." in ruta.parts or any(p.endswith((" ", ".")) for p in ruta.parts):
        raise ValueError("Ruta física de MO2 no válida")
    return ruta.as_posix().lower()


def huella(mo: Path, juego: Path, vista: Mapping[str, Any]) -> str:
    """Incluye el perfil, ambas raíces, todos los ganadores y las posiciones de los inactivos."""
    if set(vista) != {"perfil", "orden", "archivos"}:
        raise ValueError("Vista de MO2 incompleta")
    orden = vista["orden"]
    archivos = vista["archivos"]
    plugins = {n for n in archivos if n.endswith((".esp", ".esl", ".esm"))}
    if not plugins or set(orden) != plugins or any(type(n) is not int or n < -1 for n in orden.values()):
        raise ValueError("Orden de plugins incompatible")
    if sorted(n for n in orden.values() if n != -1) != list(range(sum(n != -1 for n in orden.values()))):
        raise ValueError("Posiciones de los plugins incompatibles")
    documento = {
        "mo": _ruta(mo),
        "juego": _ruta(juego),
        "perfil": vista_stock.validar_nombre(vista["perfil"]),
        "orden": orden,
        "archivos": {k: _ruta(r) for k, r in archivos.items()},
    }
    return hashlib.sha256(
        json.dumps(documento, ensure_ascii=True, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    ).hexdigest()


def _comprobar(organizador: Any, mo: Path, perfil: str) -> Path:
    if (
        organizador.profileName() != perfil
        or _ruta(organizador.profilePath()) != _ruta(mo / "profiles" / perfil)
        or _ruta(organizador.modsPath()) != _ruta(mo / "mods")
        or _ruta(organizador.overwritePath()) != _ruta(mo / "overwrite")
        or organizador.profile().localSettingsEnabled() is not True
    ):
        raise ValueError("Perfil sin INI locales o rutas de la instancia diferentes")
    return Path(organizador.managedGame().gameDirectory().absolutePath())


def responder(mensaje: Mapping[str, object], mo: Path, organizador: Any) -> dict[str, Any]:
    """Una sola vuelta del hilo Qt. No incluir rutas ni detalles privados en los errores."""
    identidad = None
    digest = None
    try:
        datos = mensaje["wb315"]
        if not isinstance(datos, dict):
            raise ValueError("Solicitud no válida")
        identidad = _identidad(datos["id"])
        if (
            set(mensaje) != {"type", "protocol_version", "wb315"}
            or mensaje["type"] != "health"
            or type(mensaje["protocol_version"]) is not int
            or mensaje["protocol_version"] != PROTOCOL_VERSION
            or set(datos) != {"id", "perfil", "rutas"}
        ):
            raise ValueError("Solicitud incompatible")
        perfil = vista_stock.validar_nombre(datos["perfil"])
        lotes = _lotes(datos["rutas"])
        if organizador is None:
            raise ValueError("La sesión no admite la consulta")
        juego = _comprobar(organizador, mo, perfil)
        vista = vista_stock._capturar_lotes(organizador, lotes, perfil)
        if _ruta(juego) != _ruta(_comprobar(organizador, mo, perfil)):
            raise ValueError("El juego cambió durante la consulta")
        digest = huella(mo, juego, vista)
    except (AttributeError, KeyError, TypeError, ValueError, OSError, RuntimeError):
        # La solicitud es sólo de lectura. Su rechazo no describe el estado de un Job.
        digest = None
    return {
        "protocol_version": PROTOCOL_VERSION,
        "type": "event",
        "event": "bridge_health",
        "wb315": {"id": identidad, "huella": digest},
    }
