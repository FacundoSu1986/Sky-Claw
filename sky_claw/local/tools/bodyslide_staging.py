"""Staging físico de BodySlide: nuevo por corrida y revalidado después (PR 2d-1, D2/D9).

BodySlide escribe sus mallas en el ``-t`` que recibe. Si ese destino estuviera dentro del
``Data`` virtual, bajo USVFS pisaría archivos de otros mods en su carpeta física (D2). El
staging vive fuera de ``Data`` y fuera de ``mods/``, en ``<padre de mods_dir>/.skyclaw/
bodyslide/<run_id>/out``: un hermano de ``mods/``, porque MO2 agrega al modlist toda carpeta
nueva que aparezca dentro de ``mods/``.

Propiedad: *lo que se publica es exactamente lo que la corrida dejó en un staging propio*.

- :func:`crear_staging` falla cerrado si el staging quedaría en otro volumen que ``mods_dir``
  (P-2: el rename de publicación de 2d-2 tiene que ser O(1) y atómico), si algún componente
  es un enlace o si la corrida ya tiene staging. La carpeta nace vacía (``mkdir`` sin
  ``exist_ok``) y se endurece a owner-only.
- :func:`retener_staging` mantiene abiertos, mientras dura la corrida, handles de la salida y
  de cada ancestro hasta ``.skyclaw``, sin ``FILE_SHARE_DELETE``: nadie puede renombrarlos ni
  reemplazarlos por un junction. **Solo Windows**; en POSIX no hay compartición obligatoria y
  el bloque solo verifica la identidad (declarado acá; Sky-Claw corre BodySlide en Windows).
- :func:`revalidar_staging`, después de la corrida, recorre la salida con ``lstat``: la raíz
  tiene que ser la misma (``st_dev``, ``st_ino``) y todo archivo, regular, con un solo enlace
  duro, sin flujos alternos (ADS, Windows) y con extensión ``.nif`` o ``.tri``. Cualquier
  enlace o reparse point es una alteración.

Dormido: ningún módulo productivo lo importa hasta 2d-2, que es su único consumidor (ancla en
``tests/test_bodyslide_staging.py``).
"""

from __future__ import annotations

import contextlib
import dataclasses
import os
import pathlib
import re
import stat
import sys
from collections.abc import Callable, Iterator
from typing import Any, Final

from sky_claw.app.security.file_permissions import restrict_to_owner

NOMBRE_DE_LA_RAIZ: Final[str] = ".skyclaw"
NOMBRE_DE_BODYSLIDE: Final[str] = "bodyslide"
NOMBRE_DE_LA_SALIDA: Final[str] = "out"
#: Lo único que BodySlide produce y que la publicación acepta.
EXTENSIONES_PERMITIDAS: Final[frozenset[str]] = frozenset({".nif", ".tri"})

_RUN_ID: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{32}")
_ATRIBUTO_REPARSE: Final[int] = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT

_GENERIC_READ: Final[int] = 0x80000000
_FILE_SHARE_READ_WRITE: Final[int] = 0x00000003
_OPEN_EXISTING: Final[int] = 3
_FILE_FLAG_BACKUP_SEMANTICS: Final[int] = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT: Final[int] = 0x00200000
_INVALID_HANDLE_VALUE: Final[int] = (1 << (8 * 8)) - 1
_ERROR_HANDLE_EOF: Final[int] = 38


class StagingError(Exception):
    """Base de los errores del staging."""


class StagingNoAdmitidoError(StagingError):
    """No se puede crear un staging seguro: no se creó nada (``PRECONDITION_FAILED``)."""


class StagingAlteradoError(StagingError):
    """El staging no es el que se creó o contiene algo que no es salida de BodySlide (``STAGING_TAMPERED``)."""


@dataclasses.dataclass(frozen=True, slots=True)
class StagingDeCorrida:
    """El staging de una corrida y la identidad de su salida al crearla."""

    corrida: pathlib.Path
    salida: pathlib.Path
    dispositivo: int
    inodo: int


def raiz_de_staging(mods_dir: pathlib.Path) -> pathlib.Path:
    """``<padre de mods_dir>/.skyclaw/bodyslide``: hermana de ``mods/``, en su mismo volumen."""
    return mods_dir.parent / NOMBRE_DE_LA_RAIZ / NOMBRE_DE_BODYSLIDE


def _exigir_run_id(run_id: object) -> str:
    if not isinstance(run_id, str) or _RUN_ID.fullmatch(run_id) is None:
        raise StagingNoAdmitidoError("el run_id del staging tiene que ser hexadecimal de 32 caracteres")
    return run_id


