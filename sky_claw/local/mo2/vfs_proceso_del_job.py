"""Un proceso del Job del launch, reconocido por su HANDLE (Skyrim detrás del loader de SKSE).

El problema. ``skse64_loader.exe`` crea ``SkyrimSE.exe`` y termina, así que el worker nunca tiene al juego como hijo
propio: no hay un handle heredado con el que saber quién es ni cuándo sale. Buscarlo por nombre y PID en toda la
máquina podía adoptar el Skyrim que abrió el usuario, y un PID se recicla. Por eso el lanzamiento de NGIO estuvo
rechazado desde #1246 hasta tener esto.

La propiedad: **un PID sólo sirve para pedir un handle; toda la identidad se comprueba sobre ese handle.**

1. El kernel lista los miembros del Job que el broker eligió para este launch (``JobObjectBasicProcessIdList``): no
   se recorre la tabla de procesos ni se mira quién es el padre de quién.
2. Por cada miembro se abre un handle de consulta y espera. Si el PID se recicló en el medio, ese handle es de otro
   proceso, e ``IsProcessInJob(<ese handle>, <este Job>)`` lo descarta.
3. Sobre el mismo handle se lee la imagen (tiene que ser el ejecutable del manifiesto) y la hora de creación.
4. El handle se conserva hasta el final. Mientras está abierto el proceso no se puede confundir con otro, y su salida
   y su código salen de ahí (``WaitForSingleObject`` + ``GetExitCodeProcess``).

Falla cerrado: dos procesos con ese ejecutable, otra instalación o un Job que no se pudo consultar son un
``AtribucionDeProcesoError``. Un miembro que no se pudo leer deja la foto incompleta, y una foto incompleta no acredita
a nadie: lo que no se vio podría ser un segundo Skyrim. Pasa de verdad, porque Windows contesta ACCESS_DENIED si se le
pregunta la imagen de un proceso que está terminando, y el loader termina justo cuando se lo mira. Se saca otra foto.

Lo que este módulo no hace: terminar procesos. Se abre sin permiso para eso; el árbol lo termina el Job del bridge.
El handle del Job se cierra en cada foto, porque uno retenido impediría que ``KILL_ON_JOB_CLOSE`` disparara.
"""

from __future__ import annotations

import ctypes
import pathlib
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from sky_claw.local.mo2.vfs_job_identity import (
    ApiDeJobs,
    JobIdentityError,
    PruebaDeJob,
    _abrir_motor,
    validar_nombre_de_job,
)

_JOB_OBJECT_BASIC_PROCESS_ID_LIST = 3
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000
_ERROR_INVALID_PARAMETER = 87
_ERROR_MORE_DATA = 234
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
#: Miembros que entran en la primera consulta; si no alcanzan, el kernel lo dice y se duplica hasta el tope.
_MIEMBROS_POR_CONSULTA = 64
_TOPE_DE_MIEMBROS = 65_536
_LARGO_MAXIMO_DE_RUTA = 32_768
#: Diferencia entre las épocas de FILETIME (1601) y Unix (1970), en intervalos de 100 ns.
_EPOCA_UNIX_EN_FILETIME = 116_444_736_000_000_000
_INTERVALOS_POR_SEGUNDO = 10_000_000.0

#: ``ctypes`` expone ``WinDLL``/``get_last_error`` sólo en Windows; vía ``Any`` se tipa igual en ambas plataformas.
_ctypes_win: Any = ctypes


class AtribucionDeProcesoError(RuntimeError):
    """No se pudo demostrar qué proceso del Job es el esperado, o cómo terminó."""


class ApiDeProcesosDelJob(Protocol):
    """Las primitivas Win32 que usa el reconocimiento; una implementación falsa permite probar cada falla."""

    def abrir_job(self, nombre: str) -> int: ...

    def proceso_actual_en_job(self, job: int) -> bool: ...

    def pids_del_job(self, job: int) -> tuple[int, ...]: ...

    def abrir_proceso(self, pid: int) -> int | None: ...

    def proceso_en_job(self, proceso: int, job: int) -> bool: ...

    def imagen(self, proceso: int) -> str: ...

    def creado_en(self, proceso: int) -> float: ...

    def espera_su_fin(self, proceso: int, milisegundos: int) -> bool: ...

    def codigo_de_salida(self, proceso: int) -> int: ...

    def cerrar(self, handle: int) -> None: ...


