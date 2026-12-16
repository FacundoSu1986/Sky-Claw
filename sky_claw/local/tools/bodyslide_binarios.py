"""Registro cerrado de binarios de BodySlide atestiguados en rig (brief de PR 2, D7).

Propiedad del mecanismo: *un binario se construye desatendido solo si su contenido es exactamente
el que se probó*. ``quiet_verified`` no es una preferencia de config: se deriva de este registro,
por SHA-256 (un binario parcheado conserva su ``VERSIONINFO``, así que la versión sola no alcanza).

Cada entrada exige evidencia de rig y la congela ``tests/test_bodyslide_cableado_productivo.py``.
"""

from __future__ import annotations

import hashlib
import pathlib
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BinarioAtestiguado:
    """Un ``BodySlide.exe`` probado: la versión es informativa, el hash es la identidad."""

    version: str
    sha256: str


BODYSLIDE_BINARIOS_ATESTIGUADOS: frozenset[BinarioAtestiguado] = frozenset(
    {
        # Rig 4c (docs/validation/2026-12-12_bodyslide_rig_4c/PREREGISTRO.md).
        BinarioAtestiguado("6.2.0", "356a6b79de9efe5ecbf5cad136193dd1f29ef21e5b7976f7981c889139445a3a"),
    }
)


def es_hash_atestiguado(sha256: str) -> bool:
    """``True`` si ese contenido está en el registro."""
    return any(b.sha256 == sha256.lower() for b in BODYSLIDE_BINARIOS_ATESTIGUADOS)


def es_binario_atestiguado(exe: pathlib.Path) -> bool:
    """``True`` si el archivo en ``exe`` es un binario atestiguado. Bloqueante; ilegible ⇒ ``False``."""
    try:
        with exe.open("rb") as archivo:
            digest = hashlib.file_digest(archivo, "sha256").hexdigest()
    except OSError:
        return False
    return es_hash_atestiguado(digest)
