"""Contrato del lanzador de BodySlide (PR 2c-2b): quién spawnea y qué prueba sobre la terminalidad.

El runner (``bodyslide_runner``) es dueño del journal, la siembra, la restauración y el
veredicto. El spawn es inyectable para que el backend brokered (USVFS, ``brokered_bodyslide``)
use la MISMA orquestación que el standalone: si cada backend tuviera su copia del journal,
la primera corrección aterrizaría en un camino y no en el otro.

Propiedad: *el lanzador reporta; el runner decide*. Todo lanzador cumple:

- devolver :class:`SalidaDelLanzamiento`, lanzar ``TimeoutError`` o cualquier otro error
  significa que **el proceso terminó**: el runner registra ``TERMINAL`` y restaura;
- lanzar :class:`TerminalidadDesconocidaError` significa que **el proceso pudo seguir
  vivo**: el runner deja el journal en ``LANZADO`` y NO restaura
  (``HOLD_TERMINALITY_UNKNOWN``). Lo libera el operador con evidencia
  (``--mode bodyslide-recovery``);
- la cancelación se propaga: HOLD sin restaurar, la regla de 2c-1.

La tabla se congela en ``tests/test_bodyslide_lanzador.py``.

Segunda propiedad: *el log solo se atribuye bien si el runner mira TODOS los lugares donde el
spawn del lanzador puede dejarlo*. Bajo MO2/USVFS, BodySlide crea el ``Log_BS.txt`` que no existía
en el ``overwrite`` y edita en su lugar el que ya estaba en un mod: el lanzador es quien sabe dónde
escribe su spawn y lo declara en ``rutas_del_log``. El runner atribuye el log solo si cambió en
exactamente una de esas rutas (hallazgo A del seco del rig N1, 2026-12-08). Ancla:
``tests/test_bodyslide_log_bajo_vfs.py``.

Este módulo no lanza procesos: solo define el contrato.
"""

from __future__ import annotations

import dataclasses
import pathlib
from typing import Final, Protocol

#: Nombre del log de BodySlide (``Log::Initialize``). Vive en el contrato porque lo usan el runner,
#: que lo atribuye, y cada lanzador, que declara dónde puede caer.
NOMBRE_DEL_LOG: Final = "Log_BS.txt"


class TerminalidadDesconocidaError(Exception):
    """El lanzador no puede probar que el proceso terminó: el runner no restaura la config."""


@dataclasses.dataclass(frozen=True, slots=True)
class PedidoDeLanzamiento:
    """Lo que el runner pide lanzar.

    ``argv`` es el que el runner construyó con ``construir_argv``. Los campos sueltos son
    los del contrato headless: el backend brokered NO manda el argv al worker; el worker lo
    reconstruye con esos campos y la misma función, así un argv armado nunca cruza el IPC.

    ``run_id`` es el de la corrida cuando el destino es el staging de 2d-1 (``None`` con el
    destino legacy). El worker VFS deriva con él la salida del staging en vez de aceptar
    ``target`` (2d-2c-2a).
    """

    argv: tuple[str, ...]
    exe: pathlib.Path
    cwd: pathlib.Path
    timeout: float
    group: str
    target: str
    preset: str | None
    preset_verified: bool
    build_morphs: bool
    quiet_verified: bool
    run_id: str | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class SalidaDelLanzamiento:
    """Lo que dejó un proceso que terminó."""

    stdout: bytes
    stderr: bytes
    return_code: int


class LanzadorDeBodySlide(Protocol):
    """Spawn de BodySlide. Ver la tabla de terminalidad en el docstring del módulo."""

    async def lanzar(self, pedido: PedidoDeLanzamiento) -> SalidaDelLanzamiento: ...

    def rutas_del_log(self, exe: pathlib.Path) -> tuple[pathlib.Path, ...]:
        """Todas las rutas físicas donde el spawn de ``exe`` puede dejar o editar ``Log_BS.txt``.

        Puede tocar el disco. Un error (``ValueError``/``OSError``) significa que no se pueden
        enumerar: el runner no lanza.
        """
        ...


__all__ = [
    "NOMBRE_DEL_LOG",
    "LanzadorDeBodySlide",
    "PedidoDeLanzamiento",
    "SalidaDelLanzamiento",
    "TerminalidadDesconocidaError",
]
