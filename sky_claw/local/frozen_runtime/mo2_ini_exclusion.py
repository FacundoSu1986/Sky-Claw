"""Exclusión verificable de ``modorganizer.ini`` durante la transición (P5-C2).

Tracker: #672
ADR 0012 §13, §29.4, §34.4

El problema que este módulo resuelve
------------------------------------
P5-C1 dejó declarado ``EXCLUSION_WITH_MO2 = NOT_ESTABLISHED``: el binder
comprueba que ``ModOrganizer.exe`` no esté vivo y revalida el INI justo antes de
mutarlo, pero entre esa revalidación y el reemplazo queda una ventana en la que
otro proceso puede escribir el archivo. El lock de Sky-Claw no la cubre porque
MO2 no participa de él.

La propiedad que este módulo hace cumplir es más estrecha y más fuerte que
«nadie abre MO2»:

    Mientras el handle está retenido, ningún otro proceso puede ESCRIBIR,
    TRUNCAR, BORRAR ni RENOMBRAR ``modorganizer.ini``.

Eso es exactamente la ventana TOCTOU. Que otro proceso lo LEA no la abre: una
lectura no cambia los bytes que el binder está a punto de reemplazar.

La configuración, y por qué es esa
----------------------------------
Medido en un rig Windows 10 19045 con procesos externos reales
(``E:/Skyclaw_Rig_MO2_Exclusion``), no deducido de la documentación:

===================================  ==========================================
``dwDesiredAccess``                  ``GENERIC_READ | GENERIC_WRITE | DELETE``
``dwShareMode``                      ``0`` (``FILE_SHARE_NONE``)
===================================  ==========================================

Con esa combinación, y medido sonda por sonda:

- escritura externa: ``ERROR_SHARING_VIOLATION`` (32), incluso si el otro
  proceso pide ``FILE_SHARE_READ|WRITE|DELETE``;
- ``MoveFileEx`` externo sobre el INI: ``ERROR_ACCESS_DENIED`` (5);
- ``ReplaceFileW`` externo: ``ERROR_SHARING_VIOLATION`` (32);
- ``DeleteFile`` externo: ``ERROR_SHARING_VIOLATION`` (32);
- apertura con sólo ``DELETE``: ``ERROR_SHARING_VIOLATION`` (32);
- lectura, tanto CRT como **compatible**: ``ERROR_SHARING_VIOLATION`` (32).
- escritura por un alias hardlink del mismo archivo: bloqueada también, porque
  la exclusión es sobre el OBJETO de archivo, no sobre el nombre.

Las alternativas se midieron y se descartaron por evidencia, no por gusto:

- ``FILE_SHARE_READ|FILE_SHARE_DELETE`` deja pasar ``ReplaceFileW`` y
  ``DeleteFile`` externos: no excluye nada útil.
- ``FILE_SHARE_READ|FILE_SHARE_WRITE`` deja pasar la escritura externa.
- ``FILE_SHARE_READ`` —la primera versión de este módulo— bloquea a los
  escritores pero **no** a los lectores compatibles, que observan la escritura a
  medias. Ver más abajo, «Lectores».

Que ``dwShareMode = 0`` también impida leer el INI durante la transición **no es
un costo que se acepta a regañadientes: es la garantía**. El INI no tiene por qué
ser legible mientras se lo está reescribiendo, y permitirlo fue justamente lo que
abrió la ventana de lectura rasgada.

Por qué la escritura es in-place y no ``os.replace``
----------------------------------------------------
Con ``DELETE`` en el acceso propio, el reemplazo por ruta es imposible: el
propio handle se bloquea a sí mismo. Se midió ``os.replace`` →
``ERROR_ACCESS_DENIED`` (5), ``MoveFileEx`` → 5, y
``SetFileInformationByHandle(FileRenameInfoEx)`` con
``FILE_RENAME_FLAG_POSIX_SEMANTICS`` sobre el destino retenido →
``ERROR_SHARING_VIOLATION`` (32). No hay reemplazo atómico posible mientras se
sostiene la exclusión.

Quedaban dos protocolos, y se midieron los dos bajo agresor:

- **rename-away + install**: deja el NOMBRE libre entre los dos renombres. Un
  creador externo en bucle ganó la carrera **40 de 40 veces** y rompió **27 de
  40** transiciones con el original ya movido.
- **escritura in-place por el handle**: el nombre nunca queda libre. El mismo
  creador ganó **0 de 123.910** intentos.

Por eso se escribe in-place. El costo es que la escritura no es atómica: una
muerte del proceso a mitad deja el INI truncado. Eso NO queda descubierto —
``binder_recovery`` ya captura los bytes completos del INI antes de mutarlo y
restaura superficie por superficie— y por eso este módulo no agrega un mecanismo
de recuperación propio.

Lectores: por qué la compartición es NINGUNA
-------------------------------------------
La primera versión de este módulo concedía ``FILE_SHARE_READ``, con el argumento
de que así el INI seguía siendo legible y de que, con ``DELETE`` en el acceso
propio, la lectura rasgada era «imposible por construcción». **Esa afirmación era
falsa**, y se corrigió midiendo.

La validación de compartición es **bidireccional**: el acceso pedido tiene que
estar contenido en el share existente, y el acceso existente tiene que estar
contenido en el share pedido. Con ``share = READ`` del lado del tenedor, un
lector que pida ``GENERIC_READ`` y conceda ``READ|WRITE|DELETE`` satisface las dos
direcciones y abre. Medido: ese lector coexistió y capturó **11.038 lecturas
rasgadas** mientras el tenedor escribía in-place con la ventana real ensanchada
(``WriteFile`` sin ``SetEndOfFile``). Un MO2 que concediera ``DELETE`` habría
leído un INI a medias.

Con ``COMPARTICION_EXCLUSIVA = 0`` ningún proceso externo abre el archivo, ni
para leer. El mismo lector recibe ``ERROR_SHARING_VIOLATION`` (32) y la escritura
a medias deja de ser observable. Ésa es la razón por la que el share es 0, y no
una preferencia estética.

Las dos garantías quedan separadas a propósito, y se prueban por separado:

- **exclusión frente a escritores**: nadie escribe, trunca, borra ni renombra;
- **no observabilidad**: nadie lee un estado intermedio.

La primera no implica la segunda —era exactamente el error de la versión
anterior— y por eso tienen tests distintos.

Consecuencia operativa: mientras el handle está retenido, el código que lee el
INI por ruta falla. Por eso el binder lee y escribe por el handle y libera antes
de los readbacks por ruta.

Qué NO afirma este módulo
-------------------------
- ``POWER_LOSS_GUARANTEE = NOT_CLAIMED``. Se hace ``FlushFileBuffers`` sobre el
  handle, que vuelca el contenido del archivo; no se hace ``fsync`` del
  directorio ni hay WAL. Un corte eléctrico sigue sin garantía.
- No impide que un proceso ABRA ``ModOrganizer.exe``. Impide que ese proceso
  modifique el INI mientras la transición lo retiene, que es la condición que
  la corrección necesita.
- No coordina con MO2 por ningún protocolo: MO2 no expone uno.
- Fuera de Windows no hay exclusión de archivos compartidos. El estado es
  ``INDETERMINATE`` y nunca autoriza una mutación.
"""

