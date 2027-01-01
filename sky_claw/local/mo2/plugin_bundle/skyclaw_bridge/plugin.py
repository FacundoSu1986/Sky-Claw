"""Plugin Python mínimo de MO2 que actúa como broker de launch/cancel."""

from __future__ import annotations

import base64
import contextlib
import json
import pathlib
import queue
import select
import socket
import threading
import time
from collections.abc import Callable, Iterator

import mobase
from PyQt6.QtCore import QCoreApplication, QEvent, QObject, Qt, pyqtSignal, pyqtSlot, qInfo, qWarning

from . import activar_wb315, orden_loot, vista_activa, vista_stock
from .kernel_launch import (
    NativeJobListLauncher,
    NativeLaunchError,
    NativeProviderIntegrityError,
    cargar_portatil,
    load_lab_launcher,
)
from .portable import Salida
from .protocol import (
    JOB_LIST_V1,
    LATE_ASSIGN_V1,
    VfsFrameError,
    bundle_digest,
    recv_authenticated_message,
    send_authenticated_message,
)
from .runtime import (
    PROTOCOL_VERSION,
    BridgeCommandError,
    BridgeCommandInbox,
    BridgeEventOutbox,
    BridgeLaunchController,
    BridgeStartupGate,
    HandleAssignLauncher,
    ascii_safe_message,
    bridge_error_event_for_command,
    bridge_hello,
    flush_outbox,
    verify_mo2_breakaway_allowed,
)

_MAX_DESCRIPTOR_BYTES = 64 * 1024
# Identidad del código que MO2 CARGÓ: se calcula una sola vez, al importar el módulo. Recalcularla en cada hello leería el
# disco de ahora, y tras un reinstall con MO2 abierto afirmaría el digest del código nuevo sobre el viejo en ejecución.
_BUNDLE_DIGEST = bundle_digest(pathlib.Path(__file__).resolve().parent)


def _qt_warning(message: object) -> None:
    qWarning(ascii_safe_message(message))


def _qt_info(message: object) -> None:
    qInfo(ascii_safe_message(message))


class _QtCommandDispatcher(QObject):
    """Entrega comandos al hilo de la aplicación mediante una señal encolada."""

    command_ready = pyqtSignal()
    listas_actualizadas = pyqtSignal(object)

    def __init__(self, handler) -> None:
        super().__init__()
        self._handler = handler
        self._ventana: QObject | None = None
        self.cierre_mo2: threading.Event | None = None
        self.command_ready.connect(self._dispatch, Qt.ConnectionType.QueuedConnection)
        self.listas_actualizadas.connect(self._verificar_orden, Qt.ConnectionType.QueuedConnection)

    def observar_cierre(self, ventana: object) -> None:
        """MO2 puede postergar aboutToQuit hasta que termine el proceso lanzado."""
        if self._ventana is not None:
            return
        if not isinstance(ventana, QObject) or ventana.thread() != self.thread():
            _qt_warning("Sky-Claw no puede observar el cierre de la ventana principal de MO2")
            return
        ventana.installEventFilter(self)
        self._ventana = ventana
        self.cierre_mo2 = threading.Event()

    def eventFilter(self, observado: QObject, evento: QEvent) -> bool:  # noqa: N802 - API de Qt
        if observado is self._ventana and evento.type() == QEvent.Type.Close and self.cierre_mo2 is not None:
            self.cierre_mo2.set()
            _qt_info("Sky-Claw VFS Bridge: solicitud de cierre de la ventana principal de MO2")
        return False  # MO2 conserva la decisión sobre el cierre.

    @pyqtSlot(object)
    def _verificar_orden(self, comprobar: Callable[[], None]) -> None:
        comprobar()

    @pyqtSlot()
    def _dispatch(self) -> None:
        self._handler()


