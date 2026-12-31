"""Selector de carpetas del asistente de WB315. Sólo lee nombres."""

from __future__ import annotations

import ctypes
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass

from sky_claw.local.mo2.wb315_taller import PasoError, ruta_escrita

_FIJA = 3  # DRIVE_FIXED
#: Oculta, de sistema o punto de reanálisis. Una copia no puede pasar por ninguna de ellas.
_EXCLUIDAS = 0x2 | 0x4 | 0x400
_TOPE = 500


@dataclass(frozen=True, slots=True)
class Hija:
    """``copia`` dice si adentro están las tres carpetas que pide el asistente. No las comprueba."""

    nombre: str
    ruta: str
    copia: bool


@dataclass(frozen=True, slots=True)
class Carpeta:
    """``ruta`` vacía es la lista de unidades. ``padre`` falta sólo ahí."""

    ruta: str
    padre: str | None
    hijas: tuple[Hija, ...]
    recortada: bool = False


def _fijas(mascara: int, tipo: Callable[[str], int]) -> list[str]:
    letras = (f"{chr(65 + i)}:\\" for i in range(26) if mascara >> i & 1)
    return [letra for letra in letras if tipo(letra) == _FIJA]


def _unidades() -> list[str]:
    if sys.platform != "win32":
        return ["/"]
    kernel32 = ctypes.windll.kernel32
    return _fijas(kernel32.GetLogicalDrives(), lambda raiz: int(kernel32.GetDriveTypeW(ctypes.c_wchar_p(raiz))))


def _atributos(entrada: os.DirEntry[str]) -> int:
    return int(getattr(entrada.stat(follow_symlinks=False), "st_file_attributes", 0))


def _visible(entrada: os.DirEntry[str]) -> bool:
    try:
        return (
            entrada.is_dir(follow_symlinks=False)
            and not entrada.name.startswith("$")
            and not _atributos(entrada) & _EXCLUIDAS
        )
    except OSError:
        return False


def listar(ruta: str) -> Carpeta:
    if not ruta.strip():
        return Carpeta("", None, tuple(Hija(u, u, False) for u in _unidades()))
    actual = ruta_escrita(ruta)
    try:
        with os.scandir(actual) as entradas:
            nombres = sorted((e.name for e in entradas if _visible(e)), key=str.lower)
    except OSError as exc:
        raise PasoError(f"«{actual}» no se puede abrir. Elegí otra carpeta.") from exc
    hijas = tuple(
        # ``isdir`` contesta que no cuando Windows niega el acceso. Una carpeta ajena no debe cortar la lista.
        Hija(n, str(actual / n), all(os.path.isdir(actual / n / p) for p in ("MO2", "Skyrim SE", "LOOT")))
        for n in nombres[:_TOPE]
    )
    padre = "" if actual.parent == actual else str(actual.parent)
    return Carpeta(str(actual), padre, hijas, recortada=len(nombres) > _TOPE)
