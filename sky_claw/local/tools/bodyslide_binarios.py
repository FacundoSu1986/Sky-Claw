"""Registro cerrado de binarios de BodySlide atestiguados en rig (brief de PR 2, D7).

Propiedad del mecanismo: *un binario se construye desatendido solo si su contenido es exactamente
el que se probó*. ``quiet_verified`` no es una preferencia de config: se deriva de este registro,
por SHA-256 (un binario parcheado conserva su ``VERSIONINFO``, así que la versión sola no alcanza).

Cada entrada exige evidencia de rig y la congela ``tests/test_bodyslide_cableado_productivo.py``.
"""

from __future__ import annotations

import hashlib
import pathlib
import stat
from dataclasses import dataclass

from sky_claw.app.security.links import link_kind_and_identity_or_raise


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


def versiones_probadas() -> str:
    """Las versiones del registro, para decirle al operador cuál instalar."""
    return ", ".join(sorted({b.version for b in BODYSLIDE_BINARIOS_ATESTIGUADOS}))


def es_hash_atestiguado(sha256: str) -> bool:
    """``True`` si ese contenido está en el registro."""
    return any(b.sha256 == sha256.lower() for b in BODYSLIDE_BINARIOS_ATESTIGUADOS)


def motivo_del_exe_no_apto(exe: pathlib.Path) -> str | None:
    """Por qué ``exe`` no sirve como binario atestiguado, o ``None`` si es un archivo propio (D7).

    Archivo regular, sin enlaces simbólicos ni junctions y con un único enlace físico (``nlink == 1``):
    un segundo nombre del mismo archivo permite cambiar su contenido sin pasar por la ruta que se validó.
    Bloqueante; lo ilegible no es apto.
    """
    try:
        tipo, identidad = link_kind_and_identity_or_raise(exe)
    except OSError as exc:
        return f"no se pudo inspeccionar el ejecutable: {exc}"
    if identidad is None:
        return "el ejecutable no existe"
    if tipo is not None:
        return f"el ejecutable es un enlace ({tipo})"
    if not stat.S_ISREG(identidad.st_mode):
        return "el ejecutable no es un archivo regular"
    if identidad.st_nlink != 1:
        return f"el ejecutable tiene {identidad.st_nlink} enlaces duros"
    return None


def es_binario_atestiguado(exe: pathlib.Path) -> bool:
    """``True`` si el archivo en ``exe`` es un binario atestiguado. Bloqueante; ilegible ⇒ ``False``."""
    if motivo_del_exe_no_apto(exe) is not None:
        return False
    try:
        with exe.open("rb") as archivo:
            digest = hashlib.file_digest(archivo, "sha256").hexdigest()
    except OSError:
        return False
    return es_hash_atestiguado(digest)
