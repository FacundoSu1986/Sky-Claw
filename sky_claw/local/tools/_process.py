"""Unified external-process execution helpers (M-1).

Consolidates the subprocess pattern that was duplicated across the local tool
runners (BodySlide, Pandora, Wrye Bash, xEdit, Synthesis): spawn via
``asyncio.create_subprocess_exec``, capture stdout/stderr under a bounded
timeout, and guarantee that no orphaned OS process survives a timeout,
cancellation, or error.

Design notes
------------
- ``kill_and_reap`` suppresses ONLY ``TimeoutError`` during the reap; a shutdown
  ``CancelledError`` raised while reaping must propagate (the process is already
  killed), matching the canonical ``app.core.windows_interop._kill_and_reap``.
- This module lives in the ``local`` layer so the local runners share one copy
  without importing it from ``app`` (layering: ``local`` may depend on
  ``app``, not the reverse — so the app layer keeps its own
  equivalent).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import ntpath
import subprocess
import sys
from collections.abc import Callable, Mapping
from typing import Any

from sky_claw.cierre_de_proceso import ProcesoParaCierre, cierre_delegado

logger = logging.getLogger("SkyClaw.Process")

#: Windows ``CREATE_NO_WINDOW`` — suppress console popups for GUI tools.
_CREATE_NO_WINDOW = 0x08000000

#: Windows ``CREATE_SUSPENDED``: el hijo nace en pausa y no ejecuta nada hasta que se lo reanude.
_CREATE_SUSPENDED = 0x00000004

#: Default grace period (seconds) to reap a killed process before giving up.
_REAP_TIMEOUT = 3.0

#: Timeout corto para ``taskkill`` — best-effort, no debe bloquear el cleanup.
_TASKKILL_TIMEOUT = 5.0

#: Bloque máximo de lectura por iteración cuando ``max_output_bytes`` está activo.
_TAMANO_BLOQUE_LECTURA = 65536


class IncompleteOutputError(OSError):
    """El proceso cerró stdout a mitad de una línea del protocolo."""


class OutputLimitExceededError(OSError):
    """La salida combinada de stdout y stderr excedió ``max_output_bytes``."""


def _kill_tree_windows(pid: int) -> None:
    """Best-effort: mata el ÁRBOL de procesos en Windows vía ``taskkill /T``.

    ``proc.kill()`` solo termina el hijo directo, dejando huérfanos a los nietos
    (DynDOLOD lanza TexGen; xEdit puede lanzar procesos auxiliares). ``taskkill
    /F /T /PID`` termina el árbol completo a partir del PID raíz.

    Best-effort por diseño: cualquier fallo (proceso ya muerto, ``taskkill``
    ausente) se ignora — la garantía dura sigue siendo ``proc.kill()`` + reap.
    El ``timeout`` acotado evita que un ``taskkill`` colgado (AV, PID en estado
    raro) bloquee indefinidamente el flujo de cleanup, aun corriendo en thread.
    """
    # Los PID Win32 son DWORD positivos; bool es int en Python, pero no un PID.
    if type(pid) is not int or not 0 < pid <= 0xFFFFFFFF:
        return
    import ctypes
    from ctypes import wintypes

    try:
        # PATH, cwd y SystemRoot pueden ser controlados por el caller. La API
        # del sistema es la única autoridad para elegir el binario de cleanup.
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetSystemDirectoryW.argtypes = [wintypes.LPWSTR, wintypes.UINT]
        kernel.GetSystemDirectoryW.restype = wintypes.UINT
        capacity = 32768
        buffer = ctypes.create_unicode_buffer(capacity)
        length = kernel.GetSystemDirectoryW(buffer, capacity)
        if not 0 < length < capacity or not ntpath.isabs(buffer.value):
            raise OSError("GetSystemDirectoryW no devolvió un directorio absoluto completo")
        executable = ntpath.join(buffer.value, "taskkill.exe")
        subprocess.run(
            [executable, "/F", "/T", "/PID", str(pid)],
            check=False,
            capture_output=True,
            creationflags=_CREATE_NO_WINDOW,
            timeout=_TASKKILL_TIMEOUT,
        )
    except (OSError, ctypes.ArgumentError, subprocess.SubprocessError) as exc:
        # subprocess.TimeoutExpired es subclase de SubprocessError → cubierto:
        # si taskkill se cuelga, se aborta y seguimos con proc.kill() + reap.
        logger.debug("taskkill best-effort falló/timeout para PID %s: %s", pid, exc)


async def kill_and_reap(
    proc: ProcesoParaCierre | None,
    timeout: float = _REAP_TIMEOUT,
) -> None:
    """Kill *proc* (y su árbol en Windows) y reap para no dejar procesos huérfanos.

    Safe with ``None`` (process never spawned) and tolerant of an already-exited
    process. Suppresses only the reap ``TimeoutError`` — a ``CancelledError``
    raised while reaping propagates (the process is already killed), so shutdown
    cancellation is never swallowed.

    En Windows mata el árbol completo (``taskkill /T``) ANTES del ``proc.kill()``,
    mientras la relación padre-hijo sigue intacta, para no orfanar nietos.
    """
    if proc is None:
        return
    # Un proceso brokered ya está contenido por el worker/Job Object. La
    # abstracción del backend entrega el cancel protocolario; nunca aplicar
    # taskkill al PID del daemon sobre un proceso que vive en otro proceso.
    if cierre_delegado(proc):
        await proc.terminate()
        return
    # Tras la salida, el PID puede haberse reutilizado: recolectar sin tocarlo.
    if proc.returncode is None:
        if sys.platform == "win32" and isinstance(getattr(proc, "pid", None), int):
            await asyncio.to_thread(_kill_tree_windows, proc.pid)
        # taskkill pudo terminar el hijo y actualizar returncode durante el await.
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), timeout=timeout)


async def _capturar_acotado(
    proc: asyncio.subprocess.Process,
    *,
    input_bytes: bytes | None,
    max_output_bytes: int,
    on_stdout_line: Callable[[bytes], bytes | None] | None = None,
) -> tuple[bytes, bytes]:
    """Lee stdout y stderr por bloques acotados y falla si la suma supera ``max_output_bytes``."""
    chunks_out: list[bytes] = []
    chunks_err: list[bytes] = []
    total = 0

    async def _escribir_stdin() -> None:
        if proc.stdin is None:
            return
        try:
            if input_bytes:
                proc.stdin.write(input_bytes)
                await proc.stdin.drain()
            if on_stdout_line is not None:
                # La conversación queda a cargo del lector de stdout.
                return
            proc.stdin.close()
            if hasattr(proc.stdin, "wait_closed"):
                await proc.stdin.wait_closed()
        except (BrokenPipeError, ConnectionResetError):
            # Si el hijo cerró stdin/salió antes, los pipes de salida y returncode informan la causa.
            pass
        finally:
            if on_stdout_line is None:
                with contextlib.suppress(BrokenPipeError, ConnectionResetError, OSError):
                    proc.stdin.close()

    async def _leer(stream: asyncio.StreamReader | None, destino: list[bytes]) -> None:
        nonlocal total
        if stream is None:
            return
        pendiente = bytearray()
        while True:
            restante = max_output_bytes - total
            # Limitar la lectura evita acumular bloques enormes en StreamReader antes de comprobar el tope.
            tamano = max(1, min(_TAMANO_BLOQUE_LECTURA, restante + 1))
            chunk = await stream.read(tamano)
            if not chunk:
                break
            total += len(chunk)
            if total > max_output_bytes:
                raise OutputLimitExceededError(f"la salida del proceso excedió el límite de {max_output_bytes} bytes")
            destino.append(chunk)
            if on_stdout_line is not None and destino is chunks_out and proc.stdin is not None:
                # No usar readline: una respuesta válida puede superar los 64 KiB.
                partes = chunk.split(b"\n")
                pendiente.extend(partes[0])
                for parte in partes[1:]:
                    siguiente = on_stdout_line(bytes(pendiente))
                    pendiente = bytearray(parte)
                    if siguiente is None:
                        proc.stdin.close()
                    elif siguiente:
                        proc.stdin.write(siguiente)
                        await proc.stdin.drain()
        if pendiente.strip():
            raise IncompleteOutputError("respuesta parcial al cerrar el proceso")

    tareas: list[asyncio.Task[Any]] = [
        asyncio.create_task(_leer(proc.stdout, chunks_out)),
        asyncio.create_task(_leer(proc.stderr, chunks_err)),
        asyncio.create_task(proc.wait()),
    ]
    if input_bytes is not None:
        tareas.append(asyncio.create_task(_escribir_stdin()))
    pendientes: set[asyncio.Task[Any]] = set(tareas)
    try:
        while pendientes:
            hechas, pendientes = await asyncio.wait(pendientes, return_when=asyncio.FIRST_EXCEPTION)
            for tarea in hechas:
                exc = tarea.exception()
                if exc is not None:
                    raise exc
    finally:
        for tarea in tareas:
            if not tarea.done():
                tarea.cancel()
        await asyncio.gather(*tareas, return_exceptions=True)
    return b"".join(chunks_out), b"".join(chunks_err)


async def run_capture(
    args: list[str],
    *,
    timeout: float,
    cwd: str | None = None,
    input_bytes: bytes | None = None,
    env: Mapping[str, str] | None = None,
    require_job: bool = False,
    max_output_bytes: int | None = None,
    on_stdout_line: Callable[[bytes], bytes | None] | None = None,
    on_process_started: Callable[[int], None] | None = None,
) -> tuple[bytes, bytes, int]:
    """Run *args* to completion, capturing stdout/stderr under *timeout*.

    On Windows, ``CREATE_NO_WINDOW`` is applied so GUI tools do not flash a
    console. The child is always killed + reaped on timeout, cancellation, or
    error — never orphaned.

    Parameters
    ----------
    args:
        Full argv vector; ``args[0]`` is the executable.
    timeout:
        Seconds before the run is aborted (the process is killed first).
    cwd:
        Working directory for the child, or ``None``.
    input_bytes:
        Bytes enviados por stdin antes de cerrarlo (p. ej. las líneas JSON-RPC de
        un servidor MCP por stdio). ``None`` conserva el comportamiento previo:
        no se abre un pipe de stdin.
    env:
        Entorno COMPLETO del hijo (reemplaza al heredado: el caller que quiera sumar
        variables parte de ``os.environ``). ``None`` conserva el comportamiento
        previo: el hijo hereda el entorno de Sky-Claw.
    require_job:
        Si es ``True`` en Windows, exige que el hijo quede asignado a un Job Object
        ``KILL_ON_JOB_CLOSE`` o mata el proceso y eleva ``OSError``. El hijo nace en pausa y
        arranca ya adentro: ni termina antes de que lo aten ni deja un nieto afuera.
    max_output_bytes:
        Tope opcional sobre los bytes combinados de ``stdout`` y ``stderr``. Si se
        supera, se mata y cosecha el proceso y se eleva ``OutputLimitExceededError``
        (subclase de ``OSError``) sin entregar salida truncada.
    on_stdout_line:
        Con captura acotada, responde a cada línea de stdout por stdin. None
        como respuesta cierra la entrada. El plazo y el tope cubren todo el diálogo.
    on_process_started:
        Hook opcional que recibe el PID del hijo apenas lanzado (ya dentro de su Job
        Object) y ANTES de esperarlo. Lo usa el monitor de SSEEdit en modo script de
        lectura (``sky_claw/local/xedit/_script_lifecycle.py``) para observar SOLO las
        ventanas de ese PID. ``None`` (el default) no cambia nada. Si el hook lanza, el
        hijo se mata y cosecha como en cualquier otra salida anormal y la excepción
        se propaga: un monitor que no arrancó no deja al proceso esperando el timeout.

    Returns
    -------
    tuple[bytes, bytes, int]
        ``(stdout, stderr, returncode)`` on success.

    Raises
    ------
    FileNotFoundError
        If the executable does not exist (caller maps to a domain error).
    TimeoutError
        If execution exceeds *timeout* (the process is killed first).
    OSError
        If ``communicate()`` returns without setting ``returncode``, if
        ``require_job`` fails in Windows, or if ``max_output_bytes`` is exceeded.
    ValueError
        If *max_output_bytes* is not a strictly positive integer.
    """
    if on_stdout_line is not None and (max_output_bytes is None or input_bytes is None):
        raise ValueError("el diálogo requiere entrada inicial y límite de salida")
    if max_output_bytes is not None and (isinstance(max_output_bytes, bool) or max_output_bytes <= 0):
        raise ValueError(f"max_output_bytes debe ser un entero > 0 (recibido: {max_output_bytes!r})")

    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = _CREATE_NO_WINDOW | (_CREATE_SUSPENDED if require_job else 0)
    if cwd is not None:
        kwargs["cwd"] = cwd
    if input_bytes is not None:
        kwargs["stdin"] = asyncio.subprocess.PIPE
    if env is not None:
        kwargs["env"] = dict(env)

    proc: asyncio.subprocess.Process | None = None
    completed = False
    job: int | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **kwargs,
        )
        # U-02: meter el hijo en un Job Object kill-on-close ANTES de esperarlo.
        # Sin esto, la muerte DURA de Python (SIGKILL/OOM/corte de luz) orfana el
        # árbol completo — toda la garantía anti-huérfano vive en este `finally`,
        # que una muerte dura no ejecuta (F1). Con el job, el propio Windows mata
        # el árbol al cerrar los handles del proceso, incluso si Python nunca
        # llega a este `finally`. No-op fuera de Windows.
        job = assign_kill_on_close_job(proc.pid, reanudar=require_job)
        if require_job and sys.platform == "win32" and job is None:
            raise OSError(f"{args[0]}: no se pudo asignar Job Object KILL_ON_JOB_CLOSE al subproceso")
        if on_process_started is not None:
            # Corre con el hijo ya contenido por su Job; si lanza, el finally mata y cosecha.
            on_process_started(proc.pid)
        if max_output_bytes is not None:
            stdout, stderr = await asyncio.wait_for(
                _capturar_acotado(
                    proc, input_bytes=input_bytes, max_output_bytes=max_output_bytes, on_stdout_line=on_stdout_line
                ),
                timeout=timeout,
            )
        else:
            comunicar = proc.communicate(input=input_bytes) if input_bytes is not None else proc.communicate()
            stdout, stderr = await asyncio.wait_for(comunicar, timeout=timeout)
        if proc.returncode is None:
            # No debería pasar nunca en asyncio real (communicate() espera a que
            # el proceso salga antes de retornar); si pasa, es un estado
            # indeterminado y NO se reporta como éxito (return_code=0 sería el
            # mismo falso verde por exit-code que F5 marca en otros rituales).
            # completed sigue False → el finally hace kill+reap por las dudas.
            raise OSError(f"{args[0]}: proceso terminó sin returncode tras communicate()")
        completed = True
        return stdout, stderr, proc.returncode
    finally:
        try:
            # Any non-normal exit — timeout, cancellation, or an I/O/pipe error
            # after spawn — must not leave the child running. The original
            # exception (if any) propagates unchanged; the caller maps it to a
            # domain error.
            if not completed:
                await kill_and_reap(proc)
        finally:
            # Cerrar el job en TODA salida (éxito incluido, espejo de
            # U-07/DynDOLOD), incluso si kill_and_reap arriba lanzó o fue
            # cancelado: de lo contrario el job queda abierto y el árbol que
            # debía aniquilar sigue vivo — contradice la garantía de "toda
            # salida". Evita además filtrar el handle en un proceso Python de
            # larga vida.
            close_job(job)


async def spawn_detached(
    args: list[str],
    *,
    cwd: str | None = None,
) -> asyncio.subprocess.Process:
    """Lanza *args* como proceso interactivo *detached* — fire-and-forget.

    Contrapartida de :func:`run_capture` para las GUIs que el usuario opera y
    cierra a mano (p. ej. abrir xEdit posicionado en un conflicto para forwardeo
    manual — T-29). Las dos diferencias clave:

    - **Sin PIPE**: no captura ``stdout``/``stderr``. En una sesión larga los
      pipes se llenarían y bloquearían al proceso; además no hay salida que
      parsear.
    - **Sin kill/reap**: el proceso debe SOBREVIVIR a esta llamada (es el editor
      abierto), así que ni se trackea ni se mata al retornar.

    En Windows aplica ``CREATE_NO_WINDOW`` para no parpadear una consola (la GUI
    del editor aparece igual; solo se suprime la consola de la que colgaría).

    Parameters
    ----------
    args:
        Full argv vector; ``args[0]`` is the executable.
    cwd:
        Working directory for the child, or ``None``.

    Returns
    -------
    asyncio.subprocess.Process
        El proceso lanzado (el caller puede leer su ``pid``).

    Raises
    ------
    FileNotFoundError
        If the executable does not exist (caller maps to a domain error).
    """
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    if cwd is not None:
        kwargs["cwd"] = cwd

    return await asyncio.create_subprocess_exec(*args, **kwargs)


def assign_kill_on_close_job(pid: int, *, reanudar: bool = False) -> int | None:
    """Windows: mete *pid* en un Job Object con ``KILL_ON_JOB_CLOSE`` y devuelve su handle.

    Cerrar ese handle (:func:`close_job`) mata el árbol completo — **incluidos
    nietos reparentados cuyo padre ya salió**, el caso que ``proc.kill()`` /
    ``taskkill /T`` NO cubren en la salida normal del proceso (U-07/U-02): una vez
    que el padre murió no hay forma de enumerar al nieto desde su PID. El job sí lo
    retiene por membresía, no por relación padre-hijo.

    Fuera de Windows, o ante cualquier fallo, devuelve ``None`` (no-op): la garantía
    dura sigue siendo :func:`kill_and_reap`. Best-effort a propósito — un fallo acá
    nunca debe romper el run.

    Espeja el ``Win32JobObject`` (validado en el smoke real del PR #350) del bundle
    del bridge MO2; no se puede importar ese porque el bundle debe ser autocontenido
    (se copia dentro de MO2) y su ``assign`` toma un HANDLE, no un pid.

    *reanudar* es para un hijo creado con ``CREATE_SUSPENDED``: lo pone a correr recién
    cuando ya está en el job. Es todo o nada: si no se pudo reanudar, el job se cierra
    —lo que mata al hijo— y devuelve ``None``.

    Caveat: sin *reanudar* hay una micro-ventana entre el spawn y esta asignación. El hijo
    puede crear descendientes antes de entrar al job, o terminar, y a un proceso terminado
    Windows no lo deja entrar. Aceptable donde el job es best-effort.
    """
    if sys.platform != "win32":
        return None
    # Defensivo: un pid inválido (None / no-int / ≤0) NUNCA debe tocar Win32.
    # ``OpenProcess`` con basura lanza ``ctypes.ArgumentError`` —que NO es
    # ``OSError``— y escaparía el best-effort, abortando el run (o colgándolo si el
    # caller quedó esperando un evento que ya no se setea). Además blinda los unit
    # tests que ejercitan ``_execute_process`` con procesos ``MagicMock``.
    if not isinstance(pid, int) or pid <= 0:
        return None
    import ctypes
    from ctypes import wintypes

    kill_on_close = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    extended_limit_class = 9  # JobObjectExtendedLimitInformation
    process_terminate = 0x0001
    process_set_quota = 0x0100
    process_suspend_resume = 0x0800
    process_query_limited_information = 0x1000

    class _BasicLimit(ctypes.Structure):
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

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _ExtendedLimit(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimit),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    job: int | None = None
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetProcessId.argtypes = [wintypes.HANDLE]
        k32.GetProcessId.restype = wintypes.DWORD
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        job = k32.CreateJobObjectW(None, None)
        if not job:
            logger.debug("assign_kill_on_close_job: CreateJobObjectW falló (err=%s)", ctypes.get_last_error())
            return None
        info = _ExtendedLimit()
        info.BasicLimitInformation.LimitFlags = kill_on_close
        if not k32.SetInformationJobObject(job, extended_limit_class, ctypes.byref(info), ctypes.sizeof(info)):
            logger.debug("assign_kill_on_close_job: SetInformationJobObject falló (err=%s)", ctypes.get_last_error())
            k32.CloseHandle(job)
            return None
        acceso = process_terminate | process_set_quota | process_query_limited_information
        if reanudar:
            acceso |= process_suspend_resume
        hproc = k32.OpenProcess(acceso, False, pid)
        if not hproc:
            logger.debug("assign_kill_on_close_job: OpenProcess(PID %s) falló (err=%s)", pid, ctypes.get_last_error())
            k32.CloseHandle(job)
            return None
        try:
            # ``OpenProcess`` ignora los dos bits bajos del PID: pedir 4242, que no existe, abre el 4240. Atar a ese
            # vecino lo mataría al cerrar el job, así que solo se ata al proceso pedido.
            abierto = k32.GetProcessId(hproc)
            if abierto != pid:
                logger.debug("assign_kill_on_close_job: se pidió el PID %s y Windows abrió el %s", pid, abierto)
                k32.CloseHandle(job)
                return None
            if not k32.AssignProcessToJobObject(job, hproc):
                logger.debug(
                    "assign_kill_on_close_job: AssignProcessToJobObject falló (err=%s)", ctypes.get_last_error()
                )
                k32.CloseHandle(job)
                return None
            if reanudar:
                # ``ResumeThread`` pide el handle del hilo principal, que ``subprocess`` ya cerró.
                ntdll = ctypes.WinDLL("ntdll")
                ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
                ntdll.NtResumeProcess.restype = wintypes.LONG
                estado = ntdll.NtResumeProcess(hproc)
                if estado < 0:
                    logger.debug("assign_kill_on_close_job: NtResumeProcess falló (estado=%#x)", estado & 0xFFFFFFFF)
                    k32.CloseHandle(job)
                    return None
        finally:
            k32.CloseHandle(hproc)
        return int(job)
    except (OSError, ctypes.ArgumentError, ValueError) as exc:
        # Best-effort: cualquier fallo —incluido el marshalling de argumentos, que
        # NO es OSError (ctypes.ArgumentError deriva de Exception)— deja el cleanup
        # en manos de kill_and_reap sin abortar el run. Si el job alcanzó a crearse,
        # lo cerramos para no filtrar el handle.
        logger.debug("assign_kill_on_close_job: no disponible para PID %s (no-op): %s", pid, exc)
        if job:
            close_job(int(job))
        return None


def close_job(job_handle: int | None) -> None:
    """Cierra el handle del Job Object → el SO mata el árbol (``KILL_ON_JOB_CLOSE``).

    No-op si *job_handle* es ``None`` (fuera de Windows o creación fallida). Cerrar
    tras una salida NORMAL en la que un nieto sobrevivió (heredó el pipe) es lo que
    aniquila a ese huérfano que ``kill_and_reap`` ya no alcanza (el padre murió).
    """
    if job_handle is None or sys.platform != "win32":
        return
    import ctypes

    with contextlib.suppress(OSError, ctypes.ArgumentError):
        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(ctypes.c_void_p(job_handle))