from __future__ import annotations

import contextlib
import ctypes
import dataclasses
import hashlib
import os
import pathlib
import time
from collections.abc import Callable
from enum import StrEnum
from typing import Any, Final

from sky_claw.local.frozen_runtime.errors import FrozenRuntimeError

__all__ = [
    "ACCESO_EXCLUSIVO",
    "COMPARTICION_EXCLUSIVA",
    "ESTADOS_AUTORIZANTES",
    "DiagnosticoExclusion",
    "EstadoExclusion",
    "ExclusionIni",
    "IdentidadIni",
    "Mo2IniExclusionError",
    "adquirir_exclusion_ini",
    "es_reparse_point",
    "excluir_ini",
]

# ---------------------------------------------------------------------------
# Constantes Win32 (los valores, no los nombres: ctypes no los exporta)
# ---------------------------------------------------------------------------

_GENERIC_READ: Final = 0x80000000
_GENERIC_WRITE: Final = 0x40000000
_DELETE: Final = 0x00010000
_OPEN_EXISTING: Final = 3
_FILE_ATTRIBUTE_NORMAL: Final = 0x00000080
_FILE_ATTRIBUTE_REPARSE_POINT: Final = 0x00000400
# ``CreateFileW`` con ``restype = c_void_p`` devuelve el puntero SIN SIGNO,
# así que el centinela -1 nunca compara igual y una apertura FALLIDA pasaría
# por válida: el gate escribiría sobre un handle inválido y reportaría éxito.
_INVALID_HANDLE_VALUE: Final = (1 << (8 * ctypes.sizeof(ctypes.c_void_p))) - 1
_FILE_BEGIN: Final = 0

_ERROR_FILE_NOT_FOUND: Final = 2
_ERROR_ACCESS_DENIED: Final = 5
_ERROR_SHARING_VIOLATION: Final = 32
_ERROR_LOCK_VIOLATION: Final = 33
_ERROR_FILE_EXISTS: Final = 80
_ERROR_PATH_NOT_FOUND: Final = 3
_ERROR_NO_MORE_FILES: Final = 18
_ERROR_MORE_DATA: Final = 234

#: ``FILE_INFO_BY_HANDLE_CLASS``. ``FileIdInfo`` existe desde Windows 8.
_FILE_ID_INFO_CLASS: Final = 18
_FILE_ID_EXTD_DIRECTORY_INFO: Final = 19
_FILE_ID_EXTD_DIRECTORY_RESTART_INFO: Final = 20
_FILE_LIST_DIRECTORY: Final = 0x0001
_FILE_SHARE_READ: Final = 0x00000001
_FILE_SHARE_WRITE: Final = 0x00000002
_FILE_SHARE_DELETE: Final = 0x00000004
_FILE_FLAG_BACKUP_SEMANTICS: Final = 0x02000000
_FILE_ID_BYTES: Final = 16
#: Layout medido de ``FILE_ID_EXTD_DIR_INFO`` (Win10 19045, NTFS): el FileId de
#: 16 bytes empieza en 72 y el nombre UTF-16 en 88. ``FileNameLength`` es en bytes.
_OFF_NOMBRE_EXTD: Final = 88
_OFF_FILE_ID_EXTD: Final = 72
_OFF_LARGO_NOMBRE_EXTD: Final = 60
_TOPE_ENTRADAS_DIRECTORIO: Final = 100_000
_TOPE_BUFFER_DIRECTORIO: Final = 1024 * 1024

#: Acceso propio. ``DELETE`` no se usa para borrar: se usa porque es lo que
#: impide que otro proceso abra con ``DELETE``, que es el permiso que habilita
#: renombrar y borrar. Ver el docstring del módulo.
ACCESO_EXCLUSIVO: Final = _GENERIC_READ | _GENERIC_WRITE | _DELETE

#: Compartición propia: **ninguna**. Ni ``FILE_SHARE_READ``, ni ``WRITE``, ni
#: ``DELETE``.
#:
#: ``FILE_SHARE_READ`` se usó primero, con el argumento de que así el INI seguía
#: siendo legible. Ese argumento era falso en el punto que importa: la validación
#: de compartición es BIDIRECCIONAL, así que un lector que pida ``GENERIC_READ``
#: con ``share = READ|WRITE|DELETE`` satisface las dos direcciones y **sí abre**
#: aunque el tenedor sólo conceda ``READ``. Medido: ese lector coexistió y observó
#: **11.038 lecturas rasgadas** durante una escritura in-place ensanchada en su
#: ventana real (``WriteFile`` sin ``SetEndOfFile``).
#:
#: Con ``0`` ningún proceso externo puede abrir el archivo —ni para leer—, así
#: que la escritura a medias deja de ser observable. Medido: el mismo lector
#: recibe ``ERROR_SHARING_VIOLATION`` (32).
#:
#: Costo medido, y es acotado: la adquisición falla cerrado mientras un lector de
#: esos tenga el archivo abierto (195/200 adquisiciones con un lector en bucle).
#: El reintento acotado ya existente lo resuelve: 200/200 con 40 reintentos de
#: 5 ms. La comprobación de identidad no abre el archivo: lista el directorio
#: padre (``FileIdExtdDirectoryInfo``) y lee ``FileIdInfo`` del handle ya
#: retenido. Por eso convive con ``share = 0``. No se compara ``os.stat().st_ino``
#: con ``nFileIndex``: desde Python 3.12 ``st_ino`` puede ser el FileId de 128
#: bits, y ``GetFileInformationByHandle`` sigue devolviendo el índice de 64.
COMPARTICION_EXCLUSIVA: Final = 0

