"""Journal de publicación de un mod de salida y su recuperación fail-closed, genérico por perfil (PR-J).

Nació como ``bodyslide_publicacion`` (BodySlide PR 2d-2b1, brief
``docs/design/specs/2026-11-23-bodyslide-pr2-concepts-brief.md`` §13.2 **C2** y §13.7). PR-J de Grass
Cache (``docs/design/plans/2026-12-06-grass-cache-ngio-gch.md``) lo extrae a este módulo **sin
cambiar la conducta**: todo lo específico de un mod llega en un :class:`PerfilDePublicacion`, y
``bodyslide_publicacion`` queda como la fachada de BodySlide con ``PERFIL_BODYSLIDE``. La
caracterización golden de ``tests/test_publicacion_de_mod.py`` congela los bytes del journal, la
matriz de recuperación, las excepciones y los mensajes.

**La propiedad, enunciada sobre el mecanismo:** *el backup del mod de salida sólo se mueve, se
restaura o se descarta cuando el journal prueba dónde está y que nadie más lo está tocando*.

- El backup vive en ``<raíz de backups del perfil>/<run_id>/<mod>``, fuera de ``mods/`` (MO2
  agrega al modlist toda carpeta de ``mods/``). El move-aside lo hace ``DirectoryRollback`` con
  ``backup_dir``: una sola implementación.
- El journal registra esa ruta **antes** del rename (``PUBLISHING_ASIDE``). Un crash en cualquier
  punto deja un journal que dice dónde buscar: la recuperación nunca escanea ``mods/``.
- Recuperar exige journal íntegro (schema v1 cerrado + checksum), misma máquina, misma carpeta
  física de ``mods_dir``, sin cuarentena del recurso, dueño muerto y una ruta de backup que coincide
  con la que se deriva de ``mods_dir`` y ``run_id`` (un journal no puede mandar a renombrar otra
  carpeta).
- Sin ``PUBLISHED`` la publicación no vale: ``mods/`` vuelve a lo que había antes de publicar. La salida
  sin confirmar no se borra: se mueve entera a ``rescate/<run_id>/<mod>``, hermana de la raíz de backups
  (decisión del propietario, 2026-12-26). Sky-Claw no vuelve a leer ni a borrar esa carpeta.

Matriz de decisión (dueño muerto e identidad probada):

=====================  ===========  ===========  =============================================
Estado                 Backup       Mod          Acción
=====================  ===========  ===========  =============================================
``PUBLISHING_ASIDE``   ausente      presente     el rename no ocurrió: se cierra el journal
``PUBLISHING_ASIDE``   presente     ausente      se restaura el backup
``PUBLISHING_ASIDE``   presente     vacío        se descarta el vacío y se restaura (nunca vacío)
``PUBLISHING_ASIDE``   presente     con datos    la salida va a ``rescate/`` y se restaura el backup
``PUBLISHING_ASIDE``   ausente      con datos    sin previo: la salida va a ``rescate/`` y se cierra
``PUBLISHING_ASIDE``   ausente      ausente      HOLD si había previo (backup perdido); si no, se cierra
``PUBLISHED``          presente     presente     la salida nueva vale: se descarta el backup
``PUBLISHED``          ausente      presente     se cierra el journal
=====================  ===========  ===========  =============================================

Cada paso es un rename dentro del volumen: un corte entre el rescate y la restauración deja otra fila de esta
misma tabla, que termina el arranque siguiente. Con la salida en uso (MO2 o el juego), Windows rechaza el
primer rename y no se mueve nada.

**Lo que se le dice al usuario** sale de ``diagnosticar``, con las mismas miradas que la recuperación: qué cierra
la publicación y, si la salida se va a apartar, en qué carpeta exacta queda y que deja de estar activa (puede
tener cambios hechos a mano).

**Esquema v1 sin campo de perfil, a propósito:** un journal escrito antes del refactor se lee igual.
El perfil se elige por el almacén y el prefijo del nombre de archivo; ``mod`` en el documento tiene
que coincidir con el del perfil o el journal es corrupto.

**Deuda declarada:** las primitivas del journal (almacén, identidad física, escritura sincronizada,
cuarentena) siguen viviendo en ``bodyslide_journal``. Moverlas está fuera del alcance de PR-J.

**Límites declarados:** los mismos del journal de la config de BodySlide (sin ``fsync`` de directorio
en Windows; el checksum detecta corrupción, no a un adversario con escritura sobre el directorio de
estado). Ver también el TOCTOU declarado en ``_dir_rollback._admitir_backup_externo``.
"""