@dataclass(frozen=True, slots=True)
class FotoDelJob:
    """Qué se vio al mirar el Job una vez."""

    encontrado: bool
    #: Por qué no se pudo leer a algún miembro. Con un motivo, ``encontrado`` es siempre ``False``.
    motivo: str = ""

    @property
    def completa(self) -> bool:
        """Se leyó a todos los miembros vivos: sólo así «no está» quiere decir que no está."""
        return not self.motivo


@dataclass(frozen=True, slots=True)
class _Reconocido:
    handle: int
    pid: int
    create_time: float


class ProcesoVigilado:
    """Reconoce UN ejecutable dentro del Job de ``prueba`` y es dueño de su handle hasta :meth:`cerrar`.

    Los métodos son síncronos y pueden bloquear: el worker los corre en un hilo y no lo abandona al cancelar, porque
    cerrar un handle que otro hilo todavía está esperando sería operar sobre un valor reciclable.
    """

    def __init__(
        self, prueba: PruebaDeJob, ejecutable: pathlib.Path, *, api: ApiDeProcesosDelJob | None = None
    ) -> None:
        self._nombre_del_job = validar_nombre_de_job(prueba.nombre)
        self._pid_del_worker = prueba.pid
        self._ejecutable = ejecutable
        self._api = api
        self._reconocido: _Reconocido | None = None
        self._handle_abierto = False
        self._codigo: int | None = None

    @property
    def pid(self) -> int:
        return self._exigir_reconocido().pid

    @property
    def create_time(self) -> float:
        """Hora de creación en segundos Unix, con el mismo redondeo que ``psutil`` (el fence se compara por igualdad)."""
        return self._exigir_reconocido().create_time

    def buscar(self) -> FotoDelJob:
        """Mira el Job una vez. Con exactamente un proceso del ejecutable y la lista entera leída, lo reconoce."""
        if self._reconocido is not None:
            raise AtribucionDeProcesoError(f"{self._ejecutable.name} ya se reconoció en este Job")
        motor = self._motor()
        abiertos: list[int] = []
        try:
            candidatos, motivo = self._mirar(motor, abiertos)
            if len(candidatos) > 1:
                raise AtribucionDeProcesoError(f"hay más de un {self._ejecutable.name} en el mismo Job")
        except Exception as exc:
            raise AtribucionDeProcesoError(_con_cierres(str(exc), motor, abiertos)) from exc
        elegido = candidatos[0] if candidatos and not motivo else None
        errores = _cerrar_todos(motor, (h for h in abiertos if elegido is None or h != elegido.handle))
        if errores:
            propio = [] if elegido is None else [elegido.handle]
            raise AtribucionDeProcesoError(_con_cierres("; además, ".join(errores), motor, propio))
        self._reconocido = elegido
        self._handle_abierto = elegido is not None
        return FotoDelJob(encontrado=elegido is not None, motivo=motivo)

    def esperar_salida(self, segundos: float) -> int | None:
        """El código de salida si terminó dentro de ``segundos``; ``None`` si sigue vivo.

        Lo decide la espera sobre el handle y no el valor: 259 (``STILL_ACTIVE``) también es un código válido.
        """
        reconocido = self._exigir_reconocido()
        if self._codigo is not None:
            return self._codigo
        if not self._handle_abierto:
            raise AtribucionDeProcesoError(f"el handle de {self._ejecutable.name} ya se cerró sin conocer su salida")
        motor = self._motor()
        try:
            if not motor.espera_su_fin(reconocido.handle, max(0, round(segundos * 1000))):
                return None
            self._codigo = motor.codigo_de_salida(reconocido.handle)
        except Exception as exc:
            raise AtribucionDeProcesoError(f"no se pudo leer la salida de {self._ejecutable.name}: {exc}") from exc
        return self._codigo

    def cerrar(self) -> None:
        """Suelta el handle. Un cierre fallido se informa una vez y no se reintenta: el valor pudo reciclarse."""
        if self._reconocido is None or not self._handle_abierto:
            return
        self._handle_abierto = False
        errores = _cerrar_todos(self._motor(), [self._reconocido.handle])
        if errores:
            raise AtribucionDeProcesoError("; además, ".join(errores))

    def _mirar(self, motor: ApiDeProcesosDelJob, abiertos: list[int]) -> tuple[list[_Reconocido], str]:
        """Los procesos del ejecutable y, si a algún miembro no se lo pudo leer, por qué.

        Todo handle que se abre queda anotado en ``abiertos`` antes de usarse: quien llama los cierra pase lo que pase.
        """
        job = motor.abrir_job(self._nombre_del_job)
        abiertos.append(job)
        if not motor.proceso_actual_en_job(job):
            raise AtribucionDeProcesoError("el worker ya no pertenece al Job de este launch")
        candidatos: list[_Reconocido] = []
        motivo = ""
        for pid in motor.pids_del_job(job):
            if pid == self._pid_del_worker:
                continue
            try:
                candidato = self._leer_miembro(motor, job, pid, abiertos)
            except (JobIdentityError, OSError) as exc:
                motivo = f"no se pudo leer al miembro {pid} del Job: {exc}"
                continue
            if candidato is not None:
                candidatos.append(candidato)
        return candidatos, motivo

    def _leer_miembro(self, motor: ApiDeProcesosDelJob, job: int, pid: int, abiertos: list[int]) -> _Reconocido | None:
        handle = motor.abrir_proceso(pid)
        if handle is None:
            return None  # terminó entre la lista y la apertura
        abiertos.append(handle)
        if not motor.proceso_en_job(handle, job) or not self._es_el_ejecutable(motor.imagen(handle)):
            return None
        return _Reconocido(handle=handle, pid=pid, create_time=motor.creado_en(handle))

    def _es_el_ejecutable(self, imagen: str) -> bool:
        ruta = pathlib.Path(imagen)
        if ruta.name.casefold() != self._ejecutable.name.casefold():
            return False
        if ruta.resolve(strict=True) != self._ejecutable:
            raise AtribucionDeProcesoError(
                f"{self._ejecutable.name} corre en el Job desde otra carpeta: no es el ejecutable del manifiesto"
            )
        return True

    def _exigir_reconocido(self) -> _Reconocido:
        if self._reconocido is None:
            raise AtribucionDeProcesoError(f"todavía no se reconoció a {self._ejecutable.name} en el Job")
        return self._reconocido

    def _motor(self) -> ApiDeProcesosDelJob:
        if self._api is None:
            self._api = _api_por_defecto()
        return self._api


