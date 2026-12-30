"""NP-D2. Corte de aceptación para un puntaje de error previsto, con garantía de muestra finita.

El puntaje ordena los casos (menor es más confiable). El corte se elige con los casos de calibración
y se mide una sola vez con otros. Este módulo simula: no decide qué se instala ni publica umbrales.

La elección recorre una rejilla fijada de antemano, de lo estricto a lo permisivo, y se detiene en el
primer corte cuya cota de Clopper-Pearson supera el máximo. Es la prueba en secuencia fija de
«Learn then Test» (Angelopoulos et al., https://arxiv.org/abs/2110.01052): la probabilidad de elegir
un corte con riesgo mayor al permitido es, como máximo, ``1 - confianza`` si los casos son
independientes y de la misma población. La rejilla no puede salir de los casos de calibración.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, fields

from sky_claw.local.native_parallax import gates


@dataclass(frozen=True, slots=True)
class Caso:
    """Un material medido. ``malo`` es la etiqueta técnica declarada por el ensayo."""

    identidad: str
    puntaje: float
    malo: bool


@dataclass(frozen=True, slots=True)
class Limites:
    confianza: float
    error_maximo: float
    revision_maxima: float

    def __post_init__(self) -> None:
        for campo in fields(self):
            valor = getattr(self, campo.name)
            if isinstance(valor, bool) or not isinstance(valor, (int, float)) or not 0 <= valor <= 1:
                raise ValueError(f"Probabilidad inválida para {campo.name}: {valor!r}")
        if not 0.5 <= self.confianza < 1:
            raise ValueError("La confianza debe estar en [0.5, 1)")
        if not 0 < self.error_maximo < 1:
            raise ValueError("El error máximo debe estar en (0, 1)")


@dataclass(frozen=True, slots=True)
class Resultado:
    total: int
    malos: int
    aceptados: int
    malos_aceptados: int
    cota_superior: float
    cota_ideal: float
    """Cota con selección perfecta que usa todo el presupuesto de revisión."""
    revision: float
    cumple_error: bool
    cumple_revision: bool

    @property
    def cumple(self) -> bool:
        return self.cumple_error and self.cumple_revision


def _verificar(casos: Iterable[Caso]) -> tuple[Caso, ...]:
    muestra = tuple(casos)
    if not muestra:
        raise ValueError("La muestra está vacía")
    if len({c.identidad for c in muestra}) != len(muestra):
        raise ValueError("Hay identidades repetidas en la muestra")
    return muestra


def _aceptados(muestra: Sequence[Caso], corte: float) -> tuple[int, int]:
    dentro = [c.malo for c in muestra if math.isfinite(c.puntaje) and c.puntaje <= corte]
    return len(dentro), sum(dentro)


def derivar_corte(casos: Iterable[Caso], *, rejilla: Sequence[float], limites: Limites) -> float | None:
    """El corte más permisivo antes de la primera falla, o ``None`` si ya falla el primero."""
    muestra = _verificar(casos)
    if (
        not rejilla
        or not all(math.isfinite(c) for c in rejilla)
        or any(b <= a for a, b in zip(rejilla, rejilla[1:], strict=False))
    ):
        raise ValueError("La rejilla debe ser finita, no vacía y estrictamente creciente")
    elegido: float | None = None
    for corte in rejilla:
        n, malos = _aceptados(muestra, corte)
        if not n or gates.cota_superior_binomial(malos, n, limites.confianza) > limites.error_maximo:
            break
        elegido = corte
    return elegido


def evaluar(casos: Iterable[Caso], *, corte: float | None, limites: Limites) -> Resultado:
    """Mide un corte ya fijado. ``None`` manda todo a revisión."""
    muestra = _verificar(casos)
    total, malos = len(muestra), sum(c.malo for c in muestra)
    n, malos_aceptados = (0, 0) if corte is None else _aceptados(muestra, corte)
    cota = gates.cota_superior_binomial(malos_aceptados, n, limites.confianza) if n else 1.0
    # La mejor selección aparta primero los malos, hasta agotar el presupuesto. Siempre queda un caso.
    apartar = max(k for k in range(min(malos, total - 1) + 1) if k / total <= limites.revision_maxima)
    revision = (total - n) / total
    return Resultado(
        total=total,
        malos=malos,
        aceptados=n,
        malos_aceptados=malos_aceptados,
        cota_superior=cota,
        cota_ideal=gates.cota_superior_binomial(malos - apartar, total - apartar, limites.confianza),
        revision=revision,
        cumple_error=cota <= limites.error_maximo,
        cumple_revision=revision <= limites.revision_maxima,
    )