from __future__ import annotations

import contextlib
import enum
import hashlib
import itertools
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
    DiagnosticoDelPendiente,
    IdentidadDeProceso,
    InformeDeRecuperacion,
    JournalCorruptoError,
    JournalError,
    JournalOcupadoError,
    PrecondicionDelJournalError,
    SalidaDelPendiente,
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
from sky_claw.local.tools.output_targets import BODYSLIDE_MESHES_RESOURCE_ID

__all__ = [
    "CLAVES_DE_PUBLICACION",
    "NOMBRE_DE_RESCATES",
    "SCHEMA_VERSION",
    "TRANSICIONES",
    "DiagnosticoDelPendiente",
    "DocumentoDePublicacion",
    "EstadoDePublicacion",
    "PerfilDePublicacion",
    "PublicacionEnCurso",
    "abrir",
    "diagnosticar",
    "leer",
    "listar",
    "recuperar",
    "recuperar_todas",
]

SCHEMA_VERSION: Final[int] = 1

#: Carpeta de las salidas sin confirmar, hermana de la raíz de backups. No más larga que ``backups``: lo que
#: entró en ``MAX_PATH`` al publicar entra también acá (``grass_publicacion.rutas_a_crear``).
NOMBRE_DE_RESCATES: Final[str] = "rescate"

_HEX32: Final = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True, slots=True)
class PerfilDePublicacion:
    """Todo lo que distingue la publicación de un mod de otra. La mecánica es la misma.

    Attributes:
        nombre_del_mod: carpeta del mod de salida dentro de ``mods/``.
        raiz_de_backups: ``mods_dir`` → carpeta de backups. Tiene que quedar FUERA de ``mods_dir`` y
            debajo de su padre; la cadena de carpetas entre ambos se crea y se verifica sin enlaces.
        prefijo_de_journal: prefijo del nombre del journal en el almacén (``<prefijo><hex32>.json``).
            Distinto del patrón del journal de la config (``<hex32>.json``): conviven en el mismo
            almacén sin que ninguna recuperación tome el journal de la otra.
        etiqueta: nombre de la herramienta en mensajes y logs.
        recurso: recurso de lock/cuarentena, para el mensaje del HOLD de cuarentena.
        logger: logger de la herramienta (su nombre es parte del contrato observable).
    """

    nombre_del_mod: str
    raiz_de_backups: Callable[[pathlib.Path], pathlib.Path]
    prefijo_de_journal: str
    etiqueta: str
    recurso: str
    logger: logging.Logger

    def __post_init__(self) -> None:
        # Un componente de ruta único y real (review CodeRabbit #1202): ``PurePath("..").name`` es ``".."`` en
        # POSIX, así que comparar con ``.name`` no alcanza; separadores y ``:`` (unidad de Windows) se rechazan
        # en cualquier plataforma para que el mismo perfil valga igual en las dos.
        nombre = self.nombre_del_mod
        if (
            not nombre
            or nombre in {".", ".."}
            or any(caracter in nombre for caracter in ("/", "\\", ":"))
            or pathlib.PurePath(nombre).name != nombre
        ):
            raise ValueError(f"nombre de mod inválido: {nombre!r}")
        if re.fullmatch(r"[a-z][a-z0-9_-]*-", self.prefijo_de_journal) is None:
            raise ValueError(f"prefijo de journal inválido: {self.prefijo_de_journal!r}")

    def _patron(self) -> re.Pattern[str]:
        return re.compile(re.escape(self.prefijo_de_journal) + r"([0-9a-f]{32})\.json")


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
    mod: str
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
            "mod": self.mod,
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


def _backups_de(perfil: PerfilDePublicacion, mods_dir: pathlib.Path) -> pathlib.Path:
    return perfil.raiz_de_backups(mods_dir)


