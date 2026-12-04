"""Journal de publicación del mod de salida de BodySlide y su recuperación fail-closed (PR 2d-2b1).

Diseño: ``docs/design/specs/2026-11-23-bodyslide-pr2-concepts-brief.md`` §13.2 **C2** y §13.7.

**La propiedad, enunciada sobre el mecanismo:** *el backup del mod de salida sólo se mueve, se
restaura o se descarta cuando el journal prueba dónde está y que nadie más lo está tocando*.

- El backup vive en ``<padre de mods_dir>/.skyclaw/bodyslide/backups/<run_id>/<mod>``, nunca como
  backup hermano del mod dentro de ``mods/`` (MO2 agrega al modlist toda carpeta de ``mods/``).
  El move-aside lo hace ``DirectoryRollback`` con ``backup_dir``: una sola implementación.
- El journal registra esa ruta **antes** del rename (``PUBLISHING_ASIDE``). Un crash en cualquier
  punto deja un journal que dice dónde buscar: la recuperación nunca escanea ``mods/``.
- Recuperar exige las mismas pruebas que el journal de la config (mismo almacén, mismas reglas):
  journal íntegro (schema v1 cerrado + checksum), misma máquina, misma carpeta física de
  ``mods_dir``, sin cuarentena del recurso, dueño muerto y una ruta de backup que coincide con la
  que se deriva de ``mods_dir`` y ``run_id`` (un journal no puede mandar a renombrar otra carpeta).

Matriz de decisión (dueño muerto e identidad probada):

=====================  ===========  ===========  =============================================
Estado                 Backup       Mod          Acción
=====================  ===========  ===========  =============================================
``PUBLISHING_ASIDE``   ausente      presente     el rename no ocurrió: se cierra el journal
``PUBLISHING_ASIDE``   presente     ausente      se restaura el backup
``PUBLISHING_ASIDE``   presente     vacío        se descarta el vacío y se restaura (nunca vacío)
``PUBLISHING_ASIDE``   presente     con datos    HOLD: salida sin confirmar; se preservan ambos
``PUBLISHING_ASIDE``   ausente      ausente      HOLD si había previo (backup perdido)
``PUBLISHED``          presente     presente     la salida nueva vale: se descarta el backup
``PUBLISHED``          ausente      presente     se cierra el journal
=====================  ===========  ===========  =============================================

**Cableado (2d-2c):** la recuperación corre en el arranque (consumidor ``bodyslide-publicacion``
del reconciliador) y ``abrir_publicacion`` la llama la corrida del servicio
(``BodySlidePipelineService._confirmar``, 2d-2c-2b), solo con la barrera productiva alta. Ancla
del censo en ``tests/test_bodyslide_publicacion.py``.

**Límites declarados:** los mismos del journal de la config (sin ``fsync`` de directorio en
Windows; el checksum detecta corrupción, no a un adversario con escritura sobre el directorio de
estado). Ver también el TOCTOU declarado en ``_dir_rollback._admitir_backup_externo``.
"""

from __future__ import annotations

import contextlib
import enum
import hashlib
import json
import logging
import os
import pathlib
import re
import stat
import types
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from sky_claw.app.security.file_permissions import restrict_to_owner
from sky_claw.app.security.links import link_kind_or_raise, rmtree_link_aware
from sky_claw.local.frozen_runtime.root_lock import OwnerLiveness, _check_process_liveness
from sky_claw.local.tools.bodyslide_journal import (
    AUSENTE,
    AlmacenDeJournal,
    IdentidadDeProceso,
    InformeDeRecuperacion,
    JournalCorruptoError,
    JournalError,
    JournalOcupadoError,
    PrecondicionDelJournalError,
    TransicionNoAutorizadaError,
    Veredicto,
    _canonico,
    _escribir_y_sincronizar,
    _fsync_directorio,
    _identidad_fisica,
    _leer_bytes_propios,
    _publicar_temporal,
    _real_finito,
    _retirar,
    _serializar,
    _tipo_de_enlace,
    cuarentena_activa,
    identidad_de_instancia,
)
from sky_claw.local.tools.bodyslide_staging import raiz_de_staging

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
    "listar_publicaciones",
    "recuperar_publicacion",
    "recuperar_publicaciones",
]