def salida_de_corrida(mods_dir: pathlib.Path, run_id: object) -> pathlib.Path:
    """Ruta de la salida del staging de ``run_id``. Pura: no toca el disco.

    Es la ÚNICA derivación de esa ruta (2d-2c-2a): la usan :func:`crear_staging` y el worker VFS,
    que la recalcula con el ``mods_dir`` de su manifiesto en vez de aceptar la que recibe por IPC.
    Ancla: ``tests/test_bodyslide_destino_staging.py``.

    Raises:
        StagingNoAdmitidoError: ``run_id`` mal formado o ``mods_dir`` con ``..``.
    """
    valido = _exigir_run_id(run_id)  # ``object``: el worker lo recibe sin tipar por IPC
    if ".." in pathlib.PurePath(mods_dir).parts:
        # Review CodeRabbit #1042: ``abspath`` colapsaría ``alias/..`` antes de revisar los
        # ancestros y ocultaría el enlace. ``mods_dir`` sale de la config: no necesita ``..``.
        raise StagingNoAdmitidoError(f"mods_dir no puede contener '..': '{mods_dir}'")
    return raiz_de_staging(pathlib.Path(os.path.abspath(mods_dir))) / valido / NOMBRE_DE_LA_SALIDA


def _dispositivo(ruta: pathlib.Path) -> int:
    return os.lstat(ruta).st_dev


def _es_enlace(estado: os.stat_result) -> bool:
    if stat.S_ISLNK(estado.st_mode):
        return True
    return bool(getattr(estado, "st_file_attributes", 0) & _ATRIBUTO_REPARSE)


def _exigir_carpeta_real(ruta: pathlib.Path, nombre: str) -> os.stat_result:
    try:
        estado = os.lstat(ruta)
    except FileNotFoundError as exc:
        raise StagingNoAdmitidoError(f"{nombre} no existe: '{ruta}'") from exc
    except OSError as exc:
        raise StagingNoAdmitidoError(f"no se pudo inspeccionar {nombre} '{ruta}': {exc}") from exc
    if _es_enlace(estado):
        raise StagingNoAdmitidoError(f"{nombre} es un enlace o reparse point: '{ruta}'")
    if not stat.S_ISDIR(estado.st_mode):
        raise StagingNoAdmitidoError(f"{nombre} no es una carpeta: '{ruta}'")
    return estado


def _exigir_ancestros_reales(mods_dir: pathlib.Path) -> None:
    """Ningún ancestro de ``mods_dir`` es un enlace (review Codex #1042).

    El ``lstat`` de un componente no sigue SU enlace, pero sí los de sus padres: sin esto un
    alias por encima de ``mods_dir`` redirigiría el staging y quedaría fuera de los handles que
    retiene :func:`retener_staging`.
    """
    for ancestro in reversed(mods_dir.parents):
        try:
            estado = os.lstat(ancestro)
        except OSError as exc:
            raise StagingNoAdmitidoError(
                f"no se pudo inspeccionar el ancestro '{ancestro}' de mods_dir: {exc}"
            ) from exc
        if _es_enlace(estado):
            raise StagingNoAdmitidoError(f"un ancestro de mods_dir es un enlace o reparse point: '{ancestro}'")


def _asegurar_ancestro(ruta: pathlib.Path) -> None:
    """Crea un ancestro compartido entre corridas si falta; nunca acepta un enlace."""
    with contextlib.suppress(FileExistsError):
        ruta.mkdir()
    _exigir_carpeta_real(ruta, f"el ancestro del staging '{ruta.name}'")


