"""Filesystem efectivo de rutas concretas, medido en la VM que corre la prueba (MAIN RECOVERY F2).

Uso: ``python fs_of.py <carril> <ruta> [<ruta> ...]``. Imprime una línea ``FSOF|<carril>|<ruta>|<raiz>|<fs>|<acls>|<tipo>``
por ruta y sale con 0. No crea nada salvo los directorios pedidos (``mkdir -p``) para poder medirlos.
"""

from __future__ import annotations

import ctypes
import pathlib
import sys
from ctypes import wintypes

_K32 = ctypes.WinDLL("kernel32", use_last_error=True)
_FILE_PERSISTENT_ACLS = 0x8


def medir(ruta: str) -> tuple[str, str, bool, int]:
    raiz = ctypes.create_unicode_buffer(261)
    if not _K32.GetVolumePathNameW(ruta, raiz, 261):
        raise OSError(ctypes.get_last_error(), f"GetVolumePathNameW: {ruta}")
    fs = ctypes.create_unicode_buffer(261)
    flags = wintypes.DWORD()
    if not _K32.GetVolumeInformationW(raiz.value, None, 0, None, None, ctypes.byref(flags), fs, 261):
        raise OSError(ctypes.get_last_error(), f"GetVolumeInformationW: {raiz.value}")
    return raiz.value, fs.value, bool(flags.value & _FILE_PERSISTENT_ACLS), int(_K32.GetDriveTypeW(raiz.value))


def main(argumentos: list[str]) -> int:
    carril, rutas = argumentos[0], argumentos[1:]
    for ruta in rutas:
        p = pathlib.Path(ruta)
        p.mkdir(parents=True, exist_ok=True)
        raiz, fs, acls, tipo = medir(str(p.resolve()))
        print(f"FSOF|{carril}|{p.resolve()}|{raiz}|{fs}|{acls}|{tipo}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