logger = logging.getLogger("SkyClaw.BodySlidePublicacion")

SCHEMA_VERSION: Final[int] = 1
NOMBRE_DEL_MOD_DE_SALIDA: Final[str] = "Sky-Claw BodySlide Output"
NOMBRE_DE_BACKUPS: Final[str] = "backups"

_HEX32: Final = re.compile(r"[0-9a-f]{32}")
#: Distinto del patrón del journal de la config (``<hex32>.json``): conviven en el mismo almacén
#: sin que ninguna recuperación tome el journal de la otra.
_NOMBRE_DE_PUBLICACION: Final = re.compile(r"publicacion-([0-9a-f]{32})\.json")


class EstadoDePublicacion(enum.StrEnum):
    """Estado del journal. Congelado por igualdad literal en ``tests/test_bodyslide_publicacion.py``."""

    #: La ruta del backup está registrada; el rename puede haber ocurrido o no.
    APARTANDO = "PUBLISHING_ASIDE"
    #: La salida nueva quedó completa en el mod: el backup es redundante.
    PUBLICADA = "PUBLISHED"


_P = EstadoDePublicacion

TRANSICIONES: Final[Mapping[EstadoDePublicacion, frozenset[EstadoDePublicacion]]] = types.MappingProxyType(
    {_P.APARTANDO: frozenset({_P.PUBLICADA}), _P.PUBLICADA: frozenset()}
)

CLAVES_DE_PUBLICACION: Final[frozenset[str]] = frozenset(
    {
        "schema_version",
        "run_id",
        "estado",
        "maquina",
        "instancia",
        "mods_dir",
        "mods_dir_volumen",
        "mods_dir_indice",
        "mod",
        "habia_previo",
        "backup",
        "duenio_pid",
        "duenio_creado",
        "integridad",
    }
)


@dataclass(frozen=True, slots=True)
class DocumentoDePublicacion:
    run_id: str
    estado: EstadoDePublicacion
    maquina: str
    instancia: str
    mods_dir: str
    mods_dir_volumen: int
    mods_dir_indice: int
    habia_previo: bool
    backup: str
    duenio_pid: int
    duenio_creado: float

    def como_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "run_id": self.run_id,
            "estado": self.estado.value,
            "maquina": self.maquina,
            "instancia": self.instancia,
            "mods_dir": self.mods_dir,
            "mods_dir_volumen": self.mods_dir_volumen,
            "mods_dir_indice": self.mods_dir_indice,
            "mod": NOMBRE_DEL_MOD_DE_SALIDA,
            "habia_previo": self.habia_previo,
            "backup": self.backup,
            "duenio_pid": self.duenio_pid,
            "duenio_creado": self.duenio_creado,
        }


# ---------------------------------------------------------------------------
# Rutas y serialización
# ---------------------------------------------------------------------------


def _dispositivo(ruta: pathlib.Path) -> int:
    return os.lstat(ruta).st_dev


def _integridad(datos: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonico(datos)).hexdigest()


def _backups_de(mods_dir: pathlib.Path) -> pathlib.Path:
    return raiz_de_staging(mods_dir) / NOMBRE_DE_BACKUPS


def _backup_dir_de(mods_dir: pathlib.Path, run_id: str) -> pathlib.Path:
    return _backups_de(mods_dir) / run_id


def _ruta_de_publicacion(almacen: AlmacenDeJournal, instancia: str) -> pathlib.Path:
    return almacen.directorio / f"publicacion-{instancia}.json"


