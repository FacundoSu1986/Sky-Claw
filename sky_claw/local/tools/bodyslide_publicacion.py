"""Journal de publicación del mod de salida de BodySlide y su recuperación fail-closed (PR 2d-2b1).

Diseño: ``docs/design/specs/2026-11-23-bodyslide-pr2-concepts-brief.md`` §13.2 **C2** y §13.7.

**Fachada desde PR-J (Grass Cache):** la mecánica vive en ``publicacion_de_mod``, genérica por
:class:`~sky_claw.local.tools.publicacion_de_mod.PerfilDePublicacion`. Este módulo fija el perfil de
BodySlide (``PERFIL_BODYSLIDE``) y conserva la API pública con las mismas firmas, así que sus
consumidores (el servicio y el reconciliador de arranque) no cambian. La conducta —bytes del
journal, matriz de recuperación, excepciones y mensajes— está congelada por la caracterización
golden de ``tests/test_publicacion_de_mod.py``.

- El backup vive en ``<padre de mods_dir>/.skyclaw/bodyslide/backups/<run_id>/<mod>``, nunca como
  backup hermano del mod dentro de ``mods/`` (MO2 agrega al modlist toda carpeta de ``mods/``).
- La matriz de decisión y los límites declarados están en el docstring de ``publicacion_de_mod``.

**Cableado (2d-2c):** la recuperación corre en el arranque (consumidor ``bodyslide-publicacion``
del reconciliador) y ``abrir_publicacion`` la llama la corrida del servicio
(``BodySlidePipelineService._confirmar``, 2d-2c-2b). Ancla del censo en ``tests/test_bodyslide_publicacion.py``.
"""

from __future__ import annotations

import logging
import pathlib
from collections.abc import Callable
from typing import Final

from sky_claw.app.security.file_permissions import restrict_to_owner
from sky_claw.local.frozen_runtime.root_lock import OwnerLiveness, _check_process_liveness
from sky_claw.local.tools import publicacion_de_mod as _generico
from sky_claw.local.tools.bodyslide_journal import (
    AlmacenDeJournal,
    DiagnosticoDelPendiente,
    IdentidadDeProceso,
    InformeDeRecuperacion,
    JournalOcupadoError,
    PrecondicionDelJournalError,
    TransicionNoAutorizadaError,
)
from sky_claw.local.tools.bodyslide_staging import raiz_de_staging
from sky_claw.local.tools.publicacion_de_mod import (
    CLAVES_DE_PUBLICACION,
    TRANSICIONES,
    EstadoDePublicacion,
    PerfilDePublicacion,
    PublicacionEnCurso,
)
from sky_claw.local.tools.publicacion_de_mod import (
    SCHEMA_VERSION as SCHEMA_VERSION,
)
from sky_claw.local.tools.publicacion_de_mod import (
    DocumentoDePublicacion as DocumentoDePublicacion,
)

__all__ = [
    "CLAVES_DE_PUBLICACION",
    "NOMBRE_DEL_MOD_DE_SALIDA",
    "TRANSICIONES",
    "EstadoDePublicacion",
    "InformeDeRecuperacion",
    "JournalOcupadoError",
    "PrecondicionDelJournalError",
    "PublicacionEnCurso",
    "TransicionNoAutorizadaError",
    "abrir_publicacion",
    "diagnosticar_publicacion",
    "leer_publicacion",
    "listar_publicaciones",
    "recuperar_publicacion",
    "recuperar_publicaciones",
]

logger = logging.getLogger("SkyClaw.BodySlidePublicacion")

NOMBRE_DEL_MOD_DE_SALIDA: Final[str] = "Sky-Claw BodySlide Output"
NOMBRE_DE_BACKUPS: Final[str] = "backups"


def _raiz_de_backups(mods_dir: pathlib.Path) -> pathlib.Path:
    return raiz_de_staging(mods_dir) / NOMBRE_DE_BACKUPS


#: Congelado por igualdad literal en ``tests/test_publicacion_de_mod.py``.
PERFIL_BODYSLIDE: Final[PerfilDePublicacion] = PerfilDePublicacion(
    nombre_del_mod=NOMBRE_DEL_MOD_DE_SALIDA,
    raiz_de_backups=_raiz_de_backups,
    #: Distinto del patrón del journal de la config (``<hex32>.json``): conviven en el mismo almacén
    #: sin que ninguna recuperación tome el journal de la otra.
    prefijo_de_journal="publicacion-",
    etiqueta="BodySlide",
    recurso="bodyslide-meshes",
    logger=logger,
)


def listar_publicaciones(almacen: AlmacenDeJournal) -> list[pathlib.Path]:
    return _generico.listar(PERFIL_BODYSLIDE, almacen)


def leer_publicacion(almacen: AlmacenDeJournal, ruta: pathlib.Path) -> DocumentoDePublicacion:
    """El journal validado, para mostrarlo (``JournalCorruptoError`` u ``OSError`` si no se puede)."""
    return _generico.leer(PERFIL_BODYSLIDE, almacen, ruta)


def diagnosticar_publicacion(
    ruta: pathlib.Path, *, almacen: AlmacenDeJournal, maquina: str | None, mods_dir: pathlib.Path | None = None
) -> DiagnosticoDelPendiente:
    """Qué cierra esta publicación y dónde queda la salida que se aparta. No escribe."""
    return _generico.diagnosticar(PERFIL_BODYSLIDE, ruta, almacen=almacen, maquina=maquina, mods_dir=mods_dir)


def abrir_publicacion(
    almacen: AlmacenDeJournal,
    *,
    mods_dir: pathlib.Path,
    run_id: str,
    maquina: str,
    duenio: IdentidadDeProceso | None = None,
    endurecer: Callable[[pathlib.Path], None] = restrict_to_owner,
) -> PublicacionEnCurso:
    """Crea la carpeta del backup y escribe el journal en ``PUBLISHING_ASIDE``. No mueve nada."""
    return _generico.abrir(
        PERFIL_BODYSLIDE,
        almacen,
        mods_dir=mods_dir,
        run_id=run_id,
        maquina=maquina,
        duenio=duenio,
        endurecer=endurecer,
    )


def recuperar_publicacion(
    ruta: pathlib.Path,
    *,
    almacen: AlmacenDeJournal,
    mods_dir: pathlib.Path,
    maquina: str | None,
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> InformeDeRecuperacion:
    """Recupera UNA publicación. Debe correr bajo el lock ``bodyslide-meshes`` (lo garantiza el consumidor)."""
    return _generico.recuperar(
        PERFIL_BODYSLIDE, ruta, almacen=almacen, mods_dir=mods_dir, maquina=maquina, vivacidad=vivacidad
    )


def recuperar_publicaciones(
    *,
    almacen: AlmacenDeJournal,
    mods_dir: pathlib.Path,
    maquina: str | None,
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> tuple[InformeDeRecuperacion, ...]:
    """Recupera cada publicación del almacén; las de otra máquina o carpeta quedan en HOLD y se reportan."""
    return _generico.recuperar_todas(
        PERFIL_BODYSLIDE, almacen=almacen, mods_dir=mods_dir, maquina=maquina, vivacidad=vivacidad
    )
