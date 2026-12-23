"""Identidad propia del worker bajo lanzamiento nativo JobList.

El bridge asocia el Job durante CreateProcess y acredita el objeto original antes
de confirmar launch. Este módulo sólo consulta su pseudo-handle y el Job query
del nombre autenticado, exige KILL_ON_JOB_CLOSE sin breakaway y cierra su handle.
No reconstruye un árbol mediante PPID/PID. La herencia se acredita en el productor
nativo; esta consulta propia, por sí sola, no prueba contención desde nacimiento.

Ante fallo, el aborto común sale con 72 y el bridge dueño termina su Job. Nunca
se intenta limpiar procesos de identidad desconocida. N3 conserva ambos errores
si fallan verificación y cierre, incluso antes de configurar logging.
"""

from __future__ import annotations

import ctypes
import logging
import os
import re
import secrets
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

logger = logging.getLogger(__name__)

#: Formato CERRADO del nombre. ``fullmatch`` (no ``$``: aceptaría un ``\n`` final) y espacio de nombres
#: ``Local\`` (por sesión): el SO nunca recibe un string arbitrario. El bridge del plugin lleva una copia
#: literal de este patrón (no puede importar ``sky_claw``); un test ancla la igualdad.
PATRON_DEL_NOMBRE_DE_JOB = r"Local\\SkyClawVfs-[0-9a-f]{32}"
_PATRON = re.compile(PATRON_DEL_NOMBRE_DE_JOB)
_PREFIJO = "Local\\SkyClawVfs-"

_JOB_OBJECT_QUERY = 0x0004
_JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_LIMITE_KILL_ON_JOB_CLOSE = 0x00002000
_LIMITE_BREAKAWAY_OK = 0x00000800
_LIMITE_SILENT_BREAKAWAY_OK = 0x00001000

#: ``ctypes`` expone ``WinDLL``/``get_last_error`` solo en Windows; vía ``Any`` el módulo se tipa igual en ambas plataformas.
_ctypes_win: Any = ctypes


class JobIdentityError(RuntimeError):
    """El worker no pudo demostrar que vive dentro del Job que el bridge creó para este launch."""


class JobHandleCloseError(JobIdentityError):
    """El cierre propio falló; la muerte del proceso no vuelve exitoso ese cierre."""


@dataclass(frozen=True, slots=True)
class PruebaDeJob:
    """Resultado de una verificación EXITOSA. No se construye sin pasar por ``verificar_identidad_del_job``."""

    nombre: str
    pid: int
    #: Procesos que pasaron alguna vez por el Job al momento de verificar (diagnóstico: censo exacto del arranque).
    procesos_totales: int
    procesos_activos: int


class ApiDeJobs(Protocol):
    """Las primitivas Win32 que usa la verificación; una implementación falsa permite probar las fallas."""

    def abrir_job(self, nombre: str) -> int: ...

    def proceso_actual_en_job(self, job: int) -> bool: ...

    def banderas_de_limite(self, job: int) -> int: ...

    def contabilidad(self, job: int) -> tuple[int, int]: ...

    def cerrar(self, handle: int) -> None: ...


def generar_nombre_de_job() -> str:
    """Nombre nuevo e inadivinable (128 bits) para UN launch; lo elige el broker."""
    return f"{_PREFIJO}{secrets.token_hex(16)}"


def validar_nombre_de_job(valor: object) -> str:
    """Devuelve ``valor`` si tiene EXACTAMENTE el formato de ``generar_nombre_de_job``; si no, ``JobIdentityError``."""
    if not isinstance(valor, str) or _PATRON.fullmatch(valor) is None:
        raise JobIdentityError("el nombre del Job no tiene el formato esperado")
    return valor


def _abrir_motor(api: ApiDeJobs | None) -> ApiDeJobs:
    """La API inyectada, o la de Windows construida DENTRO de la frontera fail-closed.

    Construir ``_ApiWin32`` (``ctypes.WinDLL`` y los ``argtypes`` de kernel32) puede fallar con ``OSError`` o
    ``AttributeError``. ``worker_main`` solo captura ``JobIdentityError``: un error crudo se saldría de ahí sin el
    código 72, sin barrer a los descendientes y sin cerrar el logging. Es el ÚNICO lugar que la construye (ancla).
    """
    if api is not None:
        return api
    try:
        return _api_por_defecto()
    except JobIdentityError:
        raise
    except Exception as exc:  # frontera de verificación: toda falla se vuelve un error de identidad
        raise JobIdentityError(f"no se pudo preparar la API de Jobs de Windows: {exc}") from exc