def _cadena_de_backups(perfil: PerfilDePublicacion, mods_dir: pathlib.Path) -> tuple[pathlib.Path, ...]:
    """Carpetas desde el padre de ``mods_dir`` (excluido) hasta la raíz de backups, de arriba abajo.

    Para BodySlide: ``.skyclaw``, ``.skyclaw/bodyslide`` y ``.skyclaw/bodyslide/backups``.
    """
    return _cadena_hasta("la raíz de backups", _backups_de(perfil, mods_dir), mods_dir)


def _cadena_de_rescates(perfil: PerfilDePublicacion, mods_dir: pathlib.Path) -> tuple[pathlib.Path, ...]:
    """Hermana de :func:`_cadena_de_backups`: hasta la carpeta de las salidas sin confirmar."""
    raiz = _backups_de(perfil, mods_dir).with_name(NOMBRE_DE_RESCATES)
    return _cadena_hasta("la carpeta de rescate", raiz, mods_dir)


def _cadena_hasta(nombre: str, crudo: pathlib.Path, mods_dir: pathlib.Path) -> tuple[pathlib.Path, ...]:
    # ``..`` se rechaza ANTES de comparar (review CodeRabbit #1202): ``<padre>/state/../mods/backups`` pasa una
    # comparación léxica y cae físicamente dentro de ``mods/``. La comparación es sobre rutas normalizadas
    # (``normpath``, sin resolver enlaces ni exigir que existan): determinista en Windows y en POSIX. Los
    # enlaces de la cadena los verifican ``abrir`` (``_exigir_carpeta_real``) y la recuperación (``_decidir``).
    if ".." in crudo.parts or ".." in mods_dir.parts:
        raise PrecondicionDelJournalError(f"{nombre} no puede contener '..': '{crudo}'")
    raiz = pathlib.Path(os.path.normpath(crudo))
    mods = pathlib.Path(os.path.normpath(mods_dir))
    padre = mods.parent
    if not raiz.is_relative_to(padre) or raiz == padre or raiz.is_relative_to(mods):
        raise PrecondicionDelJournalError(f"{nombre} '{raiz}' tiene que quedar fuera de mods_dir y debajo de '{padre}'")
    relativa = raiz.relative_to(padre)
    return tuple(padre.joinpath(*relativa.parts[: i + 1]) for i in range(len(relativa.parts)))


def _backup_dir_de(perfil: PerfilDePublicacion, mods_dir: pathlib.Path, run_id: str) -> pathlib.Path:
    return _backups_de(perfil, mods_dir) / run_id


def _ruta_de_publicacion(perfil: PerfilDePublicacion, almacen: AlmacenDeJournal, instancia: str) -> pathlib.Path:
    return almacen.directorio / f"{perfil.prefijo_de_journal}{instancia}.json"


def listar(perfil: PerfilDePublicacion, almacen: AlmacenDeJournal) -> list[pathlib.Path]:
    try:
        entradas = list(almacen.directorio.iterdir())
    except FileNotFoundError:
        return []
    patron = perfil._patron()
    return sorted(e for e in entradas if patron.fullmatch(e.name) is not None)


def _corrupto(ruta: pathlib.Path, razon: str) -> JournalCorruptoError:
    return JournalCorruptoError(f"journal de publicación '{ruta.name}' corrupto: {razon}")


def _entero(valor: Any) -> bool:
    return isinstance(valor, int) and not isinstance(valor, bool)


def _parsear(perfil: PerfilDePublicacion, ruta: pathlib.Path, crudo: bytes) -> DocumentoDePublicacion:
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
    nombre = perfil._patron().fullmatch(ruta.name)
    if nombre is None or nombre.group(1) != datos["instancia"]:
        raise _corrupto(ruta, "la instancia no coincide con el nombre del journal")
    if datos["estado"] not in {e.value for e in EstadoDePublicacion}:
        raise _corrupto(ruta, f"estado desconocido {datos['estado']!r}")
    if datos["mod"] != perfil.nombre_del_mod:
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
        mod=datos["mod"],
        habia_previo=datos["habia_previo"],
        backup=datos["backup"],
        duenio_pid=datos["duenio_pid"],
        duenio_creado=float(creado),
    )


def _leer(perfil: PerfilDePublicacion, almacen: AlmacenDeJournal, ruta: pathlib.Path) -> DocumentoDePublicacion:
    if ruta.parent != almacen.directorio or perfil._patron().fullmatch(ruta.name) is None:
        raise _corrupto(ruta, "ruta fuera del directorio de journals")
    return _parsear(perfil, ruta, _leer_bytes_propios(ruta))