class _BridgeClient:
    """Socket en thread propio; nunca llama APIs de MO2 fuera del hilo Qt."""

    def __init__(
        self,
        *,
        descriptor_path: pathlib.Path,
        instance_id: str,
        launch_provider: str,
        inbox: BridgeCommandInbox,
        outgoing: BridgeEventOutbox,
        salida: Salida | None = None,
        notificar: Callable[[], None] | None = None,
    ) -> None:
        self._descriptor_path = descriptor_path
        self._instance_id = instance_id
        self._launch_provider = launch_provider
        self._inbox = inbox
        self._outgoing = outgoing
        self._salida = salida
        self._notificar = notificar
        self._stop = threading.Event()
        self._connection_lock = threading.Lock()
        self._connection: socket.socket | None = None
        self._thread = threading.Thread(
            target=self._run,
            name="skyclaw-mo2-bridge",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self, *, drain_timeout: float = 2.0) -> None:
        self._outgoing.wait_until_drained(timeout=drain_timeout)
        self._stop.set()
        with self._connection_lock:
            connection = self._connection
        if connection is not None:
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                connection.close()
        if self._thread.is_alive():
            self._thread.join(timeout=2)

    @contextlib.contextmanager
    def _track_connection(self, connection: socket.socket) -> Iterator[None]:
        with self._connection_lock:
            self._connection = connection
        try:
            yield
        finally:
            with self._connection_lock:
                if self._connection is connection:
                    self._connection = None

    def _load_descriptor(self) -> tuple[str, int, bytes, str, pathlib.Path]:
        path = self._descriptor_path
        if path.is_symlink() or path.stat().st_size > _MAX_DESCRIPTOR_BYTES:
            raise BridgeCommandError("descriptor inseguro o demasiado grande")
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("protocol_version") != PROTOCOL_VERSION:
            raise BridgeCommandError("descriptor incompatible")
        if raw.get("host") != "127.0.0.1" or raw.get("instance_id") != self._instance_id:
            raise BridgeCommandError("descriptor de host/instancia incorrecto")
        port = raw.get("port")
        token = raw.get("token")
        session_id = raw.get("session_id")
        jobs_root = raw.get("jobs_root")
        expires_at = raw.get("expires_at")
        if type(port) is not int or not 1 <= port <= 65_535:
            raise BridgeCommandError("puerto inválido en descriptor")
        if not all(isinstance(value, str) and value for value in (token, session_id, jobs_root)):
            raise BridgeCommandError("descriptor incompleto")
        if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
            raise BridgeCommandError("expires_at inválido")
        if float(expires_at) < time.time():
            raise BridgeCommandError("descriptor vencido")
        try:
            secret = base64.b64decode(token, altchars=b"-_", validate=True)
        except (TypeError, ValueError) as exc:
            raise BridgeCommandError("token inválido") from exc
        if len(secret) < 32:
            raise BridgeCommandError("token demasiado corto")
        jobs = pathlib.Path(jobs_root)
        if not jobs.is_absolute() or jobs.is_symlink():
            raise BridgeCommandError("jobs_root inseguro")
        assert isinstance(session_id, str)
        return "127.0.0.1", port, secret, session_id, jobs.resolve()

    def _run(self) -> None:
        delay = 0.25
        while not self._stop.is_set():
            try:
                # Sólo fuera de la conexión y en una copia dedicada. Se despierta
                # el mismo dispatcher Qt que procesa los demás eventos del bridge.
                if self._salida is not None and self._notificar is not None and self._salida.solicitada():
                    self._notificar()
                    self._stop.wait(0.5)
                    continue
                host, port, secret, session_id, jobs_root = self._load_descriptor()
                with (
                    socket.create_connection((host, port), timeout=3) as connection,
                    self._track_connection(connection),
                ):
                    connection.settimeout(5)
                    send_authenticated_message(
                        connection,
                        bridge_hello(
                            instance_id=self._instance_id,
                            session_id=session_id,
                            bundle_digest=_BUNDLE_DIGEST,
                            launch_provider=self._launch_provider,
                        ),
                        secret,
                    )
                    ack = recv_authenticated_message(connection, secret)
                    if ack.get("type") != "hello_ack":
                        raise BridgeCommandError("broker rechazó hello")
                    delay = 0.25
                    self._connected_loop(connection, secret, jobs_root)
            except (OSError, ValueError, json.JSONDecodeError, VfsFrameError, BridgeCommandError) as exc:
                if not self._stop.wait(delay):
                    _qt_warning(f"Sky-Claw bridge desconectado: {exc}")
                delay = min(delay * 2, 5.0)

    def _connected_loop(
        self,
        connection: socket.socket,
        secret: bytes,
        jobs_root: pathlib.Path,
    ) -> None:
        while not self._stop.is_set():
            # Único consumidor del outbox: un evento que falla vuelve al FRENTE (orden preservado tras reconectar).
            flush_outbox(self._outgoing, lambda event: send_authenticated_message(connection, event, secret))
            readable, _, _ = select.select([connection], [], [], 0.1)
            if not readable:
                continue
            message = recv_authenticated_message(connection, secret)
            if message.get("type") in (activar_wb315.PREVER, activar_wb315.ACTIVAR):
                # Sólo en memoria, después de recibirlo. No reutilizar callbacks
                # de la conexión anterior si Qt se quedó esperando un refresco.
                def vigente() -> bool:
                    with self._connection_lock:
                        return self._connection is connection and not self._stop.is_set()

                message = {**message, "_vigente_qt": vigente}
            self._inbox.deliver(message, jobs_root=jobs_root)


