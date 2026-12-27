"""Contrato del lanzador de Pandora (T-27): quién la lanza y qué prueba sobre su final.

El runner (``pandora_runner``) es dueño de ``Settings.json``, de la salida y del veredicto; el servicio, del
lock, el journal y el rollback. Lo único que cambia entre correr suelta y correr dentro de MO2 es el spawn,
así que solo el spawn es inyectable: con una copia de la orquestación por backend, la primera corrección
aterrizaría en un camino y no en el otro.

Propiedad: *el lanzador reporta; el runner decide*. Devolver o fallar significa que Pandora terminó, salvo que
la excepción vete el rollback (``exception_forbids_rollback``): ahí puede seguir viva y no se deshace nada.

Este módulo no lanza procesos.
"""

from __future__ import annotations

import pathlib
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class PedidoDePandora:
    """Lo que el runner pide lanzar. No lleva argv: el worker lo arma con :func:`argv_de_pandora`."""

    exe: pathlib.Path
    game_path: pathlib.Path
    salida: pathlib.Path
    timeout: float


class LanzadorDePandora(Protocol):
    def motivo_para_no_lanzar(self, exe: pathlib.Path, game_path: pathlib.Path) -> str | None:
        """Por qué no se puede lanzar, o ``None``. Se consulta ANTES de tocar nada. Puede leer el disco."""
        ...

    async def lanzar(self, pedido: PedidoDePandora) -> tuple[bytes, bytes, int]:
        """``(stdout, stderr, código)`` de la corrida, la misma forma que ``run_capture``."""
        ...


def argv_de_pandora(exe: pathlib.Path, game_path: pathlib.Path, salida: pathlib.Path) -> list[str]:
    """El único argv de Pandora, para los dos backends (procedencia: ``PandoraRunner.run_pandora``)."""
    return [str(exe), "--auto_run", "--auto_close", "--tesv", str(game_path), "--output", str(salida)]


__all__ = ["LanzadorDePandora", "PedidoDePandora", "argv_de_pandora"]
