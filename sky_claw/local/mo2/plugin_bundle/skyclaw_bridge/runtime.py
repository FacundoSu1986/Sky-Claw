"""Núcleo stdlib y testeable del plugin, sin imports de mobase/PyQt."""

from __future__ import annotations

import contextlib
import ctypes
import pathlib
import queue
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from .kernel_launch import NativeLaunchError
from .protocol import LATE_ASSIGN_V1, PROVEEDORES_DE_LANZAMIENTO

PROTOCOL_VERSION = 1
#: Plazo para confirmar que el Job quedó VACÍO tras terminarlo, y cada cuánto se consulta. Los procesos terminados
#: mueren en milisegundos; el plazo es una cota de fallo cerrado, no una espera esperada.
_JOB_EMPTY_TIMEOUT_S = 10.0
_JOB_EMPTY_POLL_S = 0.02
_LAUNCH_FIELDS = frozenset(
    {
        "protocol_version",
        "type",
        "job_id",
        "profile",
        "manifest_path",
        "overwrite_mod",
        "job_object",
        "refresh_profile",
        "asentar_loot",
    }
)
#: Formato CERRADO del nombre del Job que el broker pide por launch. El plugin no puede importar ``sky_claw``, así que
#: lleva su copia; un test ancla que sea IGUAL a ``vfs_job_identity.PATRON_DEL_NOMBRE_DE_JOB``. ``fullmatch`` (no ``$``).
JOB_OBJECT_NAME_PATTERN = r"Local\\SkyClawVfs-[0-9a-f]{32}"
_JOB_OBJECT_NAME = re.compile(JOB_OBJECT_NAME_PATTERN)


def bridge_hello(*, instance_id: str, session_id: str, bundle_digest: str, launch_provider: str) -> dict[str, object]:
    """El ÚNICO ``hello`` del bridge: declara la identidad del bundle que está EJECUTANDO (H-5).

    ``PROTOCOL_VERSION`` no cambió con los fixes del bridge, así que no distingue un plugin viejo de uno nuevo; el digest
    del bundle sí. El broker lo compara con el de su propio producto y rechaza un bridge desactualizado.
    """

    return {
        "protocol_version": PROTOCOL_VERSION,
        "type": "hello",
        "role": "bridge",
        "instance_id": instance_id,
        "session_id": session_id,
        "bundle_digest": bundle_digest,
        "launch_provider": launch_provider,
    }


def ascii_safe_message(message: object) -> str:
    """Evita que el logger ASCII del Python embebido de MO2 mate un thread."""

    return str(message).encode("ascii", errors="backslashreplace").decode("ascii")


class BridgeCommandError(RuntimeError):
    """Comando del daemon no permitido por el bridge mínimo."""


class BridgeJobUnknownError(BridgeCommandError):
    """El job solicitado no está activo o ya terminó en el bridge."""


class BridgeTerminationError(BridgeCommandError):
    """Falla al terminar el Job Object o proceso del worker."""


def bridge_error_event(
    *,
    command: object,
    job_id: object,
    job_object: object,
    exc: Exception,
    kind: str | None = None,
) -> dict[str, object]:
    """Construye un evento bridge_error con clasificación estructurada (kind)."""
    resolved_kind = kind
    if resolved_kind is None:
        if isinstance(exc, BridgeJobUnknownError):
            resolved_kind = "job_unknown"
        elif isinstance(exc, BridgeTerminationError):
            resolved_kind = "termination_failed"
        elif isinstance(exc, BridgeCommandError):
            resolved_kind = "rejected"
        else:
            resolved_kind = "rejected"
    return {
        "protocol_version": PROTOCOL_VERSION,
        "type": "event",
        "event": "bridge_error",
        "command": command,
        "job_id": job_id,
        "job_object": job_object,
        "message": str(exc),
        "kind": resolved_kind,
    }


def bridge_error_event_for_command(message: Mapping[str, object], exc: Exception) -> dict[str, object]:
    """Acredita un rechazo antes del spawn o conserva la incertidumbre como error de terminación."""
    command: object = message.get("type")
    if command == "launch_worker" and isinstance(exc, BridgeTerminationError):
        command = "terminate"
    event = bridge_error_event(
        command=command, job_id=message.get("job_id"), job_object=message.get("job_object"), exc=exc
    )
    if command == "launch_worker":
        event["launch_not_started"] = True
    return event