def _blob(documento: DocumentoDePublicacion) -> bytes:
    datos = documento.como_dict()
    return _serializar({**datos, "integridad": _integridad(datos)})


def _escribir(
    perfil: PerfilDePublicacion, almacen: AlmacenDeJournal, ruta: pathlib.Path, documento: DocumentoDePublicacion
) -> None:
    """Reescribe el journal propio (temporal + ``os.replace``) y verifica releyendo."""
    temporal = ruta.with_name(f".{ruta.name}.{os.urandom(16).hex()}.tmp")
    _escribir_y_sincronizar(temporal, _blob(documento))
    _publicar_temporal(temporal, ruta)
    if _leer(perfil, almacen, ruta) != documento:
        raise JournalError(f"el journal '{ruta.name}' releído no coincide con lo escrito")


# ---------------------------------------------------------------------------
# Escritura (consumidor: la corrida del servicio de la herramienta)
# ---------------------------------------------------------------------------


def _exigir_carpeta_real(ruta: pathlib.Path, nombre: str) -> None:
    if link_kind_or_raise(ruta) is not None:
        raise PrecondicionDelJournalError(f"{nombre} es un enlace: '{ruta}'")
    if not stat.S_ISDIR(os.lstat(ruta).st_mode):
        raise PrecondicionDelJournalError(f"{nombre} no es una carpeta: '{ruta}'")


def _asegurar_carpeta(
    perfil: PerfilDePublicacion, ruta: pathlib.Path, endurecer: Callable[[pathlib.Path], None]
) -> None:
    try:
        ruta.mkdir()
    except FileExistsError:
        pass
    else:
        endurecer(ruta)
    _exigir_carpeta_real(ruta, f"una carpeta de estado de {perfil.etiqueta}")


@dataclass(slots=True)
class PublicacionEnCurso:
    """Transacción de publicación abierta. Las operaciones son síncronas: el caller las lleva a un hilo."""

    perfil: PerfilDePublicacion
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
        _escribir(self.perfil, self.almacen, self.ruta, nuevo)
        self.documento = nuevo

    def cerrar(self) -> None:
        """Retira el journal y la carpeta del backup ya vacía. Sólo tras un move-aside terminado."""
        _cerrar(self.ruta, self.backup_dir)


def _campos(documento: DocumentoDePublicacion) -> dict[str, Any]:
    return {nombre: getattr(documento, nombre) for nombre in DocumentoDePublicacion.__slots__}