#: Códigos que significan «no pude tomar la exclusión», no «no sé».
_ERRORES_DE_CONTENCION: Final = frozenset(
    {_ERROR_SHARING_VIOLATION, _ERROR_ACCESS_DENIED, _ERROR_LOCK_VIOLATION, _ERROR_FILE_EXISTS}
)

#: Códigos que significan «el archivo no está donde el preflight lo vio».
_ERRORES_DE_AUSENCIA: Final = frozenset({_ERROR_FILE_NOT_FOUND, _ERROR_PATH_NOT_FOUND})


class EstadoExclusion(StrEnum):
    """Veredicto de la adquisición. Sólo ``ESTABLISHED`` autoriza mutar."""

    ESTABLISHED = "EXCLUSION_ESTABLISHED"
    NOT_ESTABLISHED = "EXCLUSION_NOT_ESTABLISHED"
    #: No se pudo determinar. Nunca autoriza una mutación productiva.
    INDETERMINATE = "INDETERMINATE"


#: Conjunto explícito, para que un estado nuevo no herede autorización por
#: accidente. Es el patrón que el repo usa para los gates fail-closed.
ESTADOS_AUTORIZANTES: Final[frozenset[EstadoExclusion]] = frozenset({EstadoExclusion.ESTABLISHED})


class Mo2IniExclusionError(FrozenRuntimeError):
    """Error base de la exclusión de ``modorganizer.ini``."""


class ExclusionNoAutorizadaError(Mo2IniExclusionError):
    """Se intentó mutar sin una exclusión en estado autorizante."""


@dataclasses.dataclass(frozen=True, slots=True)
class IdentidadIni:
    """Identidad de archivo de grado handle.

    ``volumen`` es ``FILE_ID_INFO.VolumeSerialNumber`` (64 bits). No es el
    ``dwVolumeSerialNumber`` de 32 bits: en NTFS medido el serial de 64 bits
    tiene la mitad alta distinta de cero y sólo los 32 bajos coinciden.

    ``indice`` es el ``FILE_ID_128`` completo, como entero little-endian (el
    mismo orden que ``file_id_128_to_int``). No es ``nFileIndex``: desde Python
    3.12 ``os.stat().st_ino`` puede traer los 128 bits, y el índice de 64 que
    devuelve ``GetFileInformationByHandle`` identifica otro espacio. Truncar
    perdería archivos distintos que comparten la proyección de 64 bits.

    ``nlinks`` es ``nNumberOfLinks`` de ``BY_HANDLE_FILE_INFORMATION``. Un INI con
    más de un nombre es un riesgo de integridad MEDIDO, no teórico: escribir por
    el handle muta el OBJETO, y el objeto tiene dos nombres. El alias cambia sin
    que nadie lo haya pedido y sin que la recuperación —que trabaja por ruta— lo
    sepa. Se rechaza antes de mutar.
    """

    volumen: int
    indice: int
    nlinks: int = 1

    def __str__(self) -> str:
        return f"{self.volumen:016x}:{self.indice:032x}"


@dataclasses.dataclass(frozen=True, slots=True)
class DiagnosticoExclusion:
    """Qué pasó al intentar tomar la exclusión, con evidencia reproducible."""

    estado: EstadoExclusion
    ruta: pathlib.Path
    motivo: str
    intentos: int
    identidad: IdentidadIni | None = None

    @property
    def autoriza(self) -> bool:
        """``True`` sólo si el estado está en :data:`ESTADOS_AUTORIZANTES`."""
        return self.estado in ESTADOS_AUTORIZANTES


# ---------------------------------------------------------------------------
# Capa Win32. Se declara una sola vez y con firmas explícitas.
# ---------------------------------------------------------------------------


class _FileTime(ctypes.Structure):
    """``FILETIME`` como DOS ``DWORD``, no como ``uint64``.

    La alineación importa: ``FILETIME`` alinea a 4, un ``c_uint64`` alinearía a
    8 y desplazaría TODOS los campos siguientes cuatro bytes. Con ese error
    ``nFileIndexLow`` lee basura, la comparación de identidad falla y el gate
    rechaza archivos sanos. Se declara explícito para que el layout sea el de
    ``BY_HANDLE_FILE_INFORMATION`` y no el que sugiera el tamaño.
    """

    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


class _ByHandleFileInformation(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", ctypes.c_uint32),
        ("ftCreationTime", _FileTime),
        ("ftLastAccessTime", _FileTime),
        ("ftLastWriteTime", _FileTime),
        ("dwVolumeSerialNumber", ctypes.c_uint32),
        ("nFileSizeHigh", ctypes.c_uint32),
        ("nFileSizeLow", ctypes.c_uint32),
        ("nNumberOfLinks", ctypes.c_uint32),
        ("nFileIndexHigh", ctypes.c_uint32),
        ("nFileIndexLow", ctypes.c_uint32),
    ]


class _FileIdInfo(ctypes.Structure):
    """``FILE_ID_INFO``: serial de volumen de 64 bits + ``FILE_ID_128``.

    El índice de ``BY_HANDLE_FILE_INFORMATION`` no entra en esta estructura a
    propósito. Compararlo con ``st_ino`` es el defecto que este módulo no repite.
    """

    _fields_ = [
        ("VolumeSerialNumber", ctypes.c_uint64),
        ("FileId", ctypes.c_ubyte * _FILE_ID_BYTES),
    ]


def _cargar_kernel32() -> Any | None:
    """``kernel32`` con firmas declaradas, o ``None`` fuera de Windows.

    Devolver ``None`` en vez de fallar al importar es deliberado: el paquete se
    importa en cualquier plataforma y el gate tiene que poder decir
    ``INDETERMINATE`` en lugar de romper el import de todo Frozen Runtime.
    """
    if os.name != "nt":
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except (AttributeError, OSError):  # pragma: no cover - sólo Windows real
        return None

    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.ReadFile.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_void_p,
    ]
    kernel32.ReadFile.restype = ctypes.c_int
    kernel32.WriteFile.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_void_p,
    ]
    kernel32.WriteFile.restype = ctypes.c_int
    kernel32.SetEndOfFile.argtypes = [ctypes.c_void_p]
    kernel32.SetEndOfFile.restype = ctypes.c_int
    kernel32.SetFilePointer.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_void_p, ctypes.c_uint32]
    kernel32.SetFilePointer.restype = ctypes.c_uint32
    kernel32.FlushFileBuffers.argtypes = [ctypes.c_void_p]
    kernel32.FlushFileBuffers.restype = ctypes.c_int
    kernel32.GetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ByHandleFileInformation)]
    kernel32.GetFileInformationByHandle.restype = ctypes.c_int
    if hasattr(kernel32, "GetFileInformationByHandleEx"):
        kernel32.GetFileInformationByHandleEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        kernel32.GetFileInformationByHandleEx.restype = ctypes.c_int
    kernel32.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetFileAttributesW.restype = ctypes.c_uint32
    return kernel32