def listar_publicaciones(almacen: AlmacenDeJournal) -> list[pathlib.Path]:
    try:
        entradas = list(almacen.directorio.iterdir())
    except FileNotFoundError:
        return []
    return sorted(e for e in entradas if _NOMBRE_DE_PUBLICACION.fullmatch(e.name) is not None)


def _corrupto(ruta: pathlib.Path, razon: str) -> JournalCorruptoError:
    return JournalCorruptoError(f"journal de publicación '{ruta.name}' corrupto: {razon}")


def _entero(valor: Any) -> bool:
    return isinstance(valor, int) and not isinstance(valor, bool)


def _parsear(ruta: pathlib.Path, crudo: bytes) -> DocumentoDePublicacion:
    """Schema v1 por IGUALDAD de claves y checksum; cualquier desvío es corrupto."""
    try:
        datos = json.loads(crudo.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _corrupto(ruta, f"no es JSON legible ({exc})") from exc
    if not isinstance(datos, dict) or set(datos) != CLAVES_DE_PUBLICACION:
        raise _corrupto(ruta, "claves fuera del schema v1")
    if datos["integridad"] != _integridad({k: v for k, v in datos.items() if k != "integridad"}):
        raise _corrupto(ruta, "el checksum de integridad no coincide")
    if not _entero(datos["schema_version"]) or datos["schema_version"] != SCHEMA_VERSION:
        raise _corrupto(ruta, f"schema_version no soportada: {datos['schema_version']!r}")
    for clave in ("run_id", "instancia"):
        if not isinstance(datos[clave], str) or _HEX32.fullmatch(datos[clave]) is None:
            raise _corrupto(ruta, f"{clave} inválido")
    nombre = _NOMBRE_DE_PUBLICACION.fullmatch(ruta.name)
    if nombre is None or nombre.group(1) != datos["instancia"]:
        raise _corrupto(ruta, "la instancia no coincide con el nombre del journal")
    if datos["estado"] not in {e.value for e in EstadoDePublicacion}:
        raise _corrupto(ruta, f"estado desconocido {datos['estado']!r}")
    if datos["mod"] != NOMBRE_DEL_MOD_DE_SALIDA:
        raise _corrupto(ruta, "mod distinto del mod de salida")
    if not isinstance(datos["maquina"], str) or not datos["maquina"]:
        raise _corrupto(ruta, "maquina inválida")
    for clave in ("mods_dir", "backup"):
        if not isinstance(datos[clave], str) or not os.path.isabs(datos[clave]):
            raise _corrupto(ruta, f"{clave} no absoluto")
    for clave in ("mods_dir_volumen", "mods_dir_indice"):
        if not _entero(datos[clave]) or datos[clave] < 0:
            raise _corrupto(ruta, f"{clave} inválido")
    if not isinstance(datos["habia_previo"], bool):
        raise _corrupto(ruta, "habia_previo inválido")
    # pid > 0: un pid <= 0 se lee como "dueño muerto" y autorizaría a mover el backup.
    if not _entero(datos["duenio_pid"]) or datos["duenio_pid"] <= 0:
        raise _corrupto(ruta, "duenio_pid inválido")
    creado = datos["duenio_creado"]
    # La misma regla que el journal de config (review CodeRabbit #1060): ``Infinity`` no es NaN y
    # ``10**400`` desbordaría el ``float`` de abajo.
    if not _real_finito(creado):
        raise _corrupto(ruta, "duenio_creado inválido")
    return DocumentoDePublicacion(
        run_id=datos["run_id"],
        estado=EstadoDePublicacion(datos["estado"]),
        maquina=datos["maquina"],
        instancia=datos["instancia"],
        mods_dir=datos["mods_dir"],
        mods_dir_volumen=datos["mods_dir_volumen"],
        mods_dir_indice=datos["mods_dir_indice"],
        habia_previo=datos["habia_previo"],
        backup=datos["backup"],
        duenio_pid=datos["duenio_pid"],
        duenio_creado=float(creado),
    )


def _leer(almacen: AlmacenDeJournal, ruta: pathlib.Path) -> DocumentoDePublicacion:
    if ruta.parent != almacen.directorio or _NOMBRE_DE_PUBLICACION.fullmatch(ruta.name) is None:
        raise _corrupto(ruta, "ruta fuera del directorio de journals")
    return _parsear(ruta, _leer_bytes_propios(ruta))


def _blob(documento: DocumentoDePublicacion) -> bytes:
    datos = documento.como_dict()
    return _serializar({**datos, "integridad": _integridad(datos)})


def _escribir(almacen: AlmacenDeJournal, ruta: pathlib.Path, documento: DocumentoDePublicacion) -> None:
    """Reescribe el journal propio (temporal + ``os.replace``) y verifica releyendo."""
    temporal = ruta.with_name(f".{ruta.name}.{os.urandom(16).hex()}.tmp")
    _escribir_y_sincronizar(temporal, _blob(documento))
    _publicar_temporal(temporal, ruta)
    if _leer(almacen, ruta) != documento:
        raise JournalError(f"el journal '{ruta.name}' releído no coincide con lo escrito")


# ---------------------------------------------------------------------------
# Escritura (consumidor: la corrida de 2d-2c)
# ---------------------------------------------------------------------------


def _exigir_carpeta_real(ruta: pathlib.Path, nombre: str) -> None:
    if link_kind_or_raise(ruta) is not None:
        raise PrecondicionDelJournalError(f"{nombre} es un enlace: '{ruta}'")
    if not stat.S_ISDIR(os.lstat(ruta).st_mode):
        raise PrecondicionDelJournalError(f"{nombre} no es una carpeta: '{ruta}'")


def _asegurar_carpeta(ruta: pathlib.Path, endurecer: Callable[[pathlib.Path], None]) -> None:
    try:
        ruta.mkdir()
    except FileExistsError:
        pass
    else:
        endurecer(ruta)
    _exigir_carpeta_real(ruta, "una carpeta de estado de BodySlide")


@dataclass(slots=True)
class PublicacionEnCurso:
    """Transacción de publicación abierta. Las operaciones son síncronas: el caller las lleva a un hilo."""

    almacen: AlmacenDeJournal
    ruta: pathlib.Path
    documento: DocumentoDePublicacion

    @property
    def backup_dir(self) -> pathlib.Path:
        """El ``backup_dir`` que recibe el ``DirectoryRollback`` del mod de salida."""
        return pathlib.Path(self.documento.backup).parent

    @property
    def backup(self) -> pathlib.Path:
        return pathlib.Path(self.documento.backup)

    def marcar_publicada(self) -> None:
        """La salida nueva quedó completa en el mod: a partir de acá el backup es redundante."""
        if _P.PUBLICADA not in TRANSICIONES[self.documento.estado]:
            raise TransicionNoAutorizadaError(f"{self.documento.estado.value} -> {_P.PUBLICADA.value}")
        nuevo = DocumentoDePublicacion(**{**_campos(self.documento), "estado": _P.PUBLICADA})
        _escribir(self.almacen, self.ruta, nuevo)
        self.documento = nuevo

    def cerrar(self) -> None:
        """Retira el journal y la carpeta del backup ya vacía. Sólo tras un move-aside terminado."""
        _cerrar(self.ruta, self.backup_dir)


def _campos(documento: DocumentoDePublicacion) -> dict[str, Any]:
    return {nombre: getattr(documento, nombre) for nombre in DocumentoDePublicacion.__slots__}


def abrir_publicacion(
    almacen: AlmacenDeJournal,
    *,
    mods_dir: pathlib.Path,
    run_id: str,
    maquina: str,
    duenio: IdentidadDeProceso | None = None,
    endurecer: Callable[[pathlib.Path], None] = restrict_to_owner,
) -> PublicacionEnCurso:
    """Crea la carpeta del backup y escribe el journal en ``PUBLISHING_ASIDE``. No mueve nada.

    Raises:
        PrecondicionDelJournalError: ``run_id`` o ``maquina`` inválidos, ``mods_dir`` o el mod de
            salida enlazados, o la carpeta de backups en otro volumen que ``mods_dir``.
        JournalOcupadoError: ya hay una publicación sin recuperar para este ``mods_dir``.
    """
    if not isinstance(run_id, str) or _HEX32.fullmatch(run_id) is None:
        raise PrecondicionDelJournalError("el run_id de la publicación tiene que ser hexadecimal de 32 caracteres")
    if not maquina:
        raise PrecondicionDelJournalError("sin identidad de máquina no se journalea la publicación")
    if ".." in pathlib.PurePath(mods_dir).parts:
        raise PrecondicionDelJournalError(f"mods_dir no puede contener '..': '{mods_dir}'")
    mods_dir = pathlib.Path(os.path.abspath(mods_dir))
    absoluto, volumen, indice = _identidad_fisica(mods_dir)
    target = mods_dir / NOMBRE_DEL_MOD_DE_SALIDA
    tipo = _tipo_de_enlace(target)
    if tipo not in {None, AUSENTE}:
        raise PrecondicionDelJournalError(f"el mod de salida '{target}' es un enlace")
    habia_previo = tipo is None
    if habia_previo and not target.is_dir():
        raise PrecondicionDelJournalError(f"el mod de salida '{target}' no es una carpeta")

    backups = _backups_de(mods_dir)
    for carpeta in (backups.parent.parent, backups.parent, backups):
        _asegurar_carpeta(carpeta, endurecer)
    if _dispositivo(backups) != volumen:
        raise PrecondicionDelJournalError(
            f"los backups '{backups}' quedarían en otro volumen que mods_dir: el move-aside no sería atómico"
        )
    instancia = identidad_de_instancia(mods_dir)
    ruta = _ruta_de_publicacion(almacen, instancia)
    if os.path.lexists(ruta):
        raise JournalOcupadoError(f"hay una publicación de BodySlide sin recuperar: '{ruta}'")
    backup_dir = _backup_dir_de(mods_dir, run_id)
    try:
        backup_dir.mkdir()
    except FileExistsError as exc:
        raise PrecondicionDelJournalError(f"la carpeta de backup de la corrida ya existe: '{backup_dir}'") from exc
    yo = duenio if duenio is not None else IdentidadDeProceso.actual()
    documento = DocumentoDePublicacion(
        run_id=run_id,
        estado=_P.APARTANDO,
        maquina=maquina,
        instancia=instancia,
        mods_dir=absoluto,
        mods_dir_volumen=volumen,
        mods_dir_indice=indice,
        habia_previo=habia_previo,
        backup=str(backup_dir / NOMBRE_DEL_MOD_DE_SALIDA),
        duenio_pid=yo.pid,
        duenio_creado=yo.creado,
    )
    try:
        # Dentro del ``try`` (review PR-Agent #1060): si endurecer falla, la carpeta vacía no queda.
        endurecer(backup_dir)
        almacen.asegurar_directorio()
        _escribir_y_sincronizar(ruta, _blob(documento))  # O_EXCL: una sola publicación por mods_dir
        _fsync_directorio(ruta.parent)
    except FileExistsError as exc:
        backup_dir.rmdir()
        raise JournalOcupadoError(f"hay una publicación de BodySlide sin recuperar: '{ruta}'") from exc
    except BaseException:
        with contextlib.suppress(OSError):
            backup_dir.rmdir()
        raise
    if _leer(almacen, ruta) != documento:
        raise JournalError(f"el journal '{ruta.name}' releído no coincide con lo escrito")
    return PublicacionEnCurso(almacen=almacen, ruta=ruta, documento=documento)


def _cerrar(ruta: pathlib.Path, backup_dir: pathlib.Path) -> None:
    _retirar(ruta)
    with contextlib.suppress(OSError):
        if link_kind_or_raise(backup_dir) is None:
            backup_dir.rmdir()  # sólo si quedó vacía: nunca borra un backup


# ---------------------------------------------------------------------------
# Recuperación (consumidor: ``rollback_reconciler.reconcile_bodyslide_publicaciones``)
# ---------------------------------------------------------------------------


def _hold(veredicto: Veredicto, ruta: pathlib.Path, detalle: str) -> InformeDeRecuperacion:
    logger.warning("BodySlide: publicación '%s' en %s: %s", ruta.name, veredicto.value, detalle)
    return InformeDeRecuperacion(veredicto, ruta, detalle)


def _es_carpeta_vacia_real(ruta: pathlib.Path) -> bool:
    return _tipo_de_enlace(ruta) is None and ruta.is_dir() and not any(ruta.iterdir())


def recuperar_publicacion(
    ruta: pathlib.Path,
    *,
    almacen: AlmacenDeJournal,
    mods_dir: pathlib.Path,
    maquina: str | None,
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> InformeDeRecuperacion:
    """Recupera UNA publicación. Debe correr bajo el lock ``bodyslide-meshes`` (lo garantiza el consumidor)."""
    try:
        documento = _leer(almacen, ruta)
    except FileNotFoundError:
        return InformeDeRecuperacion(Veredicto.SIN_JOURNAL, ruta)
    except JournalCorruptoError as exc:
        return _hold(Veredicto.HOLD_JOURNAL_CORRUPTO, ruta, str(exc))

    try:
        absoluto, volumen, indice = _identidad_fisica(pathlib.Path(os.path.abspath(mods_dir)))
    except (OSError, JournalError) as exc:
        return _hold(Veredicto.HOLD_IDENTIDAD, ruta, f"mods_dir no es verificable ({exc})")
    if not maquina or documento.maquina != maquina:
        return _hold(Veredicto.HOLD_IDENTIDAD, ruta, "máquina distinta o desconocida")
    if (absoluto, volumen, indice) != (documento.mods_dir, documento.mods_dir_volumen, documento.mods_dir_indice):
        return _hold(Veredicto.HOLD_IDENTIDAD, ruta, "mods_dir no es la carpeta física que registró el journal")
    if cuarentena_activa(almacen):
        return _hold(Veredicto.HOLD_CUARENTENA, ruta, "el recurso bodyslide-meshes está en cuarentena")
    vida = vivacidad(documento.duenio_pid, documento.duenio_creado)
    if vida is OwnerLiveness.ALIVE:
        return _hold(Veredicto.HOLD_MUTACION_EN_VUELO, ruta, f"el dueño (pid {documento.duenio_pid}) sigue vivo")
    if vida is not OwnerLiveness.DEAD:
        return _hold(Veredicto.HOLD_TERMINALITY_UNKNOWN, ruta, "no se pudo determinar si el dueño terminó")

    mods = pathlib.Path(absoluto)
    backup_dir = _backup_dir_de(mods, documento.run_id)
    backup = backup_dir / NOMBRE_DEL_MOD_DE_SALIDA
    if not _mismo_backup(documento.backup, backup):
        return _hold(Veredicto.HOLD_RUTA_NO_CONFIABLE, ruta, "el backup registrado no es el que se deriva de mods_dir")
    try:
        return _decidir(ruta, documento, mods / NOMBRE_DEL_MOD_DE_SALIDA, backup, backup_dir)
    except JournalError as exc:
        return _hold(Veredicto.HOLD_RUTA_NO_CONFIABLE, ruta, str(exc))
    except OSError as exc:
        return _hold(Veredicto.RESTORE_FAILED, ruta, f"no se pudo completar la recuperación ({exc})")


def _mismo_backup(registrado: str, derivado: pathlib.Path) -> bool:
    """El backup registrado es el derivado de ``mods_dir``, con la grafía que el sistema no distingue.

    ``_identidad_fisica`` canoniza ``mods_dir`` con ``normcase``; ``abrir_publicacion`` registra el
    backup con la grafía con que lo recibió. En Windows ``C:\\MO2`` y ``c:\\mo2`` son la misma
    carpeta (review Codex #1060).
    """
    return os.path.normcase(registrado) == os.path.normcase(str(derivado))


def _decidir(
    ruta: pathlib.Path,
    documento: DocumentoDePublicacion,
    target: pathlib.Path,
    backup: pathlib.Path,
    backup_dir: pathlib.Path,
) -> InformeDeRecuperacion:
    # Toda la cadena, no solo las dos puntas (review Codex #1060): un ``.skyclaw/``, ``bodyslide/``
    # o ``backups/`` reemplazado por un enlace redirige el borrado o el rename a un árbol ajeno.
    for carpeta in (*reversed(backup_dir.parents[:3]), backup_dir, backup):
        if _tipo_de_enlace(carpeta) not in {None, AUSENTE}:
            raise JournalError(f"'{carpeta}' es un enlace: un backup legítimo nunca lo es")
    tipo_target = _tipo_de_enlace(target)
    if tipo_target not in {None, AUSENTE}:
        raise JournalError(f"el mod de salida '{target}' es un enlace")
    hay_backup = _tipo_de_enlace(backup) is None
    hay_target = tipo_target is None

    if documento.estado is _P.PUBLICADA:
        if not hay_target:
            return _hold(Veredicto.RESTORE_FAILED, ruta, "publicación confirmada pero el mod de salida no está")
        if hay_backup:
            rmtree_link_aware(backup, limpiar_readonly=True)
        _cerrar(ruta, backup_dir)
        logger.info("BodySlide: publicación '%s' confirmada; backup redundante descartado.", ruta.name)
        return InformeDeRecuperacion(Veredicto.SIN_CAMBIOS, ruta, "publicación confirmada")

    if not hay_backup:
        if documento.habia_previo and hay_target:
            _cerrar(ruta, backup_dir)
            return InformeDeRecuperacion(Veredicto.SIN_CAMBIOS, ruta, "el move-aside no llegó a ocurrir")
        if documento.habia_previo:
            return _hold(Veredicto.RESTORE_FAILED, ruta, "ni el backup ni el mod de salida están: no hay qué restaurar")
        if hay_target and not _es_carpeta_vacia_real(target):
            return _hold(
                Veredicto.CONCURRENT_MODIFICATION,
                ruta,
                "primera publicación sin confirmar: la salida parcial se preserva",
            )
        if hay_target:
            target.rmdir()
        _cerrar(ruta, backup_dir)
        return InformeDeRecuperacion(Veredicto.SIN_CAMBIOS, ruta, "primera publicación interrumpida sin salida")

    if hay_target:
        if not _es_carpeta_vacia_real(target):
            return _hold(
                Veredicto.CONCURRENT_MODIFICATION,
                ruta,
                "salida sin confirmar y backup presentes: el sistema de archivos no dice cuál vale",
            )
        target.rmdir()  # el mod de salida nunca es una carpeta vacía: es la recreada tras el move-aside
    backup.rename(target)
    _cerrar(ruta, backup_dir)
    logger.info("BodySlide: mod de salida restaurado desde '%s'.", backup)
    return InformeDeRecuperacion(Veredicto.RESTAURADO, ruta, "backup restaurado", (NOMBRE_DEL_MOD_DE_SALIDA,))


def recuperar_publicaciones(
    *,
    almacen: AlmacenDeJournal,
    mods_dir: pathlib.Path,
    maquina: str | None,
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> tuple[InformeDeRecuperacion, ...]:
    """Recupera cada publicación del almacén; las de otra máquina o carpeta quedan en HOLD y se reportan."""
    return tuple(
        recuperar_publicacion(ruta, almacen=almacen, mods_dir=mods_dir, maquina=maquina, vivacidad=vivacidad)
        for ruta in listar_publicaciones(almacen)
    )