class BridgeEventOutbox(queue.Queue[dict[str, object]]):
    """Cola con espera acotada hasta confirmar el envío de sus eventos."""

    def wait_until_drained(self, *, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        with self.all_tasks_done:
            while self.unfinished_tasks:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self.all_tasks_done.wait(remaining)
        return True

    def requeue_front(self, event: dict[str, object]) -> None:
        """Devuelve AL FRENTE un evento que se sacó y no se pudo enviar (H-14).

        No toca ``unfinished_tasks``: el evento sigue pendiente (se sacó con ``get`` y nunca se llamó ``task_done``), así que
        ``wait_until_drained`` no lo da por enviado. Un ``put`` lo mandaría al final y, tras reconectar, un evento posterior
        (``worker_exit``) saldría antes que el que falló (``launch_ack``).
        """

        with self.mutex:
            self.queue.appendleft(event)
            self.not_empty.notify()


def flush_outbox(outbox: BridgeEventOutbox, send: Callable[[dict[str, object]], None]) -> None:
    """Envía los eventos pendientes EN ORDEN; ante un fallo, el evento vuelve al frente y el error se propaga (H-14).

    Es la ÚNICA pieza que consume el outbox: un segundo consumidor (o un ``put`` de lo que se sacó) reintroduciría el
    reordenamiento tras una reconexión; un test lo ancla por AST. El evento terminal no puede perderse: tras reconectar el
    broker lo necesita para habilitar rollback y liberar los locks. Se re-encola ante CUALQUIER error del envío, no solo de
    red: perder el evento (y dejar la cuenta de pendientes sin saldar) es peor que dejar que el error mate el hilo.
    """

    while True:
        try:
            event = outbox.get_nowait()
        except queue.Empty:
            return
        try:
            send(event)
        except Exception:
            outbox.requeue_front(event)
            raise
        outbox.task_done()


class OrganizerApi(Protocol):
    """API de MO2 que consume el bridge.

    Ojo con ``startApplication``: el segundo parámetro **no** es un argv
    semántico. MO2 lo une con espacios y lo pasa a ``CreateProcess`` sin citar,
    así que cada elemento tiene que llegar ya serializado (ver
    ``encode_mo2_arguments``).
    """

    def startApplication(self, *args: object) -> int: ...  # noqa: N802 - API MO2

    def waitForApplication(  # noqa: N802 - API MO2
        self, handle: int, refresh: bool
    ) -> tuple[bool, int]: ...


class JobObject(Protocol):
    @property
    def handle_for_native_launch(self) -> int: ...

    def assign(self, process_handle: int) -> None: ...

    def terminate(self) -> None: ...

    def active_processes(self) -> int:
        """Procesos activos hoy en el Job (``ActiveProcesses``): lo que decide si el worker terminó DE VERDAD."""
        ...

    def close(self) -> None: ...


class KernelLauncher(Protocol):
    #: Contención que el ``launch_ack`` declara; el broker la compara con la anunciada en el hello.
    containment: str

    def launch(self, start: Callable[[], int], *, job_object: JobObject, executable: pathlib.Path) -> int: ...


_HANDLES_INVALIDOS = (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF)


class HandleAssignLauncher:
    """Proveedor para MO2 stock (sin export JobList): asigna al Job, POR HANDLE, el proceso de ``startApplication``.

    No hay censo, adopción ni terminación por PID/PPID. La pertenencia la cierra el worker: no abre sockets, no
    configura logs ni crea procesos hasta verse dentro del Job (``vfs_job_identity.verificar_identidad_del_job``).
    Si el proceso lanzado fuera un bootloader con un hijo nacido antes de la asignación, ese hijo se ve FUERA y
    aborta. Si la asignación falla, ``Win32JobObject.assign`` ya intentó ``TerminateProcess`` sobre ESE handle;
    el error transfiere el handle para que el bridge lo cierre sin acreditar terminalidad.
    """

    containment = LATE_ASSIGN_V1

    def launch(self, start: Callable[[], int], *, job_object: JobObject, executable: pathlib.Path) -> int:
        handle = start()
        if type(handle) is not int or handle <= 0 or handle in _HANDLES_INVALIDOS:
            raise NativeLaunchError("MO2 no entregó un handle válido para asignar al Job")
        try:
            job_object.assign(handle)
        except BaseException as exc:  # ownership: el proceso ya existe y su HANDLE tiene un único dueño
            raise NativeLaunchError(f"la asignación al Job falló: {exc}", process_handle=handle) from exc
        return handle


class CommandQueue(Protocol):
    def put(self, item: dict[str, object]) -> None: ...


class BridgeCommandInbox:
    """Encola un comando y despierta al consumidor del hilo Qt."""

    def __init__(self, *, commands: CommandQueue, notify: Callable[[], None]) -> None:
        self._commands = commands
        self._notify = notify

    def deliver(self, message: Mapping[str, object], *, jobs_root: pathlib.Path) -> None:
        command = dict(message)
        command["_jobs_root"] = str(jobs_root.resolve())
        self._commands.put(command)
        self._notify()


def _safe_component(value: object, *, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise BridgeCommandError(f"{field} debe ser un string no vacío")
    if value in (".", "..") or "/" in value or "\\" in value or "\x00" in value:
        raise BridgeCommandError(f"{field} no es un componente seguro")
    if any(ord(char) < 0x20 for char in value):
        raise BridgeCommandError(f"{field} contiene caracteres de control")
    return value


@dataclass(frozen=True, slots=True)
class LaunchRequest:
    job_id: str
    profile: str
    manifest_path: pathlib.Path
    overwrite_mod: str | None
    job_object: str
    refresh_profile: bool = False
    asentar_loot: bool = False


def validate_launch_request(
    message: Mapping[str, object],
    *,
    jobs_root: pathlib.Path,
) -> LaunchRequest:
    """Acepta solo ``launch_worker`` y confina el manifiesto al jobs_root."""
    unexpected = set(message) - _LAUNCH_FIELDS
    if unexpected:
        raise BridgeCommandError(f"campos no permitidos en launch_worker: {sorted(unexpected)}")
    if message.get("protocol_version") != PROTOCOL_VERSION or message.get("type") != "launch_worker":
        raise BridgeCommandError("comando launch_worker incompatible")
    job_id = _safe_component(message.get("job_id"), field="job_id")
    profile = _safe_component(message.get("profile"), field="profile")
    raw_manifest = message.get("manifest_path")
    if not isinstance(raw_manifest, str) or not raw_manifest:
        raise BridgeCommandError("manifest_path debe ser una ruta absoluta")
    manifest = pathlib.Path(raw_manifest)
    if not manifest.is_absolute():
        raise BridgeCommandError("manifest_path debe ser una ruta absoluta")
    root = jobs_root.resolve()
    resolved_manifest = manifest.resolve()
    try:
        resolved_manifest.relative_to(root)
    except ValueError as exc:
        raise BridgeCommandError("manifest_path queda fuera del jobs_root") from exc
    if manifest.is_symlink() or not resolved_manifest.is_file():
        raise BridgeCommandError("manifest_path debe ser un archivo regular, no symlink")

    raw_overwrite = message.get("overwrite_mod")
    overwrite: str | None = None
    if raw_overwrite is not None:
        overwrite = _safe_component(raw_overwrite, field="overwrite_mod")
    job_object = message.get("job_object")
    if not isinstance(job_object, str) or _JOB_OBJECT_NAME.fullmatch(job_object) is None:
        # Sin un nombre de Job válido no hay identidad que verificar: no se lanza nada (y al SO no llega un string libre).
        raise BridgeCommandError("job_object ausente o con un formato no permitido")
    raw_refresh = message.get("refresh_profile", False)
    if type(raw_refresh) is not bool:
        raise BridgeCommandError("refresh_profile debe ser booleano")
    asentar = message.get("asentar_loot", False)
    if type(asentar) is not bool or (asentar and (raw_refresh or overwrite is not None)):
        raise BridgeCommandError("Entrega de LOOT incompatible")
    return LaunchRequest(
        job_id=job_id,
        profile=profile,
        manifest_path=resolved_manifest,
        overwrite_mod=overwrite,
        job_object=job_object,
        refresh_profile=raw_refresh,
        asentar_loot=asentar,
    )


def build_worker_arguments(
    *,
    fixed_prefix: Sequence[str],
    request: LaunchRequest,
    descriptor_path: pathlib.Path,
) -> list[str]:
    """Construye args desde configuración fija + identificadores validados."""
    if not fixed_prefix or any(not isinstance(arg, str) or not arg for arg in fixed_prefix):
        raise BridgeCommandError("fixed_prefix debe contener argumentos no vacíos")
    descriptor = descriptor_path.resolve()
    if not descriptor.is_absolute():
        raise BridgeCommandError("descriptor_path debe ser absoluto")
    return [
        *fixed_prefix,
        "--manifest",
        str(request.manifest_path),
        "--descriptor",
        str(descriptor),
        "--job-object",
        request.job_object,
        "--job-id",
        request.job_id,
    ]


def quote_windows_argument(argument: str) -> str:
    """Serializa un argumento con las reglas del CRT de Windows.

    Es la inversa de ``CommandLineToArgvW``, que es el parser que aplica el
    proceso hijo sobre su línea de comandos.
    """
    return subprocess.list2cmdline([argument])


def encode_mo2_arguments(arguments: Sequence[str]) -> list[str]:
    """Traduce argv semántico a los fragmentos que MO2 concatena con espacios.

    MO2 2.5.2 no cita nada: ``ProcessRunner::setFromFileOrExecutable`` hace
    ``setArguments(args.join(" "))`` y ``spawn::spawn`` compone
    ``"<bin>" + " " + arguments`` y se lo pasa a ``CreateProcess``. Cada
    elemento tiene que llegar ya serializado, o el parser CRT del worker parte
    el valor en los espacios (E3-R2-D1: ``A209 F1`` → dos tokens).

    La transformación vive sólo acá. ``build_worker_arguments`` sigue
    devolviendo conceptos, no transporte: serializar dos veces dejaría comillas
    literales dentro del valor.
    """
    return [quote_windows_argument(argument) for argument in arguments]


def wait_for_process_handle(process_handle: int) -> tuple[bool, int]:
    """Espera el HANDLE prestado sin cerrarlo ni entrar al runner Qt de MO2."""

    if sys.platform != "win32":
        raise BridgeCommandError("la espera de procesos del bridge requiere Windows")
    from ctypes import wintypes as win_types

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = [win_types.HANDLE, win_types.DWORD]
    kernel32.WaitForSingleObject.restype = win_types.DWORD
    kernel32.GetExitCodeProcess.argtypes = [win_types.HANDLE, ctypes.POINTER(win_types.DWORD)]
    kernel32.GetExitCodeProcess.restype = win_types.BOOL
    wait_object_0 = 0x00000000
    infinite = 0xFFFFFFFF
    wait_result = kernel32.WaitForSingleObject(process_handle, infinite)
    if wait_result != wait_object_0:
        raise BridgeCommandError(f"WaitForSingleObject falló: result={wait_result}, error={ctypes.get_last_error()}")
    exit_code = win_types.DWORD()
    if not kernel32.GetExitCodeProcess(process_handle, ctypes.byref(exit_code)):
        raise BridgeCommandError(f"GetExitCodeProcess falló: {ctypes.get_last_error()}")
    return True, int(exit_code.value)


def close_process_handle(process_handle: int) -> None:
    """Cierra el HANDLE propio; los dobles de espera deben inyectar también su cierre."""
    if sys.platform != "win32":
        raise BridgeTerminationError("el cierre de procesos del bridge requiere Windows")
    from ctypes import wintypes as win_types

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = [win_types.HANDLE]
    kernel32.CloseHandle.restype = win_types.BOOL
    if not kernel32.CloseHandle(process_handle):
        raise BridgeTerminationError(f"CloseHandle del proceso falló: {ctypes.get_last_error()}")


@dataclass(slots=True)
class _RunningJob:
    request: LaunchRequest
    process_handle: int
    job_object: JobObject
    monitor: threading.Thread | None = None
    monitor_handoff: bool = False
    monitor_claimed: bool = False
    process_handle_close_attempted: bool = False
    process_handle_close_error: str | None = None
    forced_termination_requested: bool = False


class BridgeStartupGate:
    """Retrasa el arranque del cliente y rechaza lanzamientos hasta que la UI de MO2 esté lista."""

    def __init__(self, start_client: Callable[[], None]) -> None:
        self._start_client = start_client
        self._lock = threading.Lock()
        self._ui_ready = False
        self._started = False

    @property
    def is_ready(self) -> bool:
        with self._lock:
            return self._ui_ready

    def mark_ui_ready(self, _main_window: object = None) -> bool:
        with self._lock:
            self._ui_ready = True
            if self._started:
                return False
            self._started = True
        self._start_client()
        return True

    def require_ready(self) -> None:
        if not self.is_ready:
            raise BridgeCommandError("MO2 todavía está inicializando la UI y el perfil")


class BridgeLaunchController:
    """Lanza en el hilo Qt y espera el HANDLE fuera del hilo de UI."""

    def __init__(
        self,
        *,
        organizer: OrganizerApi,
        worker_executable: pathlib.Path,
        worker_prefix: Sequence[str],
        descriptor_path: pathlib.Path,
        jobs_root: pathlib.Path,
        send_event: Callable[[dict[str, object]], None],
        job_factory: Callable[[str], JobObject] | None = None,
        process_waiter: Callable[[int], tuple[bool, int]] | None = None,
        process_handle_closer: Callable[[int], None] | None = None,
        breakaway_checker: Callable[[], None] | None = None,
        ready_checker: Callable[[], None] | None = None,
        log_info: Callable[[str], None] | None = None,
        job_empty_timeout_s: float = _JOB_EMPTY_TIMEOUT_S,
        job_empty_poll_s: float = _JOB_EMPTY_POLL_S,
        native_launcher: KernelLauncher | None = None,
        cierre_mo2: threading.Event | None = None,
    ) -> None:
        worker = worker_executable.resolve()
        if not worker.is_file() or worker.is_symlink():
            raise BridgeCommandError("worker_executable fijo no existe o es symlink")
        self._organizer = organizer
        self._worker = worker
        self._prefix = tuple(worker_prefix)
        self._descriptor = descriptor_path.resolve()
        self._jobs_root = jobs_root.resolve()
        self._send_event = send_event
        self._job_factory = job_factory or Win32JobObject
        self._native_launcher = native_launcher
        self._cierre_mo2 = cierre_mo2
        self._process_waiter = process_waiter or wait_for_process_handle
        self._process_handle_closer = process_handle_closer or close_process_handle
        if breakaway_checker is not None:
            self._breakaway_checker = breakaway_checker
        elif job_factory is None and process_waiter is None and sys.platform == "win32":
            self._breakaway_checker = verify_mo2_breakaway_allowed
        else:
            self._breakaway_checker = lambda: None
        self._ready_checker = ready_checker or (lambda: None)
        self._log_info = log_info
        self._job_empty_timeout_s = job_empty_timeout_s
        self._job_empty_poll_s = job_empty_poll_s
        self._jobs: dict[str, _RunningJob] = {}
        # Un job deja de estar activo antes de emitir su evento. El hilo sigue siendo nuestro hasta el join.
        self._monitors: set[threading.Thread] = set()
        self._stopping = False
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._launching = 0
        self._terminalidad_incierta = False
        self._orden_loot: tuple[str, str] | None = None
        self._origen_wb315: tuple[str, str] | None = None

    def admitir_wb315(self, job_id: str, perfil: str, consumir: bool) -> bool:
        """La entrega de LOOT y la primera activación tienen consumos independientes."""
        with self._lock:
            if (
                self._origen_wb315 != (job_id, perfil)
                or self._stopping
                or self._terminalidad_incierta
                or self._jobs
                or self._launching
            ):
                return False
            if consumir:
                self._origen_wb315 = None
            return True

    def consumir_orden_loot(self, job_id: str, perfil: str) -> bool:
        """Sólo el último ordenamiento cerrado permite una entrega en el hilo de MO2."""
        with self._lock:
            anterior, self._orden_loot = self._orden_loot, None
            return anterior == (job_id, perfil) and not (
                self._stopping or self._terminalidad_incierta or self._jobs or self._launching
            )

    def launch(self, message: Mapping[str, object]) -> None:
        attempted_start = False
        with self._idle:
            if self._launching:
                raise BridgeCommandError("la instancia MO2 ya tiene un lanzamiento en curso")
            self._orden_loot = None
            self._origen_wb315 = None
            self._launching += 1

        def before_start() -> None:
            nonlocal attempted_start
            attempted_start = True

        try:
            self._launch(message, before_start)
        except BaseException as exc:
            if not attempted_start:
                raise
            with self._lock:
                self._terminalidad_incierta = True
            # Toda excepción POSTERIOR a intentar spawn es distinta de un
            # rechazo previo. Incluso startApplication puede fallar sin devolver
            # el HANDLE de un proceso creado: sin prueba no se autoriza rollback.
            raise BridgeTerminationError(f"launch con terminalidad no acreditada: {exc}") from exc
        finally:
            with self._idle:
                self._launching -= 1
                self._idle.notify_all()

    def _launch(self, message: Mapping[str, object], before_start: Callable[[], None]) -> None:
        t0 = time.perf_counter()
        request = validate_launch_request(message, jobs_root=self._jobs_root)
        if self._native_launcher is None:
            raise BridgeCommandError("lanzamiento nativo JobList no configurado; no se admite adopción posterior")
        containment = getattr(self._native_launcher, "containment", None)
        if containment not in PROVEEDORES_DE_LANZAMIENTO:
            raise BridgeCommandError(f"el lanzador no declara una contención admitida: {containment!r}")
        with self._lock:
            if self._stopping:
                raise BridgeCommandError("el bridge se está cerrando")
            if self._jobs:
                raise BridgeCommandError("la instancia MO2 ya tiene un worker activo")
            self._monitors = {monitor for monitor in self._monitors if monitor.is_alive()}
            # Hay un solo lanzamiento activo. El monitor toma la foto bajo este mismo lock
            # antes de retirar el Job. Un segundo launch rechazado nunca le borra la marca.
            if self._cierre_mo2 is not None:
                self._cierre_mo2.clear()
        self._ready_checker()
        self._breakaway_checker()
        if request.refresh_profile:
            # Solo cuando el llamador preparó un perfil/mod nuevo en disco mientras MO2
            # ya estaba abierto: recarga desde disco sin sobrescribir listas en memoria.
            refresh = getattr(self._organizer, "refresh", None)
            if not callable(refresh):
                raise BridgeCommandError("MO2 organizer no soporta refresh(False)")
            refresh(False)
        arguments = build_worker_arguments(
            fixed_prefix=self._prefix,
            request=request,
            descriptor_path=self._descriptor,
        )
        # Frontera de transporte: MO2 une con espacios y no cita (spawn.cpp).
        transport_arguments = encode_mo2_arguments(arguments)
        overwrite = "" if request.overwrite_mod is None else request.overwrite_mod
        # El Job nace ANTES que el proceso y con el nombre que pidió el broker: si ya existía, la creación falla y no
        # nace nada. El worker efectivo (que puede ser un hijo del proceso asignado) lo abre por ese nombre.
        job_object = self._job_factory(request.job_object)
        t_job = time.perf_counter()
        handle = 0
        running: _RunningJob | None = None
        try:

            def start_in_native_scope() -> int:
                before_start()
                return self._organizer.startApplication(
                    str(self._worker),
                    transport_arguments,
                    str(self._worker.parent),
                    request.profile,
                    overwrite,
                    False,
                )

            try:
                handle = self._native_launcher.launch(
                    start_in_native_scope, job_object=job_object, executable=self._worker
                )
            except NativeLaunchError as native_error:
                if native_error.process_handle is not None:
                    running = _RunningJob(
                        request=request, process_handle=native_error.process_handle, job_object=job_object
                    )
                raise BridgeCommandError(str(native_error)) from native_error
            if type(handle) is not int or handle in (0, -1):
                raise BridgeCommandError("MO2 no devolvió un HANDLE válido para el worker")
            # El launcher posee el HANDLE desde que MO2 lo entrega hasta que arranca el monitor.
            running = _RunningJob(request=request, process_handle=handle, job_object=job_object)
            t_start = time.perf_counter()
            # El productor acredita JobList ANTES de la inyección y del primer resume.
            with self._lock:
                if self._jobs or self._stopping:
                    raise BridgeCommandError("otro worker ganó la carrera de lanzamiento o el bridge se está cerrando")
                self._jobs[request.job_id] = running
            self._send_event(
                {
                    "protocol_version": PROTOCOL_VERSION,
                    "type": "launch_ack",
                    "job_id": request.job_id,
                    # El broker compara este nombre con el que pidió: sin él (o con otro) no autoriza al worker.
                    "job_object": request.job_object,
                    "containment": containment,
                }
            )
            t_ack = time.perf_counter()
            if self._log_info is not None:
                # La telemetría nunca altera el flujo del protocolo: si ``log_info`` falla, el monitor igual arranca.
                with contextlib.suppress(Exception):
                    ts_utc = datetime.now(UTC).isoformat()
                    self._log_info(
                        f"Sky-Claw VFS Bridge launch timings ts={ts_utc} job_id={request.job_id} "
                        f"job_object={request.job_object} "
                        f"create_job_ms={(t_job - t0) * 1000.0:.3f} startApplication_ms={(t_start - t_job) * 1000.0:.3f} "
                        f"containment={containment} total_to_ack_ms={(t_ack - t0) * 1000.0:.3f}"
                    )
            monitor = threading.Thread(
                target=self._run_monitor_if_owned,
                args=(running,),
                name=f"skyclaw-vfs-{request.job_id}",
                daemon=True,
            )
            # El lock impide que drain vea un hilo todavía no arrancado. Tras start, sólo el monitor cierra el HANDLE.
            with self._lock:
                running.monitor = monitor
                self._monitors.add(monitor)
                try:
                    monitor.start()
                    running.monitor_handoff = True
                except BaseException:
                    self._monitors.discard(monitor)
                    running.monitor = None
                    raise
        except BaseException as exc:
            # El retorno del proveedor transfiere el original aun si la interrupción
            # llega antes de construir el registro que luego poseerá el monitor.
            if running is None and type(handle) is int and handle > 0:
                running = _RunningJob(request=request, process_handle=handle, job_object=job_object)
            if running is not None:
                with self._lock:
                    if running.monitor_claimed:
                        # El monitor ya consumió el handoff y es el único dueño.
                        # La frontera pública informa incertidumbre, sin doble cierre.
                        raise
                    running.monitor = None
                    running.monitor_handoff = False
            problems: list[str] = []
            if running is not None:
                with self._lock:
                    if self._jobs.get(request.job_id) is running:
                        self._jobs.pop(request.job_id, None)
                try:
                    job_object.terminate()
                except Exception as cleanup_error:
                    problems.append(f"terminate: {cleanup_error}")
            try:
                job_object.close()
            except Exception as cleanup_error:
                problems.append(f"close Job: {cleanup_error}")
            if running is not None:
                close_error = self._close_process_handle(running)
                if close_error is not None:
                    problems.append(close_error)
            # Este camino corre en Qt: pide terminación y cierra recursos, pero NO espera ni acredita terminalidad.
            if problems:
                raise BridgeTerminationError(f"{exc}; limpieza de launch falló: {'; '.join(problems)}") from exc
            raise

    def _close_process_handle(self, running: _RunningJob) -> str | None:
        if running.process_handle_close_attempted:
            return running.process_handle_close_error
        # Una llamada fallida también consume la propiedad: reintentar podría cerrar un HANDLE reutilizado.
        running.process_handle_close_attempted = True
        try:
            self._process_handle_closer(running.process_handle)
        except Exception as exc:
            running.process_handle_close_error = f"cierre del HANDLE del proceso falló: {exc}"
        return running.process_handle_close_error

    def _run_monitor_if_owned(self, running: _RunningJob) -> None:
        # Thread.start puede crear el hilo y luego lanzar una excepción. El
        # mismo lock impide usar recursos hasta decidir el handoff una sola vez.
        with self._lock:
            if not running.monitor_handoff or running.monitor is not threading.current_thread():
                return
            running.monitor_claimed = True
        self._monitor(running)

    def _monitor(self, running: _RunningJob) -> None:
        wait_ok = False
        exit_code = -1
        wait_error: str | None = None
        t_wait0 = time.perf_counter()
        try:
            wait_ok, exit_code = self._process_waiter(running.process_handle)
        except Exception as exc:
            wait_error = f"espera Win32 del worker falló: {exc}"
        finally:
            t_exit = time.perf_counter()
            close_error = self._close_process_handle(running)
            # Que el proceso lanzado salga NO es que el worker terminó: el broker toma ``worker_exit`` como
            # terminalidad confirmada (y sin él pone cuarentena). Solo se emite con el Job VACÍO confirmado.
            survivors, empty_on_first_check = self._terminate_and_confirm_empty(running.job_object)
            incierta = survivors is not None or not wait_ok or wait_error is not None or close_error is not None
            with self._lock:
                if incierta:
                    self._terminalidad_incierta = True
                empty_without_termination = empty_on_first_check and not running.forced_termination_requested
                cierre_mo2 = None if self._cierre_mo2 is None else self._cierre_mo2.is_set() or self._stopping
                # Acreditar el cierre sigue siendo independiente de LOOT. Sólo el monitor
                # del lanzamiento que registramos puede entregar el orden en esta sesión.
                if self._jobs.get(running.request.job_id) is running:
                    self._jobs.pop(running.request.job_id)
                    if (
                        running.monitor_claimed
                        and not incierta
                        and empty_without_termination
                        and exit_code == 0
                        and running.request.asentar_loot
                    ):
                        self._orden_loot = running.request.job_id, running.request.profile
                        self._origen_wb315 = self._orden_loot
        if self._log_info is not None:
            # El evento que sigue (``worker_exit`` o el error de terminación) es lo que el broker espera para decidir:
            # el log no puede impedir ninguno de los dos.
            with contextlib.suppress(Exception):
                ts_utc = datetime.now(UTC).isoformat()
                self._log_info(
                    f"Sky-Claw VFS Bridge worker_exit confirmed ts={ts_utc} job_id={running.request.job_id} "
                    f"wait_ok={wait_ok} exit_code={exit_code} wait_ms={(t_exit - t_wait0) * 1000.0:.3f} "
                    f"job_empty={survivors is None}"
                )
        if incierta:
            self._send_event(
                bridge_error_event(
                    command="terminate",
                    job_id=running.request.job_id,
                    job_object=running.request.job_object,
                    exc=BridgeTerminationError(
                        "; ".join(error for error in (survivors, wait_error, close_error) if error)
                        or "espera del worker no confirmada"
                    ),
                    kind="termination_failed",
                )
            )
            return
        event: dict[str, object] = {
            "protocol_version": PROTOCOL_VERSION,
            "type": "event",
            "event": "worker_exit",
            "job_id": running.request.job_id,
            "wait_ok": wait_ok,
            "exit_code": exit_code,
            "job_empty": True,
            "job_empty_without_termination": empty_without_termination,
            "job_object": running.request.job_object,
        }
        if cierre_mo2 is not None:
            event["mo2_close_requested"] = cierre_mo2
        if wait_error is not None:
            event["message"] = wait_error
        self._send_event(event)

    def _terminate_and_confirm_empty(self, job_object: JobObject) -> tuple[str | None, bool]:
        """Informa si hubo error y si el Job ya estaba vacío al consultarlo.

        Si el Job ya está vacío no se termina nada (ciclo de vida de siempre: salida natural → cerrar). Si conserva
        procesos —o no se puede consultar— se intenta terminarlo y se vuelve a confirmar. Lo que decide es lo que sigue
        vivo: que ``TerminateJobObject`` falle no importa si el Job ya está vacío. El handle se cierra siempre
        (``KILL_ON_JOB_CLOSE`` es la última red).
        """
        problems: list[str] = []
        active: int | None
        try:
            active = job_object.active_processes()
        except Exception as exc:  # sin poder consultar no se puede afirmar que no queda nada
            active = None
            problems.append(f"no se pudo consultar el Job: {exc}")
        empty_on_first_check = active == 0
        if not empty_on_first_check:
            try:
                job_object.terminate()
            except Exception as exc:  # se intenta confirmar igual
                problems.append(f"terminate: {exc}")
            try:
                active = self._wait_for_empty_job(job_object)
            except Exception as exc:
                active = None
                problems.append(f"no se pudo consultar el Job tras terminarlo: {exc}")
        close_ok = True
        try:
            job_object.close()
        except Exception as exc:
            close_ok = False
            problems.append(f"close: {exc}")
        if active == 0 and close_ok:
            return None, empty_on_first_check
        return f"el Job no quedó vacío (activos={active}): " + "; ".join(problems or ["sin más detalle"]), False

    def _wait_for_empty_job(self, job_object: JobObject) -> int:
        deadline = time.monotonic() + self._job_empty_timeout_s
        while True:
            active = job_object.active_processes()
            if active == 0 or time.monotonic() >= deadline:
                return active
            time.sleep(self._job_empty_poll_s)

    def cancel(self, message: Mapping[str, object]) -> None:
        allowed = {"protocol_version", "type", "job_id", "job_object"}
        if set(message) - allowed:
            raise BridgeCommandError("cancel contiene campos no permitidos")
        if message.get("protocol_version") != PROTOCOL_VERSION or message.get("type") != "cancel":
            raise BridgeCommandError("comando cancel incompatible")
        job_id = _safe_component(message.get("job_id"), field="job_id")
        job_object = message.get("job_object")
        if not isinstance(job_object, str) or _JOB_OBJECT_NAME.fullmatch(job_object) is None:
            raise BridgeCommandError("cancel exige la identidad del Job")
        with self._lock:
            running = self._jobs.get(job_id)
            if running is None or running.request.job_object != job_object:
                raise BridgeJobUnknownError("cancel apunta a un intento de Job desconocido")
            running.forced_termination_requested = True
        running.job_object.terminate()

    def preparar_salida_normal(self) -> bool:
        """Reserva la salida del lanzador privado sólo si el último Job ya drenó."""
        with self._lock:
            if (
                self._launching
                or self._terminalidad_incierta
                or self._jobs
                or any(hilo.is_alive() for hilo in self._monitors)
            ):
                return False
            self._stopping = True
            return True

    def stop(self) -> None:
        with self._lock:
            self._stopping = True
            running = tuple(self._jobs.values())
            for job in running:
                job.forced_termination_requested = True
        problems = []
        for job in running:
            try:
                job.job_object.terminate()
            except Exception as exc:
                problems.append(str(exc))
        if problems:
            raise BridgeTerminationError("; ".join(problems))

    def wait_for_monitors(self, *, timeout: float) -> bool:
        """Drena todos los monitores y sus eventos con un presupuesto TOTAL; llamar siempre fuera de Qt.

        ``False`` conserva los hilos pendientes para un drenaje posterior. No confirma terminalidad ni libera la
        cuarentena: eso sólo lo decide el evento emitido por el monitor tras verificar el Job y cerrar sus recursos.
        """
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            with self._lock:
                monitors = tuple(self._monitors)
            for monitor in monitors:
                if monitor is threading.current_thread():
                    return False
                monitor.join(timeout=max(0.0, deadline - time.monotonic()))
            with self._idle:
                self._monitors = {monitor for monitor in self._monitors if monitor.is_alive()}
                if not self._monitors and not self._launching:
                    return True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                if self._launching:
                    self._idle.wait(remaining)


if sys.platform == "win32":
    from ctypes import wintypes

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _BasicLimitInformation(ctypes.Structure):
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

    class _SecurityAttributes(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        ]

    class _ExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimitInformation),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _BasicAccountingInformation(ctypes.Structure):
        """``JOBOBJECT_BASIC_ACCOUNTING_INFORMATION`` (misma disposición que usa el worker en ``vfs_job_identity``)."""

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


class Win32JobObject:
    """Job Object kill-on-close con NOMBRE que contiene al worker y todos sus descendientes.

    El nombre lo elige el broker (inadivinable, un launch = un nombre) y el worker efectivo lo abre para
    comprobar que vive dentro (``vfs_job_identity``). Por eso la creación es **fail-closed**:

    * si el nombre ya existía (squatting, reutilización) NO se adopta ese Job: se cierra el handle y se falla;
    * la DACL es de SOLO CONSULTA para el propietario y los administradores: ningún otro proceso puede
      terminar el Job, cambiarle los límites (quitar ``KILL_ON_JOB_CLOSE``) ni asignarle procesos ajenos para
      aparentar pertenencia. El creador conserva su handle con acceso total (se otorga al crear). Es defensa en
      profundidad, no una frontera de confianza frente a un proceso del mismo usuario con inyección de código.
    """

    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
    _ERROR_ALREADY_EXISTS = 183
    _ERROR_ACCESS_DENIED = 5
    _SDDL_REVISION_1 = 1
    #: DACL protegida (sin herencia): solo ``JOB_OBJECT_QUERY`` (0x4) para el propietario y los administradores.
    _SDDL_SOLO_CONSULTA = "D:P(A;;0x4;;;OW)(A;;0x4;;;BA)"

    def __init__(self, name: str) -> None:
        if sys.platform != "win32":
            raise BridgeCommandError("Win32 Job Objects solo están disponibles en Windows")
        if _JOB_OBJECT_NAME.fullmatch(name) is None:
            raise BridgeCommandError("job_object ausente o con un formato no permitido")
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self._kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        self._kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        self._kernel32.SetInformationJobObject.restype = wintypes.BOOL
        self._kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self._kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        self._kernel32.QueryInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self._kernel32.QueryInformationJobObject.restype = wintypes.BOOL
        self._kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self._kernel32.TerminateJobObject.restype = wintypes.BOOL
        self._kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self._kernel32.TerminateProcess.restype = wintypes.BOOL
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32.CloseHandle.restype = wintypes.BOOL
        self._kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        self._kernel32.LocalFree.restype = ctypes.c_void_p
        self._handle: int | None = self._crear_con_nombre_y_dacl(name)
        info = _ExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = self._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = self._kernel32.SetInformationJobObject(
            self._handle,
            self._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            error = ctypes.get_last_error()
            try:
                raise BridgeCommandError(f"SetInformationJobObject falló: {error}")
            finally:
                self.close()

    def _crear_con_nombre_y_dacl(self, name: str) -> int:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        convertir = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
        convertir.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.DWORD),
        ]
        convertir.restype = wintypes.BOOL
        descriptor = ctypes.c_void_p()
        if not convertir(self._SDDL_SOLO_CONSULTA, self._SDDL_REVISION_1, ctypes.byref(descriptor), None):
            # Sin la DACL restrictiva NO se crea con la por defecto: más permisiva = menos contención.
            raise BridgeCommandError(f"no se pudo construir la DACL del Job: {ctypes.get_last_error()}")
        try:
            atributos = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
            ctypes.set_last_error(0)
            handle = self._kernel32.CreateJobObjectW(ctypes.byref(atributos), name)
            error = ctypes.get_last_error()
        finally:
            self._kernel32.LocalFree(descriptor)
        if not handle:
            if error == self._ERROR_ACCESS_DENIED:
                # Medido en Windows: si el nombre existe y OTRO Job (p. ej. uno nuestro con esta misma DACL de solo
                # consulta) lo tiene, CreateJobObjectW no puede abrirlo con acceso total y falla con ACCESS_DENIED en
                # lugar de ERROR_ALREADY_EXISTS. Sigue siendo un rechazo; solo se nombra con claridad.
                raise BridgeCommandError(
                    f"el Job {name} ya existe y no es accesible (ACCESS_DENIED): no se adopta (squatting o nombre reutilizado)"
                )
            raise BridgeCommandError(f"CreateJobObjectW falló: {error}")
        if error == self._ERROR_ALREADY_EXISTS:
            # CreateJobObjectW devuelve un handle al Job EXISTENTE: asignarle el worker sería meterlo en un
            # contenedor que no controlamos (quien lo creó puede quitarle KILL_ON_JOB_CLOSE o dejarlo vivir).
            if not self._kernel32.CloseHandle(handle):
                raise BridgeTerminationError(f"CloseHandle del Job preexistente falló: {ctypes.get_last_error()}")
            raise BridgeCommandError(f"el Job {name} ya existía: no se adopta (squatting o nombre reutilizado)")
        return int(handle)

    @property
    def handle_for_native_launch(self) -> int:
        """Handle prestado al proveedor: no autoriza cerrar ni reabrir por PID."""
        previous_error = getattr(self, "_close_error", None)
        if previous_error is not None:
            raise previous_error
        if self._handle is None:
            raise BridgeCommandError("Job Object ya cerrado")
        return int(self._handle)

    def assign(self, process_handle: int) -> None:
        previous_error = getattr(self, "_close_error", None)
        if previous_error is not None:
            raise previous_error
        if self._handle is None:
            raise BridgeCommandError("Job Object ya cerrado")
        if not self._kernel32.AssignProcessToJobObject(self._handle, process_handle):
            error = ctypes.get_last_error()
            self._kernel32.TerminateProcess(process_handle, 1)
            raise BridgeCommandError(f"AssignProcessToJobObject falló: {error}")

    def terminate(self) -> None:
        previous_error = getattr(self, "_close_error", None)
        if previous_error is not None:
            raise previous_error
        if self._handle is not None and not self._kernel32.TerminateJobObject(self._handle, 1):
            raise BridgeTerminationError(f"TerminateJobObject falló: {ctypes.get_last_error()}")

    def active_processes(self) -> int:
        previous_error = getattr(self, "_close_error", None)
        if previous_error is not None:
            raise previous_error
        if self._handle is None:
            raise BridgeCommandError("Job Object ya cerrado")
        info = _BasicAccountingInformation()
        returned = wintypes.DWORD(0)
        if not self._kernel32.QueryInformationJobObject(
            self._handle,
            self._JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
            ctypes.byref(returned),
        ):
            raise BridgeCommandError(
                f"QueryInformationJobObject(BasicAccountingInformation) falló: {ctypes.get_last_error()}"
            )
        return int(info.ActiveProcesses)

    def close(self) -> None:
        previous_error = getattr(self, "_close_error", None)
        if previous_error is not None:
            raise previous_error
        handle = getattr(self, "_handle", None)
        if handle is not None:
            # Consumir el intento antes de llamar al SO; un error no autoriza reintentar un valor reutilizable.
            self._handle = None
            if not self._kernel32.CloseHandle(handle):
                message = f"CloseHandle del Job {handle} falló: {ctypes.get_last_error()}"
                primary = sys.exception()
                if primary is not None:
                    message = f"{primary}; además {message}"
                self._close_error = BridgeTerminationError(message)
                # Conservar identidad diagnóstica del recurso fallido, sin habilitar
                # ningún operador ni otro intento de cierre sobre ese valor.
                self._handle = handle
                raise self._close_error from primary


_JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
_JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x00001000
_ERROR_ACCESS_DENIED = 5


def _query_current_process_job_limit_flags() -> int | None:
    """Devuelve ``LimitFlags`` del Job Object actual, o ``None`` si el proceso no pertenece a ningún Job.

    Según la documentación de Win32 para ``QueryInformationJobObject``, cuando ``hJob`` es ``NULL`` y el
    proceso llamador no está asociado a ningún Job Object, la llamada falla con ``ERROR_ACCESS_DENIED (5)``.
    """
    if sys.platform != "win32":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryInformationJobObject.restype = wintypes.BOOL
    info = _ExtendedLimitInformation()
    returned = wintypes.DWORD(0)
    ok = kernel32.QueryInformationJobObject(
        None,
        Win32JobObject._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(info),
        ctypes.sizeof(info),
        ctypes.byref(returned),
    )
    if not ok:
        err = ctypes.get_last_error()
        if err == _ERROR_ACCESS_DENIED:
            return None
        raise BridgeCommandError(f"QueryInformationJobObject falló en preflight de breakaway: {err}")
    return int(info.BasicLimitInformation.LimitFlags)


def verify_mo2_breakaway_allowed(*, query_flags: Callable[[], int | None] | None = None) -> None:
    """Falla cerrado antes de ``organizer.startApplication`` si MO2 no puede usar ``CREATE_BREAKAWAY_FROM_JOB``.

    En MO2 2.5.2 (``spawn.cpp``), ``startApplication`` llama a ``usvfsCreateProcessHooked`` con
    ``dwCreationFlags = CREATE_BREAKAWAY_FROM_JOB (0x01000000)``. Si ``ModOrganizer.exe`` corre dentro
    de un Job Object cuyo ``LimitFlags`` no incluye ``JOB_OBJECT_LIMIT_BREAKAWAY_OK (0x0800)`` ni
    ``JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK (0x1000)``, ``CreateProcessW`` falla con ``ERROR_ACCESS_DENIED (5)``
    y MO2 abre un diálogo modal de error en el hilo Qt que bloquea ``startApplication`` e induce una
    cuarentena espuria en el broker aunque jamás existió ningún proceso worker.
    """
    flags = (query_flags or _query_current_process_job_limit_flags)()
    if flags is None:
        return
    if not (flags & (_JOB_OBJECT_LIMIT_BREAKAWAY_OK | _JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK)):
        raise BridgeCommandError(
            f"ModOrganizer.exe corre dentro de un Job Object sin permiso de breakaway (LimitFlags={flags:#x}); "
            "MO2/USVFS pasa CREATE_BREAKAWAY_FROM_JOB y requiere JOB_OBJECT_LIMIT_BREAKAWAY_OK"
        )
