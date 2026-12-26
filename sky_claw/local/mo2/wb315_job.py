"""Supervisión de la copia materializada, sin arrancar el auxiliar desde MO2.

Mismo contrato de creación que scripts/smoke_frozen_executable.py. El Job
es privado y sin nombre. El mismo handle acredita creación y vaciado. Un
error impide la entrega aunque haya aparecido un ESP en la carpeta temporal.
"""

from __future__ import annotations

import math
import os
import pathlib
import subprocess
import sys
import time
from collections.abc import Sequence
from contextlib import ExitStack
from typing import Any

from sky_claw.local.mo2.wrye_bash_contract import same_json


def exigir_salida(recibo: dict[str, Any], run_id: str) -> None:
    total = recibo.get("total")
    if (
        type(total) is not int
        or total < 1
        or not same_json(
            recibo,
            {
                "run": run_id,
                "inicio": "al_crear",
                "pertenencia": True,
                "raices": 1,
                "activos": 0,
                "total": total,
                "exit_code": 0,
                "espera": True,
                "cierre_natural": True,
            },
        )
    ):
        raise ValueError("falta demostrar la salida normal del Job exclusivo de WB")


def ejecutar(comando: Sequence[str], destino: pathlib.Path, entorno: dict[str, str], run_id: str) -> dict[str, Any]:
    if sys.platform != "win32":
        raise OSError("la copia de WB315 requiere un Job de Windows")
    with (destino / "motor.log").open("xb") as salida, (destino / "motor.err").open("xb") as error:
        recibo = _ejecutar_windows(comando, destino, entorno, 240.0, salida.fileno(), error.fileno(), run_id)
    exigir_salida(recibo, run_id)
    return recibo


