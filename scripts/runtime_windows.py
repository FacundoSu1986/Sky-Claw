"""Componentes externos de Windows. Comparten política el build, el SBOM y el empaquetador.

El redistribuible de Visual C++ lo instala el usuario desde el canal oficial. Que una
biblioteca esté fuera de las fuentes exigibles por la GPL no concede permiso para copiarla.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# API sets, UCRT y las familias del runtime de Visual C++, incluidas variantes
# de arquitectura y nombres con sufijo usados por algunos wheels de Windows.
_NOMBRE = re.compile(
    r"(?:api-ms-win-|ext-ms-win-|ucrtbase|vcruntime\d|msvcp(?:\d|_win)|msvcr(?:\d|t)|"
    r"concrt\d|vcomp\d|vcamp\d|vccorlib\d|mfcm?\d|atl\d)[\w.-]*\.dll",
    re.IGNORECASE,
)


def es_runtime_windows(ruta: str) -> bool:
    return _NOMBRE.fullmatch(ruta.replace("\\", "/").rsplit("/", 1)[-1]) is not None


def sin_runtime_windows(entradas: Iterable[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """Filtra antes de serializar el TOC. Conserva el orden y comprueba destino y origen."""
    return [
        (destino, origen, tipo)
        for destino, origen, tipo in entradas
        if not es_runtime_windows(destino) and not es_runtime_windows(origen)
    ]