#: Cota de la espera a la asignación por handle (``late_assign_v1``): MO2 stock devuelve el handle cuando el proceso
#: ya corre y el bridge lo asigna recién entonces. Esperar es inocuo: hasta verse dentro el worker no hace nada más.
_ESPERA_DE_ASIGNACION_S = 30.0
_SONDEO_DE_ASIGNACION_S = 0.01


def verificar_identidad_del_job(
    nombre: object,
    *,
    api: ApiDeJobs | None = None,
    espera_s: float = _ESPERA_DE_ASIGNACION_S,
    sondeo_s: float = _SONDEO_DE_ASIGNACION_S,
) -> PruebaDeJob:
    """Demuestra que ESTE proceso pertenece al Job ``nombre``, o falla cerrado.

    Con JobList el proceso ya nace dentro. Con la asignación por handle (MO2 stock) entra un instante después: se
    espera, sólo consultando, hasta ``espera_s``. Un proceso que nunca entra (p. ej. el hijo de un bootloader cuyo
    padre fue el asignado) falla cerrado al vencer la espera.
    """
    nombre_valido = validar_nombre_de_job(nombre)
    motor = _abrir_motor(api)
    try:
        handle = motor.abrir_job(nombre_valido)
    except JobIdentityError:
        raise
    except Exception as exc:  # frontera de verificación: toda falla se vuelve un error de identidad
        raise JobIdentityError(f"no se pudo abrir el Job: {exc}") from exc
    # Con verificación exitosa, cerrar mal invalida la prueba. Con fallo previo,
    # la excepción compuesta conserva ambas causas; no depende del logger temprano.
    cerrar: Callable[[ApiDeJobs, int], None] = _cerrar
    try:
        en_job = _esperar_pertenencia(motor, handle, espera_s=espera_s, sondeo_s=sondeo_s)
        return _comprobar(motor, handle, nombre_valido, en_job=en_job)
    except JobIdentityError:
        cerrar = _cerrar_sin_enmascarar
        raise
    except Exception as exc:  # fail-closed: ni una excepción inesperada puede salir como éxito
        cerrar = _cerrar_sin_enmascarar
        raise JobIdentityError(f"falló la verificación del Job: {exc}") from exc
    finally:
        cerrar(motor, handle)


def _esperar_pertenencia(motor: ApiDeJobs, handle: int, *, espera_s: float, sondeo_s: float) -> bool:
    """Sólo consulta (siempre contra el handle abierto): no abre sockets, no escribe ni crea procesos mientras espera.

    Con JobList la primera consulta ya da ``True``: una sola pregunta, como antes de la asignación por handle.
    """
    limite = time.monotonic() + espera_s
    while not motor.proceso_actual_en_job(handle):
        if time.monotonic() >= limite:
            return False
        time.sleep(sondeo_s)
    return True


def _comprobar(motor: ApiDeJobs, handle: int, nombre: str, *, en_job: bool) -> PruebaDeJob:
    if not en_job:
        raise JobIdentityError("el proceso del worker no pertenece al Job creado para este launch")
    banderas = motor.banderas_de_limite(handle)
    if not banderas & _LIMITE_KILL_ON_JOB_CLOSE:
        raise JobIdentityError("el Job no tiene KILL_ON_JOB_CLOSE: cerrarlo no terminaría al worker")
    if banderas & (_LIMITE_BREAKAWAY_OK | _LIMITE_SILENT_BREAKAWAY_OK):
        raise JobIdentityError("el Job permite breakaway: un descendiente podría salirse de la contención")
    totales, activos = motor.contabilidad(handle)
    if type(totales) is not int or type(activos) is not int or activos < 1 or totales < activos:
        raise JobIdentityError("contabilidad del Job incompatible con la pertenencia propia")
    return PruebaDeJob(nombre=nombre, pid=os.getpid(), procesos_totales=totales, procesos_activos=activos)


def _cerrar(motor: ApiDeJobs, handle: int) -> None:
    try:
        motor.cerrar(handle)
    except JobIdentityError:
        raise
    except Exception as exc:  # un handle que no se cerró invalida la propiedad que se acaba de verificar
        raise JobIdentityError(f"no se pudo cerrar el handle del Job: {exc}") from exc


