"""NP-D2. Un runner de integración puede validar resultados, pero no ajustar pesos."""

from __future__ import annotations

import os


def entrenamiento_bloqueado() -> bool:
    """También cubre los procesos secundarios y otros workflows de GitHub Actions."""
    return any(nombre in os.environ for nombre in ("GITHUB_ACTIONS", "CI", "SKYCLAW_SIN_ENTRENAMIENTO"))


def exigir_entrenamiento_local() -> None:
    """Falla antes de preparar datos, crear pesos o ejecutar el optimizador."""
    if entrenamiento_bloqueado():
        raise RuntimeError("El entrenamiento de IA está deshabilitado en este entorno")
