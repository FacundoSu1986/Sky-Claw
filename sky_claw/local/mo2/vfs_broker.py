"""Broker asíncrono entre el daemon Sky-Claw y el bridge cargado por MO2."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import errno
import functools
import hashlib
import json
import logging
import math
import os
import pathlib
import secrets
import stat
import sys
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from datetime import UTC, datetime
from enum import Enum
from typing import TYPE_CHECKING, Any, Final

import psutil

from sky_claw.app.core.vida_de_proceso import proceso_dueno_sigue_vivo
from sky_claw.app.security.file_permissions import restrict_to_owner
from sky_claw.app.security.path_validator import PathViolationError, assert_safe_component
from sky_claw.local.mo2.bridge_bundle import digest_del_bundle_del_producto
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import JOB_LIST_V1, PROVEEDORES_DE_LANZAMIENTO
from sky_claw.local.mo2.vfs_attestation import VfsAttestationChallenge
from sky_claw.local.mo2.vfs_contracts import (
    ATRIBUCION_DE_SKYRIM_VERIFICADA,
    NGIO_BROKERED_UNAVAILABLE,
    TOOL_IDS_QUE_EXIGEN_JOB_LIST,
    VFS_MANIFEST_PROTOCOL_VERSION,
    VFS_PROTOCOL_VERSION,
    VfsJob,
    VfsJobResult,
    VfsProtocolError,
    VfsSessionEvent,
    parse_worker_event,
)
from sky_claw.local.mo2.vfs_ipc import (
    VfsFrameError,
    read_authenticated_message,
    write_authenticated_message,
)
from sky_claw.local.mo2.vfs_job_identity import generar_nombre_de_job
from sky_claw.local.mo2.vfs_manifest import VfsWorkerManifest, write_worker_manifest
from sky_claw.local.mo2.vfs_session import VfsProcessSession
from sky_claw.local.mo2.wb315_transaction import fenced_io, fenced_task

if TYPE_CHECKING:
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.activar_wb315 import Cambio
    from sky_claw.local.mo2.wb315_orden import OrdenAsentada

logger = logging.getLogger(__name__)

#: Razón de la cuarentena que deja reclamar el lock de un broker que murió sin cerrar. Es la única sin job: la GUI
#: la deja liberar (:attr:`VfsExecutionBroker.cuarentena_liberable_por_el_operador`).
RAZON_LOCK_HUERFANO_RECLAMADO = "reclamación de lock huérfano tras salida no limpia de broker previo"

_BRIDGE_CONNECT_TIMEOUT = 10.0
_DESCRIPTOR_TTL_SECONDS = 24 * 60 * 60
# El broker vive toda la sesión de la app y el bridge y el worker rechazan un descriptor vencido: se renueva cada hora
# (con la misma identidad) para que nunca venza mientras el broker vive. Un fallo se reintenta en el tick siguiente.
_DESCRIPTOR_RENEWAL_SECONDS = 60 * 60
# Con un worker arrancando (lee el descriptor una vez, antes de su hello) la renovación se pospone y reintenta cada tanto.
_DESCRIPTOR_RENEWAL_DEFER_SECONDS = 1.0
_COOPERATIVE_CANCEL_GRACE_SECONDS = 0.5
# Si el bridge (MO2) se desconecta con un job en vuelo, el fence terminal espera
# su reconexión para recibir el worker_exit; pasada esta ventana sin reconectar
# se cierra el fence con terminalidad desconocida y cuarentena durable. La
# desconexión por sí sola no demuestra que el Job esté vacío.
_BRIDGE_LOSS_FENCE_GRACE_SECONDS = 30.0
#: Herramientas cuya espera del RESULTADO también corta al vencer esa gracia sin bridge. Sin el corte, un MO2 cerrado a
#: mitad de la corrida deja la espera hasta el plazo del job (hasta 600 s en BodySlide: hallazgo A2 del rig 2026-12-04).
#: Decisión del propietario (2026-12-14): solo BodySlide; las demás conservan su plazo. Ancla por igualdad literal en
#: ``tests/test_vfs_teardown_deadline.py``.
TOOLS_QUE_CORTAN_SIN_BRIDGE: Final[frozenset[str]] = frozenset({"bodyslide"})
# Deadline hard para la confirmación de worker_exit cuando el bridge MO2 permanece conectado tras solicitar terminación.
# Condición 4 del HOLD (política de teardown), decidida por el propietario el 2026-11-21: el rig real midió colas de
# 35 s (R0 ronda 7, control) y 43 s (identidad del Job) con el worker ya terminado; con 30 s caían en cuarentena. 90 s
# las cubre con más de 2x de margen. Pasado el plazo sigue siendo fail-closed: cuarentena y VfsTeardownDeadlineError.
_CONNECTED_WORKER_EXIT_DEADLINE_SECONDS = 90.0
# Política de teardown TRAS el resultado: si el job_result ya llegó y el worker_exit se demora más que esta gracia, el
# broker le pide al bridge cerrar el Job (el ``cancel`` de siempre) en vez de esperar, con el bridge conectado, hasta el
# deadline duro y poner la instancia en cuarentena. Un MO2 real midió 0,23-0,75 s entre job_result y worker_exit en lo
# normal y colas de ~22 s y ~43 s por la salida lenta del bootloader (1 de 24 corridas terminó en cuarentena con el
# resultado ya recibido): ~7x la peor demora normal. NO cambia el deadline duro ni la cuarentena: ``worker_exit`` solo se
# emite con el Job VACÍO, y si el bridge no puede cerrarlo, la cuarentena sigue igual.
_POST_RESULT_CANCEL_GRACE_SECONDS = 5.0
#: Código con el que el bridge termina un Job (``Win32JobObject.terminate`` del plugin): Windows lo informa como salida
#: del proceso lanzado, tape lo que tape. El plugin no puede importar ``sky_claw``: un test ancla que sean iguales.
_CODIGO_DEL_CIERRE_DEL_BRIDGE: Final = 1
# Ventana de gracia acotada para permitir el replay de worker_exit si el bridge MO2
# reconecta tras vencer el deadline conectado original.
_BRIDGE_RECONNECT_REPLAY_GRACE_SECONDS = 2.0
# La cola de eventos de lifecycle no tiene consumidor obligatorio; se acota para
# que no crezca sin límite durante la vida del daemon (drop-oldest).
_MAX_BUFFERED_EVENTS = 256
# Cola por job de una sesión: el worker sólo emite dos eventos por corrida, así
# que un tope chico alcanza; si se llena, es un worker desbocado y se falla
# cerrado (nada de drop silencioso en el camino que alimenta al daemon).
_MAX_EVENTOS_DE_SESION = 64


async def _cancel_and_join(task: asyncio.Future[Any]) -> None:
    """Cancela una future auxiliar del fence y absorbe su cancelación esperada."""
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


#: Atributo que marca una excepción de ``open_session`` levantada ANTES de crear
#: el driver: ningún mensaje ``launch`` salió hacia el bridge, así que no existe
#: worker cuya terminalidad haya que demostrar. Es deliberadamente distinto de la
#: marca de terminalidad confirmada de ``rollback_veto``: dice «no se remitió»,
#: no «se observó la salida», y sólo lo lee quien sabe distinguirlo.
JOB_NO_REMITIDO_ATTR = "vfs_job_no_remitido"

#: Qué hacer cuando el bridge no se conectó y no dio motivo: casi siempre, MO2 está cerrado.
_SIN_BRIDGE_ABRI_MO2 = ": ¿está MO2 abierto? Abrí MO2 (el puente de Sky-Claw se conecta solo) y volvé a intentar."


def marcar_job_no_remitido(exc: BaseException | None) -> None:
    """Marca una excepción de apertura levantada antes de remitir el job."""
    if exc is not None:
        setattr(exc, JOB_NO_REMITIDO_ATTR, True)


def job_no_remitido(exc: BaseException) -> bool:
    """True si la excepción prueba que el job nunca se remitió al bridge."""
    return getattr(exc, JOB_NO_REMITIDO_ATTR, False) is True


@dataclasses.dataclass(frozen=True, slots=True)
class _SesionFallidaConfirmada:
    """Identidad del broker para el informe. No otorga control del proceso ni habilita el rollback."""

    job_id: str
    job_object: str


_SESION_FALLIDA_ATTR = "_vfs_sesion_fallida_confirmada"


def sesion_fallida_confirmada(exc: BaseException, *, job_id: str) -> _SesionFallidaConfirmada | None:
    """Lee solo la identidad de esta apertura, con salida nativa confirmada y sin veto posterior."""
    from sky_claw.app.db.rollback_veto import exception_confirms_terminality, exception_forbids_rollback

    identidad = getattr(exc, _SESION_FALLIDA_ATTR, None)
    if not isinstance(identidad, _SesionFallidaConfirmada) or identidad.job_id != job_id:
        return None
    if job_no_remitido(exc) or not exception_confirms_terminality(exc) or exception_forbids_rollback(exc):
        return None
    return identidad


def vfs_instance_id(mo2_root: pathlib.Path) -> str:
    """Deriva un identificador estable sin filtrar la ruta local por IPC/logs."""
    normalized = os.path.normcase(str(mo2_root.resolve())).casefold()
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return f"mo2-{digest}"


def _es_la_misma_ruta(a: pathlib.Path, b: pathlib.Path) -> bool:
    """¿*a* y *b* nombran el mismo archivo? Compara sin distinguir mayúsculas en Windows; si difieren, prueba la identidad
    en disco (nombres cortos 8.3, junctions). Ante la duda (``samefile`` falla) son distintas."""
    if os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b))):
        return True
    try:
        return os.path.samefile(a, b)
    except (OSError, ValueError):
        return False


def lock_de_instancia_tiene_dueno_vivo(lock_path: pathlib.Path) -> bool:
    """¿El lock de instancia en ``lock_path`` pertenece a un proceso que sigue vivo?

    Es la ÚNICA definición de «lock huérfano»: el broker la usa al arrancar y ``vfs_quarantine`` (la superficie de
    operador de la cuarentena) la usa para decidir si puede liberar. Conservadora: ante la duda, el dueño está vivo.
    """
    try:
        raw = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return True
    if isinstance(raw, dict) and raw.get("quarantined"):
        # Si el lock está envenenado por cuarentena fail-closed, nunca se considera huérfano ni libre
        return True
    pid = raw.get("pid") if isinstance(raw, dict) else None
    if type(pid) is not int or pid <= 0:
        return True
    return proceso_dueno_sigue_vivo(pid, raw.get("create_time") if isinstance(raw, dict) else None)


class _RechazoVista(Enum):
    """Una consulta no es un fence. Perderla nunca acredita la salida de un worker."""

    SIN_CONEXION = "MO2 se desconectó durante la consulta"
    NO_CONFIRMADA = "MO2 no confirmó la vista solicitada"


class VfsBrokerError(RuntimeError):
    """Error de lifecycle o protocolo del broker VFS."""


class VfsInstanceBusyError(VfsBrokerError):
    """Otro proceso vivo de Sky-Claw ya tiene tomada la instancia MO2."""


def adquirir_guardia_de_instancia(state_dir: pathlib.Path, instance_id: str) -> int:
    """Toma la guardia exclusiva sin modificar la metadata de ownership."""
    try:
        nombre = assert_safe_component(instance_id, field="instance_id")
    except PathViolationError as exc:
        raise VfsBrokerError(str(exc)) from exc
    guard = state_dir / f".{nombre}.guard"
    for path in (guard, *guard.parents):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise VfsBrokerError("reparse point en guardia de instancia")
    descriptor = os.open(guard, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(descriptor)
        # Con la guardia tomada, ``locking`` da EACCES y ``flock`` da EAGAIN. Otro errno no dice que la tenga alguien.
        tomada = exc.errno in (errno.EACCES, errno.EAGAIN)
        raise (VfsInstanceBusyError if tomada else VfsBrokerError)(
            f"la instancia {nombre} ya esta poseida por otro broker o no es verificable"
        ) from exc
    return descriptor


class VfsInstanceQuarantinedError(VfsBrokerError):
    """La instancia MO2 está en cuarentena por un trabajo previo con terminalidad desconocida."""


class VfsTeardownError(VfsBrokerError):
    """Fallo en el teardown del worker; la terminalidad del proceso es indeterminada."""


class VfsTeardownDeadlineError(VfsTeardownError):
    """El teardown del worker no concluyó antes del deadline con el bridge conectado."""


class VfsBridgeTerminationError(VfsTeardownError):
    """El bridge reportó un error al intentar terminar el Job Object del worker."""


class VfsBridgeLostTeardownError(VfsTeardownError):
    """El bridge MO2 se perdió y no volvió a tiempo: nadie confirmó que el Job del worker quedó vacío (F1)."""


class VfsBridgeDisconnectedError(VfsBrokerError):
    """El bridge MO2 se desconectó con trabajos pendientes."""


class _BridgeSinEscrituraError(VfsBridgeDisconnectedError):
    """Sin transporte antes de intentar escribir la trama. Es seguro esperar otra conexión."""


class VfsBridgeLaunchError(VfsBrokerError):
    """MO2 rechazó el launch antes de iniciar un worker utilizable."""


class _LanzamientoNoRemitidoError(VfsBridgeLaunchError):
    """El broker rechazó el lanzamiento localmente, antes de intentar escribir la trama."""


class VfsBridgeProviderError(_LanzamientoNoRemitidoError):
    """El broker rechazó un launch antes de enviar la trama por falta de capacidad."""


_MARCA_RECHAZO_BREAKAWAY = "sin permiso de breakaway"
_PISTA_BREAKAWAY = (
    " — Remediación: el proceso que lanza MO2 hereda un Job Object que no permite breakaway (pasa al "
    "correrlo desde el shell de un IDE o de un agente). Cerrá el ModOrganizer.exe que quedó abierto dentro "
    "de ese Job y volvé a lanzar MO2 (o el arnés que lo lanza) fuera de él, por ejemplo con Start-Process "
    "desde una consola PowerShell propia o con Win32_Process.Create; ver "
    "docs/operations/loot_smoke_rig.md (F-02)."
)


def pista_de_lanzamiento(detalle: str) -> str:
    """Agrega la remediación al rechazo de breakaway del bridge; cualquier otro detalle pasa intacto.

    La pista vive en el host y no en el bundle del bridge, porque la identidad del bundle está anclada.
    """
    if _MARCA_RECHAZO_BREAKAWAY in detalle:
        return detalle + _PISTA_BREAKAWAY
    return detalle


class VfsJobTimeoutError(VfsBrokerError):
    """El worker no reportó resultado antes del timeout del job.

    ``fase`` dice dónde se quedó (``lanzamiento``: el bridge no confirmó el launch; ``arranque``: el worker no llegó a
    conectarse; ``ejecucion``: ya estaba trabajando) y ``hitos`` los segundos, desde el registro del job, de cada hito
    alcanzado. Ambos son ``None``/vacíos si el error no lo construyó el broker.
    """

    def __init__(self, message: str = "", *, fase: str | None = None, hitos: Mapping[str, float] | None = None) -> None:
        super().__init__(message)
        self.fase = fase
        self.hitos: dict[str, float] = dict(hitos or {})


class VfsWorkerDisconnectedError(VfsBrokerError):
    """El worker termino sin entregar un VfsJobResult canonico."""


class VfsResultValidationError(VfsBrokerError):
    """El resultado no corresponde al job y attestation que autorizó el daemon."""


def _recoger_deslenlace_del_driver(driver: asyncio.Task[VfsJobResult]) -> None:
    """Marca como observada la excepción de un driver que el caller pudo abandonar.

    ``Task.exception()`` no consume ni transforma el desenlace: si el caller
    llama después ``session.result()``, sigue levantando la misma causa. Sin
    este ownership, una sesión abandonada deja la task con excepción no
    recuperada y asyncio reporta "Task exception was never retrieved" al
    recolectarla — ruido que tapa la causa real del job.
    """
    if driver.cancelled():
        return
    error = driver.exception()
    if error is not None:
        logger.debug("desenlace de sesión todavía no consumido: %s", error, extra={"vfs_error": type(error).__name__})


@dataclasses.dataclass(frozen=True, slots=True)
class _RaicesEfectivas:
    """Raíces resueltas que viajan al manifiesto firmado del worker."""

    data_root: pathlib.Path
    mods_dir: pathlib.Path
    install_root: pathlib.Path


@dataclasses.dataclass(slots=True)
class _CierreWb:
    """Vínculo efímero del lanzamiento contenido con su único canal de cierre. Nunca prueba de terminalidad."""

    bridge: asyncio.StreamWriter
    salida: asyncio.Future[int | None]
    objeto: str
    worker: asyncio.StreamWriter | None = None
    listo: asyncio.Event = dataclasses.field(default_factory=asyncio.Event)
    token_confirmado: str | None = dataclasses.field(default=None, repr=False)


class VfsExecutionBroker:
    """Servidor loopback autenticado y serializado por instancia de MO2."""

    def __init__(
        self,
        *,
        instance_id: str,
        state_dir: pathlib.Path,
        secret: bytes | None = None,
        descriptor_hardener: Callable[[pathlib.Path], None] = restrict_to_owner,
        fence_grace_seconds: float = _BRIDGE_LOSS_FENCE_GRACE_SECONDS,
        connected_worker_exit_deadline_seconds: float = _CONNECTED_WORKER_EXIT_DEADLINE_SECONDS,
        bridge_reconnect_replay_grace_seconds: float = _BRIDGE_RECONNECT_REPLAY_GRACE_SECONDS,
        post_result_cancel_grace_seconds: float = _POST_RESULT_CANCEL_GRACE_SECONDS,
        expected_bundle_digest: str | None = None,
        descriptor_renewal_seconds: float = _DESCRIPTOR_RENEWAL_SECONDS,
        mo2_root: pathlib.Path | None = None,
        perfil_lectura_wb315: str | None = None,
    ) -> None:
        try:
            self._instance_id = assert_safe_component(instance_id, field="instance_id")
        except PathViolationError as exc:
            raise VfsBrokerError(str(exc)) from exc
        if not math.isfinite(post_result_cancel_grace_seconds) or post_result_cancel_grace_seconds <= 0:
            # Un valor absurdo apagaría la política (o la dispararía de inmediato) sin que nadie se entere.
            raise VfsBrokerError(
                f"post_result_cancel_grace_seconds debe ser un número positivo y finito: {post_result_cancel_grace_seconds!r}"
            )
        self._post_result_cancel_grace = post_result_cancel_grace_seconds
        if (
            not math.isfinite(descriptor_renewal_seconds)
            or descriptor_renewal_seconds <= 0
            or descriptor_renewal_seconds >= _DESCRIPTOR_TTL_SECONDS
        ):
            # Un intervalo absurdo dejaría vencer el descriptor (o lo reescribiría sin pausa) sin que nadie se entere.
            raise VfsBrokerError(
                "descriptor_renewal_seconds debe ser un número positivo, finito y menor que la vida del descriptor "
                f"({_DESCRIPTOR_TTL_SECONDS}s): {descriptor_renewal_seconds!r}"
            )
        self._descriptor_renewal = descriptor_renewal_seconds
        # Renovación del descriptor (F1). ``_descriptor_port`` es el puerto publicado (la identidad no cambia al renovar).
        # ``_descriptor_retirado`` lo fija ``close()`` bajo ``_descriptor_lock`` ANTES de borrar el archivo: una escritura
        # que ya estaba en un hilo no puede resucitarlo después del cierre.
        self._descriptor_port: int | None = None
        self._descriptor_lock = threading.Lock()
        self._descriptor_retirado = False
        self._renovacion_del_descriptor: asyncio.Task[None] | None = None
        # Limpio mientras una renovación escribe el descriptor: el registro de un job lo espera (ver
        # ``_esperar_sin_renovacion_del_descriptor``).
        self._sin_renovacion_en_vuelo = asyncio.Event()
        self._sin_renovacion_en_vuelo.set()
        # Identidad del bundle que debe declarar el bridge (H-5). ``None`` = la del bundle de ESTE producto; se inyecta
        # solo para probar. ``_bridge_rechazado`` guarda el último motivo accionable para decírselo a quien espera.
        self._expected_bundle_digest = expected_bundle_digest
        self._bridge_rechazado: str | None = None
        self._bridge_launch_provider: object = None
        # Raíz de la instancia MO2 (donde está ``plugins/skyclaw_bridge``): con ella, ``start()`` compara el descriptor
        # que el bridge instalado va a buscar con el que este broker publica. ``None`` = no se compara (tests).
        self._mo2_root = None if mo2_root is None else mo2_root.resolve()
        self.perfil_lectura_wb315 = perfil_lectura_wb315
        self.orden_lectura_wb315: OrdenAsentada | None = None
        self._state_dir = state_dir.resolve()
        self._session_id = str(uuid.uuid4())
        self._jobs_root = self._state_dir / "jobs"
        self._jobs_dir = self._jobs_root / self._session_id
        self._descriptor_path = self._state_dir / f"{self._instance_id}.json"
        self._instance_lock_path = self._state_dir / f".{self._instance_id}.lock"
        self._quarantine_path = self._state_dir / f".{self._instance_id}.quarantine"
        self._secret = secret or secrets.token_bytes(32)
        if len(self._secret) < 32:
            raise VfsBrokerError("el secreto del broker debe tener al menos 32 bytes")
        self._hardener = descriptor_hardener
        self._fence_grace = fence_grace_seconds
        self._connected_worker_exit_deadline = connected_worker_exit_deadline_seconds
        self._bridge_reconnect_replay_grace = bridge_reconnect_replay_grace_seconds
        self._bridge_connected_at: float | None = None
        # Instante (loop clock) de la última pérdida: desde ahí corre la gracia de reconexión.
        self._bridge_lost_at: float | None = None
        self._bridge_connect_count: int = 0
        self._job_replay_deadlines: dict[str, float] = {}
        self._quarantine_reason: str | None = None
        self._quarantined_job_id: str | None = None
        self._quarantined_job_object: str | None = None
        self._quarantine_persistence_failed: bool = False
        self._reclaimed_orphan_lock: bool = False
        self._server: asyncio.AbstractServer | None = None
        self._bridge_writer: asyncio.StreamWriter | None = None
        self._consulta_wb315: tuple[str, asyncio.Future[str | _RechazoVista]] | None = None
        self._bridge_task: asyncio.Task[None] | None = None
        self._worker_writers: set[asyncio.StreamWriter] = set()
        self._worker_by_job: dict[str, asyncio.StreamWriter] = {}
        self._client_tasks: set[asyncio.Task[None]] = set()
        self._bridge_ready = asyncio.Event()
        # Se activa cuando el bridge se desconecta y se limpia al (re)conectar;
        # el fence terminal lo usa para acotar la espera de worker_exit.
        self._bridge_lost = asyncio.Event()
        self._instance_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._manifest_admission_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Future[VfsJobResult]] = {}
        self._pending_context: dict[str, tuple[VfsJob, VfsAttestationChallenge]] = {}
        self._worker_exit: dict[str, asyncio.Future[int | None]] = {}
        self._apagado_anunciado = False
        self._pandora_sin_cierre_mo2: set[str] = set()
        # Jobs que el broker mandó cerrar con su resultado YA recibido. Después del ``worker_exit`` solo quedan los que
        # terminaron por ese pedido (``_salida_causada_por_el_cierre_pedido``).
        self._cierres_tras_resultado: set[str] = set()
        # Hitos por job (reloj monótono): ``registrado`` más los que llegan (``launch_ack``, ``worker_hello``,
        # ``job_result``, ``worker_exit``). Solo sirven para atribuir la fase de un timeout; no deciden nada.
        self._hitos: dict[str, dict[str, float]] = {}
        self._termination_tasks: dict[str, asyncio.Task[None]] = {}
        self._worker_cancel_tokens: dict[str, tuple[str, float]] = {}
        self._cooperative_cancellations: set[str] = set()
        self._cierres_wb: dict[str, _CierreWb] = {}
        # Routing de eventos mid-job por job: una sesión se suscribe ANTES de
        # enviar launch_worker, así que un tool_started jamás puede caer en una
        # ventana sin suscriptor ni despertar a la sesión de otro job.
        self._job_event_queues: dict[str, asyncio.Queue[VfsSessionEvent]] = {}
        self._session_drivers: dict[str, asyncio.Task[VfsJobResult]] = {}
        self._events: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=_MAX_BUFFERED_EVENTS)
        self._bridge_events_dropped = 0
        self._closing = False
        self._admissions_closed = False
        self._owns_instance_file_lock = False
        self._ownership_guard_fd: int | None = None
        self._ownership_holds = 0
        self._titular_etapa6: asyncio.Task[Any] | None = None
        self._cerrado_por_app = False
        # El bridge acredita JobList desde la creación. Tras el ack y el hello
        # del mismo Job, el broker autoriza la attestation y la herramienta,
        # siempre que el job siga vigente.
        self._launch_acked: set[str] = set()
        self._supervised_sent: set[str] = set()
        # El worker efectivo puede ser hijo del bootloader. Abre y verifica el Job
        # que el broker nombra en launch_worker y el bridge confirma en launch_ack.
        self._job_objects: dict[str, str] = {}

    @property
    def descriptor_path(self) -> pathlib.Path:
        return self._descriptor_path

    @property
    def admite_ngio(self) -> bool:
        """El worker acredita la identidad y la salida de Skyrim que exige B4, con cualquiera de los dos proveedores."""
        return ATRIBUCION_DE_SKYRIM_VERIFICADA

    @property
    def trabajo_en_curso(self) -> bool:
        """Si un job o una sesión de esta instancia tiene tomado el lock (cualquier superficie: GUI o agente LLM).

        El lock de instancia se retiene durante todo el job y toda la sesión (ADR 0007), así que también cubre las
        corridas que el agente deja en segundo plano. Lo usa el cierre de la GUI (rig MVP P21) para no cortarlas.
        """
        return self._instance_lock.locked() or self._titular_etapa6 is not None

    @property
    def quarantine_reason(self) -> str | None:
        """Razón de la cuarentena activa si la instancia está aislada por terminalidad desconocida."""
        return self._quarantine_reason

    @property
    def cuarentena_liberable_por_el_operador(self) -> bool:
        """La cuarentena es la del lock huérfano reclamado, sin job y sin trabajos en curso (rig MVP 2026-12-07, P12).

        Es el único caso que la GUI deja liberar con el broker vivo: no hay un job cuya terminalidad dudar, sólo un
        Sky-Claw anterior que se cerró sin limpiar. Cualquier otra cuarentena (con job, marcador ilegible, lock
        envenenado) sigue siendo ``--mode vfs-quarantine`` con Sky-Claw cerrado.
        """
        return (
            self._quarantine_reason == RAZON_LOCK_HUERFANO_RECLAMADO
            and self._quarantined_job_id is None
            and self._titular_etapa6 is None
            and not any(not salida.done() for salida in self._worker_exit.values())
        )

    def _load_quarantine(self, *, reclamar: bool = False) -> None:
        """Publicar el veto bajo la guardia del SO antes de retirar metadata huérfana."""
        if reclamar:
            if self._ownership_guard_fd is None:
                raise VfsBrokerError("reclamación sin guardia de instancia")
            path = self._quarantine_path
            info = self._instance_lock_path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & 0x400
                or info.st_size > 65536
            ):
                raise VfsBrokerError("metadata de reclamación ambigua")
            payload: dict[str, Any] = {
                "job_id": None,
                "session_id": self._session_id,
                "pid": os.getpid(),
                "reason": RAZON_LOCK_HUERFANO_RECLAMADO,
                "timestamp": time.time(),
            }
            previo = json.loads(self._instance_lock_path.read_text(encoding="utf-8"))
            if (
                not isinstance(previo, dict)
                or previo.get("quarantined")
                or previo.get("job_id")
                or previo.get("job_object")
            ):
                raise VfsInstanceQuarantinedError("el lock previo requiere reconciliación explícita")
            try:
                destino = path.open("xb")
            except FileExistsError:
                # Incluso un marcador ilegible debe conservarse. No seguir un alias.
                meta = path.lstat()
                if (
                    not stat.S_ISREG(meta.st_mode)
                    or meta.st_nlink != 1
                    or getattr(meta, "st_file_attributes", 0) & 0x400
                ):
                    raise VfsBrokerError("marcador de cuarentena ambiguo") from None
            else:
                with destino:
                    destino.write(json.dumps(payload, sort_keys=True).encode("utf-8"))
                    destino.flush()
                    os.fsync(destino.fileno())
                self._hardener(path)
            if not path.is_file() or not os.path.samestat(info, self._instance_lock_path.lstat()):
                raise VfsBrokerError("cambió el testigo de reclamación")

        if self._quarantine_path.exists():
            try:
                raw = json.loads(self._quarantine_path.read_text(encoding="utf-8"))
                reason = raw.get("reason", "terminalidad indeterminada previa")
                self._quarantine_reason = str(reason) or "cuarentena sin motivo legible"
                self._quarantined_job_id = raw.get("job_id")
                raw_job_object = raw.get("job_object")
                self._quarantined_job_object = raw_job_object if isinstance(raw_job_object, str) else None
            except Exception:
                self._quarantine_reason = "marcador de cuarentena presente pero ilegible (fail-closed)"
                self._quarantined_job_id = None
                self._quarantined_job_object = None
            return

        if self._instance_lock_path.exists():
            try:
                raw_lock = json.loads(self._instance_lock_path.read_text(encoding="utf-8"))
                if isinstance(raw_lock, dict) and raw_lock.get("quarantined"):
                    self._quarantine_reason = str(raw_lock.get("quarantine_reason", "envenenamiento fail-closed"))
                    self._quarantined_job_id = raw_lock.get("job_id")
                    raw_job_object = raw_lock.get("job_object")
                    self._quarantined_job_object = raw_job_object if isinstance(raw_job_object, str) else None
                    self._quarantine_persistence_failed = True
                    return
            except Exception:
                pass

        if reclamar or self._reclaimed_orphan_lock:
            raise VfsInstanceQuarantinedError("desapareció el veto de un lock huérfano reclamado")

        self._quarantine_reason = None
        self._quarantined_job_id = None
        self._quarantine_persistence_failed = False

    def _marcar_terminalidad_desconocida(self, job_id: str, reason: str) -> VfsBridgeTerminationError:
        """Persiste el veto antes de despertar a quienes podrían restaurar archivos."""
        error = VfsBridgeTerminationError(reason)
        self._quarantine_instance(job_id, reason, exc=error)
        for future in (self._worker_exit.get(job_id), self._pending.get(job_id)):
            if future is not None and not future.done():
                future.set_exception(error)
        return error

    def _quarantine_instance(
        self,
        job_id: str,
        reason: str,
        *,
        exc: BaseException | None = None,
    ) -> None:
        self._quarantine_reason = reason
        self._quarantined_job_object = self._job_objects.get(job_id) or (
            self._quarantined_job_object if self._quarantined_job_id == job_id else None
        )
        self._quarantined_job_id = job_id
        payload = {
            "job_id": job_id,
            "job_object": self._quarantined_job_object,
            "session_id": self._session_id,
            "pid": os.getpid(),
            "reason": reason,
            "error_type": type(exc).__name__ if exc is not None else None,
            "detail": str(exc) if exc is not None else None,
            "timestamp": time.time(),
        }
        tmp = self._quarantine_path.with_name(f".{self._quarantine_path.name}.{uuid.uuid4().hex}.tmp")
        try:
            tmp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
            self._hardener(tmp)
            os.replace(tmp, self._quarantine_path)
            logger.critical(
                "Instancia %s puesta en CUARENTENA por terminalidad desconocida del job %s: %s",
                self._instance_id,
                job_id,
                reason,
                extra={"instance_id": self._instance_id, "job_id": job_id, "quarantine_reason": reason},
            )
        except Exception:
            self._quarantine_persistence_failed = True
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
            logger.critical("No se pudo persistir el marcador de cuarentena para %s", self._instance_id, exc_info=True)
            try:
                poison_payload = json.dumps(
                    {
                        "pid": os.getpid(),
                        "create_time": self._create_time_propio(),
                        "session_id": self._session_id,
                        "quarantined": True,
                        "quarantine_reason": f"emergencia fail-closed por falla de persistencia: {reason}",
                        "job_id": job_id,
                        "job_object": self._quarantined_job_object,
                    },
                    sort_keys=True,
                ).encode("utf-8")
                self._escribir_lock_propio(poison_payload)
            except Exception:
                pass

    @staticmethod
    def _create_time_propio() -> float | None:
        """``create_time`` de este proceso (``None`` si psutil no lo puede leer): su identidad contra el reciclado de PID."""
        try:
            create_time: float | None = psutil.Process(os.getpid()).create_time()
        except psutil.Error:
            return None
        return create_time

    def _crear_payload_de_identidad(self) -> bytes:
        """Crea el payload JSON de identidad del proceso dueño del lock (pid, session_id, create_time).

        create_time proporciona identidad estable contra el reciclado de PID del SO,
        manejando psutil.Error de forma homogénea tanto en adquisición como en reconciliación.
        """
        return json.dumps(
            {
                "pid": os.getpid(),
                "session_id": self._session_id,
                "create_time": self._create_time_propio(),
            },
            sort_keys=True,
        ).encode("utf-8")

    def _reconciliar_lock_de_instancia_limpio(self) -> None:
        """Reconcilia el lock de instancia en disco eliminando marcas de cuarentena si el broker es el dueño."""
        if not self._owns_instance_file_lock or not self._instance_lock_path.exists():
            return
        self._escribir_lock_propio(self._crear_payload_de_identidad())

    def _escribir_lock_propio(self, payload: bytes) -> None:
        """Todos los reescritores verifican la misma identidad, también en emergencia."""
        if not self._owns_instance_file_lock:
            raise VfsBrokerError("no se posee el lock de instancia")
        try:
            owner = json.loads(self._instance_lock_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise VfsBrokerError("no se pudo verificar el dueño del lock para reconciliar") from exc
        if not isinstance(owner, dict) or owner.get("session_id") != self._session_id:
            raise VfsBrokerError("el lock pertenece a otro dueño; no se reemplaza")
        self._instance_lock_path.write_bytes(payload)

    def _registrar_prueba_terminal_tardia(self, job_id: str, job_object: str, exit_code: int) -> None:
        """Registra en el marcador, UNA vez, la prueba terminal tardía del Job en cuarentena. NO libera.

        Decisión del dueño (RC6): la terminalidad confirmada no acredita integridad de inputs ni de perfil ni que el
        rollback se haya hecho, y el broker no puede verificar esas cosas. Por eso un ``worker_exit`` tardío sólo
        actualiza el conocimiento de terminalidad: el marcador (evidencia) se conserva con su motivo e identidad
        originales y la instancia sigue bloqueada hasta que el operador la libere con evidencia (``release_quarantine``).
        Sólo cuenta la identidad EXACTA (job_id + job_object de la cuarentena); un recibo repetido no reescribe la prueba.
        """
        if (job_id, job_object) != (self._quarantined_job_id, self._quarantined_job_object):
            return
        try:
            raw = json.loads(self._quarantine_path.read_text(encoding="utf-8"))
            if (
                not isinstance(raw, dict)
                or (raw.get("job_id"), raw.get("job_object")) != (job_id, job_object)
                or "late_terminal_proof" in raw
            ):
                return
            raw["late_terminal_proof"] = {
                "job_id": job_id,
                "job_object": job_object,
                "exit_code": exit_code,
                "wait_ok": True,
                "job_empty": True,
                "session_id": self._session_id,
                "timestamp": time.time(),
            }
            tmp = self._quarantine_path.with_name(f".{self._quarantine_path.name}.{uuid.uuid4().hex}.tmp")
            try:
                tmp.write_text(json.dumps(raw, sort_keys=True), encoding="utf-8")
                self._hardener(tmp)
                os.replace(tmp, self._quarantine_path)
            finally:
                with contextlib.suppress(OSError):
                    tmp.unlink(missing_ok=True)
        except (OSError, ValueError):
            # Sin marcador legible (vía de emergencia: lock envenenado) no hay dónde registrar: la cuarentena sigue igual.
            logger.warning("No se pudo registrar la prueba terminal tardía del job %s; la cuarentena sigue", job_id)
            return
        logger.critical(
            "Prueba terminal tardía registrada para el job %s en cuarentena; la instancia %s SIGUE en cuarentena "
            "hasta que el operador la libere con evidencia",
            job_id,
            self._instance_id,
        )

    def _limpiar_estado_de_cuarentena(self) -> None:
        self._quarantine_reason = None
        self._quarantined_job_id = None
        self._quarantined_job_object = None
        self._quarantine_persistence_failed = False
        self._reclaimed_orphan_lock = False

    async def release_quarantine(self, *, evidence: str) -> None:
        """Reconcilia la cuarentena mientras este broker conserva su guardia."""
        if not isinstance(evidence, str) or not evidence.strip():
            raise VfsBrokerError("se requiere evidencia explícita para levantar la cuarentena")

        async with self._close_lock, self._instance_lock:
            self._exigir_titular()
            if self._server is None:
                raise VfsBrokerError("la reconciliación en vivo requiere la guardia de un broker iniciado")
            # Mutación breve de metadata, en el mismo turno que la reconciliación
            # por recibo tardío. El orden disco → memoria conserva la cuarentena ante fallo.
            self.assert_instance_owned()
            self._reconciliar_lock_de_instancia_limpio()
            self._quarantine_path.unlink(missing_ok=True)
            self._limpiar_estado_de_cuarentena()
            logger.critical(
                "Cuarentena de la instancia %s liberada por operador: %s",
                self._instance_id,
                evidence,
                extra={"instance_id": self._instance_id, "evidence": evidence},
            )

    async def start(self) -> None:
        """Publica una sesión nueva; es idempotente mientras siga activa."""
        # El hilo de adquisición no se cancela con su await. Drenarlo bajo el
        # mismo mutex de close impide soltar la guardia mientras puede publicar.
        async with self._close_lock:
            self._exigir_titular()
            await self._iniciar_bajo_mutex()

    async def _iniciar_bajo_mutex(self) -> None:
        if self._server is not None:
            return
        startup = asyncio.ensure_future(self._start_unlocked())
        cancelled = False
        while not startup.done():
            try:
                await asyncio.shield(startup)
            except asyncio.CancelledError:
                cancelled = True
            except BaseException:
                break  # La excepción se recupera una vez con result().
        try:
            startup.result()
            if cancelled:
                raise asyncio.CancelledError
        except BaseException:
            cleanup = asyncio.ensure_future(self._close_unlocked())
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    continue
            cleanup.result()
            raise

    async def _start_unlocked(self) -> None:
        if self._server is not None:
            return
        self._closing = False
        self._admissions_closed = False
        await asyncio.to_thread(self._acquire_instance_file_lock)
        await asyncio.to_thread(self._load_quarantine)
        try:
            server = await asyncio.start_server(self._handle_connection, "127.0.0.1", 0)
            self._server = server
            socket = server.sockets[0]
            port = int(socket.getsockname()[1])
            await asyncio.to_thread(self._write_descriptor, port)
            # Diagnóstico del bridge instalado (P2). Va DENTRO del ``try`` y después de publicar el descriptor (la
            # comparación en disco lo necesita): una cancelación acá limpia como cualquier otra del arranque, y el
            # método nunca lanza ``Exception``, así que no tumba un arranque sano.
            await asyncio.to_thread(self._verificar_el_descriptor_del_bridge_instalado)
            self._renovacion_del_descriptor = asyncio.create_task(
                self._renovar_el_descriptor(),
                name=f"vfs-descriptor-renewal-{self._instance_id}",
            )
        except BaseException:
            await self._detener_la_renovacion_del_descriptor()
            active_server = self._server
            if active_server is not None:
                active_server.close()
                await active_server.wait_closed()
            self._server = None
            await asyncio.to_thread(self._release_instance_file_lock)
            raise

    def _verificar_el_descriptor_del_bridge_instalado(self) -> None:
        """¿El bridge instalado busca el descriptor donde este broker lo publica? (rig 2026-12-07, P2)

        El instalador fija ``descriptor_path`` en ``bridge_config.json`` con el HOME de quien instaló (``Path.home()``,
        que en Windows sale de ``USERPROFILE``) y el broker lo publica bajo el HOME de quien corre. Si el perfil de
        usuario cambió entre instalar y correr, el bridge nunca encuentra el descriptor y la espera terminaba en "no se
        conectó" sin motivo. El motivo queda en ``_bridge_rechazado``, como el del digest distinto; las rutas (que
        llevan el nombre de usuario) van solo al log del operador.

        Si lo que difiere es el NOMBRE del descriptor (``<instancia>.json``), el bridge se instaló para otra instancia de
        MO2 (otro ``--mo2-root``), no con otro perfil: el motivo lo distingue para no mandar al operador a cambiar de
        cuenta sin arreglar nada.

        Es un diagnóstico, no un gate: el bridge igual no conectaría, así que no bloquea el arranque, y una config
        ausente no deja motivo y una ilegible deja uno que no acusa al perfil. Nunca lanza ``Exception``.
        """
        try:
            self._comparar_el_descriptor_del_bridge_instalado()
        except Exception:
            logger.warning("No se pudo comparar el descriptor del MO2 bridge instalado", exc_info=True)

    def _comparar_el_descriptor_del_bridge_instalado(self) -> None:
        if self._mo2_root is None:
            return
        config = self._mo2_root / "plugins" / "skyclaw_bridge" / "bridge_config.json"
        try:
            datos = json.loads(config.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, UnicodeError, ValueError) as exc:
            logger.warning("No se pudo leer %s para comparar el descriptor del bridge", config, exc_info=True)
            # Presente pero ilegible: JSON roto, o endurecida owner-only por OTRA cuenta (DEPLOYMENT.md). No se pudo
            # comparar, así que no se acusa al perfil; pero la espera dice qué hacer en vez de un "no se conectó" mudo.
            # Solo el tipo del error: el mensaje y la ruta llevan el nombre de usuario.
            self._bridge_rechazado = (
                f"no se pudo leer la bridge_config.json del MO2 bridge instalado ({type(exc).__name__}). Reinstalá el "
                "puente con `--mode install-vfs-bridge` desde el usuario con el que corre Sky-Claw, y reabrí MO2 "
                "(la ruta está en el log del broker)"
            )
            return
        declarado = datos.get("descriptor_path") if isinstance(datos, dict) else None
        if not isinstance(declarado, str) or not declarado:
            return
        descriptor_declarado = pathlib.Path(declarado)
        if _es_la_misma_ruta(descriptor_declarado, self._descriptor_path):
            return
        if os.path.normcase(descriptor_declarado.name) != os.path.normcase(self._descriptor_path.name):
            causa = "es de otra instancia de MO2 (se instaló con otro --mo2-root)"
            arreglo = "con `--mo2-root` apuntando a esta instancia"
        else:
            causa = "se instaló con otro perfil de usuario (USERPROFILE) que el que corre Sky-Claw"
            arreglo = "desde el mismo usuario y USERPROFILE con el que corre Sky-Claw"
        logger.warning(
            "El MO2 bridge instalado (%s) busca el descriptor del broker en %s, pero este broker lo publica en %s: %s.",
            config,
            declarado,
            self._descriptor_path,
            causa,
            extra={"event": "bridge_descriptor_mismatch", "operation": "vfs_broker"},
        )
        self._bridge_rechazado = (
            f"el MO2 bridge instalado busca el descriptor del broker en otra carpeta: {causa}. Reinstalá el puente con "
            f"`--mode install-vfs-bridge` {arreglo}, y reabrí MO2 (las rutas están en el log del broker)"
        )

    def _acquire_instance_file_lock(self) -> None:
        """Serializa reclamación y vida del owner con una lease real del SO.

        El archivo .guard permanece: borrarlo permitiría bloquear dos inodos.
        La metadata .lock conserva las reglas de crash/cuarentena anteriores.
        """
        self._state_dir.mkdir(parents=True, exist_ok=True)
        if self._ownership_guard_fd is not None:
            raise VfsBrokerError("el broker ya posee la guardia de instancia")
        self._ownership_guard_fd = adquirir_guardia_de_instancia(self._state_dir, self._instance_id)
        try:
            self._acquire_instance_lock_metadata()
        except BaseException:
            self._release_ownership_guard()
            raise

    def _release_ownership_guard(self) -> None:
        descriptor, self._ownership_guard_fd = self._ownership_guard_fd, None
        if descriptor is not None:
            # Cerrar el descriptor libera el lock del kernel incluso tras excepción.
            os.close(descriptor)

    def assert_instance_owned(self) -> None:
        """Fence previo a snapshot/restauración; metadata ajena nunca autoriza."""
        try:
            if not self._owns_instance_file_lock or self._ownership_guard_fd is None:
                raise VfsBrokerError("ownership de instancia no disponible")
            guard = self._state_dir / f".{self._instance_id}.guard"
            if not os.path.samestat(guard.lstat(), os.fstat(self._ownership_guard_fd)):
                raise VfsBrokerError("cambió la identidad de la guardia de instancia")
            info = self._instance_lock_path.lstat()
            if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400 or info.st_size > 65536:
                raise VfsBrokerError("metadata de ownership no es un archivo propio")
            raw = json.loads(self._instance_lock_path.read_text(encoding="utf-8"))
            if (
                not isinstance(raw, dict)
                or raw.get("session_id") != self._session_id
                or raw.get("pid") != os.getpid()
                or raw.get("create_time") != psutil.Process(os.getpid()).create_time()
            ):
                raise VfsBrokerError("cambió el owner de instancia")
        except (OSError, ValueError, psutil.Error) as exc:
            raise VfsBrokerError("no se pudo verificar ownership de instancia") from exc

    def _exigir_titular(self) -> None:
        if self._titular_etapa6 is not None and (
            self._cerrado_por_app or self._titular_etapa6 is not asyncio.current_task()
        ):
            raise VfsBrokerError("la instancia está reservada por Stage 6 o en cierre")

    @contextlib.asynccontextmanager
    async def prestamo_etapa6(self, *, construir: bool) -> AsyncIterator[None]:
        """Un único emisor. Otro submit no puede entrar entre el health y la recuperación."""
        titular = asyncio.current_task()
        async with self._close_lock:
            if (
                titular is None
                or self._titular_etapa6 is not None
                or self._ownership_holds
                or self._instance_lock.locked()
                or self._manifest_admission_lock.locked()
                or self._pending
                or self._session_drivers
                or self._termination_tasks
                or any(not salida.done() for salida in self._worker_exit.values())
                or (construir and (self._bridge_writer is not None or self._client_tasks))
            ):
                raise VfsBrokerError("no se puede reservar un broker ocupado")
            prestado = self._server is not None
            self._titular_etapa6 = titular
            self._cerrado_por_app = False
        try:
            yield
        finally:
            await fenced_task(self._devolver_etapa6(prestado))

    async def _devolver_etapa6(self, prestado: bool) -> None:
        async with self._close_lock:
            try:
                if prestado and not self._cerrado_por_app and self._server is None:
                    # La recuperación necesita cerrar sockets. Reponer la sesión
                    # del dueño vuelve a leer su cuarentena bajo la guardia del SO.
                    await self._iniciar_bajo_mutex()
            finally:
                self._titular_etapa6 = None
                self._cerrado_por_app = False

    def cierre_para_recuperacion(self) -> Callable[[], Awaitable[None]]:
        """Delega sólo el cierre del transporte a la tarea que drena el teardown."""
        titular = self._titular_etapa6
        if titular is None or titular is not asyncio.current_task() or not self._ownership_holds:
            raise VfsBrokerError("cierre de recuperación sin titular")

        async def cerrar() -> None:
            async with self._close_lock:
                if titular is not self._titular_etapa6 or not self._ownership_holds:
                    raise VfsBrokerError("venció el préstamo para recuperación")
                await fenced_task(self._close_unlocked())

        return cerrar

    @contextlib.asynccontextmanager
    async def hold_instance_ownership(self) -> AsyncIterator[None]:
        """Mantiene la guardia hasta finalizar recuperación, incluso tras close()."""
        async with self._close_lock:
            self._exigir_titular()
            prestado = self._server is not None
            if not prestado:
                await self._iniciar_bajo_mutex()
            try:
                await asyncio.to_thread(self.assert_instance_owned)
                if prestado and self._quarantine_path.exists():
                    await asyncio.to_thread(self._load_quarantine)
                self._ownership_holds += 1
            except BaseException:
                if not prestado:
                    await fenced_task(self._close_unlocked())
                raise
        try:
            yield
        finally:
            await fenced_task(self._finish_ownership_hold(prestado))

    async def _finish_ownership_hold(self, prestado: bool) -> None:
        async with self._close_lock:
            try:
                if not prestado:
                    await self._close_unlocked()
            finally:
                self._ownership_holds -= 1
                if self._server is None and self._ownership_holds == 0:
                    await asyncio.to_thread(self._release_instance_file_lock)

    def _acquire_instance_lock_metadata(self) -> None:
        for _attempt in range(2):
            try:
                descriptor = os.open(
                    self._instance_lock_path,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                    0o600,
                )
            except FileExistsError as exc:
                if self._instance_lock_owner_alive():
                    try:
                        raw_existing = json.loads(self._instance_lock_path.read_text(encoding="utf-8"))
                        if isinstance(raw_existing, dict) and raw_existing.get("quarantined"):
                            reason = str(raw_existing.get("quarantine_reason", "cuarentena persistida en lock"))
                            raise VfsInstanceQuarantinedError(
                                f"la instancia {self._instance_id} está en cuarentena fail-closed: {reason}"
                            ) from exc
                    except (OSError, UnicodeError, json.JSONDecodeError):
                        raw_existing = None
                    pid = raw_existing.get("pid") if isinstance(raw_existing, dict) else None
                    if type(pid) is not int or pid <= 0:
                        # Dañado (un corte de luz, por ejemplo): se niega igual, pero no se afirma que haya otro abierto.
                        raise VfsBrokerError(
                            f"el lock de la instancia {self._instance_id} no dice de quién es: {self._instance_lock_path}"
                        ) from exc
                    raise VfsInstanceBusyError(
                        f"la instancia {self._instance_id} ya esta poseida por otro broker"
                    ) from exc
                self._load_quarantine(reclamar=True)
                self._reclaimed_orphan_lock = True
                self._instance_lock_path.unlink()
                continue
            try:
                payload = self._crear_payload_de_identidad()
                os.write(descriptor, payload)
            finally:
                os.close(descriptor)
            try:
                self._hardener(self._instance_lock_path)
            except BaseException:
                self._instance_lock_path.unlink(missing_ok=True)
                raise
            self._owns_instance_file_lock = True
            return
        raise VfsBrokerError(f"no se pudo reclamar el lock de la instancia {self._instance_id}")

    def _instance_lock_owner_alive(self) -> bool:
        return lock_de_instancia_tiene_dueno_vivo(self._instance_lock_path)

    def _release_instance_file_lock(self) -> None:
        if self._ownership_holds:
            return
        try:
            self._release_instance_lock_metadata()
        finally:
            self._release_ownership_guard()

    def _release_instance_lock_metadata(self) -> None:
        if not self._owns_instance_file_lock:
            return
        if self._quarantine_persistence_failed:
            logger.critical(
                "Reteniendo lock de instancia %s fail-closed debido a falla previa de persistencia de cuarentena",
                self._instance_id,
            )
            try:
                poison_payload = json.dumps(
                    {
                        "pid": os.getpid(),
                        "create_time": self._create_time_propio(),
                        "session_id": self._session_id,
                        "quarantined": True,
                        "quarantine_reason": f"emergencia fail-closed retenida: {self._quarantine_reason}",
                        "job_id": self._quarantined_job_id,
                        "job_object": self._quarantined_job_object,
                    },
                    sort_keys=True,
                ).encode("utf-8")
                self._escribir_lock_propio(poison_payload)
            except Exception:
                pass
            return
        try:
            raw = json.loads(self._instance_lock_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or raw.get("session_id") != self._session_id:
                logger.warning("El lock de instancia cambio de owner; no se elimina")
                return
        except FileNotFoundError:
            return
        except (OSError, UnicodeError, json.JSONDecodeError):
            logger.warning("No se pudo verificar el owner del lock de instancia", exc_info=True)
            return
        finally:
            self._owns_instance_file_lock = False
        self._instance_lock_path.unlink(missing_ok=True)

    def _write_descriptor(self, port: int) -> None:
        self._state_dir.mkdir(parents=True, exist_ok=True)
        self._jobs_dir.mkdir(parents=True, exist_ok=True)
        self._hardener(self._state_dir)
        self._hardener(self._jobs_dir)
        with self._descriptor_lock:
            self._descriptor_port = port
            self._descriptor_retirado = False
            self._publicar_descriptor_bloqueado()

    def _renovar_descriptor(self) -> None:
        """Reescribe el descriptor con un vencimiento fresco y la MISMA identidad; no-op si ``close()`` ya lo retiró."""
        with self._descriptor_lock:
            if self._descriptor_retirado or self._descriptor_port is None:
                return
            self._publicar_descriptor_bloqueado()

    def _retirar_descriptor(self) -> None:
        """Borra el descriptor y prohíbe renovarlo: una renovación en vuelo no puede resucitarlo tras el cierre."""
        with self._descriptor_lock:
            self._descriptor_retirado = True
            self._descriptor_path.unlink(missing_ok=True)

    def _publicar_descriptor_bloqueado(self) -> None:
        """Escritura atómica (temporal + ``os.replace``). Se llama con ``_descriptor_lock`` tomado."""
        descriptor = {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "host": "127.0.0.1",
            "port": self._descriptor_port,
            "token": base64.urlsafe_b64encode(self._secret).decode("ascii"),
            "instance_id": self._instance_id,
            "session_id": self._session_id,
            # El bridge puede permanecer cargado al cambiar de broker.
            # Sólo el directorio privado de publicación cambia de propietario.
            "jobs_root": str(self._jobs_root),
            "expires_at": time.time() + _DESCRIPTOR_TTL_SECONDS,
        }
        tmp = self._descriptor_path.with_name(f".{self._descriptor_path.name}.{uuid.uuid4().hex}.tmp")
        try:
            tmp.write_text(json.dumps(descriptor, sort_keys=True), encoding="utf-8")
            self._hardener(tmp)
            os.replace(tmp, self._descriptor_path)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    async def _renovar_el_descriptor(self) -> None:
        """Renueva el descriptor cada ``_descriptor_renewal`` segundos mientras el broker vive (F1).

        El broker vive toda la sesión de la app y el bridge y el worker rechazan un descriptor vencido: sin renovar,
        pasadas 24 h el bridge no podría reconectar (ni traer el ``worker_exit`` que libera una cuarentena) y ningún
        worker nuevo arrancaría. Un fallo se loguea y se reintenta en el tick siguiente (en Windows ``os.replace`` falla
        si un lector tiene el destino abierto justo en ese instante). Si aun así venciera, el bridge no reconecta y el
        fence termina en cuarentena: sigue siendo fail-closed.

        Exclusión con el arranque del worker: el worker lee el descriptor UNA vez, antes de su hello, y no reintenta; en
        Windows, leerlo mientras ``os.replace`` lo reemplaza da ``PermissionError``. Por eso no se renueva con un worker
        arrancando, y mientras dura la escritura ningún job se registra (``_esperar_sin_renovacion_del_descriptor``). El
        chequeo y el ``clear()`` van sin ``await`` en medio: en el event loop son atómicos respecto del registro.
        """
        while True:
            await asyncio.sleep(self._descriptor_renewal)
            while self._hay_un_worker_arrancando():
                await asyncio.sleep(min(self._descriptor_renewal, _DESCRIPTOR_RENEWAL_DEFER_SECONDS))
            self._sin_renovacion_en_vuelo.clear()
            escritura = asyncio.ensure_future(asyncio.to_thread(self._renovar_descriptor))
            try:
                await asyncio.shield(escritura)
            except asyncio.CancelledError:
                # La escritura sigue en su hilo aunque cancelen esta tarea: no se libera a quien registra jobs hasta
                # que termine (un worker lanzado ahora la encontraría a medio reemplazar).
                await asyncio.wait({escritura})
                if not escritura.cancelled() and escritura.exception() is not None:
                    logger.warning(
                        "La renovación del descriptor en vuelo al detenerse falló", exc_info=escritura.exception()
                    )
                raise
            except Exception:
                logger.warning(
                    "No se pudo renovar el descriptor del broker VFS %s; se reintenta en %.0fs",
                    self._instance_id,
                    self._descriptor_renewal,
                    exc_info=True,
                    extra={"event": "descriptor_renewal_failed", "operation": "vfs_broker"},
                )
            finally:
                self._sin_renovacion_en_vuelo.set()

    def _hay_un_worker_arrancando(self) -> bool:
        """¿Hay un job lanzado cuyo worker todavía no dijo hello? Ese worker todavía puede estar leyendo el descriptor."""
        return any(
            not salida.done() and "worker_hello" not in self._hitos.get(job_id, {})
            for job_id, salida in self._worker_exit.items()
        )

    async def _esperar_sin_renovacion_del_descriptor(self, server: asyncio.AbstractServer) -> None:
        """Espera a que no haya una renovación del descriptor en vuelo.

        Quien llama registra el job en la sentencia SIGUIENTE, sin otro ``await`` en medio: así ninguna renovación
        empieza ni está en curso mientras el worker de ese job lee el descriptor (ancla AST en
        ``tests/test_vfs_teardown_deadline.py``). El manifiesto firmado ya está escrito y todavía no hay registro que
        lo limpie: si cortan la espera, el mismo camino de preparación lo borra.
        """
        while not self._sin_renovacion_en_vuelo.is_set():
            await self._sin_renovacion_en_vuelo.wait()
        self._verificar_admision_abierta(server)
        self._exigir_proveedor()

    async def _detener_la_renovacion_del_descriptor(self) -> None:
        tarea = self._renovacion_del_descriptor
        self._renovacion_del_descriptor = None
        if tarea is not None and not tarea.done():
            await _cancel_and_join(tarea)

    async def wait_until_ready(self, *, timeout: float = _BRIDGE_CONNECT_TIMEOUT) -> None:
        """Espera un bridge autenticado con proveedor declarado para lanzar jobs."""
        try:
            await asyncio.wait_for(self._bridge_ready.wait(), timeout=timeout)
        except TimeoutError as exc:
            # Sin motivo de rechazo, lo habitual es que MO2 esté cerrado (rig MVP 10/12, P23): se dice qué hacer.
            motivo = f": {self._bridge_rechazado}" if self._bridge_rechazado else _SIN_BRIDGE_ABRI_MO2
            raise VfsBrokerError(f"MO2 bridge no se conectó al broker{motivo}") from exc
        self._exigir_proveedor()

    async def consultar_vista_wb315(
        self, mo2_root: pathlib.Path, perfil: str, rutas: list[str], *, timeout: float = 5.0
    ) -> tuple[int, str]:
        """Intercambio de lectura en un préstamo existente. No autoriza ni lanza jobs."""
        return await self._intercambiar_vista(mo2_root, perfil, rutas, timeout=timeout)

    async def asentar_orden_loot(
        self,
        mo2_root: pathlib.Path,
        perfil: str,
        rutas: list[str],
        turno: int,
        job_id: str,
        previa: str,
        nueva: str,
        *,
        timeout: float = 30.0,
    ) -> None:
        """Entrega de LOOT en el mismo canal. Una consulta de WB315 nunca recarga."""
        self.exigir_vista_vigente_wb315(turno)
        vista = await self._intercambiar_vista(
            mo2_root, perfil, rutas, timeout=timeout, entrega=(turno, job_id, previa, nueva)
        )
        if vista != (turno, nueva):
            raise VfsBrokerError("MO2 no confirmó el orden recién entregado por LOOT")

    async def cambio_wb315(
        self,
        mo2_root: pathlib.Path,
        perfil: str,
        rutas: list[str],
        turno: int,
        cambio: Cambio,
        *,
        prever: bool,
        timeout: float = 35.0,
    ) -> None:
        """Usa el mismo préstamo y la misma conexión stock, con una operación distinta de health."""
        self.exigir_vista_vigente_wb315(turno)
        if self.perfil_lectura_wb315 != perfil:
            raise VfsBrokerError("La activación requiere el perfil preparado para WB315.")
        resultado = await self._intercambiar_vista(
            mo2_root, perfil, rutas, timeout=timeout, activacion=(turno, cambio, prever)
        )
        if resultado != (turno, cambio.antes if prever else cambio.despues):
            raise VfsBrokerError("MO2 no acreditó la operación sobre el parche.")

    async def _intercambiar_vista(
        self,
        mo2_root: pathlib.Path,
        perfil: str,
        rutas: list[str],
        *,
        timeout: float,
        entrega: tuple[int, str, str, str] | None = None,
        activacion: tuple[int, Cambio, bool] | None = None,
    ) -> tuple[int, str]:
        from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import activar_wb315, orden_loot, vista_activa
        from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import LATE_ASSIGN_V1

        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Plazo de consulta de MO2 no válido")
        server = self._server
        if (
            server is None
            or self._titular_etapa6 is not asyncio.current_task()
            or self._consulta_wb315 is not None
            or self._mo2_root != mo2_root
            or self._instance_id != vfs_instance_id(mo2_root)
        ):
            raise VfsBrokerError("La consulta requiere la reserva de la instancia indicada")
        self._verificar_admision_abierta(server)
        ident = uuid.uuid4().hex
        if activacion is not None:
            from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME

            mensaje = activar_wb315.solicitud(
                ident,
                perfil,
                rutas,
                activacion[1],
                nombre_salida=BASHED_PATCH_NAME,
                prever=activacion[2],
                plazo=timeout,
            )
        elif entrega is not None:
            mensaje = orden_loot.solicitud(ident, perfil, rutas, entrega[1], entrega[2], entrega[3], timeout)
        else:
            mensaje = vista_activa.consulta(ident, perfil, rutas)
        loop = asyncio.get_running_loop()
        limite = loop.time() + timeout
        try:
            async with asyncio.timeout_at(limite):
                await self.wait_until_ready(timeout=timeout)
                self._verificar_admision_abierta(server)
                canal = self._bridge_writer
                turno = self._bridge_connect_count
                if canal is None or self._bridge_launch_provider != LATE_ASSIGN_V1 or self._closing:
                    raise VfsBrokerError("La vista requiere MO2 original conectado")
                if entrega is not None:
                    self.exigir_vista_vigente_wb315(entrega[0])
                if activacion is not None:
                    self.exigir_vista_vigente_wb315(activacion[0])
                espera: asyncio.Future[str | _RechazoVista] = loop.create_future()
                self._consulta_wb315 = (ident, espera)
                try:
                    await self._send_bridge(mensaje, deadline=limite)
                    huella = await espera
                    if isinstance(huella, _RechazoVista):
                        raise VfsBrokerError(huella.value)
                finally:
                    self._consulta_wb315 = None
                    if not espera.done():
                        espera.cancel()
                self._verificar_admision_abierta(server)
                if (
                    not huella
                    or canal is not self._bridge_writer
                    or canal.is_closing()
                    or self._bridge_connect_count != turno
                    or self._closing
                    or self._bridge_launch_provider != LATE_ASSIGN_V1
                    or loop.time() >= limite
                ):
                    raise VfsBrokerError("MO2 no confirmó una vista de la misma sesión")
                return turno, huella
        except TimeoutError as exc:
            raise VfsBrokerError("Venció la consulta de la vista de MO2") from exc

    def exigir_vista_vigente_wb315(self, turno: int) -> None:
        """Comprueba la misma conexión después de releer el perfil fuera del loop."""
        from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import LATE_ASSIGN_V1

        if (
            self._server is None
            or self._closing
            or self._titular_etapa6 is not asyncio.current_task()
            or self._bridge_launch_provider != LATE_ASSIGN_V1
            or not self._bridge_ready.is_set()
            or self._bridge_writer is None
            or self._bridge_writer.is_closing()
            or turno != self._bridge_connect_count
        ):
            raise VfsBrokerError("La sesión consultada de MO2 dejó de estar disponible")
        self._verificar_admision_abierta(self._server)

    def _recibir_vista_wb315(self, message: Mapping[str, object]) -> None:
        import re

        pendiente = self._consulta_wb315
        datos = message["wb315"]
        if pendiente is None or pendiente[1].done() or not isinstance(datos, dict) or datos.get("id") != pendiente[0]:
            return
        huella = datos.get("huella")
        if (
            set(message) != {"protocol_version", "type", "event", "wb315"}
            or type(message["protocol_version"]) is not int
            or set(datos) != {"id", "huella"}
            or not isinstance(huella, str)
            or not re.fullmatch("[0-9a-f]{64}", huella)
        ):
            pendiente[1].set_result(_RechazoVista.NO_CONFIRMADA)
            return
        pendiente[1].set_result(huella)

    def _exigir_proveedor(self, job: VfsJob | None = None) -> None:
        """Exige un proveedor admitido y, si se conoce el job, el que su contención exige.

        ``late_assign_v1`` (MO2 stock) alcanza para las herramientas comunes; las de ``TOOL_IDS_QUE_EXIGEN_JOB_LIST``
        necesitan nacer dentro del Job. Lo que el bridge anuncie fuera del contrato falla cerrado.
        """
        proveedor = self._bridge_launch_provider
        if isinstance(proveedor, str) and proveedor in PROVEEDORES_DE_LANZAMIENTO:
            if job is not None and job.tool_id in TOOL_IDS_QUE_EXIGEN_JOB_LIST and proveedor != JOB_LIST_V1:
                raise VfsBridgeProviderError(
                    f"{job.tool_id} exige el proveedor JobList (creación dentro del Job); este MO2 sólo ofrece "
                    "asignación por handle"
                )
            return
        motivos = {
            "unconfigured": "proveedor JobList sin configurar",
            "incompatible": "proveedor JobList incompatible con esta instalación MO2",
            "altered": "integridad del proveedor JobList rechazada",
        }
        falta_capacidad = "el bridge no declara una capacidad de lanzamiento compatible con JobList"
        motivo = motivos.get(proveedor, falta_capacidad) if isinstance(proveedor, str) else falta_capacidad
        raise VfsBridgeProviderError(motivo)

    async def _esperar_bridge_sin_remitir(self) -> None:
        """Espera al bridge; si no llega, el job no se remitió (ni manifiesto ni launch) y la excepción lo dice.

        Las dos entradas (``submit`` y ``open_session``) pasan por acá: sin la marca, quien llama trataba un MO2
        cerrado como terminalidad desconocida y dejaba la reserva de load-order pendiente (rig MVP 10/12, P23).
        """
        try:
            await self.wait_until_ready()
        except BaseException as exc:
            marcar_job_no_remitido(exc)
            raise

    def avisar_cierre_de_sky_claw(self) -> None:
        """M4. El drenado puede dejar que Pandora termine mientras se apaga la aplicación."""
        self._apagado_anunciado = True

    def _exigir_pandora_admitida(self, job: VfsJob) -> None:
        if job.tool_id == "pandora" and (self._apagado_anunciado or self._admissions_closed):
            raise _LanzamientoNoRemitidoError("Sky-Claw se está cerrando. No se inicia Pandora.")

    def _precondiciones(self, job: VfsJob, challenge: VfsAttestationChallenge) -> asyncio.AbstractServer:
        """Validaciones comunes de ``submit``/``open_session`` (una sola copia)."""
        server = self._server
        if server is None:
            raise VfsBrokerError("el broker no está iniciado")
        self._verificar_admision_abierta(server)
        if job.instance_id != self._instance_id:
            raise VfsBrokerError("el job apunta a otra instancia MO2")
        if job.profile != challenge.profile or job.expected_fingerprint != challenge.profile_fingerprint:
            raise VfsBrokerError("job y attestation no comparten perfil/fingerprint")
        self._exigir_pandora_admitida(job)
        if job.tool_id == "ngio" and not self.admite_ngio:
            raise VfsBrokerError(NGIO_BROKERED_UNAVAILABLE)
        return server

    def _verificar_admision_abierta(self, server: asyncio.AbstractServer) -> None:
        self._exigir_titular()
        if self._admissions_closed or self._server is not server:
            raise VfsBrokerError("el broker cerró la admisión de jobs")
        if self._quarantine_reason is not None:
            raise VfsInstanceQuarantinedError(
                f"la instancia {self._instance_id} está en cuarentena por terminalidad indeterminada: {self._quarantine_reason}"
            )

    @staticmethod
    def _raices_efectivas(
        *,
        mo2_root: pathlib.Path | None,
        data_root: pathlib.Path | None,
        mods_dir: pathlib.Path | None,
        install_root: pathlib.Path | None,
    ) -> _RaicesEfectivas:
        effective_data = data_root or mo2_root
        if effective_data is None:
            raise VfsBrokerError("se requiere data_root o mo2_root")
        effective_mods = mods_dir or (effective_data / "mods")
        effective_install = install_root or mo2_root or effective_data
        return _RaicesEfectivas(
            data_root=effective_data.resolve(),
            mods_dir=effective_mods.resolve(),
            install_root=effective_install.resolve(),
        )

    async def _escribir_manifiesto(
        self,
        job: VfsJob,
        challenge: VfsAttestationChallenge,
        raices: _RaicesEfectivas,
        virtual_data_dir: pathlib.Path,
    ) -> pathlib.Path:
        manifest_path = self._jobs_dir / f"{job.job_id}.json"
        manifest = VfsWorkerManifest(
            protocol_version=VFS_MANIFEST_PROTOCOL_VERSION,
            job=job,
            challenge=challenge,
            data_root=raices.data_root,
            mods_dir=raices.mods_dir,
            install_root=raices.install_root,
            virtual_data_dir=virtual_data_dir.resolve(),
            descriptor_path=self._descriptor_path,
        )
        await fenced_io(write_worker_manifest, manifest_path, manifest, secret=self._secret, hardener=self._hardener)
        return manifest_path

    async def _preparar_y_registrar_job(
        self,
        server: asyncio.AbstractServer,
        job: VfsJob,
        challenge: VfsAttestationChallenge,
        raices: _RaicesEfectivas,
        virtual_data_dir: pathlib.Path,
    ) -> tuple[pathlib.Path, asyncio.Future[VfsJobResult], asyncio.Future[int | None]]:
        async with self._manifest_admission_lock:
            self._verificar_admision_abierta(server)
            self._exigir_proveedor(job)
            try:
                manifest_path = await self._escribir_manifiesto(job, challenge, raices, virtual_data_dir)
                await self._esperar_sin_renovacion_del_descriptor(server)
                result_future, exit_future = self._registrar_job(job, challenge)
            except BaseException as exc:
                try:
                    await self._descartar_apertura_sin_driver(job.job_id)
                except Exception as limpieza:  # noqa: BLE001 - conservar la causa anterior al launch
                    logger.exception("no se pudo descartar la preparación del job %s", job.job_id)
                    exc.add_note(f"limpieza de la apertura fallida: {limpieza!r}")
                raise
            return manifest_path, result_future, exit_future

    def _registrar_job(
        self,
        job: VfsJob,
        challenge: VfsAttestationChallenge,
    ) -> tuple[asyncio.Future[VfsJobResult], asyncio.Future[int | None]]:
        loop = asyncio.get_running_loop()
        result_future: asyncio.Future[VfsJobResult] = loop.create_future()
        exit_future: asyncio.Future[int | None] = loop.create_future()
        self._pending[job.job_id] = result_future
        self._pending_context[job.job_id] = (job, challenge)
        self._worker_exit[job.job_id] = exit_future
        self._hitos[job.job_id] = {"registrado": time.monotonic()}
        # Único punto por el que pasan `submit` y `open_session`: ambas superficies piden un Job con nombre.
        self._job_objects[job.job_id] = generar_nombre_de_job()
        return result_future, exit_future

    async def _limpiar_registro(
        self,
        job_id: str,
        manifest_path: pathlib.Path,
        result_future: asyncio.Future[VfsJobResult],
        session: VfsProcessSession | None = None,
    ) -> None:
        """Limpieza idempotente del job: mapas, suscripción, futuro y manifiesto.

        El futuro se marca como recuperado cuando ya tiene excepción: nadie más lo
        va a esperar y ``asyncio`` sólo avisa por futures con excepción nunca
        recuperada (ruido de crash sin causa accionable).
        """
        self._pending.pop(job_id, None)
        self._pending_context.pop(job_id, None)
        self._worker_exit.pop(job_id, None)
        self._pandora_sin_cierre_mo2.discard(job_id)
        self._termination_tasks.pop(job_id, None)
        self._worker_cancel_tokens.pop(job_id, None)
        self._cooperative_cancellations.discard(job_id)
        self._cierres_wb.pop(job_id, None)
        self._job_replay_deadlines.pop(job_id, None)
        self._launch_acked.discard(job_id)
        self._supervised_sent.discard(job_id)
        self._job_objects.pop(job_id, None)
        self._hitos.pop(job_id, None)
        self._cierres_tras_resultado.discard(job_id)
        if session is not None:
            await session._detener_recolector()
            self._job_event_queues.pop(job_id, None)
            self._session_drivers.pop(job_id, None)
        if not result_future.done():
            result_future.cancel()
        else:
            with contextlib.suppress(BaseException):
                result_future.exception()
        await fenced_io(manifest_path.unlink, missing_ok=True)

    def _mensaje_de_launch(
        self,
        job: VfsJob,
        manifest_path: pathlib.Path,
        overwrite_mod: str | None,
        *,
        refresh_profile: bool = False,
    ) -> dict[str, object]:
        mensaje: dict[str, object] = {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "launch_worker",
            "job_id": job.job_id,
            "profile": job.profile,
            "manifest_path": str(manifest_path),
            "overwrite_mod": overwrite_mod,
            "job_object": self._job_objects[job.job_id],
        }
        if refresh_profile:
            mensaje["refresh_profile"] = True
        if job.tool_id == "loot_sort" and self.perfil_lectura_wb315 == job.profile:
            mensaje["asentar_loot"] = True
        return mensaje

    async def submit(
        self,
        job: VfsJob,
        *,
        challenge: VfsAttestationChallenge,
        mo2_root: pathlib.Path | None = None,
        data_root: pathlib.Path | None = None,
        mods_dir: pathlib.Path | None = None,
        install_root: pathlib.Path | None = None,
        virtual_data_dir: pathlib.Path,
        overwrite_mod: str | None = None,
        refresh_profile: bool = False,
    ) -> VfsJobResult:
        """Serializa, lanza y espera un único job para esta instancia."""
        try:
            server = self._precondiciones(job, challenge)
            raices = self._raices_efectivas(
                mo2_root=mo2_root,
                data_root=data_root,
                mods_dir=mods_dir,
                install_root=install_root,
            )
            await self._instance_lock.acquire()
        except BaseException as exc:
            # Hermano de `open_session`: rechazo previo, ni manifiesto ni launch.
            marcar_job_no_remitido(exc)
            raise

        try:
            try:
                self._verificar_admision_abierta(server)
                await self._esperar_bridge_sin_remitir()
                manifest_path, result_future, exit_future = await self._preparar_y_registrar_job(
                    server, job, challenge, raices, virtual_data_dir
                )
            except BaseException as exc:
                marcar_job_no_remitido(exc)
                raise
            try:
                mensaje = self._mensaje_de_launch(job, manifest_path, overwrite_mod, refresh_profile=refresh_profile)
                try:
                    return await self._lanzar_y_esperar_resultado(
                        mensaje,
                        result_future,
                        exit_future,
                        job_id=job.job_id,
                        timeout=job.timeout_seconds,
                    )
                except TimeoutError as exc:
                    hitos_al_vencer = self._instantanea_de_hitos(job.job_id)
                    td_err: Exception | None = None
                    try:
                        await self._send_cancel(job.job_id)
                    except Exception as t_exc:  # noqa: BLE001 - todo fallo del fence veta rollback
                        td_err = t_exc
                    err = self._error_de_timeout(job.job_id, job.timeout_seconds, hitos_al_vencer)
                    err.__cause__ = exc
                    if td_err is not None:
                        from sky_claw.app.db.rollback_veto import mark_unknown_terminality

                        mark_unknown_terminality(err, teardown_error=td_err)
                    raise err from exc
                except asyncio.CancelledError as exc:
                    td_err = None
                    try:
                        await self._send_cancel(job.job_id)
                    except Exception as t_exc:  # noqa: BLE001 - preservar cancelación y causa del teardown
                        td_err = t_exc
                    if td_err is not None:
                        from sky_claw.app.db.rollback_veto import mark_unknown_terminality

                        canc = asyncio.CancelledError()
                        mark_unknown_terminality(canc, teardown_error=td_err)
                        canc.__cause__ = td_err
                        raise canc from td_err
                    from sky_claw.app.db.rollback_veto import mark_confirmed_terminality

                    mark_confirmed_terminality(exc)
                    raise
                except _LanzamientoNoRemitidoError as exc:
                    marcar_job_no_remitido(exc)
                    raise
                except Exception as exc:
                    # Un resultado inválido o un fallo de lifecycle tampoco
                    # habilita rollback mientras el árbol siga ejecutándose.
                    td_err = None
                    try:
                        await self._await_worker_exit(exit_future, job_id=job.job_id)
                    except Exception as t_exc:  # noqa: BLE001 - el error original conserva el veto
                        td_err = t_exc
                    if td_err is not None:
                        from sky_claw.app.db.rollback_veto import mark_unknown_terminality

                        mark_unknown_terminality(exc, teardown_error=td_err)
                    else:
                        from sky_claw.app.db.rollback_veto import mark_confirmed_terminality

                        mark_confirmed_terminality(exc)
                    raise
            finally:
                await self._limpiar_registro(job.job_id, manifest_path, result_future)
        finally:
            self._instance_lock.release()

    async def open_session(
        self,
        job: VfsJob,
        *,
        challenge: VfsAttestationChallenge,
        mo2_root: pathlib.Path | None = None,
        data_root: pathlib.Path | None = None,
        mods_dir: pathlib.Path | None = None,
        install_root: pathlib.Path | None = None,
        virtual_data_dir: pathlib.Path,
        overwrite_mod: str | None = None,
    ) -> VfsProcessSession:
        """Lanza el job y retorna con un ``tool_started`` válido ya observado.

        Comparte con ``submit`` la serialización por instancia, el manifiesto
        firmado, la validación del resultado y el fence ``worker_exit``; la
        diferencia es que NO espera el desenlace: devuelve un handle del proceso
        vivo. Si el job falla antes de crear el tool (manifest, attestation,
        bootstrap del worker, bridge caído), levanta la excepción causal y jamás
        entrega una sesión con PID placeholder.

        **Lock de instancia (ADR 0007).** La sesión retiene ``_instance_lock``
        durante TODA su vida: un ``submit``/``open_session`` concurrente para la
        misma instancia espera al terminal (no se libera mientras el tool vive).
        Lo libera el ``finally`` del driver, que también limpia el tracking.
        """
        try:
            server = self._precondiciones(job, challenge)
            raices = self._raices_efectivas(
                mo2_root=mo2_root,
                data_root=data_root,
                mods_dir=mods_dir,
                install_root=install_root,
            )
        except BaseException as exc:
            # Rechazo de validación previa: ni manifiesto ni launch.
            marcar_job_no_remitido(exc)
            raise
        # El lock se adquiere ACÁ y lo libera el finally del driver (o el except
        # de abajo si ni siquiera llegó a existir): una sesión viva serializa la
        # instancia tanto como un submit en vuelo.
        try:
            await self._instance_lock.acquire()
        except BaseException as exc:
            # Cancelado esperando el lock (otra sesión de la instancia en vuelo):
            # no se escribió manifiesto ni se envió launch.
            marcar_job_no_remitido(exc)
            raise
        job_registrado = False
        driver_creado = False
        try:
            self._verificar_admision_abierta(server)
            await self._esperar_bridge_sin_remitir()
            manifest_path, result_future, exit_future = await self._preparar_y_registrar_job(
                server, job, challenge, raices, virtual_data_dir
            )
            job_registrado = True
            # La suscripción existe ANTES de que el launch pueda crear un worker:
            # no hay ventana en la que un tool_started se pierda por llegar antes
            # que el suscriptor.
            cola: asyncio.Queue[VfsSessionEvent] = asyncio.Queue(maxsize=_MAX_EVENTOS_DE_SESION)
            self._job_event_queues[job.job_id] = cola
            sesion = VfsProcessSession(
                job_id=job.job_id,
                job_object=self._job_objects[job.job_id],
                result_future=result_future,
                event_queue=cola,
                cancelar=functools.partial(self._cancelar_job_de_sesion, job.job_id),
            )
            sesion._iniciar_recolector()
            driver = asyncio.create_task(
                self._conducir_sesion(
                    sesion,
                    mensaje_launch=self._mensaje_de_launch(job, manifest_path, overwrite_mod),
                    result_future=result_future,
                    exit_future=exit_future,
                    manifest_path=manifest_path,
                    timeout=job.timeout_seconds,
                ),
                name=f"vfs-session-{job.job_id}",
            )
            # Ownership del desenlace: si el caller abandona la sesión sin
            # consumir result()/wait()/cancel(), la excepción del driver queda
            # observada y no ensucia el event loop (la causa sigue disponible).
            driver.add_done_callback(_recoger_deslenlace_del_driver)
            sesion._vincular_driver(driver)
            self._session_drivers[job.job_id] = driver
            driver_creado = True
            try:
                await sesion._esperar_tool_started()
            except BaseException as exc:
                with contextlib.suppress(asyncio.CancelledError):
                    await sesion._fence_de_teardown()
                if sesion.confirmed_terminal and not sesion.terminality_unknown:
                    from sky_claw.app.db.rollback_veto import mark_confirmed_terminality

                    mark_confirmed_terminality(exc)
                    # El driver ya pudo retirar el Job del registro. La sesión conserva la elección
                    # local del broker. Sólo worker_exit validado completa este futuro con un entero.
                    if (
                        not job_no_remitido(exc)
                        and exit_future.done()
                        and not exit_future.cancelled()
                        and exit_future.exception() is None
                        and type(exit_future.result()) is int
                    ):
                        identidad = _SesionFallidaConfirmada(sesion.job_id, sesion.job_object)
                        setattr(exc, _SESION_FALLIDA_ATTR, identidad)
                raise
            return sesion
        except BaseException as exc_apertura:
            # Sin driver (fallo antes de crearlo) no hay finally que limpie ni
            # libere el lock: se descarta lo que se haya alcanzado a escribir o
            # registrar y recién ahí se libera. Con driver, su finally es el
            # único responsable.
            if not driver_creado:
                # El launch sólo lo envía el driver: sin driver no hubo worker.
                marcar_job_no_remitido(exc_apertura)
                try:
                    if job_registrado:
                        await self._descartar_apertura_sin_driver(job.job_id)
                except Exception as exc_limpieza:  # noqa: BLE001 - la causa original manda
                    # La limpieza fallida no tapa la causa ni retiene la instancia:
                    # queda visible en el log y como nota de la excepción original.
                    logger.error(
                        "no se pudo descartar la apertura sin driver del job %s: %s",
                        job.job_id,
                        exc_limpieza,
                        exc_info=True,
                    )
                    exc_apertura.add_note(f"limpieza de la apertura fallida: {exc_limpieza!r}")
                except BaseException as exc_limpieza:
                    # Cancelada durante la limpieza: sigue sin haber launch.
                    marcar_job_no_remitido(exc_limpieza)
                    raise
                finally:
                    self._instance_lock.release()
            raise

    async def _conducir_sesion(
        self,
        sesion: VfsProcessSession,
        *,
        mensaje_launch: Mapping[str, object],
        result_future: asyncio.Future[VfsJobResult],
        exit_future: asyncio.Future[int | None],
        manifest_path: pathlib.Path,
        timeout: float,
    ) -> VfsJobResult:
        """Task dueña del desenlace de una sesión (espeja el lifecycle de submit)."""
        try:
            try:
                return await self._lanzar_y_esperar_resultado(
                    mensaje_launch,
                    result_future,
                    exit_future,
                    job_id=sesion.job_id,
                    timeout=timeout,
                )
            except TimeoutError as exc:
                hitos_al_vencer = self._instantanea_de_hitos(sesion.job_id)
                td_err: Exception | None = None
                try:
                    await self._send_cancel(sesion.job_id)
                except Exception as t_exc:  # noqa: BLE001 - todo fallo del fence veta rollback
                    td_err = t_exc
                err = self._error_de_timeout(sesion.job_id, timeout, hitos_al_vencer)
                err.__cause__ = exc
                if td_err is not None:
                    from sky_claw.app.db.rollback_veto import mark_unknown_terminality

                    mark_unknown_terminality(err, teardown_error=td_err)
                    sesion._registrar_terminalidad_desconocida(err)
                raise err from exc
            except asyncio.CancelledError:
                td_err = None
                try:
                    await self._send_cancel(sesion.job_id)
                except Exception as t_exc:  # noqa: BLE001 - preservar cancelación y causa del teardown
                    td_err = t_exc
                if td_err is not None:
                    from sky_claw.app.db.rollback_veto import mark_unknown_terminality

                    canc = asyncio.CancelledError()
                    mark_unknown_terminality(canc, teardown_error=td_err)
                    canc.__cause__ = td_err
                    sesion._registrar_terminalidad_desconocida(canc)
                    raise canc from td_err
                sesion._confirmar_terminalidad()
                raise
            except _LanzamientoNoRemitidoError as exc:
                marcar_job_no_remitido(exc)
                raise
            except Exception as exc:
                # Un error de envío todavía puede dejar un worker en ejecución.
                try:
                    await self._await_worker_exit(exit_future, job_id=sesion.job_id)
                except Exception as td_err:  # noqa: BLE001 - el error original conserva el veto
                    from sky_claw.app.db.rollback_veto import mark_unknown_terminality

                    mark_unknown_terminality(exc, teardown_error=td_err)
                from sky_claw.app.db.rollback_veto import exception_forbids_rollback

                if exception_forbids_rollback(exc):
                    sesion._registrar_terminalidad_desconocida(exc)
                raise
        finally:
            try:
                await self._limpiar_registro(sesion.job_id, manifest_path, result_future, sesion)
            finally:
                self._instance_lock.release()

    async def _descartar_apertura_sin_driver(self, job_id: str) -> None:
        """Limpia una apertura fallida ANTES de que exista driver o sesión.

        Cuando el driver ya existe, su ``finally`` es el único dueño de la
        limpieza; esta ruta cubre el hueco previo: si el fallo llega después de
        escribir el manifiesto firmado (o de registrar futuros), nadie más lo
        borraría y el artefacto quedaría en ``state_dir``. El path se
        reconstruye —es determinista por job— en vez de depender de una variable
        que puede no haberse asignado si el fallo vino del propio manifiesto.
        """
        self._pending.pop(job_id, None)
        self._pending_context.pop(job_id, None)
        self._worker_exit.pop(job_id, None)
        self._pandora_sin_cierre_mo2.discard(job_id)
        self._termination_tasks.pop(job_id, None)
        self._worker_cancel_tokens.pop(job_id, None)
        self._cooperative_cancellations.discard(job_id)
        self._cierres_wb.pop(job_id, None)
        self._job_replay_deadlines.pop(job_id, None)
        self._job_event_queues.pop(job_id, None)
        self._session_drivers.pop(job_id, None)
        self._launch_acked.discard(job_id)
        self._supervised_sent.discard(job_id)
        self._job_objects.pop(job_id, None)
        self._hitos.pop(job_id, None)
        self._cierres_tras_resultado.discard(job_id)
        await fenced_io((self._jobs_dir / f"{job_id}.json").unlink, missing_ok=True)

    async def _cancelar_job_de_sesion(self, job_id: str) -> None:
        """Cancelación pedida por una sesión: idempotente y tolerante a terminal.

        ``_send_cancel`` sólo falla si el job ya no está en tracking; para una
        sesión eso significa "ya terminó", no un error de cancelación.
        """
        if job_id not in self._worker_exit:
            return
        try:
            await self._send_cancel(job_id)
        except VfsTeardownError:
            raise
        except VfsBrokerError:
            if job_id in self._worker_exit:
                raise

    async def _send_cancel(self, job_id: str) -> None:
        termination = self._termination_tasks.get(job_id)
        if termination is None:
            termination = asyncio.create_task(
                self._request_termination_and_wait(job_id),
                name=f"vfs-terminate-{job_id}",
            )
            self._termination_tasks[job_id] = termination
        cancelled_again = False
        while not termination.done():
            try:
                await asyncio.shield(termination)
            except asyncio.CancelledError:
                # La cancelación externa no puede interrumpir el fence que
                # protege rollback. Se propaga únicamente después de worker_exit.
                cancelled_again = True
        termination.result()
        if cancelled_again:
            raise asyncio.CancelledError

    async def _lanzar_y_esperar_resultado(
        self,
        mensaje: Mapping[str, object],
        result_future: asyncio.Future[VfsJobResult],
        exit_future: asyncio.Future[int | None],
        *,
        job_id: str,
        timeout: float,
    ) -> VfsJobResult:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        # La trama puede llegar al bridge aunque drain falle. El caller
        # conserva el fence nativo si el envío acaba en error o timeout.
        async with asyncio.timeout_at(deadline):
            await self._send_bridge(mensaje, deadline=deadline)
        restante = deadline - loop.time()
        if restante <= 0:
            raise TimeoutError("venció el plazo durante el envío al bridge")
        return await self._await_job_completion(
            result_future,
            exit_future,
            job_id=job_id,
            timeout=restante,
            result_deadline=deadline,
        )

    async def _await_job_completion(
        self,
        result_future: asyncio.Future[VfsJobResult],
        exit_future: asyncio.Future[int | None],
        *,
        job_id: str | None = None,
        timeout: float,
        result_deadline: float | None = None,
    ) -> VfsJobResult:
        result = await self._esperar_resultado(result_future, exit_future, job_id=job_id, timeout=timeout)
        if result_deadline is not None and asyncio.get_running_loop().time() >= result_deadline:
            raise TimeoutError("venció el plazo de recepción del resultado")
        # El deadline duro es ABSOLUTO y se fija antes de la espera blanda: pedir el cierre no lo extiende.
        now = asyncio.get_running_loop().time()
        deadline = now + self._connected_worker_exit_deadline
        loss_deadline = now + self._fence_grace
        await self._pedir_cierre_si_el_worker_exit_se_demora(exit_future, job_id=job_id, deadline=deadline)
        while not exit_future.done():
            await self._await_exit_or_bridge_loss(
                exit_future, deadline, job_id=job_id, bridge_loss_deadline=loss_deadline
            )
        worker_exit_code = exit_future.result()
        # Si lo cerró este broker con el resultado ya recibido, el código es el de ese cierre y no dice nada del worker.
        if result.success and worker_exit_code != 0 and job_id not in self._cierres_tras_resultado:
            raise VfsResultValidationError(f"resultado exitoso contradice salida real del worker: {worker_exit_code}")
        # M4/M5. Un cierre invalida el éxito de Pandora, pero no sustituye a la prueba de
        # terminalidad. Recién con el Job vacío se le puede devolver el control al rollback.
        if not result.success:
            return result
        contexto = self._pending_context.get(job_id) if job_id is not None else None
        if contexto is None:
            raise VfsResultValidationError("No se puede validar un éxito sin el contexto del trabajo.")
        if contexto[0].tool_id == "pandora":
            if self._apagado_anunciado or self._admissions_closed:
                raise VfsResultValidationError("Se pidió cerrar Sky-Claw durante la ejecución de Pandora.")
            if job_id not in self._pandora_sin_cierre_mo2:
                raise VfsResultValidationError("No se pudo confirmar que MO2 siguiera abierto durante Pandora.")
        return result

    async def _esperar_resultado(
        self,
        result_future: asyncio.Future[VfsJobResult],
        exit_future: asyncio.Future[int | None],
        *,
        job_id: str | None,
        timeout: float,
    ) -> VfsJobResult:
        """Espera el resultado del worker hasta el plazo del job; ``TimeoutError`` si vence.

        En :data:`TOOLS_QUE_CORTAN_SIN_BRIDGE` corta antes si el bridge se va y no vuelve dentro de la gracia. El
        desenlace es el de F1, el mismo que tendría al vencer el plazo: cuarentena, terminalidad desconocida y veto de
        rollback. Antes de fallar el fence sale el cancel al worker: uno que sobrevivió al bridge no puede quedar
        construyendo sin dueño, y con el fence ya fallado ``_dispatch_cancel`` no le escribe. No pasa por
        ``_send_cancel``, que con el fence abierto esperaría una segunda gracia.
        """
        contexto = self._pending_context.get(job_id) if job_id is not None else None
        if job_id is None or contexto is None or contexto[0].tool_id not in TOOLS_QUE_CORTAN_SIN_BRIDGE:
            return await asyncio.wait_for(asyncio.shield(result_future), timeout=timeout)
        perdida = asyncio.create_task(self._esperar_perdida_definitiva_del_bridge())
        esperados: set[asyncio.Future[Any]] = {result_future, perdida}
        try:
            await asyncio.wait(esperados, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if result_future.done():
                return result_future.result()
            if not perdida.done():
                raise TimeoutError
        finally:
            await _cancel_and_join(perdida)
        inicio = asyncio.get_running_loop().time()
        await self._dispatch_cancel(
            job_id,
            {"protocol_version": VFS_PROTOCOL_VERSION, "type": "cancel", "job_id": job_id},
            exit_future,
            inicio + 2 * _COOPERATIVE_CANCEL_GRACE_SECONDS,
            inicio=inicio,
        )
        self._fallar_por_perdida_del_bridge(exit_future, job_id)
        exit_future.result()
        # Solo se llega acá si el ``worker_exit`` ya estaba confirmado: el worker terminó y nunca reportó.
        raise VfsWorkerDisconnectedError(f"worker {job_id} termino sin resultado y el bridge MO2 no volvió")

    async def _esperar_perdida_definitiva_del_bridge(self) -> None:
        """Retorna cuando el bridge se fue y no volvió en la gracia. Cada pérdida abre su propia gracia."""
        while True:
            await self._bridge_lost.wait()
            try:
                await asyncio.wait_for(self._bridge_ready.wait(), timeout=self._fence_grace)
            except TimeoutError:
                return

    async def _pedir_cierre_si_el_worker_exit_se_demora(
        self,
        exit_future: asyncio.Future[int | None],
        *,
        job_id: str | None,
        deadline: float,
    ) -> None:
        """Con el resultado ya recibido, pide al bridge cerrar el Job si el ``worker_exit`` se demora.

        Es una espera BLANDA: no pone cuarentena ni marca error (eso lo decide, a su plazo, la espera dura que sigue).
        Solo envía el ``cancel`` de siempre, una vez. Los tres desenlaces conservan la garantía de antes:

        * el bridge cierra el Job, lo confirma vacío y emite ``worker_exit``: se libera normal, sin cuarentena. Su código
          es el del cierre, no el del worker, y no descarta el resultado (``_salida_causada_por_el_cierre_pedido``);
        * el job ya no existe en el bridge (carrera): ``job_unknown`` se trata como benigno y se sigue esperando;
        * el bridge no puede cerrarlo, o no confirma antes del deadline duro: cuarentena, como siempre.

        Si la gracia no es menor que el deadline duro no hay ventana donde pedirlo: la política no se activa. Un bridge
        desconectado no es un error de este camino: rige el contrato de pérdida de bridge de la espera dura.

        ``deadline`` es el instante ABSOLUTO del deadline duro. El envío corre como tarea y se espera lo primero que
        ocurra —que termine, que llegue el ``worker_exit`` o que venza ese deadline—: un socket que no drena (o un lock de
        escritura retenido por otro) no puede dejar colgado a un job exitoso, ni impedir que el deadline venza, ni
        retener a un ``worker_exit`` que ya llegó. Cancelar el envío es seguro: la trama ya está en el buffer antes del
        ``drain()`` (no queda una trama a medias) y el lock de escritura se libera.
        """
        gracia = self._post_result_cancel_grace
        if job_id is None or gracia >= self._connected_worker_exit_deadline:
            return
        await asyncio.wait({exit_future}, timeout=gracia)
        if exit_future.done():
            return
        restante = deadline - asyncio.get_running_loop().time()
        if restante <= 0:
            return  # el deadline duro ya venció: lo resuelve la espera dura que sigue (cuarentena), sin enviar nada
        logger.warning(
            "El worker VFS %s ya reportó su resultado pero no confirmó worker_exit en %.1fs; se pide al bridge MO2 "
            "cerrar el Job (la cuarentena sigue vigente si no lo confirma)",
            job_id,
            gracia,
            extra={"event": "post_result_cancel_requested", "operation": "vfs_broker", "job_id": job_id},
        )
        envio = asyncio.create_task(
            self._send_bridge(self._mensaje_cancel_al_bridge(job_id)),
            name=f"vfs-post-result-cancel-{job_id}",
        )
        try:
            # Se espera lo PRIMERO que ocurra: el envío termina, llega el worker_exit o vence el deadline duro. Un envío
            # trabado no retiene ni al evento terminal ni al deadline.
            esperados: set[asyncio.Future[Any]] = {envio, exit_future}
            await asyncio.wait(esperados, timeout=restante, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if not envio.done():
                await _cancel_and_join(envio)
        if envio.cancelled():
            if not exit_future.done():
                logger.warning("No se pudo pedir al bridge cerrar el Job de %s tras el resultado a tiempo", job_id)
            return
        error = envio.exception()
        if error is None:
            return
        if isinstance(error, (VfsBrokerError, ConnectionError, OSError)):
            logger.warning("No se pudo pedir al bridge cerrar el Job de %s tras el resultado", job_id, exc_info=error)
            return
        raise error

    async def _await_worker_exit(
        self,
        exit_future: asyncio.Future[int | None],
        *,
        job_id: str | None = None,
        deadline: float | None = None,
    ) -> None:
        """Espera el ``worker_exit`` del bridge sin poder colgar para siempre.

        Resiste la cancelación externa —rollback no puede empezar antes de la
        confirmación terminal— pero si el deadline vence o si el bridge se
        desconecta y no reconecta dentro de ``_fence_grace`` segundos, resuelve
        el fence. En los dos casos vence con error tipado (terminalidad
        indeterminada) y cuarentena: con el bridge conectado,
        :class:`VfsTeardownDeadlineError`; si el bridge se fue y no reconectó,
        :class:`VfsBridgeLostTeardownError` (F1: nunca se asume el worker muerto).

        La ventana de gracia es un deadline ABSOLUTO: corre desde que el bridge se
        perdió (o desde la entrada al fence, si ya faltaba). Una ``CancelledError``
        absorbida no mueve ninguno de los dos instantes, así que ni siquiera
        cancelaciones repetidas extienden el fence más allá del límite absoluto
        (review CodeRabbit PR #352).
        """
        cancelled = False
        loop = asyncio.get_running_loop()
        now = loop.time()
        connected_limite = deadline if deadline is not None else (now + self._connected_worker_exit_deadline)
        bridge_loss_limite = now + self._fence_grace
        resolved_job_id = job_id
        if resolved_job_id is None:
            for j_id, f in self._worker_exit.items():
                if f is exit_future:
                    resolved_job_id = j_id
                    break
        while not exit_future.done():
            try:
                await self._await_exit_or_bridge_loss(
                    exit_future,
                    connected_limite,
                    job_id=resolved_job_id,
                    bridge_loss_deadline=bridge_loss_limite,
                )
            except asyncio.CancelledError:
                cancelled = True
        exit_future.result()
        if cancelled:
            raise asyncio.CancelledError

    async def _await_exit_or_bridge_loss(
        self,
        exit_future: asyncio.Future[int | None],
        deadline: float,
        *,
        job_id: str | None = None,
        bridge_loss_deadline: float | None = None,
    ) -> None:
        """Una espera acotada: worker_exit, error de terminación o pérdida terminal del bridge.

        ``deadline`` es el instante absoluto (loop clock) tras el cual, si el
        worker no confirmó salida, el fence vence. Si el bridge está vivo,
        vence con :class:`VfsTeardownDeadlineError` (sin fingir terminalidad);
        si el bridge está desconectado y expira la gracia, vence con
        :class:`VfsBridgeLostTeardownError` y la instancia queda en cuarentena
        (F1: que el bridge no vuelva no prueba que el Job quedó vacío).
        """
        exit_wait: asyncio.Task[Any] = asyncio.create_task(asyncio.wait({exit_future}))
        try:
            resolved_job_id = job_id
            if resolved_job_id is None:
                for j_id, f in self._worker_exit.items():
                    if f is exit_future:
                        resolved_job_id = j_id
                        break
            now = asyncio.get_running_loop().time()
            bridge_connected = self._bridge_ready.is_set() and not self._bridge_lost.is_set()
            if bridge_connected:
                # Bridge vivo: acotado al deadline absoluto o a la replay window
                # acotada si el bridge reconectó tras vencer el deadline conectado original.
                effective_deadline = deadline
                key = resolved_job_id if resolved_job_id is not None else str(id(exit_future))
                is_reconnect = (self._bridge_connect_count > 1) or (
                    self._bridge_connected_at is not None and self._bridge_connected_at >= deadline
                )
                if (
                    now >= deadline
                    and is_reconnect
                    and self._bridge_connected_at is not None
                    and key not in self._job_replay_deadlines
                ):
                    self._job_replay_deadlines[key] = self._bridge_connected_at + self._bridge_reconnect_replay_grace
                if key in self._job_replay_deadlines:
                    effective_deadline = self._job_replay_deadlines[key]

                remaining = effective_deadline - now
                if remaining <= 0:
                    if self._bridge_ready.is_set() and not self._bridge_lost.is_set():
                        if not exit_future.done():
                            logger.warning(
                                "El worker VFS %s no confirmó worker_exit en %.1fs con el bridge MO2 conectado; "
                                "la terminalidad del proceso es indeterminada",
                                resolved_job_id or "desconocido",
                                self._connected_worker_exit_deadline,
                            )
                            if resolved_job_id is not None:
                                self._quarantine_instance(
                                    resolved_job_id,
                                    f"teardown sin confirmación de worker_exit tras {self._connected_worker_exit_deadline:.1f}s con bridge conectado",
                                )
                            exit_future.set_exception(
                                VfsTeardownDeadlineError(
                                    f"el teardown del worker no confirmó worker_exit en {self._connected_worker_exit_deadline:.1f}s con el bridge MO2 conectado"
                                )
                            )
                        return
                else:
                    lost_wait: asyncio.Task[Any] = asyncio.create_task(self._bridge_lost.wait())
                    grace: asyncio.Task[Any] = asyncio.create_task(asyncio.sleep(remaining))
                    try:
                        await asyncio.wait({exit_wait, lost_wait, grace}, return_when=asyncio.FIRST_COMPLETED)
                        if (
                            grace.done()
                            and not lost_wait.done()
                            and not self._bridge_lost.is_set()
                            and self._bridge_ready.is_set()
                            and not exit_future.done()
                        ):
                            logger.warning(
                                "El worker VFS %s no confirmó worker_exit en %.1fs con el bridge MO2 conectado; "
                                "la terminalidad del proceso es indeterminada",
                                resolved_job_id or "desconocido",
                                self._connected_worker_exit_deadline,
                            )
                            if resolved_job_id is not None:
                                self._quarantine_instance(
                                    resolved_job_id,
                                    f"teardown sin confirmación de worker_exit tras {self._connected_worker_exit_deadline:.1f}s con bridge conectado",
                                )
                            exit_future.set_exception(
                                VfsTeardownDeadlineError(
                                    f"el teardown del worker no confirmó worker_exit en {self._connected_worker_exit_deadline:.1f}s con el bridge MO2 conectado"
                                )
                            )
                    finally:
                        await _cancel_and_join(lost_wait)
                        await _cancel_and_join(grace)
                    return
            # Bridge caído: sólo el tiempo que reste hasta el deadline de pérdida de bridge. La gracia mide su
            # AUSENCIA: si se perdió DESPUÉS de empezar la espera corre desde el corte. Contada sólo desde la entrada,
            # un corte breve posterior a la gracia ponía cuarentena en el acto, sin darle a MO2 ocasión de volver.
            effective_loss_deadline = (
                bridge_loss_deadline
                if bridge_loss_deadline is not None
                else (asyncio.get_running_loop().time() + self._fence_grace)
            )
            if self._bridge_lost_at is not None:
                effective_loss_deadline = max(effective_loss_deadline, self._bridge_lost_at + self._fence_grace)
            remaining_loss = effective_loss_deadline - asyncio.get_running_loop().time()
            if remaining_loss <= 0:
                self._fallar_por_perdida_del_bridge(exit_future, resolved_job_id)
                return
            ready_wait: asyncio.Task[Any] = asyncio.create_task(self._bridge_ready.wait())
            grace = asyncio.create_task(asyncio.sleep(remaining_loss))
            try:
                await asyncio.wait({exit_wait, ready_wait, grace}, return_when=asyncio.FIRST_COMPLETED)
                if grace.done() and not ready_wait.done() and not exit_future.done():
                    self._fallar_por_perdida_del_bridge(exit_future, resolved_job_id)
            finally:
                await _cancel_and_join(ready_wait)
                await _cancel_and_join(grace)
        finally:
            await _cancel_and_join(exit_wait)

    def _fallar_por_perdida_del_bridge(self, exit_future: asyncio.Future[int | None], job_id: str | None) -> None:
        """Venció la gracia sin bridge: nadie puede confirmar el Job vacío, así que la terminalidad es DESCONOCIDA.

        F1 (auditoría de código sobre 3f8547c8): antes se resolvía el fence con ``set_result(None)`` asumiendo el
        worker muerto por kill-on-close. La premisa no se sostiene: el bridge puede no volver con MO2 y el Job vivos
        (un descriptor vencido, un bundle rechazado). Espeja la rama hermana del plazo con el bridge conectado:
        cuarentena persistida y error tipado (un :class:`VfsTeardownError`, que veta el rollback). Un ``worker_exit``
        tardío —el bridge reconecta y lo reenvía— queda REGISTRADO en el marcador (``_registrar_prueba_terminal_tardia``) pero NO libera la cuarentena: eso lo hace el operador con evidencia.
        """
        if exit_future.done():
            return
        motivo = (
            f"el bridge MO2 no reconectó en {self._fence_grace:.1f}s y nadie confirmó que el Job del worker quedó vacío"
        )
        logger.warning(
            "El worker VFS %s no confirmó worker_exit: %s; la terminalidad del proceso es indeterminada",
            job_id or "desconocido",
            motivo,
            extra={"event": "bridge_loss_terminality_unknown", "operation": "vfs_broker", "job_id": job_id},
        )
        error = VfsBridgeLostTeardownError(f"el teardown del worker no se pudo confirmar: {motivo}")
        if job_id is not None:
            self._quarantine_instance(job_id, f"teardown sin confirmación de worker_exit: {motivo}", exc=error)
        if not exit_future.done():
            exit_future.set_exception(error)
        pending = self._pending.get(job_id) if job_id is not None else None
        if pending is not None and not pending.done():
            pending.set_exception(error)

    async def _request_termination_and_wait(self, job_id: str) -> None:
        exit_future = self._worker_exit.get(job_id)
        if exit_future is None:
            raise VfsBrokerError(f"no existe tracking terminal para job {job_id}")
        message = {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "cancel",
            "job_id": job_id,
        }
        inicio = asyncio.get_running_loop().time()
        deadline = inicio + self._connected_worker_exit_deadline
        if exit_future.done():
            # Un fallo previo conserva el intento acotado sobre el Job y su excepción original.
            await self._dispatch_cancel(job_id, message, exit_future, deadline, inicio=inicio)
            exit_future.result()
            return
        dispatch = asyncio.create_task(
            self._dispatch_cancel(job_id, message, exit_future, deadline, inicio=inicio),
            name=f"vfs-cancel-send-{job_id}",
        )
        # El fence observa la salida y pérdida de bridge aunque el transporte siga detenido.
        try:
            await self._await_worker_exit(exit_future, job_id=job_id, deadline=deadline)
        finally:
            try:
                await _cancel_and_join(dispatch)
            except Exception:
                logger.exception("Fallo inesperado al enviar cancel para job %s", job_id)

    def _cierre_wb_vigente(self, job_id: str, cierre: _CierreWb) -> bool:
        return (
            self._cierres_wb.get(job_id) is cierre
            and self._worker_exit.get(job_id) is cierre.salida
            and not cierre.salida.done()
            and self._job_objects.get(job_id) == cierre.objeto
            and job_id in self._launch_acked
            and self._bridge_writer is cierre.bridge
            and not cierre.bridge.is_closing()
            and self._bridge_launch_provider == JOB_LIST_V1
        )

    def _vincular_cierre_wb(self, job_id: str, writer: asyncio.StreamWriter) -> None:
        cierre = self._cierres_wb.get(job_id)
        if (
            cierre is not None
            and cierre.worker is None
            and self._worker_by_job.get(job_id) is writer
            and self._cierre_wb_vigente(job_id, cierre)
        ):
            cierre.worker = writer
            cierre.listo.set()

    async def _esperar_arranque_para_cancelar(
        self, job_id: str, cierre: _CierreWb, limite: float
    ) -> asyncio.StreamWriter | None:
        """El plazo de ejecución ya venció. No se envía supervised ni se inicia una herramienta."""
        # El JobList ya acreditó la creación contenida. Permitir terminar la extracción y
        # recibir exclusivamente cancel. El observador de terminalidad sigue en paralelo.
        listo = asyncio.create_task(cierre.listo.wait())
        perdida = asyncio.create_task(self._bridge_lost.wait())
        try:
            esperas: set[asyncio.Future[Any]] = {listo, perdida, cierre.salida}
            await asyncio.wait(
                esperas,
                timeout=max(0.0, limite - asyncio.get_running_loop().time()),
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            await _cancel_and_join(listo)
            await _cancel_and_join(perdida)
        if (
            asyncio.get_running_loop().time() < limite
            and self._cierre_wb_vigente(job_id, cierre)
            and job_id not in self._supervised_sent
            and cierre.worker is self._worker_by_job.get(job_id)
        ):
            return cierre.worker
        return None

    async def _enviar_cancel_diferido(self, job_id: str, cierre: _CierreWb, deadline: float) -> None:
        """Conservar una orden pendiente únicamente mientras no se intentó escribir la trama."""
        while asyncio.get_running_loop().time() < deadline and not cierre.salida.done():
            # La misma sesión puede reconectar con otro socket. El observador cancela
            # esta tarea si llega worker_exit o vence el plazo de pérdida del bridge.
            await self._bridge_ready.wait()
            if cierre.salida.done():
                return
            # Una conexión fugaz puede despertar esta tarea y cerrarse antes de que se reanude.
            if not self._bridge_ready.is_set() or self._bridge_writer is None or self._bridge_writer.is_closing():
                await asyncio.sleep(0.025)
                continue
            if (
                self._cierres_wb.get(job_id) is not cierre
                or self._worker_exit.get(job_id) is not cierre.salida
                or self._job_objects.get(job_id) != cierre.objeto
                or job_id not in self._launch_acked
                or self._bridge_launch_provider != JOB_LIST_V1
            ):
                raise VfsBridgeDisconnectedError("se perdió la identidad del cierre WB315")
            try:
                await self._send_bridge(
                    self._mensaje_cancel_al_bridge(job_id), deadline=deadline, exit_future=cierre.salida
                )
                return
            except _BridgeSinEscrituraError:
                # No repetir si writer.write o drain pudieron enviar datos.
                await asyncio.sleep(0.025)

    async def _dispatch_cancel(
        self,
        job_id: str,
        message: Mapping[str, object],
        exit_future: asyncio.Future[int | None],
        deadline: float,
        *,
        inicio: float,
    ) -> None:
        loop = asyncio.get_running_loop()
        mitad = inicio + (deadline - inicio) / 2
        worker = self._worker_by_job.get(job_id)
        # El bridge puede caer antes de terminar el acuse. Conservar la orden aún sin escribir.
        arranque = self._cierres_wb.get(job_id) if not exit_future.done() else None
        desde = inicio
        if (
            arranque is not None
            and arranque.worker is None
            and not self._closing
            and job_id not in self._supervised_sent
            and self._cierre_wb_vigente(job_id, arranque)
        ):
            # Como máximo un cuarto del presupuesto de cierre para el primer hello.
            # Reservar la otra mitad completa para la orden al bridge y la salida nativa.
            worker = await self._esperar_arranque_para_cancelar(job_id, arranque, inicio + (mitad - inicio) / 2)
            desde = loop.time()

        if worker is not None and not worker.is_closing():
            now = loop.time()
            # Si el presupuesto es corto, reservar parte para el bridge y la confirmación nativa.
            coop_deadline = now + min((deadline - now) / 2, _COOPERATIVE_CANCEL_GRACE_SECONDS)
            if arranque is not None:
                coop_deadline = min(coop_deadline, mitad)
            cierre: _CierreWb | None = None
            token = ""
            try:
                async with asyncio.timeout_at(coop_deadline):
                    async with self._write_lock:
                        if (
                            loop.time() < coop_deadline
                            and not exit_future.done()
                            and self._worker_by_job.get(job_id) is worker
                            and not worker.is_closing()
                        ):
                            cierre = self._cierres_wb.get(job_id)
                            token = secrets.token_hex(16)
                            self._worker_cancel_tokens[job_id] = (token, coop_deadline)
                            await write_authenticated_message(worker, {**message, "cancel_token": token}, self._secret)
                            # Si se reservó supervised pero la cancelación impidió enviarlo bajo el lock,
                            # la entrega de cancel identifica al único receptor del cierre.
                            self._vincular_cierre_wb(job_id, worker)
                while (
                    (job_id in self._worker_by_job or job_id in self._cooperative_cancellations)
                    and not exit_future.done()
                    and (remaining := coop_deadline - loop.time()) > 0
                ):
                    await asyncio.sleep(min(0.025, remaining))
            except (TimeoutError, ConnectionError, OSError, VfsFrameError):
                logger.warning("No se pudo entregar cancel al worker %s", job_id, exc_info=True)
            else:
                # El handler cancelado ya respondió, pero el bootloader onefile puede seguir
                # retirando su extracción. El acuse sólo difiere la orden de terminación.
                # El arranque tardío consume parte de la misma primera mitad.
                if (
                    cierre is not None
                    and cierre.worker is worker
                    and cierre.token_confirmado == token
                    and cierre.salida is exit_future
                    and self._cierre_wb_vigente(job_id, cierre)
                    and job_id in self._cooperative_cancellations
                    and job_id not in self._worker_by_job
                ):
                    limite = min(desde + self._post_result_cancel_grace, mitad)
                    if (restante := limite - loop.time()) > 0:
                        await asyncio.wait({exit_future}, timeout=restante)
            finally:
                self._worker_cancel_tokens.pop(job_id, None)
        if loop.time() < deadline and not (
            exit_future.done() and not exit_future.cancelled() and exit_future.exception() is None
        ):
            try:
                # El envío al bridge comparte el presupuesto del fence terminal.
                async with asyncio.timeout_at(deadline):
                    if arranque is not None:
                        await self._enviar_cancel_diferido(job_id, arranque, deadline)
                        return
                    await self._send_bridge(
                        self._mensaje_cancel_al_bridge(job_id), deadline=deadline, exit_future=exit_future
                    )
            except (TimeoutError, VfsBrokerError, ConnectionError, OSError):
                logger.warning("No se pudo entregar cancel para job %s", job_id, exc_info=True)

    def _mensaje_cancel_al_bridge(self, job_id: str) -> dict[str, object]:
        return {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "cancel",
            "job_id": job_id,
            "job_object": self._job_objects.get(job_id),
        }

    def _anotar_cierre_tras_resultado(self, job_id: str) -> None:
        """Anota que el broker va a pedir el cierre de un job que YA entregó su resultado y todavía no salió.

        Sin resultado no se anota: ahí el pedido es una cancelación o un plazo vencido, y un éxito que llegue con el
        cierre en marcha se sigue contrastando con el código de salida. Con la salida ya vista el pedido no causó nada.
        """
        resultado = self._pending.get(job_id)
        salida = self._worker_exit.get(job_id)
        if (
            resultado is not None
            and resultado.done()
            and not resultado.cancelled()
            and resultado.exception() is None
            and salida is not None
            and not salida.done()
        ):
            self._cierres_tras_resultado.add(job_id)

    def _salida_causada_por_el_cierre_pedido(self, job_id: str, exit_code: int, message: Mapping[str, object]) -> bool:
        """El código es el de ``TerminateJobObject`` y lo pidió este broker, no un error del worker.

        Haberlo pedido no alcanza: el worker pudo salir solo, con su propio error, mientras viajaba el pedido. Hacen
        falta las tres cosas: el pedido, el código con el que cierra el bridge y que el bridge diga que el Job no se
        vació solo.
        """
        return (
            job_id in self._cierres_tras_resultado
            and exit_code == _CODIGO_DEL_CIERRE_DEL_BRIDGE
            and message.get("job_empty_without_termination") is False
        )

    async def _send_bridge(
        self,
        message: Mapping[str, object],
        *,
        deadline: float | None = None,
        exit_future: asyncio.Future[int | None] | None = None,
    ) -> None:
        writer = self._bridge_writer
        if writer is None or writer.is_closing():
            raise _BridgeSinEscrituraError("MO2 bridge no está conectado")
        async with self._write_lock:
            if (
                exit_future is not None
                and exit_future.done()
                and not exit_future.cancelled()
                and exit_future.exception() is None
            ):
                return
            if deadline is not None and asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("venció el presupuesto de envío al bridge")
            if self._bridge_writer is not writer or writer.is_closing():
                raise _BridgeSinEscrituraError("MO2 bridge cambió durante la espera de escritura")
            if message.get("type") == "launch_worker":
                # El aviso puede haber llegado mientras se esperaba este lock. La última
                # comprobación y la escritura no deben ceder el control entre sí.
                job_id = str(message.get("job_id"))
                contexto = self._pending_context.get(job_id)
                try:
                    if contexto is None:
                        raise _LanzamientoNoRemitidoError("Falta el contexto del trabajo que se intenta lanzar.")
                    self._exigir_proveedor(contexto[0])
                    self._exigir_pandora_admitida(contexto[0])
                except _LanzamientoNoRemitidoError:
                    # close() puede estar esperando este mismo futuro. No hay worker:
                    # todavía no se invocó write_authenticated_message. Tras intentarlo,
                    # incluso si drain falla, sigue siendo obligatorio el fence real.
                    salida = self._worker_exit.get(job_id)
                    if salida is not None and not salida.done():
                        salida.set_result(None)
                    raise
            elif message.get("type") == "cancel":
                # Antes de escribir: la trama puede llegar al bridge aunque ``drain`` falle o se cancele.
                self._anotar_cierre_tras_resultado(str(message.get("job_id")))
            try:
                await write_authenticated_message(writer, message, self._secret)
            except (ConnectionError, OSError, VfsFrameError) as exc:
                raise VfsBridgeDisconnectedError("falló el envío al MO2 bridge") from exc

    async def _handle_connection(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        current = asyncio.current_task()
        if current is not None:
            self._client_tasks.add(current)
        peer = writer.get_extra_info("peername")
        if not isinstance(peer, tuple) or peer[0] not in ("127.0.0.1", "::1"):
            writer.close()
            await writer.wait_closed()
            return
        worker_job_id: str | None = None
        try:
            hello = await asyncio.wait_for(
                read_authenticated_message(reader, self._secret),
                timeout=5,
            )
            role, worker_job_id = self._validate_hello(hello)
            if role == "bridge":
                if self._bridge_writer is not None and not self._bridge_writer.is_closing():
                    raise VfsBrokerError("ya existe un bridge conectado para la instancia")
                self._bridge_ready.clear()
                self._bridge_writer = writer
                self._bridge_task = current
                self._bridge_launch_provider = hello.get("launch_provider")
            else:
                assert worker_job_id is not None
                self._worker_writers.add(writer)
                self._worker_by_job[worker_job_id] = writer
                self._marcar_hito(worker_job_id, "worker_hello")
            await write_authenticated_message(
                writer,
                {
                    "protocol_version": VFS_PROTOCOL_VERSION,
                    "type": "hello_ack",
                    "session_id": self._session_id,
                },
                self._secret,
            )
            if role == "bridge":
                self._bridge_connect_count += 1
                self._bridge_connected_at = asyncio.get_running_loop().time()
                self._bridge_ready.set()
                self._bridge_lost.clear()
                while not self._closing:
                    message = await read_authenticated_message(reader, self._secret)
                    self._handle_bridge_message(message)
                    if message.get("type") == "launch_ack":
                        await self._registrar_launch_ack(
                            message.get("job_id"), message.get("job_object"), containment=message.get("containment")
                        )
            else:
                assert worker_job_id is not None
                # El ack pudo llegar ANTES que el hello del worker (el bridge asigna
                # y confirma en el mismo callback que lanza): se autoriza ahora.
                await self._autorizar_worker_si_corresponde(worker_job_id)
                if worker_job_id in self._termination_tasks and worker_job_id not in self._supervised_sent:
                    # Tras hello_ack, la única orden permitida durante el cierre es cancel.
                    self._vincular_cierre_wb(worker_job_id, writer)
                while not self._closing:
                    message = await read_authenticated_message(reader, self._secret)
                    is_cancel = message.get("type") == "cancel_completed"
                    pending_cancel = self._worker_cancel_tokens.get(worker_job_id) if is_cancel else None
                    if self._handle_worker_message(message, expected_job_id=worker_job_id):
                        ack_deadline = pending_cancel[1] if pending_cancel is not None else None
                        async with asyncio.timeout_at(ack_deadline):
                            async with self._write_lock:
                                if ack_deadline is not None and asyncio.get_running_loop().time() >= ack_deadline:
                                    raise TimeoutError("venció el plazo para confirmar la cancelación al worker")
                                await write_authenticated_message(
                                    writer,
                                    {
                                        "protocol_version": VFS_PROTOCOL_VERSION,
                                        "type": "cancel_completed_ack" if is_cancel else "job_result_ack",
                                        "job_id": worker_job_id,
                                    },
                                    self._secret,
                                )
                                cierre = self._cierres_wb.get(worker_job_id)
                                if (
                                    cierre is not None
                                    and cierre.worker is writer
                                    and pending_cancel is not None
                                    and asyncio.get_running_loop().time() < pending_cancel[1]
                                ):
                                    cierre.token_confirmado = pending_cancel[0]
                        break
        except (TimeoutError, VfsFrameError, VfsBrokerError, ConnectionError, OSError) as exc:
            if not self._closing:
                if worker_job_id is not None:
                    logger.info("Conexión del VFS worker %s cerrada: %s", worker_job_id, exc)
                else:
                    logger.warning("Conexión del MO2 bridge terminada: %s", exc)
        finally:
            if self._bridge_writer is writer:
                if self._consulta_wb315 is not None and not self._consulta_wb315[1].done():
                    self._consulta_wb315[1].set_result(_RechazoVista.SIN_CONEXION)
                self._bridge_writer = None
                self._bridge_task = None
                self._bridge_launch_provider = None
                self._bridge_ready.clear()
                self._bridge_lost_at = asyncio.get_running_loop().time()
                self._bridge_lost.set()
                # Una desconexión transitoria NO invalida jobs en vuelo: el
                # resultado llega por el socket del worker (independiente) y el
                # bridge reconecta reenviando el worker_exit. Sólo el cierre real
                # del broker (_closing) falla los pendientes; el fence acotado
                # (_await_worker_exit) cubre el caso de bridge sin retorno con
                # cuarentena y terminalidad desconocida (F1), nunca asumiendo muerte.
                if self._closing:
                    self._fail_pending(VfsBridgeDisconnectedError("MO2 bridge desconectado"))
            self._worker_writers.discard(writer)
            if worker_job_id is not None and self._worker_by_job.get(worker_job_id) is writer:
                self._worker_by_job.pop(worker_job_id, None)
            if current is not None:
                self._client_tasks.discard(current)
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()

    def _marcar_hito(self, job_id: str, hito: str) -> None:
        """Anota el instante del primer ``hito`` de un job vigente (un job ya limpiado no se resucita)."""
        hitos = self._hitos.get(job_id)
        if hitos is not None:
            hitos.setdefault(hito, time.monotonic())

    def _instantanea_de_hitos(self, job_id: str) -> dict[str, float]:
        """Copia los hitos del job al vencer el plazo, ANTES de esperar el cierre del worker.

        Durante el cierre pueden llegar hitos tardíos (un ``worker_hello`` de un worker lento, un ``worker_exit``): no
        cuentan para la fase en la que el job se quedó al vencer el plazo. ``_error_de_timeout`` usa esta foto, no el
        registro vivo.
        """
        return dict(self._hitos.get(job_id, {}))

    def _error_de_timeout(self, job_id: str, timeout: float, hitos: Mapping[str, float]) -> VfsJobTimeoutError:
        """Construye el timeout del job diciendo en qué fase se quedó. Único constructor: ``submit`` y la sesión lo usan.

        ``hitos`` es la foto tomada al vencer el plazo (``_instantanea_de_hitos``), no el registro vivo del job.
        """
        base = hitos.get("registrado")
        offsets = {} if base is None else {k: round(v - base, 3) for k, v in hitos.items() if k != "registrado"}
        if "launch_ack" not in hitos:
            fase = "lanzamiento"
        elif "worker_hello" not in hitos:
            fase = "arranque"
        else:
            fase = "ejecucion"
        detalle = ", ".join(f"{k} +{v:g}s" for k, v in offsets.items()) or "ninguno"
        logger.warning(
            "El job VFS %s excedió %gs en la fase de %s (hitos: %s)",
            job_id,
            timeout,
            fase,
            detalle,
            extra={
                "event": "vfs_job_timeout",
                "operation": "vfs_broker",
                "job_id": job_id,
                "fase": fase,
                "hitos": offsets,
            },
        )
        return VfsJobTimeoutError(
            f"job {job_id} excedió {timeout:g}s en la fase de {fase} (hitos: {detalle})", fase=fase, hitos=offsets
        )

    async def _registrar_launch_ack(
        self, job_id: object, job_object: object = None, *, containment: object = None
    ) -> None:
        """Registra la confirmación de supervisión del bridge y autoriza al worker de ESE job.

        Ignora —sin autorizar nada— un ack de un job desconocido o de otro job, de un
        job ya resuelto (p. ej. un launch que falló) o en cancelación. Es idempotente:
        un ack duplicado (el bridge reencola eventos tras reconectar) no reenvía nada.

        El ack debe NOMBRAR el Job que el broker pidió para ESE launch: uno sin nombre (bridge viejo,
        que ni siquiera acepta ``job_object`` en ``launch_worker``) o con otro nombre significa que lo
        asignado no es el Job cuya identidad el worker va a verificar. No autoriza y corta al worker.
        """
        if not isinstance(job_id, str) or not job_id:
            logger.warning("launch_ack sin job_id válido: se ignora")
            return
        future = self._pending.get(job_id)
        if future is None or future.done():
            logger.warning("launch_ack ignorado: el job %s no está pendiente", job_id)
            return
        if job_id in self._termination_tasks:
            logger.warning("launch_ack tardío ignorado: el job %s está siendo cancelado", job_id)
            return
        esperado = self._job_objects.get(job_id)
        if esperado is None or job_object != esperado:
            if job_id in self._launch_acked:
                # Ya hubo un ack con la identidad pedida: uno ajeno posterior es un reenvío de otro intento (el bridge
                # reencola eventos al reconectar) y no cambia el job vigente (test_vfs_terminalidad_explicita).
                logger.warning("launch_ack ignorado: identidad de otro intento para job %s ya confirmado", job_id)
                return
            # ANTES de una confirmación válida (contrato de main, test_vfs_job_identity_broker): lo asignado no es el
            # Job que el worker va a verificar. No se autoriza y se corta al worker ya, en vez de esperar al timeout.
            logger.error(
                "launch_ack del job %s sin la identidad de Job pedida (recibido=%r): no se autoriza al worker",
                job_id,
                job_object,
            )
            self._denegar_supervision(job_id)
            return
        contexto = self._pending_context.get(job_id)
        exige_job_list = contexto is not None and contexto[0].tool_id in TOOL_IDS_QUE_EXIGEN_JOB_LIST
        if (
            not isinstance(containment, str)
            or containment not in PROVEEDORES_DE_LANZAMIENTO
            or containment != self._bridge_launch_provider
            or (exige_job_list and containment != JOB_LIST_V1)
        ):
            logger.error(
                "launch_ack del job %s sin identidad y contención nativa acreditadas (recibido=%r): no se autoriza",
                job_id,
                job_object,
            )
            self._denegar_supervision(job_id)
            return
        self._launch_acked.add(job_id)
        bridge = self._bridge_writer
        salida = self._worker_exit.get(job_id)
        if (
            contexto is not None
            and contexto[0].tool_id == "wrye_bash"
            and containment == JOB_LIST_V1
            and bridge is not None
            and not bridge.is_closing()
            and salida is not None
            and not salida.done()
        ):
            self._cierres_wb.setdefault(job_id, _CierreWb(bridge, salida, esperado))
        self._marcar_hito(job_id, "launch_ack")
        await self._autorizar_worker_si_corresponde(job_id)

    def _supervision_vigente(self, job_id: str, writer: asyncio.StreamWriter | None) -> bool:
        """El job sigue pendiente, NO se está cancelando y ``writer`` sigue siendo su worker conectado."""
        future = self._pending.get(job_id)
        if future is None or future.done() or job_id in self._termination_tasks:
            return False
        return writer is not None and writer is self._worker_by_job.get(job_id) and not writer.is_closing()

    async def _autorizar_worker_si_corresponde(self, job_id: str) -> None:
        """Envía `supervised` al worker del job si, y sólo si, se dan TODAS las condiciones."""
        if job_id not in self._launch_acked or job_id in self._supervised_sent:
            return
        writer = self._worker_by_job.get(job_id)
        if not self._supervision_vigente(job_id, writer):
            return
        assert writer is not None  # lo garantiza _supervision_vigente
        # Se marca ANTES del await: el hello del worker y el ack del bridge corren en
        # tareas distintas y ambos intentan autorizar; sólo uno debe enviar. La reserva se
        # conserva si el job se cancela mientras se espera el lock: un job en cancelación
        # no se autoriza nunca.
        self._supervised_sent.add(job_id)
        try:
            async with self._write_lock:
                # Re-chequeo DENTRO del lock: si estaba tomado, esta tarea se suspendió acá y la
                # cancelación pudo registrarse durante la espera. Su `cancel` quedó detrás de este
                # `supervised` en la cola FIFO del lock; sin este chequeo el worker sería
                # autorizado con el job ya cancelándose.
                if not self._supervision_vigente(job_id, writer):
                    logger.warning("supervised no enviado: el job %s dejó de estar vigente esperando el lock", job_id)
                    return
                await write_authenticated_message(
                    writer,
                    {"protocol_version": VFS_PROTOCOL_VERSION, "type": "supervised", "job_id": job_id},
                    self._secret,
                )
                # La reserva previa al lock no implica entrega.
                self._vincular_cierre_wb(job_id, writer)
        except (ConnectionError, OSError, VfsFrameError):
            self._supervised_sent.discard(job_id)
            logger.warning("No se pudo entregar supervised al worker %s", job_id, exc_info=True)

    def _denegar_supervision(self, job_id: str) -> None:
        """El launch falló: jamás se autoriza y el worker (si ya conectó) se corta al instante."""
        self._launch_acked.discard(job_id)
        self._cierres_wb.pop(job_id, None)
        writer = self._worker_by_job.get(job_id)
        if writer is not None and not writer.is_closing():
            writer.close()

    def _validate_hello(self, message: Mapping[str, object]) -> tuple[str, str | None]:
        if message.get("protocol_version") != VFS_PROTOCOL_VERSION:
            raise VfsBrokerError("versión incompatible en hello")
        if message.get("type") != "hello" or message.get("role") not in ("bridge", "worker"):
            raise VfsBrokerError("rol no permitido en hello")
        if message.get("instance_id") != self._instance_id:
            raise VfsBrokerError("bridge conectado para otra instancia")
        if message.get("session_id") != self._session_id:
            raise VfsBrokerError("session_id del bridge no coincide")
        role = str(message["role"])
        if role == "bridge":
            self._verificar_el_bundle_del_bridge(message.get("bundle_digest"))
            return role, None
        if message.get("supervision_fence") is not True:
            # Un worker sin el fence despacharía sin esperar la supervisión: el
            # broker no ejecuta ningún job con él. Actualización coordinada: daemon
            # y worker son el mismo ejecutable (el bridge instalado no cambia).
            raise VfsBrokerError(
                "worker sin la capacidad supervision_fence: se rechaza (actualizá worker y daemon juntos)"
            )
        job_id = message.get("job_id")
        if not isinstance(job_id, str) or job_id not in self._pending:
            raise VfsBrokerError("worker conectado para un job desconocido")
        declarado = message.get("job_object")
        if not isinstance(declarado, str) or declarado != self._job_objects.get(job_id):
            # El worker no demostró estar dentro del Job que se pidió para ESTE launch (o es un worker sin P2).
            raise VfsBrokerError(
                "worker sin la identidad de Job pedida para este launch: se rechaza (actualizá worker y daemon juntos)"
            )
        cierre = self._cierres_wb.get(job_id)
        if cierre is not None and (cierre.worker is not None or job_id in self._worker_by_job):
            raise VfsBrokerError("WB315 ya tiene un canal de cierre para este lanzamiento")
        return role, job_id

    def _verificar_el_bundle_del_bridge(self, declarado: object) -> None:
        """Rechaza un bridge cuyo bundle no es el que trae esta versión de Sky-Claw (H-5).

        ``protocol_version`` no cambió con los fixes del bridge, así que un plugin viejo seguía conectándose con el bug
        vivo y sin aviso. El motivo queda en ``_bridge_rechazado``: ``wait_until_ready`` lo muestra a quien espera.
        """

        accion = "reinstalalo con `--mode install-vfs-bridge` y reabrí MO2"
        try:
            esperado = self._expected_bundle_digest or digest_del_bundle_del_producto()
        except (OSError, ValueError) as exc:
            # El detalle (rutas de la instalación incluidas) va al log del operador; el mensaje que viaja hacia
            # ``wait_until_ready`` y hacia quien consulta el estado es genérico: no filtra la estructura del disco.
            logger.warning("no se pudo calcular la identidad del bundle del bridge de este Sky-Claw", exc_info=True)
            self._bridge_rechazado = (
                "no se pudo calcular la identidad del bundle de este Sky-Claw: revisá el log del broker "
                "(la instalación de Sky-Claw puede estar incompleta; reinstalá Sky-Claw y luego el bridge)"
            )
            raise VfsBrokerError(self._bridge_rechazado) from exc
        if not isinstance(declarado, str) or not declarado:
            self._bridge_rechazado = (
                f"el MO2 bridge instalado no declara la identidad de su bundle (es de una versión anterior): {accion}"
            )
        elif declarado != esperado:
            self._bridge_rechazado = (
                f"el MO2 bridge instalado ({declarado[:12]}) no es el bundle de esta versión de Sky-Claw "
                f"({esperado[:12]}): {accion}"
            )
        else:
            self._bridge_rechazado = None
            return
        raise VfsBrokerError(self._bridge_rechazado)

    def _handle_bridge_message(self, message: Mapping[str, object]) -> None:
        if message.get("protocol_version") != VFS_PROTOCOL_VERSION:
            raise VfsBrokerError("versión incompatible en mensaje del bridge")
        message_type = message.get("type")
        if message_type in ("event", "launch_ack"):
            event = message.get("event") if message_type == "event" else None
            if event == "bridge_health" and "wb315" in message:
                self._recibir_vista_wb315(message)
                return
            if event == "bridge_error":
                job_id = message.get("job_id")
                if not isinstance(job_id, str) or not job_id:
                    raise VfsBrokerError(f"bridge_error con job_id no válido: {job_id!r}")
                expected_job = self._job_objects.get(job_id)
                if expected_job is None or message.get("job_object") != expected_job:
                    logger.warning("bridge_error ignorado: identidad de otro intento para job %s", job_id)
                    return
                if message.get("command") == "launch_worker":
                    future = self._pending.get(job_id)
                    exit_future = self._worker_exit.get(job_id)
                    detail = message.get("message")
                    if (
                        future is None
                        or future.done()
                        or exit_future is None
                        or not isinstance(detail, str)
                        or not detail
                    ):
                        raise VfsBrokerError("bridge_error de launch no corresponde a un job pendiente")
                    if (
                        message.get("launch_not_started") is True
                        and job_id not in self._launch_acked
                        and job_id not in self._worker_by_job
                    ):
                        future.set_exception(VfsBridgeLaunchError(pista_de_lanzamiento(detail)))
                        if not exit_future.done():
                            exit_future.set_result(None)
                    else:
                        self._marcar_terminalidad_desconocida(
                            job_id, f"launch falló sin acreditar ausencia de proceso: {detail}"
                        )
                    self._denegar_supervision(job_id)
                elif message.get("command") in ("cancel", "terminate") or job_id in self._termination_tasks:
                    if job_id not in self._worker_exit and job_id != self._quarantined_job_id:
                        return
                    detail = message.get("message")
                    detail_str = detail if isinstance(detail, str) and detail else "error no especificado del bridge"
                    kind = message.get("kind")
                    if kind == "job_unknown":
                        logger.info(
                            "Bridge reportó job desconocido para cancel/terminate de %s; posible carrera benigna con worker_exit en tránsito: %s",
                            job_id,
                            detail_str,
                        )
                        # No fallamos exit_future ni ponemos en cuarentena: dejamos que
                        # el worker_exit del monitor resuelva el fence normalmente.
                        # Y el bridge no cerró nada: el código que llegue es el del worker.
                        self._cierres_tras_resultado.discard(job_id)
                        return
                    logger.error(
                        "MO2 bridge reportó error durante terminación del job %s: %s",
                        job_id,
                        detail_str,
                        extra={"job_id": job_id, "command": message.get("command")},
                    )
                    err = VfsBridgeTerminationError(
                        f"error del bridge durante la terminación del job {job_id}: {detail_str}"
                    )
                    self._quarantine_instance(
                        job_id,
                        f"error del bridge durante terminación ({detail_str})",
                        exc=err,
                    )
                    exit_future = self._worker_exit.get(job_id)
                    if exit_future is not None and not exit_future.done():
                        exit_future.set_exception(err)
                    future = self._pending.get(job_id)
                    if future is not None and not future.done():
                        future.set_exception(err)
                    self._denegar_supervision(job_id)
            elif event == "worker_exit":
                job_id = message.get("job_id")
                if not isinstance(job_id, str):
                    raise VfsBrokerError("worker_exit sin job_id válido")
                expected_job = self._job_objects.get(job_id)
                if expected_job is None and self._quarantined_job_id == job_id:
                    expected_job = self._quarantined_job_object
                if expected_job is None or message.get("job_object") != expected_job:
                    return
                exit_code = message.get("exit_code")
                if (
                    message.get("wait_ok") is not True
                    or message.get("job_empty") is not True
                    or type(exit_code) is not int
                    or not 0 <= exit_code <= 0xFFFFFFFF
                ):
                    self._marcar_terminalidad_desconocida(
                        job_id, "worker_exit sin prueba válida de espera, árbol vacío y código de salida"
                    )
                    return
                self._registrar_prueba_terminal_tardia(job_id, expected_job, exit_code)
                exit_future = self._worker_exit.get(job_id)
                parsed_exit_code = exit_code
                # La prueba viene del canal del worker. El bridge solo acredita la salida nativa.
                if "cooperative_cancel_confirmed" in message:
                    message = {k: v for k, v in message.items() if k != "cooperative_cancel_confirmed"}
                if exit_future is not None and not exit_future.done():
                    if (
                        parsed_exit_code == 2
                        and job_id in self._cooperative_cancellations
                        and message.get("job_empty_without_termination") is True
                    ):
                        message = {**message, "cooperative_cancel_confirmed": True}
                    if self._salida_causada_por_el_cierre_pedido(job_id, parsed_exit_code, message):
                        logger.info(
                            "El código %s del worker VFS %s es el del cierre que pidió este broker con el resultado ya "
                            "recibido: no lo contradice",
                            parsed_exit_code,
                            job_id,
                            extra={
                                "event": "worker_exit_by_own_request",
                                "operation": "vfs_broker",
                                "job_id": job_id,
                                "exit_code": parsed_exit_code,
                            },
                        )
                    else:
                        self._cierres_tras_resultado.discard(job_id)
                    contexto = self._pending_context.get(job_id)
                    # Solo cuenta el primer worker_exit válido del mismo Job. La ausencia
                    # del observador o un dato mal tipado no acreditan una sesión intacta.
                    if (
                        contexto is not None
                        and contexto[0].tool_id == "pandora"
                        and message.get("mo2_close_requested") is False
                    ):
                        self._pandora_sin_cierre_mo2.add(job_id)
                    exit_future.set_result(parsed_exit_code)
                    if isinstance(job_id, str):
                        self._marcar_hito(job_id, "worker_exit")
                    ts_utc = datetime.now(UTC).isoformat()
                    logger.info(
                        "VFS worker_exit confirmado ts=%s job_id=%s exit_code=%r",
                        ts_utc,
                        job_id,
                        parsed_exit_code,
                        extra={
                            "event": "worker_exit_confirmed",
                            "operation": "vfs_broker",
                            "job_id": job_id,
                            "exit_code": parsed_exit_code,
                            "ts_utc": ts_utc,
                        },
                    )
                future = self._pending.get(job_id) if isinstance(job_id, str) else None
                if (
                    isinstance(job_id, str)
                    and future is not None
                    and not future.done()
                    and job_id not in self._termination_tasks
                ):
                    pending_context = self._pending_context.get(job_id)
                    tool_id = pending_context[0].tool_id if pending_context is not None else "unknown"
                    logger.error(
                        "VFS worker %s termino sin resultado",
                        job_id,
                        extra={
                            "event": "worker_exit",
                            "operation": "vfs_worker",
                            "tool": tool_id,
                            "job_id": job_id,
                            "exit_code": parsed_exit_code,
                        },
                    )
                    future.set_exception(
                        VfsWorkerDisconnectedError(
                            f"worker {job_id} termino sin resultado (exit_code={parsed_exit_code!r})"
                        )
                    )
            self._emit_event(message)
            return
        raise VfsBrokerError(f"tipo de mensaje del bridge no permitido: {message_type!r}")

    def _handle_worker_message(
        self,
        message: Mapping[str, object],
        *,
        expected_job_id: str,
    ) -> bool:
        if message.get("protocol_version") != VFS_PROTOCOL_VERSION:
            raise VfsBrokerError("versión incompatible en mensaje del worker")
        message_type = message.get("type")
        if message_type == "cancel_completed":
            pending_cancel = self._worker_cancel_tokens.get(expected_job_id)
            terminal = self._worker_exit.get(expected_job_id)
            if (
                message.get("job_id") != expected_job_id
                or pending_cancel is None
                or message.get("cancel_token") != pending_cancel[0]
                or asyncio.get_running_loop().time() >= pending_cancel[1]
                or terminal is None
                or terminal.done()
            ):
                raise VfsBrokerError("confirmación cooperativa sin cancelación vigente del mismo job")
            self._worker_cancel_tokens.pop(expected_job_id)
            self._cooperative_cancellations.add(expected_job_id)
            return True
        if message_type == "event":
            if message.get("job_id") != expected_job_id:
                raise VfsBrokerError("evento del worker atribuido a otro job")
            try:
                evento = parse_worker_event(message)
            except VfsProtocolError as exc:
                raise VfsBrokerError(f"evento de sesión inválido del worker: {exc}") from exc
            self._publicar_evento_de_sesion(evento)
            return False
        if message_type != "job_result":
            raise VfsBrokerError(f"tipo de mensaje del worker no permitido: {message_type!r}")
        raw_result = message.get("result")
        if not isinstance(raw_result, Mapping):
            raise VfsBrokerError("job_result del worker sin resultado válido")
        result = VfsJobResult.from_dict(raw_result)
        if result.job_id != expected_job_id:
            raise VfsBrokerError("resultado del worker atribuido a otro job")
        future = self._pending.get(expected_job_id)
        if future is None or future.done():
            raise VfsBrokerError(f"resultado para job desconocido: {expected_job_id}")
        context = self._pending_context.get(expected_job_id)
        if context is None:
            raise VfsBrokerError(f"contexto para job desconocido: {expected_job_id}")
        try:
            self._validate_worker_result(result, job=context[0], challenge=context[1])
        except VfsResultValidationError as exc:
            future.set_exception(exc)
            raise
        future.set_result(result)
        self._marcar_hito(expected_job_id, "job_result")
        ts_utc = datetime.now(UTC).isoformat()
        logger.info(
            "VFS job_result recibido ts=%s job_id=%s success=%s",
            ts_utc,
            expected_job_id,
            result.success,
            extra={
                "event": "job_result_received",
                "operation": "vfs_broker",
                "job_id": expected_job_id,
                "success": result.success,
                "ts_utc": ts_utc,
            },
        )
        return True

    @staticmethod
    def _validate_worker_result(
        result: VfsJobResult,
        *,
        job: VfsJob,
        challenge: VfsAttestationChallenge,
    ) -> None:
        undeclared = tuple(path for path in result.outputs if path not in job.mutation_targets)
        if undeclared:
            raise VfsResultValidationError("resultado declara outputs fuera de mutation_targets")

        proof = result.attestation
        if proof is None:
            if result.success:
                raise VfsResultValidationError("resultado exitoso sin attestation")
            return
        expected = {
            "profile": job.profile,
            "source_mod": challenge.source_mod,
            "relative_path": challenge.relative_path.as_posix(),
            "visible_sha256": challenge.sha256,
            "profile_fingerprint": job.expected_fingerprint,
        }
        if any(proof.get(field) != value for field, value in expected.items()):
            raise VfsResultValidationError("attestation del resultado no corresponde al job aprobado")
        if result.success and proof.get("grandchild_sha256") != challenge.sha256:
            raise VfsResultValidationError("resultado exitoso sin attestation válida del proceso nieto")

    def _fail_pending(self, error: Exception) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(error)

    @property
    def bridge_events_dropped(self) -> int:
        """Pérdidas de la cola local de lifecycle durante la vida de este broker."""
        return self._bridge_events_dropped

    def _emit_event(self, message: Mapping[str, object]) -> None:
        """La cola sigue acotada. Vaciarla no puede ocultar descartes al consumidor."""
        if self._events.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._events.get_nowait()
                self._bridge_events_dropped += 1
        try:
            self._events.put_nowait(dict(message))
        except asyncio.QueueFull:
            self._bridge_events_dropped += 1

    def _publicar_evento_de_sesion(self, evento: VfsSessionEvent) -> None:
        """Enruta un evento mid-job a la cola de SU job (nunca a la de otro).

        Sin sesión registrada, un evento de sesión es una violación de protocolo
        y no ruido: aceptarlo alimentaría una cola que nadie lee y escondería a
        un worker emitiendo fuera de contrato.
        """
        cola = self._job_event_queues.get(evento.job_id)
        if cola is None:
            raise VfsBrokerError(f"evento de sesión para un job sin sesión registrada: {evento.job_id}")
        try:
            cola.put_nowait(evento)
        except asyncio.QueueFull as exc:
            raise VfsBrokerError(f"la sesión {evento.job_id} desbordó su cola de eventos") from exc

    async def next_event(self) -> dict[str, Any]:
        """Devuelve el siguiente evento de lifecycle reportado por el bridge."""
        return await self._events.get()

    async def close(self) -> None:
        """Termina jobs activos y luego cierra sesión, sockets y descriptor."""
        async with self._close_lock:
            if self._titular_etapa6 is not None and self._titular_etapa6 is not asyncio.current_task():
                self._cerrado_por_app = True
            cleanup = asyncio.ensure_future(self._close_unlocked())
            cancelled = False
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    # El cierre es un fence: la cancelación se conserva, pero no
                    # puede abandonar sockets, descriptor o lock de instancia.
                    cancelled = True
            cleanup.result()
            if cancelled:
                raise asyncio.CancelledError

    async def _close_unlocked(self) -> None:
        self._admissions_closed = True
        async with self._manifest_admission_lock:
            # Una admisión anterior todavía puede escribir o borrar su manifiesto.
            # Drenarla antes de inventariar jobs y antes de soltar la guardia de disco.
            pass
        if self._server is None:
            await self._detener_la_renovacion_del_descriptor()
            await asyncio.to_thread(self._release_instance_file_lock)
            return
        teardown_error: VfsTeardownError | None = None
        cancelled_during_cancel = False
        active_jobs = tuple(job_id for job_id, future in self._worker_exit.items() if not future.done())
        for job_id in active_jobs:
            try:
                await self._send_cancel(job_id)
            except VfsTeardownError as exc:
                if teardown_error is None:
                    teardown_error = exc
            except asyncio.CancelledError:
                cancelled_during_cancel = True
        self._closing = True
        # Hasta acá la renovación siguió viva: mientras se cancelaban los jobs, el bridge pudo reconectar con un
        # descriptor vigente y traer su worker_exit. Desde acá no se renueva más (el descriptor se retira al final).
        await self._detener_la_renovacion_del_descriptor()
        server = self._server
        server.close()
        writer = self._bridge_writer
        if writer is not None:
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()
        worker_writers = tuple(self._worker_writers)
        for worker_writer in worker_writers:
            worker_writer.close()
        for worker_writer in worker_writers:
            with contextlib.suppress(ConnectionError, OSError):
                await worker_writer.wait_closed()
        task = self._bridge_task
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._bridge_writer = None
        self._bridge_task = None
        current = asyncio.current_task()
        client_tasks = tuple(task for task in self._client_tasks if task is not current and not task.done())
        for client_task in client_tasks:
            client_task.cancel()
        for client_task in client_tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await client_task
        await server.wait_closed()
        self._server = None
        self._worker_writers.clear()
        self._cierres_wb.clear()
        self._worker_by_job.clear()
        self._client_tasks.clear()
        self._bridge_ready.clear()
        self._fail_pending(VfsBridgeDisconnectedError("broker cerrado"))
        # El cierre no puede dejar sesiones en vuelo: al fallar los pendientes
        # los drivers despiertan y su finally limpia y libera el lock de
        # instancia. Se los espera para que "close() terminó" implique teardown.
        session_drivers = tuple(
            driver for driver in self._session_drivers.values() if driver is not current and not driver.done()
        )
        for driver in session_drivers:
            while not driver.done():
                try:
                    await asyncio.shield(driver)
                except asyncio.CancelledError:
                    # La cancelación externa se propaga al final de close(); no
                    # puede abandonar el teardown de una sesión a medio camino.
                    continue
                except BaseException:
                    # Desenlace de la sesión: lo lee result(), no close().
                    pass
            if not driver.cancelled():
                driver.exception()  # recuperada
        self._job_event_queues.clear()
        self._session_drivers.clear()
        try:
            await asyncio.to_thread(self._retirar_descriptor)
        finally:
            await asyncio.to_thread(self._release_instance_file_lock)
        if teardown_error is not None:
            raise teardown_error
        if cancelled_during_cancel:
            raise asyncio.CancelledError
