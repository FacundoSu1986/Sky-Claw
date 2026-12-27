"""Smoke de arranque del ejecutable PyInstaller, apto para CI de Windows.

El test ejecuta ``SkyClawApp.exe --help`` con perfil, config, logs y temporales
acotados a un directorio descartable. No requiere Skyrim, MO2, credenciales ni
ninguna herramienta de modding instalada.
"""

from __future__ import annotations

import argparse
import locale
import math
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from contextlib import ExitStack
from typing import Any, Final

DEFAULT_TIMEOUT_SECONDS: Final[float] = 60.0
_DIAGNOSTIC_LIMIT: Final[int] = 4_000
_PROCESS_REAP_TIMEOUT_SECONDS: Final[float] = 2.0
_SIGNAL_KILL: Final[int] = int(getattr(signal, "SIGKILL", signal.SIGTERM))
_SENSITIVE_ENV_MARKERS: Final[tuple[str, ...]] = (
    "ACCESS_KEY",
    "API_KEY",
    "CREDENTIAL",
    "PASSWORD",
    "PRIVATE_KEY",
    "SECRET",
    "TOKEN",
)


class FrozenExecutableSmokeError(RuntimeError):
    """El ejecutable empaquetado no superó la prueba de arranque."""

    def __init__(self, message: str, *, cleanup_warning: str | None = None) -> None:
        super().__init__(message)
        self.cleanup_warning = cleanup_warning


class _ProcessTimeoutError(RuntimeError):
    """Timeout tras intentar terminar el árbol del proceso lanzado."""

    def __init__(self, *, cleanup_warning: str | None = None) -> None:
        super().__init__("El proceso superó el timeout configurado.")
        self.cleanup_warning = cleanup_warning


def _variable_es_sensible(nombre: str) -> bool:
    nombre_normalizado = nombre.upper()
    return (
        nombre_normalizado.startswith(("SKY_CLAW_", "SKYCLAW_"))
        or nombre_normalizado
        in {
            "PYTHONHOME",
            "PYTHONPATH",
            "PYTHONSTARTUP",
            "DOCKER_AUTH_CONFIG",
            "SSH_AUTH_SOCK",
        }
        or any(marca in nombre_normalizado for marca in _SENSITIVE_ENV_MARKERS)
    )


def _construir_entorno_aislado(perfil: pathlib.Path, temporal: pathlib.Path) -> dict[str, str]:
    """Conserva el entorno de Windows y descarta config y secretos heredados."""
    entorno = {nombre: valor for nombre, valor in os.environ.items() if not _variable_es_sensible(nombre)}
    appdata = perfil / "AppData" / "Roaming"
    local_appdata = perfil / "AppData" / "Local"
    for directorio in (perfil, appdata, local_appdata, temporal):
        directorio.mkdir(parents=True, exist_ok=True)

    entorno.update(
        {
            "HOME": str(perfil),
            "USERPROFILE": str(perfil),
            "APPDATA": str(appdata),
            "LOCALAPPDATA": str(local_appdata),
            "TEMP": str(temporal),
            "TMP": str(temporal),
            "TMPDIR": str(temporal),
            # Hasta --help construye Config. El llavero pertenece a la cuenta y
            # sigue disponible aunque se reemplacen HOME y USERPROFILE.
            "SKYCLAW_ISOLATED": "1",
            "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
        }
    )
    return entorno


def _decodificar_salida(contenido: bytes) -> str:
    """Decodifica UTF-8 y hace fallback a la página local de Windows/CP1252."""
    codificaciones = ["utf-8", locale.getpreferredencoding(do_setlocale=False), "cp1252"]
    visitadas: set[str] = set()
    for codificacion in codificaciones:
        if not codificacion or codificacion.lower() in visitadas:
            continue
        visitadas.add(codificacion.lower())
        try:
            return contenido.decode(codificacion)
        except (LookupError, UnicodeDecodeError):
            continue
    return contenido.decode("utf-8", errors="replace")


def _leer_final(ruta: pathlib.Path, limite: int = _DIAGNOSTIC_LIMIT) -> bytes:
    try:
        with ruta.open("rb") as archivo:
            archivo.seek(0, os.SEEK_END)
            tamano = archivo.tell()
            archivo.seek(max(0, tamano - limite), os.SEEK_SET)
            return archivo.read(limite)
    except OSError:
        return b""


def _recortar_evidencia(texto: str) -> str:
    texto = texto.strip()
    if len(texto) > _DIAGNOSTIC_LIMIT:
        return f"…\n{texto[-_DIAGNOSTIC_LIMIT:]}"
    return texto