def abrir(
    perfil: PerfilDePublicacion,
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
    target = mods_dir / perfil.nombre_del_mod
    tipo = _tipo_de_enlace(target)
    if tipo not in {None, AUSENTE}:
        raise PrecondicionDelJournalError(f"el mod de salida '{target}' es un enlace")
    habia_previo = tipo is None
    if habia_previo and not target.is_dir():
        raise PrecondicionDelJournalError(f"el mod de salida '{target}' no es una carpeta")

    cadena = _cadena_de_backups(perfil, mods_dir)
    backups = cadena[-1]
    for carpeta in cadena:
        _asegurar_carpeta(perfil, carpeta, endurecer)
    if _dispositivo(backups) != volumen:
        raise PrecondicionDelJournalError(
            f"los backups '{backups}' quedarían en otro volumen que mods_dir: el move-aside no sería atómico"
        )
    instancia = identidad_de_instancia(mods_dir)
    ruta = _ruta_de_publicacion(perfil, almacen, instancia)
    if os.path.lexists(ruta):
        raise JournalOcupadoError(f"hay una publicación de {perfil.etiqueta} sin recuperar: '{ruta}'")
    backup_dir = _backup_dir_de(perfil, mods_dir, run_id)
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
        mod=perfil.nombre_del_mod,
        habia_previo=habia_previo,
        backup=str(backup_dir / perfil.nombre_del_mod),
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
        raise JournalOcupadoError(f"hay una publicación de {perfil.etiqueta} sin recuperar: '{ruta}'") from exc
    except BaseException:
        with contextlib.suppress(OSError):
            backup_dir.rmdir()
        raise
    if _leer(perfil, almacen, ruta) != documento:
        raise JournalError(f"el journal '{ruta.name}' releído no coincide con lo escrito")
    return PublicacionEnCurso(perfil=perfil, almacen=almacen, ruta=ruta, documento=documento)


def _cerrar(ruta: pathlib.Path, backup_dir: pathlib.Path) -> None:
    _retirar(ruta)
    with contextlib.suppress(OSError):
        if link_kind_or_raise(backup_dir) is None:
            backup_dir.rmdir()  # sólo si quedó vacía: nunca borra un backup


# ---------------------------------------------------------------------------
# Recuperación (consumidor: el reconciliador de arranque de cada herramienta)
# ---------------------------------------------------------------------------


def _hold(perfil: PerfilDePublicacion, veredicto: Veredicto, ruta: pathlib.Path, detalle: str) -> InformeDeRecuperacion:
    perfil.logger.warning("%s: publicación '%s' en %s: %s", perfil.etiqueta, ruta.name, veredicto.value, detalle)
    return InformeDeRecuperacion(veredicto, ruta, detalle)


def _es_carpeta_vacia_real(ruta: pathlib.Path) -> bool:
    return _tipo_de_enlace(ruta) is None and ruta.is_dir() and not any(ruta.iterdir())


def _destino_de_rescate(perfil: PerfilDePublicacion, mods: pathlib.Path, run_id: str) -> pathlib.Path:
    """Dónde queda la salida sin confirmar. No crea nada: lo usan :func:`_rescatar` y :func:`diagnosticar`.

    Raises:
        PrecondicionDelJournalError: una carpeta del camino es un enlace o no es una carpeta.
        OSError: no se pudo mirar una carpeta del camino.
    """
    cadena = _cadena_de_rescates(perfil, mods)
    for carpeta in cadena:
        if _tipo_de_enlace(carpeta) != AUSENTE:
            _exigir_carpeta_real(carpeta, "una carpeta de rescate")
    for intento in itertools.count(1):
        propia = cadena[-1] / (run_id if intento == 1 else f"{run_id}-{intento}")
        # Vacía: la dejó un intento cuyo rename falló. Con algo adentro es otro rescate, y no se pisa.
        if _tipo_de_enlace(propia) == AUSENTE or _es_carpeta_vacia_real(propia):
            break
    return propia / perfil.nombre_del_mod


def _rescatar(perfil: PerfilDePublicacion, mods: pathlib.Path, target: pathlib.Path, run_id: str) -> pathlib.Path:
    """Mueve la salida sin confirmar fuera de ``mods/`` y devuelve dónde quedó. No copia, no pisa y no borra.

    Raises:
        PrecondicionDelJournalError: una carpeta del camino es un enlace o no es una carpeta.
        OSError: no se pudo crear la carpeta o mover la salida; ``target`` sigue en su lugar.
    """
    destino = _destino_de_rescate(perfil, mods, run_id)
    for carpeta in (*_cadena_de_rescates(perfil, mods), destino.parent):
        with contextlib.suppress(FileExistsError):
            carpeta.mkdir()  # sin endurecer: Sky-Claw no vuelve a leer lo que se guarda acá
        _exigir_carpeta_real(carpeta, "una carpeta de rescate")
    target.rename(destino)
    perfil.logger.warning(
        "%s: la salida sin confirmar de '%s' se movió entera a '%s'; no se borró nada. Si habías cambiado ese mod a "
        "mano, tus cambios están ahí, pero ya no están activos.",
        perfil.etiqueta,
        target,
        destino,
    )
    return destino


def recuperar(
    perfil: PerfilDePublicacion,
    ruta: pathlib.Path,
    *,
    almacen: AlmacenDeJournal,
    mods_dir: pathlib.Path,
    maquina: str | None,
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> InformeDeRecuperacion:
    """Recupera UNA publicación. Debe correr bajo el lock del recurso del perfil (lo garantiza el consumidor)."""
    try:
        documento = _leer(perfil, almacen, ruta)
    except FileNotFoundError:
        return InformeDeRecuperacion(Veredicto.SIN_JOURNAL, ruta)
    except JournalCorruptoError as exc:
        return _hold(perfil, Veredicto.HOLD_JOURNAL_CORRUPTO, ruta, str(exc))

    try:
        absoluto, volumen, indice = _identidad_fisica(pathlib.Path(os.path.abspath(mods_dir)))
    except (OSError, JournalError) as exc:
        return _hold(perfil, Veredicto.HOLD_IDENTIDAD, ruta, f"mods_dir no es verificable ({exc})")
    if not maquina or documento.maquina != maquina:
        return _hold(perfil, Veredicto.HOLD_IDENTIDAD, ruta, "máquina distinta o desconocida")
    if (absoluto, volumen, indice) != (documento.mods_dir, documento.mods_dir_volumen, documento.mods_dir_indice):
        return _hold(perfil, Veredicto.HOLD_IDENTIDAD, ruta, "mods_dir no es la carpeta física que registró el journal")
    if cuarentena_activa(almacen):
        return _hold(perfil, Veredicto.HOLD_CUARENTENA, ruta, f"el recurso {perfil.recurso} está en cuarentena")
    vida = vivacidad(documento.duenio_pid, documento.duenio_creado)
    if vida is OwnerLiveness.ALIVE:
        return _hold(
            perfil, Veredicto.HOLD_MUTACION_EN_VUELO, ruta, f"el dueño (pid {documento.duenio_pid}) sigue vivo"
        )
    if vida is not OwnerLiveness.DEAD:
        return _hold(perfil, Veredicto.HOLD_TERMINALITY_UNKNOWN, ruta, "no se pudo determinar si el dueño terminó")

    mods = pathlib.Path(absoluto)
    backup_dir = _backup_dir_de(perfil, mods, documento.run_id)
    backup = backup_dir / perfil.nombre_del_mod
    if not _mismo_backup(documento.backup, backup):
        return _hold(
            perfil, Veredicto.HOLD_RUTA_NO_CONFIABLE, ruta, "el backup registrado no es el que se deriva de mods_dir"
        )
    try:
        return _decidir(perfil, ruta, documento, mods, mods / perfil.nombre_del_mod, backup, backup_dir)
    except JournalError as exc:
        return _hold(perfil, Veredicto.HOLD_RUTA_NO_CONFIABLE, ruta, str(exc))
    except OSError as exc:
        return _hold(perfil, Veredicto.RESTORE_FAILED, ruta, f"no se pudo completar la recuperación ({exc})")


def _mismo_backup(registrado: str, derivado: pathlib.Path) -> bool:
    """El backup registrado es el derivado de ``mods_dir``, con la grafía que el sistema no distingue.

    ``_identidad_fisica`` canoniza ``mods_dir`` con ``normcase``; ``abrir`` registra el backup con la
    grafía con que lo recibió. En Windows ``C:\\MO2`` y ``c:\\mo2`` son la misma carpeta (review
    Codex #1060).
    """
    return os.path.normcase(registrado) == os.path.normcase(str(derivado))


@dataclass(frozen=True, slots=True)
class _EnDisco:
    """Lo que hay del mod de salida y de su backup, mirado una sola vez."""

    hay_backup: bool
    hay_target: bool
    #: El mod es una carpeta vacía: la recreada tras el move-aside, nunca una salida.
    vacio: bool

    def se_rescata(self, documento: DocumentoDePublicacion) -> bool:
        """Hay una salida sin confirmar que ocupa el lugar del mod. Sin backup y con previo, el mod ES el previo."""
        return (
            documento.estado is _P.APARTANDO
            and self.hay_target
            and not self.vacio
            and (self.hay_backup or not documento.habia_previo)
        )


def _mirar(
    perfil: PerfilDePublicacion,
    mods: pathlib.Path,
    target: pathlib.Path,
    backup: pathlib.Path,
    backup_dir: pathlib.Path,
) -> _EnDisco:
    """Qué hay en disco. Un enlace en cualquier punto del camino es ``JournalError``: no se decide sobre él."""
    # Toda la cadena, no solo las dos puntas (review Codex #1060): una carpeta intermedia (para
    # BodySlide ``.skyclaw/``, ``bodyslide/`` o ``backups/``) reemplazada por un enlace redirige el
    # borrado o el rename a un árbol ajeno.
    for carpeta in (*_cadena_de_backups(perfil, mods), backup_dir, backup):
        if _tipo_de_enlace(carpeta) not in {None, AUSENTE}:
            raise JournalError(f"'{carpeta}' es un enlace: un backup legítimo nunca lo es")
    tipo_target = _tipo_de_enlace(target)
    if tipo_target not in {None, AUSENTE}:
        raise JournalError(f"el mod de salida '{target}' es un enlace")
    return _EnDisco(
        hay_backup=_tipo_de_enlace(backup) is None,
        hay_target=tipo_target is None,
        vacio=tipo_target is None and _es_carpeta_vacia_real(target),
    )


def _decidir(
    perfil: PerfilDePublicacion,
    ruta: pathlib.Path,
    documento: DocumentoDePublicacion,
    mods: pathlib.Path,
    target: pathlib.Path,
    backup: pathlib.Path,
    backup_dir: pathlib.Path,
) -> InformeDeRecuperacion:
    disco = _mirar(perfil, mods, target, backup, backup_dir)
    if documento.estado is _P.PUBLICADA:
        if not disco.hay_target:
            return _hold(perfil, Veredicto.RESTORE_FAILED, ruta, "publicación confirmada pero el mod de salida no está")
        if disco.hay_backup:
            rmtree_link_aware(backup, limpiar_readonly=True)
        _cerrar(ruta, backup_dir)
        perfil.logger.info("%s: publicación '%s' confirmada; backup redundante descartado.", perfil.etiqueta, ruta.name)
        return InformeDeRecuperacion(Veredicto.SIN_CAMBIOS, ruta, "publicación confirmada")

    if not disco.hay_backup:
        if documento.habia_previo and disco.hay_target:
            _cerrar(ruta, backup_dir)
            return InformeDeRecuperacion(Veredicto.SIN_CAMBIOS, ruta, "el move-aside no llegó a ocurrir")
        if documento.habia_previo:
            return _hold(
                perfil, Veredicto.RESTORE_FAILED, ruta, "ni el backup ni el mod de salida están: no hay qué restaurar"
            )
        if disco.se_rescata(documento):
            rescate = _rescatar(perfil, mods, target, documento.run_id)
            _cerrar(ruta, backup_dir)
            return InformeDeRecuperacion(
                Veredicto.RESTAURADO, ruta, f"primera publicación sin confirmar: la salida quedó en '{rescate}'"
            )
        if disco.hay_target:
            target.rmdir()
        _cerrar(ruta, backup_dir)
        return InformeDeRecuperacion(Veredicto.SIN_CAMBIOS, ruta, "primera publicación interrumpida sin salida")

    detalle = "backup restaurado"
    if disco.se_rescata(documento):
        rescate = _rescatar(perfil, mods, target, documento.run_id)
        detalle += f"; la salida sin confirmar quedó en '{rescate}'"
    elif disco.hay_target:
        target.rmdir()  # el mod de salida nunca es una carpeta vacía: es la recreada tras el move-aside
    backup.rename(target)
    _cerrar(ruta, backup_dir)
    perfil.logger.info("%s: mod de salida restaurado desde '%s'.", perfil.etiqueta, backup)
    return InformeDeRecuperacion(Veredicto.RESTAURADO, ruta, detalle, (perfil.nombre_del_mod,))


def recuperar_todas(
    perfil: PerfilDePublicacion,
    *,
    almacen: AlmacenDeJournal,
    mods_dir: pathlib.Path,
    maquina: str | None,
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> tuple[InformeDeRecuperacion, ...]:
    """Recupera cada publicación del perfil en el almacén; las de otra máquina o carpeta quedan en HOLD."""
    return tuple(
        recuperar(perfil, ruta, almacen=almacen, mods_dir=mods_dir, maquina=maquina, vivacidad=vivacidad)
        for ruta in listar(perfil, almacen)
    )


def leer(perfil: PerfilDePublicacion, almacen: AlmacenDeJournal, ruta: pathlib.Path) -> DocumentoDePublicacion:
    """El journal validado, para mostrarlo.

    Raises:
        JournalCorruptoError: no es un journal v1 íntegro de este perfil.
        OSError: no se pudo leer.
    """
    return _leer(perfil, almacen, ruta)


def diagnosticar(
    perfil: PerfilDePublicacion,
    ruta: pathlib.Path,
    *,
    almacen: AlmacenDeJournal,
    maquina: str | None,
    mods_dir: pathlib.Path | None = None,
) -> DiagnosticoDelPendiente:
    """Qué tiene que hacer el usuario para cerrar esta publicación, y dónde queda lo que se aparta. No escribe.

    Hermano de ``bodyslide_journal.diagnosticar_pendiente``: tampoco mira al dueño, porque todas las salidas
    empiezan por cerrar Sky-Claw y la recuperación vuelve a exigir sus pruebas. ``mods_dir`` es la del MO2 abierto;
    sin ella (la CLI no abre MO2) se mira la carpeta que registró la publicación.
    """
    try:
        documento = _leer(perfil, almacen, ruta)
    except JournalCorruptoError as exc:
        return DiagnosticoDelPendiente(SalidaDelPendiente.PEDIR_AYUDA, str(exc))
    except OSError as exc:  # se cerró entretanto, o el disco no contestó: el arranque vuelve a mirar
        return DiagnosticoDelPendiente(SalidaDelPendiente.REABRIR_PUBLICACION, str(exc), sin_comprobar=True)
    if documento.maquina != maquina:
        return DiagnosticoDelPendiente(
            SalidaDelPendiente.PEDIR_AYUDA, "la publicación es de otra máquina o no se la conoce"
        )
    mods = pathlib.Path(documento.mods_dir)
    registrada = (documento.mods_dir, documento.mods_dir_volumen, documento.mods_dir_indice)
    try:
        es_la_misma = _identidad_fisica(mods) == registrada
    except (OSError, JournalError):
        es_la_misma = False
    if not es_la_misma:
        return DiagnosticoDelPendiente(
            SalidaDelPendiente.PEDIR_AYUDA,
            f"la carpeta de mods '{mods}' no está o no es la que registró la publicación",
        )
    if mods_dir is not None and os.path.normcase(os.path.abspath(mods_dir)) != documento.mods_dir:
        return DiagnosticoDelPendiente(SalidaDelPendiente.ABRIR_OTRO_MO2, f"'{mods}'")
    if cuarentena_activa(almacen):
        if perfil.recurso == BODYSLIDE_MESHES_RESOURCE_ID:  # el único que ``bodyslide-recovery`` libera
            return DiagnosticoDelPendiente(SalidaDelPendiente.LIBERAR_CUARENTENA)
        return DiagnosticoDelPendiente(
            SalidaDelPendiente.PEDIR_AYUDA, f"el recurso {perfil.recurso} está en cuarentena"
        )
    target = mods / perfil.nombre_del_mod
    backup_dir = _backup_dir_de(perfil, mods, documento.run_id)
    backup = backup_dir / perfil.nombre_del_mod
    if not _mismo_backup(documento.backup, backup):
        return DiagnosticoDelPendiente(
            SalidaDelPendiente.PEDIR_AYUDA, "el backup registrado no es el que se deriva de mods_dir"
        )
    try:
        disco = _mirar(perfil, mods, target, backup, backup_dir)
        rescate = _destino_de_rescate(perfil, mods, documento.run_id) if disco.se_rescata(documento) else None
    except JournalError as exc:
        return DiagnosticoDelPendiente(SalidaDelPendiente.QUITAR_ENLACE_DEL_MOD, str(exc))
    except OSError as exc:
        return DiagnosticoDelPendiente(SalidaDelPendiente.REABRIR_PUBLICACION, str(exc), sin_comprobar=True)

    if not disco.hay_target and (documento.estado is _P.PUBLICADA or (documento.habia_previo and not disco.hay_backup)):
        return DiagnosticoDelPendiente(SalidaDelPendiente.DEVOLVER_EL_MOD, f"'{target}'")
    vuelve = documento.estado is _P.APARTANDO and disco.hay_backup
    if rescate is not None:
        detalle = (
            f"lo que hay ahora en el mod '{target}' no se llegó a confirmar: se mueve entero a '{rescate}', también "
            "lo que hayas cambiado a mano, y deja de estar activo"
        )
        if vuelve:
            detalle += ". En su lugar vuelve la versión anterior del mod"
    elif vuelve:
        detalle = f"vuelve la versión anterior del mod '{target}'"
    else:
        detalle = f"el mod '{target}' queda como está"
    return DiagnosticoDelPendiente(SalidaDelPendiente.REABRIR_PUBLICACION, detalle)