if sys.platform == "win32":
    import ctypes as ct
    import msvcrt
    from ctypes import wintypes as wt

    _ATTRIBUTE_HANDLE_LIST = 0x00020002
    _ATTRIBUTE_JOB_LIST = 0x0002000D
    _KILL_ON_JOB_CLOSE = 0x2000
    _JOB_ACCOUNTING = 1
    _JOB_EXTENDED_LIMIT = 9
    _CREATE_SUSPENDED = 0x00000004
    _CREATE_UNICODE_ENVIRONMENT = 0x00000400
    _EXTENDED_STARTUPINFO_PRESENT = 0x00080000
    _STARTF_USESTDHANDLES = 0x00000100

    class _StartupInfoEx(ct.Structure):
        # STARTUPINFOEXW. Se omiten las opciones de ventana.
        _fields_ = [
            ("cb", wt.DWORD),
            ("lpReserved", wt.LPWSTR),
            ("lpDesktop", wt.LPWSTR),
            ("lpTitle", wt.LPWSTR),
            ("geometria", wt.DWORD * 7),
            ("dwFlags", wt.DWORD),
            ("wShowWindow", wt.WORD),
            ("cbReserved2", wt.WORD),
            ("lpReserved2", ct.c_void_p),
            ("hStdInput", wt.HANDLE),
            ("hStdOutput", wt.HANDLE),
            ("hStdError", wt.HANDLE),
            ("lpAttributeList", ct.c_void_p),
        ]

    class _ProcessInfo(ct.Structure):
        _fields_ = [("process", wt.HANDLE), ("thread", wt.HANDLE), ("_ids", wt.DWORD * 2)]

    class _JobLimits(ct.Structure):
        _fields_ = [
            ("tiempos", ct.c_int64 * 2),
            ("flags", wt.DWORD),
            ("minimo", ct.c_size_t),
            ("maximo", ct.c_size_t),
            ("procesos", wt.DWORD),
            ("afinidad", ct.c_size_t),
            ("prioridad", wt.DWORD),
            ("clase", wt.DWORD),
            ("io", ct.c_uint64 * 6),
            ("memoria", ct.c_size_t * 4),
        ]

    class _JobAccounting(ct.Structure):
        _fields_ = [
            ("tiempos", ct.c_int64 * 4),
            ("fallos", wt.DWORD),
            ("total", wt.DWORD),
            ("activos", wt.DWORD),
            ("terminados", wt.DWORD),
        ]

    def _api_job() -> ct.WinDLL:
        api = ct.WinDLL("kernel32.dll", use_last_error=True)
        h, d, v, s, b = wt.HANDLE, wt.DWORD, ct.c_void_p, ct.c_size_t, wt.BOOL
        firmas: dict[str, tuple[Any, ...]] = {
            "CreateJobObjectW": (h, v, wt.LPCWSTR),
            "SetInformationJobObject": (b, h, d, v, d),
            "QueryInformationJobObject": (b, h, d, v, d, v),
            "InitializeProcThreadAttributeList": (b, v, d, d, v),
            "UpdateProcThreadAttribute": (b, v, d, s, v, s, v, v),
            "DeleteProcThreadAttributeList": (None, v),
            "CreateProcessW": (b, wt.LPCWSTR, wt.LPWSTR, v, v, b, d, v, wt.LPCWSTR, v, v),
            "IsProcessInJob": (b, h, h, v),
            "ResumeThread": (d, h),
            "WaitForSingleObject": (d, h, d),
            "GetExitCodeProcess": (b, h, v),
            "TerminateJobObject": (b, h, d),
            "CloseHandle": (b, h),
        }
        for nombre, (tipo, *argumentos) in firmas.items():
            funcion = getattr(api, nombre)
            funcion.restype = tipo
            funcion.argtypes = argumentos
        return api

    def _comprobar_win32(resultado: object) -> None:
        if not resultado:
            raise ct.WinError(ct.get_last_error())

    def _cuentas(api: ct.WinDLL, job: int) -> _JobAccounting:
        datos = _JobAccounting()
        _comprobar_win32(api.QueryInformationJobObject(job, _JOB_ACCOUNTING, ct.byref(datos), ct.sizeof(datos), None))
        return datos

    def _esperar_cierre(api: ct.WinDLL, job: int, proceso: int, plazo: float) -> bool:
        """La salida de la raíz sólo habilita la espera del último descendiente."""
        limite = time.monotonic() + plazo
        while True:
            restante = max(0.0, limite - time.monotonic())
            espera = api.WaitForSingleObject(proceso, math.ceil(min(restante, 60) * 1000))
            if espera == 0:
                if _cuentas(api, job).activos == 0:
                    return True
                time.sleep(min(0.01, restante))
            elif espera != 258:  # WAIT_TIMEOUT
                raise ct.WinError(ct.get_last_error())
            if time.monotonic() >= limite:
                return False

    def _cerrar_job(api: ct.WinDLL, job: int, proceso: int) -> str | None:
        try:
            _comprobar_win32(api.TerminateJobObject(job, 1))
            if not _esperar_cierre(api, job, proceso, 10.0):
                return "no se acreditó el vaciado del Job de WB"
        except OSError as exc:
            return f"error al vaciar el Job de WB: {exc}"
        return None

    def _crear_suspendido(
        api: ct.WinDLL,
        job: int,
        comando: Sequence[str],
        cwd: pathlib.Path,
        env: dict[str, str],
        salida: int,
        error: int,
        recursos: ExitStack,
    ) -> _ProcessInfo:
        """Asocia el Job al crear la raíz. Sólo los tres descriptores de E/S son heredables."""
        imagen = comando[0]
        if not pathlib.Path(imagen).is_absolute() or any("\0" in s for s in comando):
            raise OSError("WB exige una ruta absoluta y argumentos válidos")
        if any(not k or "=" in k or "\0" in k or "\0" in v for k, v in env.items()):
            raise OSError("entorno inválido para WB")
        bloque = ct.create_unicode_buffer(
            "\0".join(f"{k}={v}" for k, v in sorted(env.items(), key=lambda p: p[0].upper())) + "\0"
        )
        linea = subprocess.list2cmdline(comando)
        sys.audit("subprocess.Popen", imagen, linea, cwd, env)
        memoria = ct.c_size_t()
        if (
            api.InitializeProcThreadAttributeList(None, 2, 0, ct.byref(memoria))
            or ct.get_last_error() != 122
            or not memoria.value
        ):
            raise OSError("no se pudo dimensionar la lista de atributos")
        atributos = ct.create_string_buffer(memoria.value)
        with ExitStack() as temporal:
            entrada = temporal.enter_context(open(os.devnull, "rb"))
            heredados = (wt.HANDLE * 3)()
            for i, fd in enumerate((entrada.fileno(), salida, error)):
                dup = os.dup(fd)
                temporal.callback(os.close, dup)
                os.set_inheritable(dup, True)
                heredados[i] = msvcrt.get_osfhandle(dup)
            lista = (wt.HANDLE * 1)(job)
            _comprobar_win32(api.InitializeProcThreadAttributeList(atributos, 2, 0, ct.byref(memoria)))
            temporal.callback(api.DeleteProcThreadAttributeList, atributos)
            for clave, datos in ((_ATTRIBUTE_JOB_LIST, lista), (_ATTRIBUTE_HANDLE_LIST, heredados)):
                _comprobar_win32(
                    api.UpdateProcThreadAttribute(atributos, 0, clave, datos, ct.sizeof(datos), None, None)
                )
            inicio = _StartupInfoEx()
            inicio.cb = ct.sizeof(inicio)
            inicio.dwFlags = _STARTF_USESTDHANDLES
            inicio.hStdInput, inicio.hStdOutput, inicio.hStdError = heredados
            inicio.lpAttributeList = ct.addressof(atributos)
            flags = (
                subprocess.CREATE_NO_WINDOW
                | _CREATE_SUSPENDED
                | _CREATE_UNICODE_ENVIRONMENT
                | _EXTENDED_STARTUPINFO_PRESENT
            )
            proc = _ProcessInfo()
            _comprobar_win32(
                api.CreateProcessW(
                    imagen,
                    ct.create_unicode_buffer(linea),
                    None,
                    None,
                    True,
                    flags,
                    bloque,
                    str(cwd),
                    ct.byref(inicio),
                    ct.byref(proc),
                )
            )
            recursos.callback(_cerrar_handle, api, proc.process)
            recursos.callback(_cerrar_handle, api, proc.thread)
        return proc

    def _cerrar_handle(api: ct.WinDLL, handle: int) -> None:
        _comprobar_win32(api.CloseHandle(handle))

    def _ejecutar_windows(
        comando: Sequence[str],
        cwd: pathlib.Path,
        env: dict[str, str],
        timeout_s: float,
        salida: int,
        error: int,
        run_id: str,
    ) -> dict[str, Any]:
        """Job exclusivo desde creación. Sin permiso de breakaway ni segunda vía de lanzamiento."""
        api = _api_job()
        with ExitStack() as recursos:
            job = api.CreateJobObjectW(None, None)
            _comprobar_win32(job)
            recursos.callback(_cerrar_handle, api, job)
            limites = _JobLimits()
            limites.flags = _KILL_ON_JOB_CLOSE
            _comprobar_win32(
                api.SetInformationJobObject(job, _JOB_EXTENDED_LIMIT, ct.byref(limites), ct.sizeof(limites))
            )
            efectivos = _JobLimits()
            _comprobar_win32(
                api.QueryInformationJobObject(job, _JOB_EXTENDED_LIMIT, ct.byref(efectivos), ct.sizeof(efectivos), None)
            )
            if efectivos.flags != _KILL_ON_JOB_CLOSE:
                raise OSError("contención de Job incompatible")
            from sky_claw.local.mo2.wb315_candidate_lab import external_dll_search

            with external_dll_search():
                proc = _crear_suspendido(api, job, comando, cwd, env, salida, error, recursos)
            dentro = wt.BOOL()
            _comprobar_win32(api.IsProcessInJob(proc.process, job, ct.byref(dentro)))
            cuentas = _cuentas(api, job)
            if not dentro.value or cuentas.activos != 1 or cuentas.total != 1:
                raise OSError("la raíz de WB no pertenece al Job exclusivo")
            if api.ResumeThread(proc.thread) != 1:
                raise OSError("no se pudo reanudar la raíz de WB")
            if not _esperar_cierre(api, job, proc.process, timeout_s):
                detalle = _cerrar_job(api, job, proc.process)
                raise TimeoutError(detalle or "WB agotó el plazo en la copia aislada")
            codigo = wt.DWORD()
            _comprobar_win32(api.GetExitCodeProcess(proc.process, ct.byref(codigo)))
            final = _cuentas(api, job)
            return {
                "run": run_id,
                "inicio": "al_crear",
                "pertenencia": bool(dentro.value),
                "raices": cuentas.total,
                "activos": final.activos,
                "total": final.total,
                "exit_code": int(codigo.value),
                "espera": True,
                "cierre_natural": final.terminados == 0,
            }