def _leer_crash_log(ruta: pathlib.Path) -> str:
    return _recortar_evidencia(_decodificar_salida(_leer_final(ruta)))


def _formatear_evidencia(
    stdout: str,
    stderr: str,
    crash_log: pathlib.Path,
) -> str:
    secciones: list[str] = []
    for nombre, contenido in (("stderr", stderr), ("stdout", stdout)):
        evidencia = _recortar_evidencia(contenido)
        if evidencia:
            secciones.append(f"{nombre}:\n{evidencia}")
    log = _leer_crash_log(crash_log)
    if log:
        secciones.append(f"crash.log:\n{log}")
    return "\n\n".join(secciones)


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

    def _kernel_smoke() -> ct.WinDLL:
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
            if not _esperar_cierre(api, job, proceso, _PROCESS_REAP_TIMEOUT_SECONDS):
                return "no se acreditó el vaciado del Job del smoke"
        except OSError as exc:
            return f"error al vaciar el Job del smoke: {exc}"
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
            raise OSError("el smoke exige una ruta absoluta y argumentos válidos")
        if any(not k or "=" in k or "\0" in k or "\0" in v for k, v in env.items()):
            raise OSError("entorno inválido para el smoke")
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
        comando: Sequence[str], cwd: pathlib.Path, env: dict[str, str], timeout_s: float, salida: int, error: int
    ) -> int:
        """Job exclusivo desde creación. Sin permiso de breakaway ni segunda vía de lanzamiento."""
        api = _kernel_smoke()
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
            proc = _crear_suspendido(api, job, comando, cwd, env, salida, error, recursos)
            dentro = wt.BOOL()
            _comprobar_win32(api.IsProcessInJob(proc.process, job, ct.byref(dentro)))
            cuentas = _cuentas(api, job)
            if not dentro.value or cuentas.activos != 1 or cuentas.total != 1:
                raise OSError("la raíz del smoke no pertenece al Job exclusivo")
            if api.ResumeThread(proc.thread) != 1:
                raise OSError("no se pudo reanudar la raíz del smoke")
            if not _esperar_cierre(api, job, proc.process, timeout_s):
                raise _ProcessTimeoutError(cleanup_warning=_cerrar_job(api, job, proc.process))
            codigo = wt.DWORD()
            _comprobar_win32(api.GetExitCodeProcess(proc.process, ct.byref(codigo)))
            return int(codigo.value)


