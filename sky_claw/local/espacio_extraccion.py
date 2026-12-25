"""Espacio en disco al descomprimir: un archivo chico no puede llenar el disco ni dejar una extracción a medias.

El límite solo protege si TODOS los que descomprimen participan: los censa ``tests/test_limite_de_extraccion.py``.

Lo que se compara es el tamaño **declarado** en el archivo, antes de escribir nada. Alcanza aunque el archivo mienta:
``zipfile``, ``rarfile`` y ``py7zr`` dejan de escribir al llegar a lo declarado y después rechazan la suma de control.
"""

from __future__ import annotations

import collections
import contextlib
import errno
import os
import pathlib
import shutil
from collections.abc import Iterable, Iterator
from typing import Final

from sky_claw.app.security.links import rmtree_link_aware

#: Queda siempre libre, para no dejar a Windows sin disco mientras se instala.
RESERVA_LIBRE_BYTES: Final[int] = 256 * 1024 * 1024


class EspacioInsuficienteError(RuntimeError):
    """No entra en el disco. El mensaje es para el usuario: dice cuánto falta y qué hacer."""


def _legible(cantidad: int) -> str:
    if cantidad >= 1024**3:
        return f"{cantidad / 1024**3:.1f} GB".replace(".", ",")
    return f"{cantidad / 1024**2:.0f} MB"


def exigir_espacio(nombre: str, destino: pathlib.Path, ocupa: int) -> None:
    """Falla si *ocupa* bytes, más la reserva, no entran en el disco de *destino* (que puede no existir todavía)."""
    carpeta = next(c for c in (destino, *destino.parents) if c.exists())
    necesario = ocupa + RESERVA_LIBRE_BYTES
    libre = shutil.disk_usage(carpeta).free
    if libre < necesario:
        raise EspacioInsuficienteError(
            f"Para «{nombre}» hacen falta {_legible(necesario)} libres en {carpeta.resolve().anchor} "
            f"y hay {_legible(libre)}. Liberá espacio y volvé a intentar."
        )


@contextlib.contextmanager
def _explicar_disco_lleno(nombre: str, destino: pathlib.Path) -> Iterator[None]:
    """Otro programa puede ocupar el disco después de medirlo: el usuario ve el mismo aviso, no un errno."""
    try:
        yield
    except OSError as exc:
        if exc.errno != errno.ENOSPC:
            raise
        raise EspacioInsuficienteError(
            f"El disco {destino.resolve().anchor} se llenó mientras se instalaba «{nombre}». "
            "Liberá espacio y volvé a intentar."
        ) from exc


def _rutas_nuevas(destino: pathlib.Path, nombres: Iterable[str]) -> list[pathlib.Path]:
    """Lo que la extracción puede crear en *destino* y todavía no existe, de lo más profundo a lo más alto."""
    nuevas: set[pathlib.Path] = set()
    vistos: collections.Counter[str] = collections.Counter()
    for nombre in nombres:
        # py7zr no pisa los repetidos: el segundo «a.txt» sale como «a.txt_0» y el tercero como «a.txt_1».
        ruta = destino / (f"{nombre}_{vistos[nombre] - 1}" if vistos[nombre] else nombre)
        vistos[nombre] += 1
        while ruta != destino and ruta not in nuevas and not os.path.lexists(ruta):
            nuevas.add(ruta)
            ruta = ruta.parent
    return sorted(nuevas, key=lambda ruta: len(ruta.parts), reverse=True)


@contextlib.contextmanager
def extraccion_acotada(
    archivo: pathlib.Path, destino: pathlib.Path, nombres: Iterable[str], ocupa: int
) -> Iterator[None]:
    """Extrae *archivo* solo si sus *ocupa* bytes entran en *destino*; si falla a mitad, borra lo que haya escrito.

    *nombres* son los miembros ya validados contra zip-slip, en el orden del archivo. Lo que estaba antes en
    *destino* no se borra, y una carpeta nueva se quita solo si quedó vacía. Lo que otro programa cree en una de esas
    mismas rutas mientras se extrae no se distingue de lo extraído: si la extracción termina bien también se pisa.
    """
    exigir_espacio(archivo.name, destino, ocupa)
    nuevas = _rutas_nuevas(destino, nombres)
    try:
        with _explicar_disco_lleno(archivo.name, destino):
            yield
    except BaseException:
        for ruta in nuevas:
            with contextlib.suppress(OSError):
                if ruta.is_dir() and not ruta.is_symlink():
                    ruta.rmdir()
                else:
                    rmtree_link_aware(ruta, limpiar_readonly=True)
        raise


def copiar_si_entra(origen: str | pathlib.Path, destino: str | pathlib.Path) -> str:
    """``shutil.copy2`` que no llena el disco. Sirve como ``copy_function`` de ``shutil.copytree``."""
    nombre, carpeta = pathlib.Path(origen).name, pathlib.Path(destino).parent
    exigir_espacio(nombre, carpeta, os.path.getsize(origen))
    with _explicar_disco_lleno(nombre, carpeta):
        return str(shutil.copy2(origen, destino))
