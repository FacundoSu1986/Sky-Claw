"""Censo de BodySlide y Outfit Studio abiertos (Activación PR B; brief de PR 2, D8, caso A9).

Propiedad: *Sky-Claw no siembra la config con otro BodySlide abierto, y una corrida que termina con uno
abierto nunca es un éxito*. BodySlide y Outfit Studio comparten ``Config.xml``: uno abierto pudo leer la
siembra —con la salida apuntando al staging— y guardarla al cerrarse, después de la restauración.

Lo llaman ``BodySlideRunner.run_batch``, por donde pasan la GUI y el agente, y las acciones del operador
que cierran un journal (``bodyslide_operador``). Una instancia externa que se
abra y se cierre DENTRO de la corrida no se ve en ninguno de los dos censos (residual declarado).

Los workers de Sky-Claw se miran aparte (:func:`workers_de_sky_claw`): son los únicos que lanzan un BodySlide de
Sky-Claw dentro de MO2. Para dar por terminada una corrida que nadie vio terminar hacen falta los dos censos, y en
este orden: *sin workers, ya nadie puede lanzar; recién entonces no ver un BodySlide prueba que no lo hay*.
Ancla: ``tests/test_bodyslide_censo_de_procesos.py``.
"""

from __future__ import annotations

import fnmatch
import os
import pathlib
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

import psutil

from sky_claw.local.mo2.vfs_arranque import FLAG_WORKER

#: Nombres de imagen, en minúscula: cualquier edición (``x64`` o no) de los dos programas.
_PATRONES: Final[tuple[str, ...]] = ("bodyslide*.exe", "outfitstudio*.exe")

#: Con qué argumento arranca un worker: el ``.exe`` congelado, o el módulo si corre desde el código. Son los
#: ``worker_prefix`` que registra ``--mode install-vfs-bridge`` (el ancla los lee de ahí).
_MARCAS_DEL_WORKER: Final[frozenset[str]] = frozenset({FLAG_WORKER, "sky_claw.local.mo2.vfs_worker"})
#: Un proceso con el nombre de Sky-Claw del que no se puede leer el comando puede ser un worker.
_NOMBRES_DE_SKY_CLAW: Final[frozenset[str]] = frozenset(
    {"skyclawapp.exe", pathlib.PurePath(sys.executable).name.casefold()}
)


class CensoIlegibleError(Exception):
    """No se pudo leer la tabla de procesos: «no sé» no es «no hay ninguno»."""


@dataclass(frozen=True, slots=True)
class ProcesoDeBodySlide:
    """Un proceso vivo de los que se censan: BodySlide, Outfit Studio o un worker de Sky-Claw."""

    pid: int
    nombre: str


def _procesos_vivos() -> Iterable[Mapping[str, Any]]:
    """La medición. Un proceso que muere durante el barrido se saltea; un campo sin permiso llega en ``None``."""
    return [proceso.info for proceso in psutil.process_iter(["pid", "name", "exe"])]


def _procesos_con_comando() -> Iterable[Mapping[str, Any]]:
    """Aparte de la de arriba: leer los comandos es más lento y falla más, y construir no lo necesita."""
    return [proceso.info for proceso in psutil.process_iter(["pid", "name", "cmdline"])]


def _identidad(ruta: str | pathlib.Path | None) -> tuple[int, int] | None:
    """Volumen y archivo de *ruta*, o ``None`` si no se puede saber."""
    if not ruta:
        return None
    try:
        estado = os.stat(ruta)
    except (OSError, ValueError):
        return None
    return estado.st_dev, estado.st_ino


def procesos_de_bodyslide(exe: pathlib.Path) -> tuple[ProcesoDeBodySlide, ...]:
    """Los BodySlide y Outfit Studio abiertos: por nombre, o por ser la misma imagen que *exe*. Bloqueante.

    Un proceso del que el sistema no da ni nombre ni ruta (los protegidos de Windows) no se puede atribuir y
    no cuenta: exigirlo dejaría a BodySlide sin poder correr nunca.

    Raises:
        CensoIlegibleError: la tabla de procesos no se pudo leer.
    """
    propia = _identidad(exe)
    abiertos: list[ProcesoDeBodySlide] = []
    try:
        for info in _procesos_vivos():
            imagen = info.get("exe")
            nombre = str(info.get("name") or (pathlib.PurePath(imagen).name if imagen else ""))
            por_nombre = any(fnmatch.fnmatchcase(nombre.casefold(), patron) for patron in _PATRONES)
            if por_nombre or (propia is not None and _identidad(imagen) == propia):
                abiertos.append(ProcesoDeBodySlide(int(info["pid"]), nombre))
    except Exception as exc:  # noqa: BLE001 — psutil lanza tipos propios; cualquier fallo del observador es «no sé»
        raise CensoIlegibleError(f"no se pudo leer la lista de procesos: {exc}") from exc
    return tuple(abiertos)


def workers_de_sky_claw() -> tuple[ProcesoDeBodySlide, ...]:
    """Los workers que Sky-Claw tiene dentro de MO2, sea cual sea la herramienta que corren. Bloqueante.

    Raises:
        CensoIlegibleError: sin workers confirmados, no se pudo leer la tabla o un comando de Sky-Claw.
    """
    workers: list[ProcesoDeBodySlide] = []
    ilegible: str | None = None
    try:
        for info in _procesos_con_comando():
            nombre = str(info.get("name") or "")
            comando = info.get("cmdline")
            if not comando:
                if nombre.casefold() in _NOMBRES_DE_SKY_CLAW and ilegible is None:
                    ilegible = f"no se pudo ver qué hace {nombre} (pid {info['pid']})"
                continue
            if not _MARCAS_DEL_WORKER.isdisjoint(comando):
                workers.append(ProcesoDeBodySlide(int(info["pid"]), nombre))
    except Exception as exc:  # noqa: BLE001 — psutil y el sistema pueden interrumpir la lectura
        if not workers:
            raise CensoIlegibleError(f"no se pudo leer la lista de procesos: {exc}") from exc
    # La CLI admite evidencia del operador ante la duda, pero nunca frente a un worker visible.
    if ilegible is not None and not workers:
        raise CensoIlegibleError(ilegible)
    return tuple(workers)


def describir(procesos: Iterable[ProcesoDeBodySlide]) -> str:
    """Los procesos como los busca el usuario en el administrador de tareas."""
    return ", ".join(f"{proceso.nombre} (pid {proceso.pid})" for proceso in procesos)


__all__ = [
    "CensoIlegibleError",
    "ProcesoDeBodySlide",
    "describir",
    "procesos_de_bodyslide",
    "workers_de_sky_claw",
]
