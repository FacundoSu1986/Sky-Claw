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
    filtradas: list[tuple[str, str, str]] = []
    for destino, origen, tipo in entradas:
        externos = [ruta for ruta in (destino, origen) if es_runtime_windows(ruta)]
        if not externos:
            filtradas.append((destino, origen, tipo))
        elif any(re.search(r"-[0-9a-f]{32}\.dll$", ruta, re.IGNORECASE) for ruta in externos):
            raise RuntimeError(
                "Una extensión pide un runtime renombrado que el instalador de Microsoft no provee. "
                "Use el build controlado con scripts/compilar_numpy_windows.py para native-parallax."
            )
    return filtradas