class SkyClawBridgePlugin(mobase.IPlugin):
    """Bridge delgado: socket/validación + ``startApplication`` explícito."""

    def __init__(self) -> None:
        super().__init__()
        self._organizer = None
        self._dispatcher: _QtCommandDispatcher | None = None
        self._client: _BridgeClient | None = None
        self._startup_gate: BridgeStartupGate | None = None
        self._controller: BridgeLaunchController | None = None
        self._salida: Salida | None = None
        self._saliendo = False
        self._native_launcher: NativeJobListLauncher | HandleAssignLauncher | None = None
        self._commands: queue.Queue[dict[str, object]] = queue.Queue()
        self._outgoing = BridgeEventOutbox()
        self._shutdown_thread: threading.Thread | None = None

    def init(self, organizer: mobase.IOrganizer) -> bool:
        self._organizer = organizer
        try:
            config_path = pathlib.Path(__file__).with_name("bridge_config.json")
            config = json.loads(config_path.read_text(encoding="utf-8"))
            if not isinstance(config, dict) or config.get("protocol_version") != PROTOCOL_VERSION:
                raise BridgeCommandError("bridge_config tiene una version incompatible")
            raw_descriptor = pathlib.Path(config["descriptor_path"])
            raw_worker = pathlib.Path(config["worker_executable"])
            instance_id = config["instance_id"]
            raw_prefix = config.get("worker_prefix", ["--vfs-worker"])
            if not isinstance(instance_id, str) or not instance_id:
                raise BridgeCommandError("instance_id invalido")
            if instance_id in (".", "..") or any(char in instance_id for char in ("/", "\\", "\x00")):
                raise BridgeCommandError("instance_id inseguro")
            if not isinstance(raw_prefix, list):
                raise BridgeCommandError("worker_prefix debe ser una lista")
            worker_prefix = tuple(raw_prefix)
            if raw_descriptor.is_symlink() or raw_worker.is_symlink():
                raise BridgeCommandError("la configuracion fija no admite symlinks")
            descriptor = raw_descriptor.resolve()
            worker = raw_worker.resolve()
            if not descriptor.is_absolute() or not worker.is_file():
                raise BridgeCommandError("configuración de rutas inválida")
            if not worker_prefix or any(not isinstance(arg, str) or not arg for arg in worker_prefix):
                raise BridgeCommandError("worker_prefix inválido")
        except (
            OSError,
            KeyError,
            TypeError,
            ValueError,
            json.JSONDecodeError,
            BridgeCommandError,
        ) as exc:
            _qt_warning(f"Sky-Claw VFS Bridge no pudo cargar bridge_config.json: {exc}")
            return False

        launch_provider = self._configurar_proveedor(config, organizer)
        # jobs_root llega en el descriptor de sesión. Se actualiza en el primer
        # launch antes de crear el controller, siempre en el hilo Qt.
        app = QCoreApplication.instance()
        if app is None:
            _qt_warning("Sky-Claw VFS Bridge requiere una aplicación Qt activa")
            return False
        if self._salida is not None and (
            worker != self._salida.raiz / "candidate/mit/SkyClawApp.exe" or worker_prefix != ("--vfs-worker",)
        ):
            _qt_warning("Sky-Claw VFS Bridge no admite este worker de la copia")
            return False
        self._dispatcher = _QtCommandDispatcher(self._drain_commands)
        self._dispatcher.moveToThread(app.thread())
        inbox = BridgeCommandInbox(
            commands=self._commands,
            notify=self._dispatcher.command_ready.emit,
        )
        self._bridge_config = (descriptor, worker, instance_id, worker_prefix)
        self._client = _BridgeClient(
            descriptor_path=descriptor,
            instance_id=instance_id,
            launch_provider=launch_provider,
            inbox=inbox,
            outgoing=self._outgoing,
            salida=self._salida,
            notificar=self._dispatcher.command_ready.emit,
        )
        self._startup_gate = BridgeStartupGate(self._start_client)
        app.aboutToQuit.connect(self._shutdown)
        try:
            organizer.onUserInterfaceInitialized(self._on_ui_ready)
        except Exception as exc:
            _qt_warning(f"Sky-Claw VFS Bridge no pudo registrar onUserInterfaceInitialized: {exc}")
            return False
        _qt_info("Sky-Claw VFS Bridge cargado; esperando inicializacion de la UI de MO2")
        return True

    def _configurar_proveedor(self, config: dict[str, object], organizer: mobase.IOrganizer) -> str:
        self._native_launcher = None
        self._salida = None
        if "stock_profile" in config and "stock_launch" not in config:
            return "incompatible"
        if "stock_launch" in config:
            if "native_launch" in config:
                return "incompatible"
            try:
                self._salida = vista_stock.sesion(
                    pathlib.Path(__file__).resolve().parents[2], config["stock_launch"], config.get("stock_profile")
                )
            except (OSError, TypeError, ValueError, RuntimeError) as exc:
                _qt_warning(f"Sky-Claw VFS Bridge no admitió la copia stock: {exc}")
                return "incompatible"
        if "native_launch" not in config:
            # MO2 stock (instalación normal, sin el proveedor de laboratorio): asignación por HANDLE, sin PID. Sólo
            # cuando NO hay configuración nativa: un JobList configurado y roto sigue fallando cerrado abajo.
            self._native_launcher = HandleAssignLauncher()
            return LATE_ASSIGN_V1
        try:
            native_config = config["native_launch"]
            if not isinstance(native_config, dict):
                raise NativeLaunchError("native_launch debe ser un objeto cerrado")
            if "portable_launch" in native_config:
                self._native_launcher, self._salida = cargar_portatil(
                    native_config,
                    mo2_root=pathlib.Path(__file__).resolve().parents[2],
                    game_directory=lambda: pathlib.Path(organizer.managedGame().gameDirectory().absolutePath()),
                )
            else:
                self._native_launcher = load_lab_launcher(
                    native_config,
                    mo2_root=pathlib.Path(__file__).resolve().parents[2],
                    game_directory=lambda: pathlib.Path(organizer.managedGame().gameDirectory().absolutePath()),
                )
        except NativeProviderIntegrityError as exc:
            _qt_warning(f"Sky-Claw VFS Bridge rechazó la integridad del proveedor: {exc}")
            return "altered"
        except (NativeLaunchError, OSError, TypeError, ValueError) as exc:
            _qt_warning(f"Sky-Claw VFS Bridge no admite el proveedor: {exc}")
            return "incompatible"
        return JOB_LIST_V1

    def _on_ui_ready(self, main_window: object = None) -> None:
        if self._dispatcher is not None:
            try:
                self._dispatcher.observar_cierre(main_window)
            except (AttributeError, RuntimeError, TypeError) as exc:
                _qt_warning(f"Sky-Claw no pudo instalar el observador de cierre de MO2: {exc}")
        if self._startup_gate is not None:
            self._startup_gate.mark_ui_ready(main_window)

    def _start_client(self) -> None:
        if self._client is not None:
            if isinstance(self._salida, vista_stock.SalidaStock):
                try:
                    self._salida.exigir_juego(self._organizer)
                except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
                    _qt_warning(f"Sky-Claw no puede abrir la sesión de MO2 original: {exc}")
                    return
            self._client.start()
            _qt_info("Sky-Claw VFS Bridge iniciado tras inicializacion de la UI de MO2")

    def _salir_si_inactivo(self) -> None:
        """Exclusivo de la copia. Sólo el hilo Qt solicita la salida normal de su aplicación."""
        if self._salida is None or not self._salida.solicitada() or not self._commands.empty():
            return
        if self._controller is not None and not self._controller.preparar_salida_normal():
            return
        if isinstance(self._salida, vista_stock.SalidaStock):
            try:
                self._salida.exigir_juego(self._organizer)
                self._salida.exportar(self._organizer)
            except Exception as exc:
                # La ausencia de una lectura completa impide el build. Qt puede salir igualmente.
                _qt_warning(f"Sky-Claw no pudo exportar la vista de MO2: {type(exc).__name__}")
        try:
            self._salida.confirmar()
        except (OSError, ValueError) as exc:
            _qt_warning(f"Sky-Claw bridge no pudo confirmar la salida de Qt: {exc}")
            return
        self._saliendo = True
        QCoreApplication.quit()

    def _drain_commands(self) -> None:
        if self._salida is not None and not self._saliendo:
            self._salir_si_inactivo()
        if self._saliendo:
            return
        for _ in range(16):
            try:
                message = self._commands.get_nowait()
            except queue.Empty:
                return
            jobs_root = pathlib.Path(str(message.pop("_jobs_root", "")))
            if (
                message.get("type") in ("health", "asentar_orden_loot", activar_wb315.PREVER, activar_wb315.ACTIVAR)
                and "wb315" in message
            ):
                # Qt ya tiene que reconocer el juego y el perfil. Una consulta
                # health nunca pasa por la recarga posterior a LOOT.
                disponible = (
                    self._shutdown_thread is None
                    and self._salida is None
                    and isinstance(self._native_launcher, HandleAssignLauncher)
                    and self._startup_gate is not None
                    and self._startup_gate.is_ready
                )
                if message.get("type") in (activar_wb315.PREVER, activar_wb315.ACTIVAR):
                    vigente = message.pop("_vigente_qt", None)
                    if self._dispatcher is None or not callable(vigente):
                        continue
                    activar_wb315.atender(
                        message,
                        pathlib.Path(__file__).resolve().parents[2],
                        self._organizer if disponible else None,
                        self._controller.admitir_wb315 if self._controller is not None else None,
                        vigente,
                        self._outgoing.put,
                        self._dispatcher.listas_actualizadas.emit,
                    )
                    continue
                if message.get("type") == "asentar_orden_loot":
                    if self._dispatcher is None:
                        continue
                    orden_loot.asentar(
                        message,
                        pathlib.Path(__file__).resolve().parents[2],
                        self._organizer if disponible else None,
                        self._controller.consumir_orden_loot if self._controller is not None else None,
                        self._outgoing.put,
                        self._dispatcher.listas_actualizadas.emit,
                    )
                    continue
                self._outgoing.put(
                    vista_activa.responder(
                        message, pathlib.Path(__file__).resolve().parents[2], self._organizer if disponible else None
                    )
                )
                continue
            try:
                if self._controller is None:
                    descriptor, worker, _instance_id, worker_prefix = self._bridge_config
                    self._controller = BridgeLaunchController(
                        organizer=self._organizer,
                        worker_executable=worker,
                        worker_prefix=worker_prefix,
                        descriptor_path=descriptor,
                        jobs_root=jobs_root,
                        send_event=self._outgoing.put,
                        breakaway_checker=verify_mo2_breakaway_allowed,
                        ready_checker=self._startup_gate.require_ready if self._startup_gate is not None else None,
                        log_info=lambda msg: qInfo(ascii_safe_message(msg)),
                        native_launcher=self._native_launcher,
                        cierre_mo2=self._dispatcher.cierre_mo2 if self._dispatcher is not None else None,
                    )
                message_type = message.get("type")
                if message_type == "launch_worker":
                    self._controller.launch(message)
                elif message_type == "cancel":
                    self._controller.cancel(message)
                elif message_type == "health":
                    self._outgoing.put(
                        {
                            "protocol_version": PROTOCOL_VERSION,
                            "type": "event",
                            "event": "bridge_health",
                        }
                    )
                else:
                    raise BridgeCommandError(f"operación no permitida: {message_type!r}")
            except (OSError, RuntimeError, ValueError) as exc:
                _qt_warning(f"Sky-Claw bridge rechazó comando: {exc}")
                self._outgoing.put(bridge_error_event_for_command(message, exc))

    def _shutdown(self) -> None:
        if self._shutdown_thread is not None:
            return
        if self._controller is not None:
            try:
                self._controller.stop()
            except (OSError, RuntimeError) as exc:
                _qt_warning(f"Sky-Claw bridge no pudo pedir terminación al cerrar: {exc}")
        # aboutToQuit corre en Qt: ni el join de procesos ni el drenaje de sockets pueden bloquear ese hilo.
        self._shutdown_thread = threading.Thread(target=self._shutdown_drain, name="skyclaw-vfs-shutdown", daemon=True)
        self._shutdown_thread.start()

    def _shutdown_drain(self) -> None:
        try:
            if self._controller is not None and not self._controller.wait_for_monitors(timeout=2.0):
                _qt_warning("Sky-Claw bridge cerró sin drenar todos los monitores; terminalidad no acreditada")
        finally:
            if self._client is not None:
                self._client.stop(drain_timeout=2.0)

    def name(self) -> str:
        return "Sky-Claw VFS Bridge"

    def author(self) -> str:
        return "Sky-Claw"

    def description(self) -> str:
        return "Lanza workers allowlisted de Sky-Claw bajo el perfil USVFS solicitado."

    def version(self):
        return mobase.VersionInfo(1, 0, 0)

    def settings(self) -> list[mobase.PluginSetting]:
        return []

    def enabledByDefault(self) -> bool:  # noqa: N802 - override de la API MO2
        return True