def crear_staging(
    mods_dir: pathlib.Path,
    run_id: str,
    *,
    endurecer: Callable[[pathlib.Path], None] = restrict_to_owner,
) -> StagingDeCorrida:
    """Crea el staging vacío de ``run_id`` en el volumen de ``mods_dir``.

    Raises:
        StagingNoAdmitidoError: ``run_id`` mal formado, ``mods_dir`` ausente o enlace, un
            ancestro enlace, otro volumen o un staging previo de la misma corrida. Ante otro
            volumen o un ``run_id`` inválido no se crea la carpeta de la corrida.
    """
    salida = salida_de_corrida(mods_dir, run_id)
    corrida = salida.parent
    mods_dir = pathlib.Path(os.path.abspath(mods_dir))
    _exigir_ancestros_reales(mods_dir)
    estado_mods = _exigir_carpeta_real(mods_dir, "mods_dir")
    raiz = raiz_de_staging(mods_dir)
    try:
        _asegurar_ancestro(raiz.parent)
        _asegurar_ancestro(raiz)
    except OSError as exc:
        raise StagingNoAdmitidoError(f"no se pudo preparar la raíz del staging '{raiz}': {exc}") from exc
    if _dispositivo(raiz) != estado_mods.st_dev:
        raise StagingNoAdmitidoError(
            f"el staging '{raiz}' quedaría en otro volumen que mods_dir: la publicación no sería un rename atómico"
        )
    try:
        corrida.mkdir()
    except FileExistsError as exc:
        raise StagingNoAdmitidoError(f"el staging de la corrida ya existe: '{corrida}'") from exc
    except OSError as exc:
        raise StagingNoAdmitidoError(f"no se pudo crear el staging '{corrida}': {exc}") from exc
    try:
        endurecer(corrida)
        salida.mkdir()
        estado = os.lstat(salida)
    except OSError as exc:
        raise StagingNoAdmitidoError(f"no se pudo preparar el staging '{corrida}': {exc}") from exc
    return StagingDeCorrida(corrida=corrida, salida=salida, dispositivo=estado.st_dev, inodo=estado.st_ino)


def _exigir_identidad(staging: StagingDeCorrida) -> None:
    try:
        estado = os.lstat(staging.salida)
    except OSError as exc:
        raise StagingAlteradoError(f"la salida del staging desapareció: '{staging.salida}' ({exc})") from exc
    if _es_enlace(estado) or not stat.S_ISDIR(estado.st_mode):
        raise StagingAlteradoError(f"la salida del staging ya no es una carpeta real: '{staging.salida}'")
    if (estado.st_dev, estado.st_ino) != (staging.dispositivo, staging.inodo):
        raise StagingAlteradoError(f"la salida del staging fue reemplazada: '{staging.salida}'")


def _flujos_alternos(ruta: pathlib.Path) -> list[str]:
    """Nombres de los flujos de ``ruta`` distintos del principal (NTFS)."""
    if sys.platform != "win32":  # mypy: fuera de Windows este cuerpo no se analiza
        return []
    import ctypes
    from ctypes import wintypes

    class _Datos(ctypes.Structure):
        _fields_ = [("StreamSize", ctypes.c_longlong), ("cStreamName", ctypes.c_wchar * 296)]

    kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.FindFirstStreamW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.FindFirstStreamW.restype = ctypes.c_void_p
    kernel32.FindNextStreamW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.FindNextStreamW.restype = wintypes.BOOL
    kernel32.FindClose.argtypes = [ctypes.c_void_p]
    datos = _Datos()
    handle = kernel32.FindFirstStreamW(str(ruta), 0, ctypes.byref(datos), 0)
    if handle is None or handle == _INVALID_HANDLE_VALUE:
        raise StagingAlteradoError(f"no se pudieron enumerar los flujos de '{ruta}' (Win32 {ctypes.get_last_error()})")
    nombres: list[str] = []
    try:
        while True:
            if datos.cStreamName != "::$DATA":
                nombres.append(datos.cStreamName)
            if not kernel32.FindNextStreamW(handle, ctypes.byref(datos)):
                codigo = ctypes.get_last_error()
                if codigo != _ERROR_HANDLE_EOF:
                    # Review Codex #1042: un 0 sin EOF es una enumeración incompleta, no "sin ADS".
                    raise StagingAlteradoError(f"no se pudieron enumerar todos los flujos de '{ruta}' (Win32 {codigo})")
                break
    finally:
        kernel32.FindClose(handle)
    return nombres


def _revisar_archivo(ruta: pathlib.Path, estado: os.stat_result) -> None:
    if not stat.S_ISREG(estado.st_mode):
        raise StagingAlteradoError(f"el staging contiene algo que no es un archivo regular: '{ruta}'")
    if estado.st_nlink != 1:
        raise StagingAlteradoError(f"el staging contiene un archivo con {estado.st_nlink} enlaces duros: '{ruta}'")
    if ruta.suffix.casefold() not in EXTENSIONES_PERMITIDAS:
        raise StagingAlteradoError(f"el staging contiene un archivo que BodySlide no produce: '{ruta}'")
    flujos = _flujos_alternos(ruta)
    if flujos:
        raise StagingAlteradoError(f"el staging contiene un archivo con flujos alternos {flujos}: '{ruta}'")


