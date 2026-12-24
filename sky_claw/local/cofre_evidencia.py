"""Escritura exclusiva de evidencias del operador, fuera del almacenamiento del juego."""

from __future__ import annotations

import os
from pathlib import Path

from sky_claw.local.frozen_runtime.independence import exigir_namespace_escribible


def escribir_evidencia_cofre(ruta: Path, contenido: str) -> None:
    """Publica en la carpeta de evidencias que admitió la preparación."""
    exigir_namespace_escribible(ruta.parent)
    # Una escritura interrumpida se conserva para revisión. El lector la
    # rechaza y el modo exclusivo impide sustituir el archivo de otro intento.
    with ruta.open("x", encoding="utf-8") as salida:
        salida.write(contenido)
        salida.flush()
        os.fsync(salida.fileno())