_KERNEL32: Final[Any | None] = _cargar_kernel32()


def _ultimo_error() -> int:
    return int(ctypes.get_last_error())


def _atributos_archivo(ruta: str | os.PathLike[str]) -> tuple[int | None, int]:
    """Atributos del archivo y el código de error si no se pudieron leer.

    Devuelve ``(attrs, 0)`` en éxito y ``(None, codigo)`` en fallo. Se separa de
    :func:`es_reparse_point` porque el código de error distingue «no existe»
    —que es un veredicto— de «no sé qué pasó», que es otro.
    """
    if _KERNEL32 is None:
        return None, 0
    attrs = int(_KERNEL32.GetFileAttributesW(os.fspath(ruta)))
    if attrs == 0xFFFFFFFF:
        return None, _ultimo_error()
    return attrs, 0


def es_reparse_point(ruta: str | os.PathLike[str]) -> bool | None:
    """``True``/``False``, o ``None`` si no se pudo determinar.

    Un reparse point en la ruta del INI rompe la premisa del gate: la identidad
    del PATH deja de ser la identidad del archivo que se va a mutar, y el
    destino real queda fuera de la exclusión. Por eso se rechaza antes de abrir.

    ``None`` no es ``False``: no poder leer los atributos no prueba que el
    archivo sea ordinario.
    """
    attrs, _ = _atributos_archivo(ruta)
    if attrs is None:
        return None
    return bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT)


@dataclasses.dataclass(slots=True)
class _Apertura:
    handle: int
    identidad: IdentidadIni


class _AperturaError(Exception):
    """Fallo de ``CreateFileW`` con el código Win32 preservado.

    No se usa ``OSError``: ``OSError(codigo, mensaje)`` deja ``winerror`` en
    ``None`` en Windows —el cuarto argumento posicional es el que lo puebla— y
    entonces la clasificación por código cae siempre en «no clasificado» y el
    gate devuelve ``INDETERMINATE`` donde debía decir ``NOT_ESTABLISHED``. Un
    error con el código perdido es un error que no se puede adjudicar.
    """

    def __init__(self, codigo: int, detalle: str) -> None:
        self.codigo = codigo
        self.detalle = detalle
        super().__init__(f"WinError {codigo}: {detalle}")