def _cerrar_todos(motor: ApiDeProcesosDelJob, handles: Iterable[int]) -> list[str]:
    """Un intento de cierre por handle; un fallo no salva a los demás y se devuelve para que se vea."""
    errores: list[str] = []
    for handle in handles:
        try:
            motor.cerrar(handle)
        except Exception as exc:  # noqa: BLE001 - se junta con los otros cierres y lo informa quien llama
            errores.append(f"no se pudo cerrar un handle: {exc}")
    return errores


def _con_cierres(causa: str, motor: ApiDeProcesosDelJob, handles: Iterable[int]) -> str:
    return "; además, ".join([causa, *_cerrar_todos(motor, handles)])


# ---------------------------------------------------------------------------
# Implementación real (Windows)
# ---------------------------------------------------------------------------


def _api_por_defecto() -> ApiDeProcesosDelJob:
    if sys.platform != "win32":
        raise AtribucionDeProcesoError("reconocer un proceso dentro del Job requiere Windows")
    try:
        return _ApiWin32DeProcesos(_abrir_motor(None))
    except Exception as exc:
        raise AtribucionDeProcesoError(f"no se pudo preparar la API de procesos de Windows: {exc}") from exc


class _ApiWin32DeProcesos:
    """``kernel32`` real. Abrir y cerrar el Job se delega en el único motor que sabe hacerlo (sólo consulta)."""

    def __init__(self, jobs: ApiDeJobs) -> None:
        from ctypes import wintypes

        k32 = _ctypes_win.WinDLL("kernel32", use_last_error=True)
        k32.QueryInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.QueryInformationJobObject.restype = wintypes.BOOL
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
        k32.IsProcessInJob.restype = wintypes.BOOL
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
        k32.GetProcessTimes.restype = wintypes.BOOL
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        self._k32 = k32
        self._wintypes = wintypes
        self._jobs = jobs

    def _fallo(self, llamada: str) -> JobIdentityError:
        return JobIdentityError(f"{llamada} falló (GetLastError={_ctypes_win.get_last_error()})")

    def abrir_job(self, nombre: str) -> int:
        return self._jobs.abrir_job(nombre)

    def proceso_actual_en_job(self, job: int) -> bool:
        return self._jobs.proceso_actual_en_job(job)

    def cerrar(self, handle: int) -> None:
        self._jobs.cerrar(handle)

    def pids_del_job(self, job: int) -> tuple[int, ...]:
        capacidad = _MIEMBROS_POR_CONSULTA
        while capacidad <= _TOPE_DE_MIEMBROS:
            lista = _lista_de_procesos(capacidad)()
            devueltos = self._wintypes.DWORD(0)
            if self._k32.QueryInformationJobObject(
                job,
                _JOB_OBJECT_BASIC_PROCESS_ID_LIST,
                ctypes.byref(lista),
                ctypes.sizeof(lista),
                ctypes.byref(devueltos),
            ):
                if lista.en_lista >= lista.asignados:
                    return tuple(int(pid) for pid in lista.pids[: lista.en_lista])
            elif _ctypes_win.get_last_error() != _ERROR_MORE_DATA:
                raise self._fallo("QueryInformationJobObject(BasicProcessIdList)")
            capacidad *= 2
        raise JobIdentityError(f"el Job tiene más de {_TOPE_DE_MIEMBROS} procesos: no se puede leer la lista entera")

    def abrir_proceso(self, pid: int) -> int | None:
        handle = self._k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE, False, pid)
        if handle:
            return int(handle)
        if _ctypes_win.get_last_error() == _ERROR_INVALID_PARAMETER:
            return None  # ya no existe un proceso con ese PID
        raise self._fallo("OpenProcess")

    def proceso_en_job(self, proceso: int, job: int) -> bool:
        if not job:
            raise JobIdentityError("handle de Job nulo: IsProcessInJob(NULL) no prueba identidad")
        resultado = self._wintypes.BOOL(0)
        if not self._k32.IsProcessInJob(proceso, job, ctypes.byref(resultado)):
            raise self._fallo("IsProcessInJob")
        return bool(resultado.value)

    def imagen(self, proceso: int) -> str:
        largo = self._wintypes.DWORD(_LARGO_MAXIMO_DE_RUTA)
        ruta = ctypes.create_unicode_buffer(_LARGO_MAXIMO_DE_RUTA)
        if not self._k32.QueryFullProcessImageNameW(proceso, 0, ruta, ctypes.byref(largo)):
            raise self._fallo("QueryFullProcessImageNameW")
        return ruta.value

    def creado_en(self, proceso: int) -> float:
        creado, salida, kernel, usuario = (self._wintypes.FILETIME() for _ in range(4))
        if not self._k32.GetProcessTimes(
            proceso, ctypes.byref(creado), ctypes.byref(salida), ctypes.byref(kernel), ctypes.byref(usuario)
        ):
            raise self._fallo("GetProcessTimes")
        intervalos = (creado.dwHighDateTime << 32) + creado.dwLowDateTime - _EPOCA_UNIX_EN_FILETIME
        # Primero a ``float`` y después la división, como ``psutil``: dividir enteros redondea distinto en el último bit.
        return float(intervalos) / _INTERVALOS_POR_SEGUNDO

    def espera_su_fin(self, proceso: int, milisegundos: int) -> bool:
        resultado = self._k32.WaitForSingleObject(proceso, milisegundos)
        if resultado not in (_WAIT_OBJECT_0, _WAIT_TIMEOUT):
            raise self._fallo("WaitForSingleObject")
        return bool(resultado == _WAIT_OBJECT_0)

    def codigo_de_salida(self, proceso: int) -> int:
        codigo = self._wintypes.DWORD(0)
        if not self._k32.GetExitCodeProcess(proceso, ctypes.byref(codigo)):
            raise self._fallo("GetExitCodeProcess")
        return int(codigo.value)


def _lista_de_procesos(capacidad: int) -> Any:
    from ctypes import wintypes

    class _ListaDeProcesos(ctypes.Structure):
        _fields_ = [
            ("asignados", wintypes.DWORD),
            ("en_lista", wintypes.DWORD),
            ("pids", ctypes.c_size_t * capacidad),
        ]

    return _ListaDeProcesos