def _exigir_misma_carpeta(carpeta: pathlib.Path, dispositivo: int, inodo: int) -> None:
    """La carpeta recorrida es la misma que se inspeccionó al descubrirla (review PR-Agent #1042).

    Entre el ``lstat`` que la clasificó como carpeta y su ``scandir`` pudieron cambiarla por un
    enlace: ``scandir`` lo habría seguido y listado contenido de afuera del staging.
    """
    try:
        estado = os.lstat(carpeta)
    except OSError as exc:
        raise StagingAlteradoError(f"la carpeta '{carpeta}' cambió durante el recorrido: {exc}") from exc
    if _es_enlace(estado) or not stat.S_ISDIR(estado.st_mode) or (estado.st_dev, estado.st_ino) != (dispositivo, inodo):
        raise StagingAlteradoError(f"la carpeta '{carpeta}' cambió durante el recorrido del staging")


def revalidar_staging(staging: StagingDeCorrida) -> tuple[pathlib.PurePosixPath, ...]:
    """Recorre la salida después de la corrida y devuelve sus artefactos, relativos y ordenados.

    Raises:
        StagingAlteradoError: raíz reemplazada o ausente, enlace o reparse point, archivo no
            regular, hardlink, extensión ajena o flujo alterno.
    """
    _exigir_identidad(staging)
    artefactos: list[pathlib.PurePosixPath] = []
    pendientes = [(staging.salida, staging.dispositivo, staging.inodo)]
    while pendientes:
        carpeta, dispositivo, inodo = pendientes.pop()
        try:
            entradas = list(os.scandir(carpeta))
        except OSError as exc:
            raise StagingAlteradoError(f"no se pudo recorrer el staging '{carpeta}': {exc}") from exc
        _exigir_misma_carpeta(carpeta, dispositivo, inodo)
        for entrada in entradas:
            ruta = pathlib.Path(entrada.path)
            try:
                # ``os.lstat`` y no ``DirEntry.stat``: en Windows este devuelve ``st_nlink`` en 0
                # (review Codex #1042) y todo artefacto limpio se rechazaría como hardlink.
                estado = os.lstat(ruta)
            except OSError as exc:
                raise StagingAlteradoError(f"no se pudo inspeccionar '{ruta}': {exc}") from exc
            if _es_enlace(estado):
                raise StagingAlteradoError(f"el staging contiene un enlace o reparse point: '{ruta}'")
            if stat.S_ISDIR(estado.st_mode):
                pendientes.append((ruta, estado.st_dev, estado.st_ino))
                continue
            _revisar_archivo(ruta, estado)
            artefactos.append(pathlib.PurePosixPath(ruta.relative_to(staging.salida).as_posix()))
    _exigir_identidad(staging)
    return tuple(sorted(artefactos))


def _abrir_carpeta_windows(ruta: pathlib.Path) -> int:
    """Handle de la carpeta que comparte lectura y escritura, nunca borrado ni renombre."""
    if sys.platform != "win32":  # mypy: fuera de Windows este cuerpo no se analiza
        raise StagingAlteradoError("la retención por CreateFileW solo existe en Windows")
    import ctypes
    from ctypes import wintypes

    kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    handle = kernel32.CreateFileW(
        str(ruta),
        _GENERIC_READ,
        _FILE_SHARE_READ_WRITE,
        None,
        _OPEN_EXISTING,
        _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if handle is None or handle == _INVALID_HANDLE_VALUE:
        raise StagingAlteradoError(f"no se pudo retener '{ruta}' (Win32 {ctypes.get_last_error()})")
    return int(handle)


def _cerrar_handle_windows(handle: int) -> None:
    if sys.platform != "win32":  # mypy: fuera de Windows este cuerpo no se analiza
        return
    import ctypes

    kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle(handle)


@contextlib.contextmanager
def retener_staging(staging: StagingDeCorrida) -> Iterator[None]:
    """Retiene la salida y sus ancestros hasta ``.skyclaw`` mientras dura la corrida (Windows).

    Verifica la identidad de la salida después de tomar los handles: un reemplazo previo se
    detecta y el bloque no corre.

    Raises:
        StagingAlteradoError: la salida no es la que se creó o no se pudo retener.
    """
    rutas = (staging.salida, staging.corrida, staging.corrida.parent, staging.corrida.parent.parent)
    handles: list[int] = []
    try:
        if sys.platform == "win32":
            for ruta in rutas:
                handles.append(_abrir_carpeta_windows(ruta))
        _exigir_identidad(staging)
        yield
    finally:
        for handle in reversed(handles):
            _cerrar_handle_windows(handle)


__all__ = [
    "EXTENSIONES_PERMITIDAS",
    "StagingAlteradoError",
    "StagingDeCorrida",
    "StagingError",
    "StagingNoAdmitidoError",
    "crear_staging",
    "raiz_de_staging",
    "retener_staging",
    "revalidar_staging",
    "salida_de_corrida",
]