def _terminar_grupo_posix(proceso: subprocess.Popen[bytes]) -> str | None:
    advertencias: list[str] = []
    kill_group = getattr(os, "killpg", None)
    if kill_group is None:
        advertencias.append("os.killpg no está disponible para terminar el grupo de procesos")
    else:
        try:
            kill_group(proceso.pid, _SIGNAL_KILL)
        except ProcessLookupError:
            pass
        except OSError as exc:
            advertencias.append(f"no se pudo terminar el grupo de procesos: {exc}")

    if advertencias:
        try:
            proceso.kill()
        except OSError as kill_exc:
            advertencias.append(f"tampoco se pudo terminar el proceso padre: {kill_exc}")

    try:
        proceso.wait(timeout=_PROCESS_REAP_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        advertencias.append("el proceso padre no terminó dentro del plazo de recolección")
        try:
            proceso.kill()
        except OSError as exc:
            advertencias.append(f"no se pudo forzar el cierre del proceso padre: {exc}")
        try:
            proceso.wait(timeout=_PROCESS_REAP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            advertencias.append("el proceso padre siguió activo tras el cierre forzado")

    return "; ".join(advertencias) or None


def _ejecutar_proceso(
    comando: Sequence[str],
    *,
    cwd: pathlib.Path,
    env: dict[str, str],
    timeout_s: float,
    stdout_path: pathlib.Path,
    stderr_path: pathlib.Path,
) -> int:
    proceso: subprocess.Popen[bytes] | None = None
    limpieza_intentada = False
    with stdout_path.open("wb") as stdout_file, stderr_path.open("wb") as stderr_file:
        if sys.platform == "win32":
            return _ejecutar_windows(comando, cwd, env, timeout_s, stdout_file.fileno(), stderr_file.fileno())
        try:
            proceso = subprocess.Popen(
                list(comando),
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stdout_file,
                stderr=stderr_file,
                close_fds=True,
                shell=False,
                start_new_session=True,
            )
            try:
                return proceso.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired as exc:
                limpieza_intentada = True
                advertencia = _terminar_grupo_posix(proceso)
                raise _ProcessTimeoutError(cleanup_warning=advertencia) from exc
        finally:
            if proceso is not None and proceso.poll() is None and not limpieza_intentada:
                _terminar_grupo_posix(proceso)


def _run_smoke_command(
    comando: Sequence[str],
    *,
    cwd: pathlib.Path,
    env: dict[str, str],
    timeout_s: float,
    stdout_path: pathlib.Path,
    stderr_path: pathlib.Path,
    crash_log: pathlib.Path,
) -> None:
    try:
        returncode = _ejecutar_proceso(
            comando,
            cwd=cwd,
            env=env,
            timeout_s=timeout_s,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
        )
    except _ProcessTimeoutError as exc:
        evidencia = _formatear_evidencia(
            _decodificar_salida(_leer_final(stdout_path)),
            _decodificar_salida(_leer_final(stderr_path)),
            crash_log,
        )
        detalle = f"\n\n{evidencia}" if evidencia else ""
        cleanup_warning = exc.cleanup_warning
        limpieza = f"\nAdvertencia de cleanup: {cleanup_warning}" if cleanup_warning else ""
        raise FrozenExecutableSmokeError(
            f"El arranque del ejecutable superó el timeout de {timeout_s:g} s.{detalle}{limpieza}",
            cleanup_warning=cleanup_warning,
        ) from exc
    except OSError as exc:
        raise FrozenExecutableSmokeError(f"No se pudo iniciar el ejecutable empaquetado: {exc}") from exc

    if returncode != 0:
        evidencia = _formatear_evidencia(
            _decodificar_salida(_leer_final(stdout_path)),
            _decodificar_salida(_leer_final(stderr_path)),
            crash_log,
        )
        detalle = f"\n\n{evidencia}" if evidencia else ""
        raise FrozenExecutableSmokeError(f"El ejecutable empaquetado terminó con código {returncode}.{detalle}")


def smoke_frozen_executable(
    executable: pathlib.Path,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_SECONDS,
) -> None:
    """Arranca el binario congelado en un perfil temporal y falla si no inicia.

    ``--help`` fuerza el bootstrap del bundle y del parser sin iniciar la GUI,
    abrir servicios de red o realizar operaciones sobre MO2/Skyrim.
    """
    _probar_ejecutable(executable, "--help", timeout_s)


def _probar_ejecutable(executable: pathlib.Path, argumento: str, timeout_s: float) -> None:
    """Cada invocación recibe su propio perfil, Job, plazo y diagnóstico."""
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise FrozenExecutableSmokeError("El timeout debe ser finito y mayor que cero.")

    ruta_ejecutable = pathlib.Path(executable)
    try:
        ruta_ejecutable = ruta_ejecutable.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise FrozenExecutableSmokeError(f"El ejecutable no existe o no se puede resolver: {ruta_ejecutable}") from exc
    if not ruta_ejecutable.is_file():
        raise FrozenExecutableSmokeError(f"La ruta no apunta a un ejecutable: {ruta_ejecutable}")

    with tempfile.TemporaryDirectory(prefix="skyclaw-frozen-smoke-", ignore_cleanup_errors=True) as directorio_temporal:
        raiz_temporal = pathlib.Path(directorio_temporal)
        perfil = raiz_temporal / "perfil"
        temporal = raiz_temporal / "temp"
        entorno = _construir_entorno_aislado(perfil, temporal)
        crash_log = perfil / ".sky_claw" / "logs" / "crash.log"
        comando = [str(ruta_ejecutable), argumento]
        _run_smoke_command(
            comando,
            cwd=raiz_temporal,
            env=entorno,
            timeout_s=timeout_s,
            stdout_path=raiz_temporal / "stdout.bin",
            stderr_path=raiz_temporal / "stderr.bin",
            crash_log=crash_log,
        )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Smoke de arranque de Sky-Claw empaquetado.")
    parser.add_argument("executable", type=pathlib.Path, help="Ruta al ejecutable generado por PyInstaller.")
    parser.add_argument(
        "--profile", choices=("base", "native-parallax"), default=os.environ.get("SKYCLAW_SMOKE_PROFILE", "base")
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"Tiempo máximo de arranque en segundos (default: {DEFAULT_TIMEOUT_SECONDS:g}).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.profile not in ("base", "native-parallax"):
            raise FrozenExecutableSmokeError("Perfil de prueba desconocido.")
        smoke_frozen_executable(args.executable, timeout_s=args.timeout)
        if args.profile == "native-parallax":
            _probar_ejecutable(args.executable, "--smoke-native-parallax", args.timeout)
    except FrozenExecutableSmokeError as exc:
        print(f"Smoke del ejecutable congelado falló: {exc}", file=sys.stderr)
        return 1

    print(f"Smoke del ejecutable congelado aprobado: {args.executable}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