def _abrir_exclusivo(ruta: pathlib.Path) -> _Apertura:
    """Un intento de ``CreateFileW`` con la configuración medida.

    Raises:
        _AperturaError: cuando Windows rechaza la apertura, con el código exacto.
    """
    if _KERNEL32 is None:
        raise _AperturaError(0, "kernel32 no disponible")
    handle = _KERNEL32.CreateFileW(
        os.fspath(ruta),
        ACCESO_EXCLUSIVO,
        COMPARTICION_EXCLUSIVA,
        None,
        _OPEN_EXISTING,
        _FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if not handle or int(handle) == _INVALID_HANDLE_VALUE:
        codigo = _ultimo_error()
        raise _AperturaError(codigo, f"CreateFileW({ruta})")

    retenido = int(handle)
    entregado = False
    try:
        identidad = _identidad_de_handle(retenido)
        apertura = _Apertura(handle=retenido, identidad=identidad)
        entregado = True
        return apertura
    except Mo2IniExclusionError as exc:
        raise _IdentidadNoDisponibleError(str(exc)) from exc
    finally:
        if not entregado:
            _cerrar_handle(retenido)


def _cerrar_handle(handle: int) -> None:
    if _KERNEL32 is not None and handle:
        _KERNEL32.CloseHandle(ctypes.c_void_p(handle))


def _leer_handle(handle: int) -> bytes:
    """Lee el archivo completo desde el principio.

    Rebobina primero: ``ReadFile`` avanza el puntero, así que sin esto un
    readback después de escribir devuelve ``b""`` y una verificación ingenua
    compara vacío contra vacío y «pasa».
    """
    if _KERNEL32 is None:
        raise Mo2IniExclusionError("kernel32 no disponible: no se puede leer por handle")
    if _KERNEL32.SetFilePointer(ctypes.c_void_p(handle), 0, None, _FILE_BEGIN) == 0xFFFFFFFF:
        codigo = _ultimo_error()
        raise Mo2IniExclusionError(f"SetFilePointer(rewind) falló con WinError {codigo}")

    trozos: list[bytes] = []
    buffer = ctypes.create_string_buffer(65536)
    leidos = ctypes.c_uint32(0)
    while True:
        ok = _KERNEL32.ReadFile(ctypes.c_void_p(handle), buffer, len(buffer), ctypes.byref(leidos), None)
        if not ok:
            codigo = _ultimo_error()
            raise Mo2IniExclusionError(f"ReadFile falló con WinError {codigo}")
        if leidos.value == 0:
            return b"".join(trozos)
        trozos.append(buffer.raw[: leidos.value])


class _IdentidadNoDisponibleError(Exception):
    """La identidad de 128 bits no se pudo leer. No autoriza y no se reintenta."""


class _RutaNoCoincideError(Exception):
    """El nombre ya no está en el directorio que se abrió. Es sustitución, no duda."""

    def __init__(self, motivo: str) -> None:
        self.motivo = motivo
        super().__init__(motivo)


def _file_id_a_entero(crudo: bytes) -> int:
    """``FILE_ID_128`` → entero. Little-endian, igual que ``file_id_128_to_int``."""
    if len(crudo) != _FILE_ID_BYTES:
        raise Mo2IniExclusionError(
            f"FILE_ID_128 exige {_FILE_ID_BYTES} bytes y llegaron {len(crudo)}: identidad indeterminada"
        )
    return int.from_bytes(crudo, byteorder="little", signed=False)


def _leer_par_file_id(handle: int) -> tuple[int, int]:
    """``(VolumeSerialNumber de 64 bits, FileId de 128 bits)`` del handle.

    No degrada a ``nFileIndex``. Si la API falta, falla o devuelve ceros en el
    archivo que se va a mutar, el llamador corta en fail-closed. El cero se
    rechaza en :func:`_identidad_de_handle`, no aquí: el directorio padre puede
    tener un FileId que no usamos y sólo nos importa su serial de volumen.
    """
    if _KERNEL32 is None or not hasattr(_KERNEL32, "GetFileInformationByHandleEx"):
        raise Mo2IniExclusionError("GetFileInformationByHandleEx no está disponible: identidad indeterminada")
    info = _FileIdInfo()
    ok = _KERNEL32.GetFileInformationByHandleEx(
        ctypes.c_void_p(handle),
        _FILE_ID_INFO_CLASS,
        ctypes.byref(info),
        ctypes.sizeof(info),
    )
    if not ok:
        codigo = _ultimo_error()
        raise Mo2IniExclusionError(f"GetFileInformationByHandleEx(FileIdInfo) falló con WinError {codigo}")
    return int(info.VolumeSerialNumber), _file_id_a_entero(bytes(info.FileId))


def _identidad_de_handle(handle: int) -> IdentidadIni:
    """Identidad del OBJETO retenido, leída AHORA.

    Se vuelve a consultar en vez de reusar la de la apertura: entre adquirir la
    exclusión y escribir pueden pasar minutos, y un hardlink creado en esa
    ventana convierte una escritura de un nombre en una escritura de dos.

    El único constructor de :class:`IdentidadIni` vive aquí. La apertura y la
    revalidación previa a escribir tienen que ver el mismo espacio —volumen de
    64 bits y FileId de 128— o la segunda comparación rechaza un archivo sano.
    """
    if _KERNEL32 is None:
        raise Mo2IniExclusionError("kernel32 no disponible: no se puede leer la identidad del handle")
    links = _ByHandleFileInformation()
    if not _KERNEL32.GetFileInformationByHandle(ctypes.c_void_p(handle), ctypes.byref(links)):
        codigo = _ultimo_error()
        raise Mo2IniExclusionError(f"GetFileInformationByHandle falló con WinError {codigo}")
    volumen, indice = _leer_par_file_id(handle)
    if volumen == 0 or indice == 0:
        raise Mo2IniExclusionError(
            "FileIdInfo devolvió identidad nula "
            f"(volumen={volumen}, indice={indice}): no se muta con la identidad indeterminada"
        )
    return IdentidadIni(volumen=volumen, indice=indice, nlinks=int(links.nNumberOfLinks))


def _abrir_directorio_de_identidad(ruta: pathlib.Path) -> int:
    """Abre el directorio para listarlo, sin tocar el archivo excluido."""
    if _KERNEL32 is None:
        raise Mo2IniExclusionError("kernel32 no disponible: no se puede identificar la ruta")
    handle = _KERNEL32.CreateFileW(
        os.fspath(ruta),
        _FILE_LIST_DIRECTORY,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
        None,
        _OPEN_EXISTING,
        _FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if not handle or int(handle) == _INVALID_HANDLE_VALUE:
        codigo = _ultimo_error()
        raise Mo2IniExclusionError(f"no se pudo abrir el directorio de la ruta (WinError {codigo})")
    return int(handle)


def _offset_de_la_siguiente(off: int, largo_nombre: int, nxt: int, tamano: int) -> int | None:
    """Offset de la entrada siguiente, o ``None`` si esta cierra la cadena.

    MS-FSCC alinea cada ``FILE_ID_EXTD_DIR_INFORMATION`` a 8 bytes, dice que el
    lector use ``NextEntryOffset`` y que ignore el relleno de alineación. No
    exige que el offset sea mayor que el tamaño alineado de esta entrada. En
    NTFS medido el valor no nulo es exactamente ese tamaño: el relleno de 0 a 7
    bytes ya entra ahí. Un hueco más grande no está demostrado en ReFS y
    permitiría saltearse un registro posterior, así que se rechaza.
    """
    if nxt == 0:
        return None
    ocupado = _OFF_NOMBRE_EXTD + largo_nombre
    resto = ocupado % 8
    alineado = ocupado if resto == 0 else ocupado + (8 - resto)
    siguiente = off + nxt
    if nxt != alineado or siguiente + _OFF_NOMBRE_EXTD > tamano:
        raise Mo2IniExclusionError("NextEntryOffset no respeta la cadena alineada a 8 bytes: identidad indeterminada")
    return siguiente


def _buscar_file_id_por_nombre(parent: int, nombre: str) -> bytes | None:
    """FileId de 16 bytes del nombre en ``parent``, o ``None`` si no está.

    Recorre el directorio completo: un homónimo con otro FileId es ambiguo y
    no se puede decidir con la primera coincidencia.
    """
    if _KERNEL32 is None:
        raise Mo2IniExclusionError("kernel32 no disponible: no se puede enumerar la ruta")
    objetivo = os.path.normcase(nombre)
    encontrados: list[bytes] = []
    buffer_size = 16 * 1024
    clase = _FILE_ID_EXTD_DIRECTORY_RESTART_INFO
    vistos = 0
    rondas = 0
    while vistos <= _TOPE_ENTRADAS_DIRECTORIO and rondas <= _TOPE_ENTRADAS_DIRECTORIO:
        rondas += 1
        buf = ctypes.create_string_buffer(buffer_size)
        ok = _KERNEL32.GetFileInformationByHandleEx(ctypes.c_void_p(parent), clase, buf, len(buf))
        if not ok:
            codigo = _ultimo_error()
            if codigo == _ERROR_NO_MORE_FILES:
                break
            if codigo == _ERROR_MORE_DATA and buffer_size < _TOPE_BUFFER_DIRECTORIO:
                buffer_size = min(buffer_size * 2, _TOPE_BUFFER_DIRECTORIO)
                continue
            raise Mo2IniExclusionError(f"FileIdExtdDirectoryInfo falló con WinError {codigo}")
        data = buf.raw
        off = 0
        avanzo = False
        while off + _OFF_NOMBRE_EXTD <= len(data):
            nxt = int.from_bytes(data[off : off + 4], "little")
            largo = int.from_bytes(data[off + _OFF_LARGO_NOMBRE_EXTD : off + _OFF_LARGO_NOMBRE_EXTD + 4], "little")
            fin = off + _OFF_NOMBRE_EXTD + largo
            if largo % 2 != 0 or fin > len(data):
                raise Mo2IniExclusionError(
                    "entrada de directorio con largo de nombre inválido: identidad indeterminada"
                )
            crudo = bytes(data[off + _OFF_FILE_ID_EXTD : off + _OFF_FILE_ID_EXTD + _FILE_ID_BYTES])
            try:
                entrada = data[off + _OFF_NOMBRE_EXTD : fin].decode("utf-16-le")
            except UnicodeDecodeError as exc:
                raise Mo2IniExclusionError("nombre de directorio ilegible: identidad indeterminada") from exc
            vistos += 1
            avanzo = True
            if os.path.normcase(entrada) == objetivo:
                encontrados.append(crudo)
            siguiente = _offset_de_la_siguiente(off, largo, nxt, len(data))
            if siguiente is None:
                break
            off = siguiente
            if vistos > _TOPE_ENTRADAS_DIRECTORIO:
                break
        if vistos > _TOPE_ENTRADAS_DIRECTORIO:
            raise Mo2IniExclusionError("el directorio supera el tope de entradas: identidad indeterminada")
        if not avanzo:
            raise Mo2IniExclusionError("la enumeración del directorio no avanzó: identidad indeterminada")
        clase = _FILE_ID_EXTD_DIRECTORY_INFO
    else:
        raise Mo2IniExclusionError("el directorio supera el tope de entradas: identidad indeterminada")
    distintos = set(encontrados)
    if len(distintos) > 1:
        raise Mo2IniExclusionError("el nombre aparece con más de un FileId: identidad indeterminada")
    if not distintos:
        return None
    return encontrados[0]


def _clave_fisica_de_ruta(ruta: pathlib.Path) -> tuple[int, int]:
    """Identidad del PATH sin abrir el archivo (la exclusión ya lo retiene).

    Devuelve el mismo par que :func:`_leer_par_file_id` sobre el handle: serial
    de volumen del directorio y FileId de 128 bits de la entrada con ese nombre.
    ``GetFileInformationByName`` no está en Windows 10 19045, que es la línea
    base medida de este gate; un segundo mecanismo de lectura quedaría sin la
    misma receta. El directorio no es el archivo excluido, así que ``share = 0``
    no impide listarlo.
    """
    parent = _abrir_directorio_de_identidad(ruta.parent)
    try:
        volumen, _file_id_del_directorio = _leer_par_file_id(parent)
        if volumen == 0:
            raise Mo2IniExclusionError("el directorio de la ruta no tiene serial de volumen: identidad indeterminada")
        crudo = _buscar_file_id_por_nombre(parent, ruta.name)
    finally:
        _cerrar_handle(parent)
    if crudo is None:
        raise _RutaNoCoincideError(
            "el nombre ya no está en el directorio del path: el archivo retenido y la ruta se separaron"
        )
    indice = _file_id_a_entero(crudo)
    if indice == 0:
        raise Mo2IniExclusionError("la entrada de directorio tiene FileId nulo: identidad indeterminada")
    return volumen, indice


def _escribir_handle(handle: int, datos: bytes, al_escribir: Callable[[], None] | None = None) -> None:
    """Escribe ``datos`` desde el byte 0 y trunca al final, por el handle.

    ``al_escribir`` se invoca INMEDIATAMENTE antes del ``WriteFile``, después de
    posicionar el puntero y antes de la primera llamada que muta. Es el único
    punto en el que «voy a escribir» es verdad: antes de aquí están la
    revalidación de identidad y la comprobación de hardlinks, que pueden abortar
    sin tocar el archivo (CodeRabbit sobre #851).
    """
    if _KERNEL32 is None:
        raise Mo2IniExclusionError("kernel32 no disponible: no se puede escribir por handle")
    if _KERNEL32.SetFilePointer(ctypes.c_void_p(handle), 0, None, _FILE_BEGIN) == 0xFFFFFFFF:
        codigo = _ultimo_error()
        raise Mo2IniExclusionError(f"SetFilePointer falló con WinError {codigo}")

    if al_escribir is not None:
        al_escribir()

    escritos = ctypes.c_uint32(0)
    if datos:
        ok = _KERNEL32.WriteFile(ctypes.c_void_p(handle), datos, len(datos), ctypes.byref(escritos), None)
        if not ok:
            codigo = _ultimo_error()
            raise Mo2IniExclusionError(f"WriteFile falló con WinError {codigo}")
        if escritos.value != len(datos):
            raise Mo2IniExclusionError(f"WriteFile escribió {escritos.value} de {len(datos)} bytes: escritura parcial")

    if not _KERNEL32.SetEndOfFile(ctypes.c_void_p(handle)):
        codigo = _ultimo_error()
        raise Mo2IniExclusionError(f"SetEndOfFile falló con WinError {codigo}")
    # Vuelca el contenido del archivo. NO es un fsync de directorio: no cambia
    # POWER_LOSS_GUARANTEE, que sigue en NOT_CLAIMED.
    if not _KERNEL32.FlushFileBuffers(ctypes.c_void_p(handle)):
        codigo = _ultimo_error()
        raise Mo2IniExclusionError(f"FlushFileBuffers falló con WinError {codigo}")


# ---------------------------------------------------------------------------
# Gate
# ---------------------------------------------------------------------------


class ExclusionIni:
    """Handle que excluye la mutación externa de un INI mientras esté abierto.

    No se construye directamente: se obtiene con :func:`adquirir_exclusion_ini`
    o con :func:`excluir_ini`. Cerrar es obligatorio; el ``__exit__`` lo hace
    aunque el cuerpo lance.
    """

    __slots__ = ("_diagnostico", "_handle")

    def __init__(self, handle: int | None, diagnostico: DiagnosticoExclusion) -> None:
        self._handle = handle
        self._diagnostico = diagnostico

    @property
    def diagnostico(self) -> DiagnosticoExclusion:
        return self._diagnostico

    @property
    def estado(self) -> EstadoExclusion:
        return self._diagnostico.estado

    @property
    def autoriza(self) -> bool:
        return self._diagnostico.autoriza

    @property
    def identidad(self) -> IdentidadIni | None:
        return self._diagnostico.identidad

    def _exigir_autorizacion(self) -> int:
        if self._handle is None or not self.autoriza:
            raise ExclusionNoAutorizadaError(
                f"la exclusión no autoriza mutar {self._diagnostico.ruta}: "
                f"estado={self.estado.value} motivo={self._diagnostico.motivo}"
            )
        return self._handle

    def leer_bytes(self) -> bytes:
        """Bytes actuales del INI, leídos por el handle retenido.

        Raises:
            ExclusionNoAutorizadaError: si la exclusión no está establecida.
            Mo2IniExclusionError: si la lectura por handle falla.
        """
        return _leer_handle(self._exigir_autorizacion())

    def huella(self) -> str:
        """``sha256`` de los bytes leídos por el handle."""
        return hashlib.sha256(self.leer_bytes()).hexdigest()

    def verificar_huella(self, esperada: str) -> None:
        """Falla cerrado si el contenido actual no es el que se autorizó.

        Es el cierre de la ventana TOCTOU: la comprobación y la mutación usan el
        MISMO handle, así que ningún escritor externo puede interponerse entre
        ambas.

        Raises:
            Mo2IniExclusionError: si el contenido cambió.
        """
        actual = self.huella()
        if actual != esperada:
            raise Mo2IniExclusionError(
                f"{self._diagnostico.ruta}: el contenido cambió respecto de la huella autorizada "
                f"({actual} != {esperada}): no se muta una superficie cuya identidad no liga"
            )

    def escribir_bytes(self, datos: bytes, *, al_escribir: Callable[[], None] | None = None) -> None:
        """Reemplaza el contenido del INI por ``datos``, por el handle retenido.

        La escritura NO es atómica: no hay reemplazo atómico posible mientras se
        sostiene la exclusión (ver el docstring del módulo). La recuperación ante
        una muerte a mitad la cubre ``binder_recovery``, que captura los bytes
        previos antes de mutar.

        Raises:
            ExclusionNoAutorizadaError: si la exclusión no está establecida.
            Mo2IniExclusionError: si la identidad cambió, o si la escritura o el
                volcado fallan.
        """
        handle = self._exigir_autorizacion()

        # Revalidación INMEDIATAMENTE antes de mutar. La adquisición comprobó
        # ``nlinks == 1`` y que el path apuntara a este objeto; eso fue antes. Un
        # hardlink creado en el intervalo hace que esta escritura mute también el
        # alias, y el rollback por ruta no puede deshacerlo. Se vuelve a preguntar
        # al handle —que es el único que no miente— y se falla cerrado.
        esperada = self._diagnostico.identidad
        if esperada is None:
            raise Mo2IniExclusionError("la exclusión no registró identidad: no se puede revalidar antes de mutar")
        actual = _identidad_de_handle(handle)
        if actual.indice != esperada.indice or actual.volumen != esperada.volumen:
            raise Mo2IniExclusionError(
                f"{self._diagnostico.ruta}: el objeto retenido cambió de identidad antes de escribir "
                f"({actual} != {esperada}): no se muta"
            )
        if actual.nlinks != 1:
            raise Mo2IniExclusionError(
                f"{self._diagnostico.ruta}: el INI tiene {actual.nlinks} nombres (hardlinks) sobre el mismo "
                f"objeto {actual}: escribir mutaría TODOS los alias y la recuperación por ruta no puede "
                "revertirlos. No se muta"
            )

        _escribir_handle(handle, datos, al_escribir)

    def cerrar(self) -> None:
        """Libera el handle. Idempotente."""
        if self._handle is not None:
            _cerrar_handle(self._handle)
            self._handle = None

    def __enter__(self) -> ExclusionIni:
        return self

    def __exit__(self, *_: object) -> None:
        self.cerrar()


def _diagnostico_por_error(ruta: pathlib.Path, exc: _AperturaError, intentos: int) -> DiagnosticoExclusion:
    codigo = exc.codigo
    if codigo in _ERRORES_DE_AUSENCIA:
        return DiagnosticoExclusion(
            estado=EstadoExclusion.NOT_ESTABLISHED,
            ruta=ruta,
            motivo=f"el archivo no existe (WinError {codigo}): no hay nada que excluir",
            intentos=intentos,
        )
    if codigo in _ERRORES_DE_CONTENCION:
        return DiagnosticoExclusion(
            estado=EstadoExclusion.NOT_ESTABLISHED,
            ruta=ruta,
            motivo=(
                f"otro proceso mantiene el archivo abierto con un modo incompatible (WinError {codigo}): "
                "no se puede tomar la exclusión sin desalojarlo"
            ),
            intentos=intentos,
        )
    return DiagnosticoExclusion(
        estado=EstadoExclusion.INDETERMINATE,
        ruta=ruta,
        motivo=f"la apertura exclusiva falló por un motivo no clasificado (WinError {codigo}): {exc.detalle}",
        intentos=intentos,
    )


def adquirir_exclusion_ini(
    ruta: str | os.PathLike[str],
    *,
    intentos: int = 40,
    espera_s: float = 0.005,
) -> ExclusionIni:
    """Toma la exclusión sobre ``ruta``, con reintento acotado.

    El reintento no es cosmético: un lector que tenga el archivo abierto en el
    instante del intento hace fallar la apertura con ``ERROR_SHARING_VIOLATION``
    (medido: 291 de 300 intentos bajo un lector en bucle). Con 40 reintentos y
    5 ms de espera, la misma prueba dio 0 fallos. El reintento es acotado a
    propósito: esperar indefinidamente convertiría una negativa en un cuelgue.

    Args:
        ruta: camino al ``modorganizer.ini``.
        intentos: cantidad máxima de intentos de apertura. ``>= 1``.
        espera_s: espera entre intentos.

    Returns:
        Una :class:`ExclusionIni`. El llamador DEBE consultar
        :attr:`ExclusionIni.autoriza` antes de mutar, y cerrarla siempre.
    """
    destino = pathlib.Path(os.path.abspath(os.fspath(ruta)))
    total = max(1, int(intentos))

    if _KERNEL32 is None:
        return ExclusionIni(
            None,
            DiagnosticoExclusion(
                estado=EstadoExclusion.INDETERMINATE,
                ruta=destino,
                motivo="la exclusión de archivos compartidos no existe fuera de Windows",
                intentos=0,
            ),
        )

    # Un reparse point en la ruta rompe la premisa: la identidad del path deja
    # de ser la del archivo que se muta, y el destino real queda fuera del gate.
    attrs, error_atributos = _atributos_archivo(destino)
    if attrs is None:
        if error_atributos in _ERRORES_DE_AUSENCIA:
            return ExclusionIni(
                None,
                DiagnosticoExclusion(
                    estado=EstadoExclusion.NOT_ESTABLISHED,
                    ruta=destino,
                    motivo=f"el archivo no existe (WinError {error_atributos}): no hay nada que excluir",
                    intentos=0,
                ),
            )
        return ExclusionIni(
            None,
            DiagnosticoExclusion(
                estado=EstadoExclusion.INDETERMINATE,
                ruta=destino,
                motivo=(
                    "no se pudieron leer los atributos del archivo "
                    f"(WinError {error_atributos}): no se puede descartar un reparse point"
                ),
                intentos=0,
            ),
        )
    if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
        return ExclusionIni(
            None,
            DiagnosticoExclusion(
                estado=EstadoExclusion.NOT_ESTABLISHED,
                ruta=destino,
                motivo="la ruta es un reparse point (symlink/junction): la exclusión no cubriría el destino real",
                intentos=0,
            ),
        )

    ultimo: _AperturaError | None = None
    for intento in range(1, total + 1):
        try:
            apertura = _abrir_exclusivo(destino)
        except _IdentidadNoDisponibleError as exc:
            return ExclusionIni(
                None,
                DiagnosticoExclusion(
                    estado=EstadoExclusion.INDETERMINATE,
                    ruta=destino,
                    motivo=f"identidad física indeterminada: {exc}",
                    intentos=intento,
                ),
            )
        except _AperturaError as exc:
            ultimo = exc
            if exc.codigo in _ERRORES_DE_AUSENCIA:
                # No tiene sentido reintentar: el archivo no está.
                return ExclusionIni(None, _diagnostico_por_error(destino, exc, intento))
            if intento < total:
                time.sleep(espera_s)
            continue

        # El handle es nuestro hasta transferirlo a ExclusionIni. Cualquier
        # salida —prevista o una excepción que no conocemos— lo cierra. Cerrar
        # dos veces reciclaría el valor si Windows lo reasigna.
        entregado = False
        try:
            # La ruta pudo convertirse en enlace entre la comprobación y la apertura.
            reparse_post = es_reparse_point(destino)
            if reparse_post is None or reparse_post:
                return ExclusionIni(
                    None,
                    DiagnosticoExclusion(
                        estado=EstadoExclusion.NOT_ESTABLISHED if reparse_post else EstadoExclusion.INDETERMINATE,
                        ruta=destino,
                        motivo="la ruta cambió de naturaleza durante la apertura: no se puede afirmar qué archivo se retuvo",
                        intentos=intento,
                    ),
                )

            # El handle tiene que ser el archivo que el path nombra AHORA. Los dos
            # lados usan FileId de 128 bits y el serial de volumen de 64. Igualar
            # ``st_ino`` con ``nFileIndex`` rechaza el mismo archivo cuando el
            # volumen publica un identificador de 128 bits (CI py3.12, run
            # 46685385251 intento 1) y aceptaría dos archivos que sólo comparten
            # la proyección de 64.
            try:
                volumen_ruta, indice_ruta = _clave_fisica_de_ruta(destino)
            except _RutaNoCoincideError as exc:
                return ExclusionIni(
                    None,
                    DiagnosticoExclusion(
                        estado=EstadoExclusion.NOT_ESTABLISHED,
                        ruta=destino,
                        motivo=str(exc),
                        intentos=intento,
                    ),
                )
            except (Mo2IniExclusionError, _IdentidadNoDisponibleError) as exc:
                return ExclusionIni(
                    None,
                    DiagnosticoExclusion(
                        estado=EstadoExclusion.INDETERMINATE,
                        ruta=destino,
                        motivo=f"no se pudo reidentificar el path tras abrir el handle: {exc}",
                        intentos=intento,
                    ),
                )
            if volumen_ruta != apertura.identidad.volumen or indice_ruta != apertura.identidad.indice:
                return ExclusionIni(
                    None,
                    DiagnosticoExclusion(
                        estado=EstadoExclusion.NOT_ESTABLISHED,
                        ruta=destino,
                        motivo=(
                            "la identidad del path no coincide con la del handle "
                            f"(volumen {volumen_ruta:016x} id {indice_ruta:032x} != "
                            f"volumen {apertura.identidad.volumen:016x} id {apertura.identidad.indice:032x}): "
                            "el path apunta a otro archivo o a otro volumen"
                        ),
                        intentos=intento,
                    ),
                )

            # Un archivo con más de un nombre NO se muta: escribir por el handle
            # cambia el objeto, y el objeto tiene dos nombres. MEDIDO en este repo:
            # tras `os.link(ini, alias)`, `escribir_bytes` deja el mismo contenido
            # nuevo en AMBOS. El alias cambia sin pedido y la recuperación por ruta
            # no lo ve. Fail-closed antes de tocar nada.
            if apertura.identidad.nlinks != 1:
                return ExclusionIni(
                    None,
                    DiagnosticoExclusion(
                        estado=EstadoExclusion.NOT_ESTABLISHED,
                        ruta=destino,
                        motivo=(
                            f"el INI tiene {apertura.identidad.nlinks} nombres (hardlinks) sobre el mismo objeto "
                            f"{apertura.identidad}: escribir por el handle mutaría TODOS los alias, y la "
                            "recuperación por ruta no puede revertirlos. Se rechaza antes de mutar"
                        ),
                        intentos=intento,
                        identidad=apertura.identidad,
                    ),
                )

            resultado = ExclusionIni(
                apertura.handle,
                DiagnosticoExclusion(
                    estado=EstadoExclusion.ESTABLISHED,
                    ruta=destino,
                    motivo="exclusión de mutación establecida sobre el archivo retenido",
                    intentos=intento,
                    identidad=apertura.identidad,
                ),
            )
            entregado = True
            return resultado
        finally:
            if not entregado:
                _cerrar_handle(apertura.handle)

    assert ultimo is not None
    return ExclusionIni(None, _diagnostico_por_error(destino, ultimo, total))


@contextlib.contextmanager
def excluir_ini(
    ruta: str | os.PathLike[str],
    *,
    intentos: int = 40,
    espera_s: float = 0.005,
) -> Any:
    """Context manager sobre :func:`adquirir_exclusion_ini`.

    No oculta el estado: el cuerpo tiene que consultar ``.autoriza``. Un
    context manager que «libera y sigue» cuando no pudo excluir sería justo el
    falso PASS que este módulo existe para evitar.
    """
    exclusion = adquirir_exclusion_ini(ruta, intentos=intentos, espera_s=espera_s)
    try:
        yield exclusion
    finally:
        exclusion.cerrar()