def _cerrar_sin_enmascarar(motor: ApiDeJobs, handle: int) -> None:
    """Conserva ambas causas en la excepción, incluso antes de configurar logging."""
    primary = sys.exception()
    try:
        _cerrar(motor, handle)
    except JobIdentityError as exc:
        message = f"{primary}; además, no se pudo cerrar el handle del Job: {exc}" if primary else str(exc)
        # El log temprano es auxiliar: el aborto noconsole persiste str(exc) después.
        try:
            logger.error("además del fallo de verificación, no se pudo cerrar el handle del Job: %s", exc)
        finally:
            raise JobHandleCloseError(message) from (primary or exc)


def _api_por_defecto() -> ApiDeJobs:
    if sys.platform != "win32":
        raise JobIdentityError(
            "la verificación de identidad del Job requiere Windows: fuera de Windows no hay prueba posible"
        )
    return _ApiWin32()


class _ApiWin32:
    """``kernel32`` real. Cada error de Win32 es un ``JobIdentityError`` con su ``GetLastError``."""

    def __init__(self) -> None:
        from ctypes import wintypes

        k32 = _ctypes_win.WinDLL("kernel32", use_last_error=True)
        k32.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        k32.OpenJobObjectW.restype = wintypes.HANDLE
        k32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
        k32.IsProcessInJob.restype = wintypes.BOOL
        k32.QueryInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.QueryInformationJobObject.restype = wintypes.BOOL
        k32.GetCurrentProcess.argtypes = []
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        self._k32 = k32
        self._wintypes = wintypes

    def _fallo(self, llamada: str) -> JobIdentityError:
        codigo = _ctypes_win.get_last_error()
        return JobIdentityError(f"{llamada} falló (GetLastError={codigo})")

    def abrir_job(self, nombre: str) -> int:
        # Mínimo privilegio: solo consulta. Con este handle no se puede terminar el Job, cambiar sus límites
        # ni asignarle procesos.
        handle = self._k32.OpenJobObjectW(_JOB_OBJECT_QUERY, False, nombre)
        if not handle:
            raise self._fallo("OpenJobObjectW")
        return int(handle)

    def proceso_actual_en_job(self, job: int) -> bool:
        if not job:
            raise JobIdentityError("handle de Job nulo: IsProcessInJob(NULL) no prueba identidad")
        resultado = self._wintypes.BOOL(0)
        if not self._k32.IsProcessInJob(self._k32.GetCurrentProcess(), job, ctypes.byref(resultado)):
            raise self._fallo("IsProcessInJob")
        return bool(resultado.value)

    def banderas_de_limite(self, job: int) -> int:
        info = _estructura_de_limites()()
        devueltos = self._wintypes.DWORD(0)
        if not self._k32.QueryInformationJobObject(
            job,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
            ctypes.byref(devueltos),
        ):
            raise self._fallo("QueryInformationJobObject(ExtendedLimitInformation)")
        return int(info.BasicLimitInformation.LimitFlags)

    def contabilidad(self, job: int) -> tuple[int, int]:
        info = _estructura_de_contabilidad()()
        devueltos = self._wintypes.DWORD(0)
        if not self._k32.QueryInformationJobObject(
            job,
            _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
            ctypes.byref(devueltos),
        ):
            raise self._fallo("QueryInformationJobObject(BasicAccountingInformation)")
        return int(info.TotalProcesses), int(info.ActiveProcesses)

    def cerrar(self, handle: int) -> None:
        if not self._k32.CloseHandle(handle):
            error = self._fallo(f"CloseHandle({handle})")
            primary = sys.exception()
            if primary is not None:
                raise JobHandleCloseError(f"{primary}; además {error}") from primary
            raise JobHandleCloseError(str(error))


def _estructura_de_limites() -> Any:
    from ctypes import wintypes

    class _Contadores(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _Basicos(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _Extendidos(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _Basicos),
            ("IoInfo", _Contadores),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    return _Extendidos


def _estructura_de_contabilidad() -> Any:
    from ctypes import wintypes

    class _Contabilidad(ctypes.Structure):
        _fields_ = [
            ("TotalUserTime", ctypes.c_longlong),
            ("TotalKernelTime", ctypes.c_longlong),
            ("ThisPeriodTotalUserTime", ctypes.c_longlong),
            ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        ]

    return _Contabilidad
