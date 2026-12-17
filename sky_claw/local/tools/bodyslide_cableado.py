"""BodySlide PR 4b2a — el cableado de BodySlide que comparten el agente LLM y la GUI (D-L).

Brief: ``docs/design/specs/2026-12-06-bodyslide-pr4-brief.md`` §3 (D-L).

Propiedad del mecanismo: *el preset efectivo y el destino son conocidos solo si TODAS las superficies los
resuelven en el mismo lugar*. El registry del agente (``AsyncToolRegistry``) ya resuelve el ejecutable
(``local_cfg.bodyslide_exe`` validado contra el sandbox), el destino MO2 (instancia y perfil de la
sesión) y el lector de los presets guardados (``config_path``). Lo publica como este cableado y
``AppContext`` le entrega el MISMO objeto al supervisor de la GUI: no hay una segunda resolución que
pueda contestar distinto.

Este módulo no resuelve nada por su cuenta ni importa el servicio: solo transporta los resolvedores.
"""

from __future__ import annotations

import pathlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

#: Mod vacío que la sesión fuerza como overwrite al correr BodySlide (D3): contiene lo que escriba.
MOD_SCRATCH_DE_BODYSLIDE = "Sky-Claw BodySlide Scratch"


@dataclass(frozen=True, slots=True)
class CableadoDeBodySlide:
    """Los resolvedores de BodySlide de la sesión, tal como los usa el agente.

    - ``runner``: el ``BodySlideRunner`` configurado, o ``None``. Se llama en cada uso: una instalación
      hecha durante la sesión se ve en la corrida siguiente. Puede tocar el disco.
    - ``destino``: el ``DestinoDePublicacion`` de la instancia MO2, o ``None``. Bloqueante (lee la
      identidad de la máquina): se llama en un hilo.
    - ``presets``: lee los presets que eligió el operador desde ``config_path``, o ``None`` sin ruta.
    - ``config_path``: dónde se guarda la elección; ``None`` = no hay dónde guardar.
    - ``ganadores``: lee los ganadores guardados por clave, ``{grupo: {clave: outfit}}`` (4c-1c), o
      ``None`` sin ruta. Sin lector, un choque del grupo sigue siendo ``CONFLICT_IN_GROUP``.
    """

    runner: Callable[[], Any]
    destino: Callable[[], Any]
    presets: Callable[[], Mapping[str, str]] | None
    config_path: pathlib.Path | None
    ganadores: Callable[[], Mapping[str, Mapping[str, str]]] | None = None


__all__ = ["CableadoDeBodySlide"]
