"""Tests del deadline interno de teardown en el broker VFS y sesión (issue #623).

Verifica que el teardown brokered:
1. No cuelga indefinidamente cuando el bridge permanece conectado pero el worker no sale.
2. Falla con VfsTeardownDeadlineError y marca terminality_unknown (sin falso verde de éxito).
3. Despierta de inmediato ante bridge_error de terminación con VfsBridgeTerminationError.
4. Impide que un rollback que requiere terminalidad demostrada proceda como seguro.
5. Preserva el camino feliz cuando worker_exit real llega en tiempo.
6. La desconexión sin prueba de Job vacío conserva la cuarentena tras la gracia.
7. Resiste cancelaciones externas repetidas sin reiniciar el deadline absoluto ni perder la excepción.
8. Tolera worker_exit tardío sin corromper el estado del broker ni reactivar el job.
9. B1: Clasifica carrera benigna pop(job)->worker_exit en bridge sin falso VfsBridgeTerminationError.
10. B2: close() ejecuta la limpieza completa de recursos locales aunque cancel falle con teardown error.
11. B3: submit() y BrokeredLootRunner preservan el timeout tipado con atributos de teardown.
12. Cuarentena: terminalidad desconocida persiste un marcador y bloquea nuevos jobs hasta resolución.
13. Completed driver: cancel() en sesión con driver completado propaga error de teardown y marca unknown.
14. Protocolo: bridge_error con job_id no válido falla cerrado con error de protocolo.
15. Concurrencia: _cancel_and_join no suprime BaseException indiscriminadamente.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import contextlib
import dataclasses
import inspect
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
from typing import Any

import psutil
import pytest

from sky_claw.local.mo2 import vfs_broker
from sky_claw.local.mo2.bridge_bundle import digest_del_bundle_del_producto
from sky_claw.local.mo2.brokered_dyndolod import BrokeredDynDOLODProcess
from sky_claw.local.mo2.brokered_loot import BrokeredLootRunner, LOOTTimeoutError
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.runtime import (
    BridgeCommandError,
    BridgeLaunchController,
    HandleAssignLauncher,
    Win32JobObject,
)
from sky_claw.local.mo2.vfs_attestation import build_attestation_challenge
from sky_claw.local.mo2.vfs_broker import (
    VfsBridgeLaunchError,
    VfsBridgeLostTeardownError,
    VfsBridgeTerminationError,
    VfsBrokerError,
    VfsExecutionBroker,
    VfsJobTimeoutError,
    VfsResultValidationError,
    VfsTeardownDeadlineError,
    VfsTeardownError,
)
from sky_claw.local.mo2.vfs_contracts import (
    ALLOWED_VFS_TOOL_IDS,
    NGIO_BROKERED_UNAVAILABLE,
    VFS_PROTOCOL_VERSION,
    VfsJob,
)
from sky_claw.local.mo2.vfs_ipc import (
    read_authenticated_message,
    write_authenticated_message,
)
from sky_claw.local.tools._process import kill_and_reap
from tests._native_launcher import LanzadorNativoFalso


def _kw_broker(tmp_path: pathlib.Path, **kwargs) -> VfsExecutionBroker:
    sig = inspect.signature(VfsExecutionBroker.__init__)
    deadline = kwargs.pop("deadline", 0.2)
    if "connected_worker_exit_deadline_seconds" in sig.parameters:
        kwargs["connected_worker_exit_deadline_seconds"] = deadline
    else:
        kwargs["fence_grace_seconds"] = deadline
    instance_id = kwargs.pop("instance_id", "portable-main")
    state_dir = kwargs.pop("state_dir", tmp_path / "state")
    secret = kwargs.pop("secret", b"x" * 32)
    hardener = kwargs.pop("descriptor_hardener", lambda _path: None)
    return VfsExecutionBroker(
        instance_id=instance_id,
        state_dir=state_dir,
        secret=secret,
        descriptor_hardener=hardener,
        **{k: v for k, v in kwargs.items() if k in sig.parameters},
    )


def _entorno(tmp_path: pathlib.Path, *, timeout: float = 10.0):
    mo2 = tmp_path / "MO2"
    profile = mo2 / "profiles" / "Default"
    mod = mo2 / "mods" / "CanaryMod"
    data = tmp_path / "Skyrim" / "Data"
    profile.mkdir(parents=True)
    mod.mkdir(parents=True)
    data.mkdir(parents=True)
    (profile / "modlist.txt").write_text("+CanaryMod\n", encoding="utf-8-sig")
    (mod / "canary.txt").write_bytes(b"canary")
    challenge = build_attestation_challenge(
        mo2_root=mo2,
        profile="Default",
        physical_data_dir=data,
    )
    job = VfsJob.create(
        instance_id="portable-main",
        profile="Default",
        tool_id="health",
        payload={},
        timeout_seconds=timeout,
        expected_fingerprint=challenge.profile_fingerprint,
        mutation_targets=(),
    )
    return mo2, data, challenge, job


def _leer_descriptor(broker: VfsExecutionBroker) -> dict[str, Any]:
    """Lee como el bridge: en Windows, leer justo mientras ``os.replace`` reemplaza el archivo da ``PermissionError``.

    El bridge lo tolera (reintenta en su bucle de reconexión); un lector de test hace lo mismo. Con la renovación rápida
    de los tests F1, un lector directo sería flaky.
    """
    for _intento in range(200):
        try:
            return json.loads(broker.descriptor_path.read_text(encoding="utf-8"))
        except PermissionError:
            threading.Event().wait(0.005)
    raise AssertionError("el descriptor siguió ilegible: no es una colisión transitoria con la renovación")


#: Con qué código termina el bridge un Job (``Win32JobObject.terminate``): es el que Windows informa del proceso lanzado.
_CODIGO_DEL_CIERRE = 1


class _BridgeFalso:
    """Bridge MO2 simulado. Tras recibir un ``cancel`` contesta lo que contesta el real, no una salida limpia.

    El real atiende el ``cancel`` con ``TerminateJobObject(..., 1)``: el ``worker_exit`` llega con código 1 y
    ``job_empty_without_termination=False``. Este doble mandaba 0 y por eso ningún test vio que el broker descartaba
    las corridas buenas que él mismo había mandado cerrar (rig 2026-12-27).
    """

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, secret: bytes, broker: VfsExecutionBroker
    ) -> None:
        self.broker = broker
        self.reader = reader
        self.writer = writer
        self.secret = secret
        self.cierres_atendidos: set[str] = set()

    @classmethod
    async def conectar(cls, broker: VfsExecutionBroker, *, launch_provider: str = "job_list_v1") -> _BridgeFalso:
        descriptor = _leer_descriptor(broker)
        secret = base64.urlsafe_b64decode(descriptor["token"])
        reader, writer = await asyncio.open_connection(descriptor["host"], descriptor["port"])
        await write_authenticated_message(
            writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "hello",
                "role": "bridge",
                "instance_id": "portable-main",
                "session_id": descriptor["session_id"],
                "bundle_digest": digest_del_bundle_del_producto(),
                "launch_provider": launch_provider,
            },
            secret,
        )
        ack = await read_authenticated_message(reader, secret)
        assert ack["type"] == "hello_ack"
        await broker.wait_until_ready(timeout=1)
        return cls(reader, writer, secret, broker)

    async def recv(self, *, timeout: float = 3.0) -> dict[str, object]:
        mensaje = await asyncio.wait_for(read_authenticated_message(self.reader, self.secret), timeout=timeout)
        if mensaje["type"] == "cancel":
            self.cierres_atendidos.add(str(mensaje["job_id"]))
        return mensaje

    async def worker_exit(
        self, job_id: str, *, exit_code: int | None = None, sin_terminacion: bool | None = None
    ) -> None:
        """Lo que manda el bridge real. Los dos campos se fijan a mano solo para simular una carrera."""
        cerrado = job_id in self.cierres_atendidos
        await write_authenticated_message(
            self.writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "event",
                "event": "worker_exit",
                "job_id": job_id,
                "wait_ok": True,
                "job_empty": True,
                "job_empty_without_termination": not cerrado if sin_terminacion is None else sin_terminacion,
                "job_object": self.broker._job_objects.get(job_id) or self.broker._quarantined_job_object,
                "exit_code": (_CODIGO_DEL_CIERRE if cerrado else 0) if exit_code is None else exit_code,
            },
            self.secret,
        )

    async def bridge_error(
        self,
        job_id: str,
        *,
        command: str = "cancel",
        message: str = "error",
        kind: str | None = None,
        launch_not_started: bool = False,
    ) -> None:
        payload: dict[str, object] = {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "event",
            "event": "bridge_error",
            "command": command,
            "job_id": job_id,
            "job_object": self.broker._job_objects.get(job_id),
            "message": message,
        }
        if kind is not None:
            payload["kind"] = kind
        if kind == "job_unknown":
            self.cierres_atendidos.discard(job_id)  # el pedido llegó tarde: este bridge no cerró nada
        if launch_not_started:
            payload["launch_not_started"] = True
        await write_authenticated_message(self.writer, payload, self.secret)

    async def cerrar(self) -> None:
        self.writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await self.writer.wait_closed()


class _WorkerFalso:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, secret: bytes, job_id: str) -> None:
        self.reader = reader
        self.writer = writer
        self.secret = secret
        self.job_id = job_id

    @classmethod
    async def conectar(cls, broker: VfsExecutionBroker, job_id: str) -> _WorkerFalso:
        descriptor = _leer_descriptor(broker)
        secret = base64.urlsafe_b64decode(descriptor["token"])
        reader, writer = await asyncio.open_connection(descriptor["host"], descriptor["port"])
        await write_authenticated_message(
            writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "hello",
                "role": "worker",
                "supervision_fence": True,  # un worker nuevo declara que espera la supervisión
                "job_object": broker._job_objects[job_id],  # y el Job (pedido por el broker) donde se verificó
                "instance_id": "portable-main",
                "session_id": descriptor["session_id"],
                "job_id": job_id,
            },
            secret,
        )
        ack = await read_authenticated_message(reader, secret)
        assert ack["type"] == "hello_ack"
        return cls(reader, writer, secret, job_id)

    async def started(self, pid: int) -> None:
        await write_authenticated_message(
            self.writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "event",
                "event": "tool_started",
                "job_id": self.job_id,
                "tool_pid": pid,
            },
            self.secret,
        )

    async def report_result(self, *, success: bool = True, exit_code: int = 0, challenge=None) -> None:
        attestation = None
        if challenge is not None:
            attestation = {
                "profile": "Default",
                "source_mod": challenge.source_mod,
                "relative_path": challenge.relative_path.as_posix(),
                "visible_sha256": challenge.sha256,
                "profile_fingerprint": challenge.profile_fingerprint,
                "grandchild_sha256": challenge.sha256,
            }
        await write_authenticated_message(
            self.writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "job_result",
                "result": {
                    "protocol_version": VFS_PROTOCOL_VERSION,
                    "job_id": self.job_id,
                    "success": success,
                    "message": "",
                    "exit_code": exit_code,
                    "stdout": "ok",
                    "stderr": "",
                    "outputs": [],
                    "rollback_state": "not_required",
                    "tool_result": {},
                    "attestation": attestation,
                },
            },
            self.secret,
        )

    async def cerrar(self) -> None:
        self.writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await self.writer.wait_closed()


async def _abrir_sesion(
    broker: VfsExecutionBroker, bridge: _BridgeFalso, job: VfsJob, challenge, mo2, data, *, pid: int = 4242
):
    apertura = asyncio.create_task(broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    launch = await bridge.recv()
    assert launch["type"] == "launch_worker"
    worker = await _WorkerFalso.conectar(broker, job.job_id)
    await worker.started(pid)
    sesion = await asyncio.wait_for(apertura, timeout=3)
    return sesion, worker


@pytest.mark.asyncio
async def test_teardown_con_bridge_conectado_y_sin_worker_exit_falla_con_deadline(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=1234)

        with pytest.raises(VfsTeardownDeadlineError):
            await asyncio.wait_for(sesion.cancel(), timeout=10.0)

        assert not sesion.confirmed_terminal
        assert sesion.terminality_unknown
        assert not broker._instance_lock.locked()
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


@pytest.mark.asyncio
async def test_bridge_error_durante_terminacion_despierta_inmediatamente_con_error_tipado(
    tmp_path: pathlib.Path,
) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=5.0)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=5555)

        cancelacion = asyncio.create_task(sesion.cancel())
        cancel_msg = await bridge.recv()
        assert cancel_msg["type"] == "cancel"

        # Error genuino de terminación
        await bridge.bridge_error(
            job.job_id,
            command="cancel",
            message="Job object termination failed",
            kind="termination_failed",
        )

        with pytest.raises(VfsBridgeTerminationError) as exc_info:
            await asyncio.wait_for(cancelacion, timeout=1.0)

        assert "Job object termination failed" in str(exc_info.value)
        assert not sesion.confirmed_terminal
        assert sesion.terminality_unknown
        assert not broker._instance_lock.locked()
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


@pytest.mark.asyncio
async def test_un_launch_que_deja_un_descendiente_vivo_fuera_del_job_pone_la_instancia_en_cuarentena(
    tmp_path: pathlib.Path,
) -> None:
    """Contrato en el que se apoya el bridge (#877, hallazgo P1 de Codex).

    Si el bridge no logra contener NI terminar a un descendiente del worker, queda un proceso vivo fuera del Job que
    ``TerminateJobObject`` no alcanza. Lo reporta como ``terminate``/``termination_failed`` (no como un launch
    rechazado) y el broker debe tratarlo como terminalidad desconocida: cuarentena, no «nada corrió».
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=5.0)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    try:
        apertura = asyncio.create_task(
            broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
        )
        launch = await bridge.recv()
        assert launch["type"] == "launch_worker"

        await bridge.bridge_error(
            job.job_id,
            command="terminate",
            message="no se pudo contener a los descendientes del worker (quedan vivos fuera del Job: [101])",
            kind="termination_failed",
        )

        with pytest.raises(VfsBridgeTerminationError, match="vivos fuera del Job"):
            await asyncio.wait_for(apertura, timeout=3.0)
        assert broker.quarantine_reason is not None, "un proceso vivo fuera del Job no puede dar un launch «limpio»"
    finally:
        await bridge.cerrar()
        await broker.close()


@pytest.mark.asyncio
async def test_un_launch_rechazado_sin_vivos_no_pone_la_instancia_en_cuarentena(tmp_path: pathlib.Path) -> None:
    """Control del anterior: el rechazo ordinario (nada vivo) sigue sin cuarentena. La distinción es el ``command``."""
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=5.0)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    try:
        apertura = asyncio.create_task(
            broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
        )
        launch = await bridge.recv()
        assert launch["type"] == "launch_worker"

        await bridge.bridge_error(
            job.job_id, command="launch_worker", message="manifiesto inválido", kind="rejected", launch_not_started=True
        )

        with pytest.raises(VfsBridgeLaunchError, match="manifiesto inválido"):
            await asyncio.wait_for(apertura, timeout=3.0)
        assert broker.quarantine_reason is None
    finally:
        await bridge.cerrar()
        await broker.close()


@pytest.mark.asyncio
async def test_rollback_safety_impide_rollback_si_terminalidad_es_indeterminada(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=8888)
        proc = BrokeredDynDOLODProcess(sesion)

        rollback_ejecutado = False

        async def operacion_con_cleanup_y_rollback():
            nonlocal rollback_ejecutado
            try:
                raise RuntimeError("falla en runner")
            except Exception:
                await kill_and_reap(proc)
                if proc.confirmed_terminal:
                    rollback_ejecutado = True

        with pytest.raises(VfsTeardownDeadlineError):
            await operacion_con_cleanup_y_rollback()

        assert not rollback_ejecutado
        assert not proc.confirmed_terminal
        assert proc.terminality_unknown
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


@pytest.mark.asyncio
async def test_teardown_con_worker_exit_real_confirma_terminalidad_exitosamente(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=1.0)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=9999)
        proc = BrokeredDynDOLODProcess(sesion)

        cancelacion = asyncio.create_task(sesion.cancel())
        cancel_msg = await bridge.recv()
        assert cancel_msg["type"] == "cancel"

        await bridge.worker_exit(job.job_id)
        await asyncio.wait_for(cancelacion, timeout=2.0)

        assert sesion.confirmed_terminal
        assert not sesion.terminality_unknown
        assert proc.confirmed_terminal
        assert not proc.terminality_unknown
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


@pytest.mark.asyncio
async def test_bridge_desconectado_sin_reconexion_no_confirma_terminalidad(tmp_path: pathlib.Path) -> None:
    """Antes: «contrato kill-on-close», el cancel con el bridge caído daba la sesión por terminada.

    F1: que el bridge no vuelva no prueba que el Job quedó vacío. El cancel sigue acotado (no cuelga) pero falla tipado y
    deja la terminalidad desconocida.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, fence_grace_seconds=0.2, deadline=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=1111)

        await bridge.cerrar()
        await asyncio.sleep(0.05)

        with pytest.raises(vfs_broker.VfsBridgeLostTeardownError):
            await asyncio.wait_for(sesion.cancel(), timeout=30.0)

        assert not sesion.confirmed_terminal
        assert sesion.terminality_unknown
        assert broker.quarantine_reason is not None
    finally:
        if worker is not None:
            await worker.cerrar()
        await broker.close()


@pytest.mark.asyncio
async def test_cancelacion_repetida_no_reinicia_deadline_ni_pierde_excepcion(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=0.3)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=2222)

        tarea_cancel = asyncio.create_task(sesion.cancel())
        await bridge.recv()

        await asyncio.sleep(0.05)
        tarea_cancel.cancel()
        await asyncio.sleep(0.05)
        tarea_cancel.cancel()

        # Debe lanzar CancelledError (la cancelación del caller) con la causa vinculada
        with pytest.raises(asyncio.CancelledError) as exc_info:
            await asyncio.wait_for(tarea_cancel, timeout=1.5)

        assert getattr(exc_info.value, "terminality_unknown", False) is True

        # Llamar cancel() subsecuentemente re-lanza el error de teardown exacto
        with pytest.raises(VfsTeardownDeadlineError):
            await sesion.cancel()

        assert not sesion.confirmed_terminal
        assert sesion.terminality_unknown
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


@pytest.mark.asyncio
async def test_worker_exit_tardio_no_sobrescribe_ni_corrompe_estado(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=3333)

        with pytest.raises(VfsTeardownDeadlineError):
            await asyncio.wait_for(sesion.cancel(), timeout=10.0)

        # Este bridge no llegó a leer el cancel; el real sí lo atiende, y contesta con el código del cierre.
        await bridge.worker_exit(job.job_id, exit_code=_CODIGO_DEL_CIERRE, sin_terminacion=False)
        await asyncio.sleep(0.05)

        assert not sesion.confirmed_terminal
        assert sesion.terminality_unknown
        assert not broker._instance_lock.locked()
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


# ==============================================================================
# R1: Carrera benigna pop(job) -> worker_exit con BridgeLaunchController real
# ==============================================================================


class _OrganizerFake:
    def __init__(self) -> None:
        self.started_apps: list[object] = []

    def startApplication(self, *args: object) -> int:  # noqa: N802
        self.started_apps.append(args)
        return 9999

    def waitForApplication(self, handle: int, refresh: bool) -> tuple[bool, int]:  # noqa: N802
        return True, 0


class _JobObjectFake:
    def __init__(self, nombre: str | None = None) -> None:
        self.nombre = nombre
        self.assigned: list[int] = []
        self.terminated = False
        self.closed = False

    def assign(self, handle: int) -> None:
        self.assigned.append(handle)

    def terminate(self) -> None:
        self.terminated = True

    def adopt_descendants(self, process_handle: int) -> int:
        return 0

    def active_processes(self) -> int:
        return 0

    def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_benign_cancel_race_with_real_bridge_launch_controller(tmp_path: pathlib.Path) -> None:
    """B1: Cuando el worker ya terminó en el bridge (pop(job) ejecutado) pero

    worker_exit está en tránsito, un cancel genera BridgeJobUnknownError /
    'job desconocido'. El broker NO debe convertirlo en VfsBridgeTerminationError,
    debe esperar worker_exit y preservar el resultado válido.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=2.0)
    await broker.start()

    worker_binary = tmp_path / "mock_worker.exe"
    worker_binary.write_bytes(b"binary")

    organizer = _OrganizerFake()
    process_unblock = threading.Event()
    worker_exit_gate = threading.Event()

    def _waiter(handle: int) -> tuple[bool, int]:
        process_unblock.wait(timeout=5.0)
        return True, 0

    bridge_events_out: list[dict[str, object]] = []

    def _send_bridge_event(evt: dict[str, object]) -> None:
        if evt.get("event") == "worker_exit":
            worker_exit_gate.wait(timeout=5.0)
        bridge_events_out.append(evt)

    controller = BridgeLaunchController(
        organizer=organizer,
        worker_executable=worker_binary,
        worker_prefix=["--dummy"],
        descriptor_path=broker.descriptor_path,
        jobs_root=broker._jobs_dir,
        send_event=_send_bridge_event,
        job_factory=_JobObjectFake,
        process_waiter=_waiter,
        process_handle_closer=lambda _handle: None,
        native_launcher=LanzadorNativoFalso(),
    )

    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=7777)

        # Simulamos que el controller del bridge lanza y monitorea el job
        controller.launch(
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "launch_worker",
                "job_id": job.job_id,
                "profile": job.profile,
                "manifest_path": str((broker._jobs_dir / f"{job.job_id}.json").resolve()),
                "overwrite_mod": None,
                "job_object": broker._job_objects[job.job_id],
            }
        )

        # El proceso termina en el bridge: monitor ejecuta pop() y queda frenado en worker_exit_gate
        process_unblock.set()
        deadline_pop = asyncio.get_running_loop().time() + 1.0
        while job.job_id in controller._jobs and asyncio.get_running_loop().time() < deadline_pop:
            await asyncio.sleep(0.005)
        assert job.job_id not in controller._jobs, "El monitor del bridge no realizó pop(job) dentro del plazo"

        # Ahora llega un cancel desde el broker/sesión:
        cancel_task = asyncio.create_task(sesion.cancel())
        cancel_req = await bridge.recv()
        assert cancel_req["type"] == "cancel"

        # El plugin del bridge ejecuta controller.cancel(cancel_req)
        # Como pop() ya ocurrió en el controller, cancel() lanza "job desconocido"
        with pytest.raises(BridgeCommandError) as cmd_exc:
            controller.cancel(cancel_req)
        assert "desconocido" in str(cmd_exc.value)

        # El bridge reporta el error con clasificación estructurada kind="job_unknown"
        # (o el mensaje tradicional)
        await bridge.bridge_error(
            job.job_id,
            command="cancel",
            message=str(cmd_exc.value),
            kind="job_unknown",
        )

        # Damos un instante: en HEAD, el broker convierte esto inmediatamente en VfsBridgeTerminationError!
        await asyncio.sleep(0.05)

        # Liberamos worker_exit_gate para que llegue el worker_exit real
        worker_exit_gate.set()
        await bridge.worker_exit(job.job_id)

        # El cancel debe completar SIN VfsBridgeTerminationError falso
        await asyncio.wait_for(cancel_task, timeout=2.0)

        assert sesion.confirmed_terminal is True
        assert sesion.terminality_unknown is False
        assert getattr(broker, "quarantine_reason", None) is None
    finally:
        worker_exit_gate.set()
        process_unblock.set()
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


# ==============================================================================
# R2: close() limpia recursos locales aunque active job falle teardown
# ==============================================================================


@pytest.mark.asyncio
async def test_close_limpia_recursos_locales_aunque_cancel_falle_con_teardown_error(
    tmp_path: pathlib.Path,
) -> None:
    """B2: broker.close() debe cerrar sockets, servidor y descriptor local

    aun si un job activo en vuelo falla teardown con VfsTeardownDeadlineError.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=6666)

        # No enviamos worker_exit: el teardown durante close() expirará por deadline
        with pytest.raises(VfsTeardownError):
            await broker.close()

        # RECURSOS LOCALES DEBEN ESTAR CERRADOS Y LIMPIOS:
        assert broker._server is None
        assert not broker.descriptor_path.exists()
        assert len(broker._client_tasks) == 0
        assert len(broker._worker_writers) == 0
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        # close idempotente
        with contextlib.suppress(Exception):
            await broker.close()


# ==============================================================================
# R3: Preservación de timeout tipado con atributos de teardown
# ==============================================================================


@pytest.mark.asyncio
async def test_submit_preserva_vfs_job_timeout_error_con_atributos_de_teardown(
    tmp_path: pathlib.Path,
) -> None:
    """B3: submit() ante timeout del job debe levantar VfsJobTimeoutError

    conservando terminality_unknown=True y teardown_error en lugar de ser
    enmascarado por VfsTeardownDeadlineError.
    """
    mo2, data, challenge, job = _entorno(tmp_path, timeout=0.2)
    broker = _kw_broker(tmp_path, deadline=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    try:
        submit_task = asyncio.create_task(
            broker.submit(
                job,
                challenge=challenge,
                mo2_root=mo2,
                virtual_data_dir=data,
            )
        )
        launch = await bridge.recv()
        assert launch["type"] == "launch_worker"

        # No enviamos resultado ni worker_exit: expira timeout(0.2) y luego deadline(0.2)
        with pytest.raises(VfsJobTimeoutError) as exc_info:
            await asyncio.wait_for(submit_task, timeout=2.0)

        err = exc_info.value
        assert getattr(err, "terminality_unknown", False) is True
        assert isinstance(getattr(err, "teardown_error", None), VfsTeardownDeadlineError)
    finally:
        await bridge.cerrar()
        with contextlib.suppress(Exception):
            await broker.close()


@pytest.mark.asyncio
async def test_brokered_loot_runner_sort_propaga_atributos_de_teardown_en_loot_timeout(
    tmp_path: pathlib.Path,
) -> None:
    """B3: BrokeredLootRunner.sort traduce VfsJobTimeoutError a LOOTTimeoutError

    copiando terminality_unknown=True y teardown_error.
    """
    mo2, data, challenge, job = _entorno(tmp_path, timeout=0.2)
    broker = _kw_broker(tmp_path, deadline=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)

    fake_loot_exe = tmp_path / "Loot.exe"
    fake_loot_exe.write_bytes(b"loot")

    runner = BrokeredLootRunner(
        broker=broker,
        instance_id="portable-main",
        data_root=mo2,
        mo2_root=mo2,
        profile="Default",
        game_data_dir=data,
        loot_exe=fake_loot_exe,
        timeout=1,
        mutation_targets=lambda: (),
        loot_data_path=tmp_path / "AppData" / "Local" / "LOOT",
        loot_data_base=tmp_path / "AppData" / "Local" / "LOOT",
    )

    try:
        sort_task = asyncio.create_task(runner.sort())
        launch = await bridge.recv()
        assert launch["type"] == "launch_worker"

        with pytest.raises(LOOTTimeoutError) as exc_info:
            await asyncio.wait_for(sort_task, timeout=2.0)

        err = exc_info.value
        assert getattr(err, "terminality_unknown", False) is True
        assert isinstance(getattr(err, "teardown_error", None), VfsTeardownDeadlineError)
    finally:
        await bridge.cerrar()
        with contextlib.suppress(Exception):
            await broker.close()


# ==============================================================================
# R4: Cuarentena de instancia ante terminalidad desconocida
# ==============================================================================


@pytest.mark.asyncio
async def test_quarantine_marca_instancia_y_rechaza_nuevos_jobs(tmp_path: pathlib.Path) -> None:
    """Quarantine: Si un job termina con terminalidad desconocida, la instancia

    queda en cuarentena:
    1. Se crea el marcador .{instance_id}.quarantine en disco.
    2. broker.quarantine_reason queda poblado.
    3. Nuevos jobs en la misma instancia fallan con VfsInstanceQuarantinedError.
    4. Un segundo broker en el mismo state_dir rechaza admisiones.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    state_dir = tmp_path / "state"
    broker = _kw_broker(tmp_path, state_dir=state_dir, deadline=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    vfs_instance_quarantined_error = getattr(vfs_broker, "VfsInstanceQuarantinedError", None)
    assert vfs_instance_quarantined_error is not None, "VfsInstanceQuarantinedError debe existir"

    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=4444)

        with pytest.raises(VfsTeardownDeadlineError):
            await asyncio.wait_for(sesion.cancel(), timeout=10.0)

        # 1. Marcador persistente en disco
        quarantine_file = state_dir / f".{broker._instance_id}.quarantine"
        assert quarantine_file.exists()
        payload = json.loads(quarantine_file.read_text(encoding="utf-8"))
        assert payload["job_id"] == job.job_id

        # 2. En memoria
        assert getattr(broker, "quarantine_reason", None) is not None

        # 3. Admisión rechazada
        job2 = VfsJob.create(
            instance_id="portable-main",
            profile="Default",
            tool_id="health",
            payload={},
            timeout_seconds=5.0,
            expected_fingerprint=challenge.profile_fingerprint,
            mutation_targets=(),
        )
        with pytest.raises(vfs_instance_quarantined_error):
            await broker.open_session(job2, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)

        with pytest.raises(vfs_instance_quarantined_error):
            await broker.submit(job2, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)

        # 4. Segundo broker creado tras restart en el mismo state_dir
        await bridge.cerrar()
        await broker.close()

        broker2 = _kw_broker(tmp_path, state_dir=state_dir, deadline=0.2)
        await broker2.start()
        try:
            assert getattr(broker2, "quarantine_reason", None) is not None
            with pytest.raises(vfs_instance_quarantined_error):
                await broker2.open_session(job2, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
        finally:
            await broker2.close()

    finally:
        if worker is not None:
            await worker.cerrar()


@pytest.mark.asyncio
async def test_quarantine_liberada_por_operador_con_evidencia(tmp_path: pathlib.Path) -> None:
    """Quarantine: release_quarantine(*, evidence='...') remueve el marcador

    y permite la admisión de nuevos jobs.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    state_dir = tmp_path / "state"
    broker = _kw_broker(tmp_path, state_dir=state_dir, deadline=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=4445)
        with pytest.raises(VfsTeardownDeadlineError):
            await sesion.cancel()

        quarantine_file = state_dir / f".{broker._instance_id}.quarantine"
        assert quarantine_file.exists()

        # Operador libera con evidencia
        assert hasattr(broker, "release_quarantine"), "broker debe implementar release_quarantine"
        await broker.release_quarantine(evidence="verificado via Task Manager que el proceso no existe")

        assert not quarantine_file.exists()
        assert getattr(broker, "quarantine_reason", None) is None
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


async def _cuarentena_por_deadline(tmp_path: pathlib.Path, pid: int):  # noqa: ANN202
    """Escenario real: el teardown no confirma worker_exit a tiempo y la instancia queda en cuarentena."""
    mo2, data, challenge, job = _entorno(tmp_path)
    state_dir = tmp_path / "state"
    broker = _kw_broker(tmp_path, state_dir=state_dir, deadline=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=pid)
    with pytest.raises(VfsTeardownDeadlineError):
        await sesion.cancel()
    marcador = state_dir / f".{broker._instance_id}.quarantine"
    assert marcador.exists()
    return broker, bridge, worker, job, marcador


async def _enviar_salida(bridge, job_id: str, **campos) -> None:  # noqa: ANN001
    """Recibo TARDÍO: el broker ya había pedido cerrar el Job, así que el bridge real informa el código del cierre."""
    mensaje = {
        "protocol_version": VFS_PROTOCOL_VERSION,
        "type": "event",
        "event": "worker_exit",
        "job_id": job_id,
        "wait_ok": True,
        "job_empty": True,
        "job_object": bridge.broker._quarantined_job_object,
        "exit_code": _CODIGO_DEL_CIERRE,
        "job_empty_without_termination": False,
    }
    mensaje.update(campos)
    await write_authenticated_message(bridge.writer, mensaje, bridge.secret)
    await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_worker_exit_tardio_no_libera_la_cuarentena_y_registra_la_prueba_terminal(tmp_path: pathlib.Path) -> None:
    """Decisión del dueño (RC6): una prueba terminal tardía ACTUALIZA el conocimiento de terminalidad, pero NO borra
    evidencia ni rehabilita la instancia. La terminalidad no acredita integridad de inputs, perfil ni rollback: la
    liberación sólo la hace el operador con evidencia (``release_quarantine``)."""
    broker, bridge, worker, job, marcador = await _cuarentena_por_deadline(tmp_path, 4446)
    try:
        antes = json.loads(marcador.read_text(encoding="utf-8"))
        motivo = broker.quarantine_reason

        await _enviar_salida(bridge, job.job_id)

        assert marcador.exists(), "la cuarentena es evidencia: un recibo tardío no la borra"
        assert broker.quarantine_reason == motivo
        despues = json.loads(marcador.read_text(encoding="utf-8"))
        assert {k: despues[k] for k in antes} == antes, "el motivo y la identidad originales se conservan"
        prueba = despues["late_terminal_proof"]
        assert (prueba["job_id"], prueba["job_object"]) == (job.job_id, antes["job_object"])
        assert prueba["exit_code"] == _CODIGO_DEL_CIERRE
        assert prueba["session_id"] == broker._session_id
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


@pytest.mark.asyncio
async def test_un_recibo_terminal_duplicado_no_reescribe_la_prueba_registrada(tmp_path: pathlib.Path) -> None:
    broker, bridge, worker, job, marcador = await _cuarentena_por_deadline(tmp_path, 4447)
    try:
        await _enviar_salida(bridge, job.job_id)
        primera = marcador.read_bytes()
        await _enviar_salida(bridge, job.job_id, exit_code=7)  # reenvío / recibo reutilizado
        assert marcador.read_bytes() == primera
        assert broker.quarantine_reason is not None
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


@pytest.mark.parametrize(
    "campos",
    [
        pytest.param({"job_object": "Local\\SkyClawVfs-" + "f" * 32}, id="job_ajeno"),
        pytest.param({"job_id": "otro-job"}, id="otra_corrida"),
        pytest.param({"wait_ok": False}, id="sin_espera"),
        pytest.param({"job_empty": False}, id="arbol_vivo"),
        pytest.param({"exit_code": None}, id="sin_codigo"),
        pytest.param({"exit_code": True}, id="codigo_bool"),
    ],
)
@pytest.mark.asyncio
async def test_un_recibo_ajeno_o_insuficiente_no_registra_prueba_ni_libera(
    tmp_path: pathlib.Path, campos: dict[str, object]
) -> None:
    broker, bridge, worker, job, marcador = await _cuarentena_por_deadline(tmp_path, 4448)
    try:
        antes = marcador.read_bytes()
        job_id = str(campos.pop("job_id", job.job_id))
        await _enviar_salida(bridge, job_id, **campos)
        assert marcador.exists()
        assert "late_terminal_proof" not in json.loads(marcador.read_text(encoding="utf-8"))
        assert broker.quarantine_reason is not None
        assert marcador.read_bytes() == antes or b"late_terminal_proof" not in marcador.read_bytes()
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


@pytest.mark.asyncio
async def test_si_el_marcador_y_la_memoria_divergen_un_recibo_del_job_del_marcador_no_registra_prueba(
    tmp_path: pathlib.Path,
) -> None:
    """La identidad que cuenta es la de la cuarentena VIVA (memoria) Y la del marcador: si un marcador ajeno o viejo
    (otro job) quedó en disco, un recibo que coincide sólo con ese marcador no escribe prueba sobre la cuarentena."""
    state_dir = tmp_path / "vfs_state"
    broker = VfsExecutionBroker(instance_id="inst-divergente", state_dir=state_dir)
    await broker.start()
    try:
        broker._job_objects["job-A"] = "job-object-A"
        broker._quarantine_instance("job-A", "terminalidad indeterminada job-A")
        raw = json.loads(broker._quarantine_path.read_text(encoding="utf-8"))
        raw.update(job_id="job-C", job_object="job-object-C")
        broker._quarantine_path.write_text(json.dumps(raw), encoding="utf-8")
        antes = broker._quarantine_path.read_bytes()

        broker._registrar_prueba_terminal_tardia("job-C", "job-object-C", 0)

        assert broker._quarantine_path.read_bytes() == antes
        assert broker._quarantined_job_id == "job-A"
        assert broker.quarantine_reason is not None
    finally:
        await broker.close()


@pytest.mark.asyncio
async def test_tras_la_prueba_tardia_la_liberacion_sigue_siendo_del_operador(tmp_path: pathlib.Path) -> None:
    broker, bridge, worker, job, marcador = await _cuarentena_por_deadline(tmp_path, 4449)
    try:
        await _enviar_salida(bridge, job.job_id)
        assert marcador.exists() and broker.quarantine_reason is not None
        await broker.release_quarantine(evidence="prueba terminal tardía + verificación de integridad del operador")
        assert not marcador.exists()
        assert broker.quarantine_reason is None
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


# ==============================================================================
# R6: Driver completado con fallo en teardown propaga error en cancel()
# ==============================================================================


@pytest.mark.asyncio
async def test_completed_driver_cancel_propaga_teardown_error_y_marca_unknown(
    tmp_path: pathlib.Path,
) -> None:
    """Completed driver: Si el driver de la sesión completó pero el teardown falló

    por deadline, cancel() no debe retornar silenciosamente; debe propagar
    el error y reflejar terminality_unknown=True.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=4447)

        # Worker entrega resultado
        await worker.report_result(success=True, challenge=challenge)

        # Esperamos a que el driver complete el job_result pero el fence de exit_future falle por deadline
        with pytest.raises(VfsTeardownDeadlineError):
            await sesion.result()

        # Ahora el driver terminó con excepción de teardown. Llamar cancel() debe propagar y marcar unknown
        with pytest.raises(VfsTeardownDeadlineError):
            await sesion.cancel()

        assert sesion.terminality_unknown is True
        assert sesion.confirmed_terminal is False
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


# ==============================================================================
# R7: Validación estricta de bridge_error
# ==============================================================================


@pytest.mark.asyncio
async def test_bridge_error_validacion_estricta(tmp_path: pathlib.Path) -> None:
    """R7: bridge_error con job_id no str o ausente debe levantar VfsBrokerError

    (error de protocolo) en lugar de proceder con None o int.
    """
    broker = _kw_broker(tmp_path)
    with pytest.raises(VfsBrokerError, match="job_id"):
        broker._handle_bridge_message(
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "event",
                "event": "bridge_error",
                "command": "cancel",
                "job_id": 12345,
                "message": "error",
            }
        )


# ==============================================================================
# R8: _cancel_and_join no suprime BaseException indiscriminadamente
# ==============================================================================


@pytest.mark.asyncio
async def test_cancel_and_join_no_traga_base_exception() -> None:
    """R8: _cancel_and_join no debe usar suppress(BaseException).

    Si la tarea tiene una falla como RuntimeError o SystemExit, no debe enmascararse
    silenciosamente.
    """
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[None] = loop.create_future()
    fut.set_exception(RuntimeError("error inesperado en join"))

    # Con la versión arreglada, no debe suprimir RuntimeError
    # (o la función solo suprime CancelledError)
    with pytest.raises(RuntimeError):
        await vfs_broker._cancel_and_join(fut)


# ==============================================================================
# F1: _await_worker_exit propaga TypeError interno sin reintento con firma vieja
# ==============================================================================


@pytest.mark.asyncio
async def test_await_worker_exit_propaga_type_error_interno_sin_reintento(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F1: Si ocurre un TypeError DENTRO de _await_exit_or_bridge_loss, debe propagarse.

    Pre-fix: la llamada estaba envuelta en `except TypeError:` que reintentaba con 2 argumentos,
    confundiendo un error de lógica interno con drift de firma.
    """
    broker = VfsExecutionBroker(instance_id="inst-f1", state_dir=tmp_path)
    loop = asyncio.get_running_loop()
    exit_future: asyncio.Future[int | None] = loop.create_future()

    llamadas = 0

    async def _failing_exit(*args: Any, **kwargs: Any) -> None:
        nonlocal llamadas
        llamadas += 1
        raise TypeError("type error interno de logica")

    monkeypatch.setattr(broker, "_await_exit_or_bridge_loss", _failing_exit)

    with pytest.raises(TypeError, match="type error interno de logica"):
        await broker._await_worker_exit(exit_future, job_id="job-1", deadline=loop.time() + 5.0)

    assert llamadas == 1, f"Se esperaba exactamente 1 llamada, pero hubo {llamadas} (indica reintento)"


# ==============================================================================
# F2: Completed driver con error tipado de timeout y terminalidad desconocida
# ==============================================================================


@pytest.mark.asyncio
async def test_session_cancel_con_driver_terminado_con_timeout_marcado_unknown_falla_tipado() -> None:
    """F2: Si el driver terminó con VfsJobTimeoutError marcado terminality_unknown,

    session.cancel() debe propagar el error tipado y marcar la sesión con terminalidad desconocida,
    en lugar de retornar silenciosamente si _resultado_futuro está done.
    """
    from sky_claw.app.db.rollback_veto import mark_unknown_terminality
    from sky_claw.local.mo2.vfs_contracts import VfsJobResult
    from sky_claw.local.mo2.vfs_job_identity import generar_nombre_de_job
    from sky_claw.local.mo2.vfs_session import VfsProcessSession

    loop = asyncio.get_running_loop()
    resultado_fut: asyncio.Future[VfsJobResult] = loop.create_future()
    # Simular que el resultado ya fue recibido antes de la cancelación
    res_fake = VfsJobResult.from_dict(
        {
            "protocol_version": 1,
            "job_id": "job-timeout",
            "success": True,
            "message": "",
            "exit_code": 0,
            "stdout": "",
            "stderr": "",
            "outputs": [],
            "rollback_state": "not_required",
            "attestation": None,
            "tool_result": {},
        }
    )
    resultado_fut.set_result(res_fake)

    event_q: asyncio.Queue[Any] = asyncio.Queue()

    async def _dummy_cancel() -> None:
        pass

    sesion = VfsProcessSession(
        job_id="job-timeout",
        job_object=generar_nombre_de_job(),
        result_future=resultado_fut,
        event_queue=event_q,
        cancelar=_dummy_cancel,
    )

    # Crear driver que falló con VfsJobTimeoutError marcado con terminality_unknown
    exc_timeout = VfsJobTimeoutError("timeout de espera del worker")
    mark_unknown_terminality(exc_timeout)

    driver_task: asyncio.Task[VfsJobResult] = loop.create_task(asyncio.sleep(0))
    await driver_task
    # Convertir driver en done con la excepción
    driver_fut: asyncio.Future[VfsJobResult] = loop.create_future()
    driver_fut.set_exception(exc_timeout)
    sesion._vincular_driver(driver_fut)  # type: ignore[arg-type]

    # Pre-fix: cancel() retorna None silenciosamente porque VfsJobTimeoutError no es VfsTeardownError
    # Post-fix: debe levantar VfsJobTimeoutError, marcar terminality_unknown=True y confirmed_terminal=False
    with pytest.raises(VfsJobTimeoutError, match="timeout de espera del worker"):
        await sesion.cancel()

    assert sesion.terminality_unknown is True
    assert sesion.confirmed_terminal is False


# ==============================================================================
# F3: Clasificación estructurada sin inferencia por substring matching
# ==============================================================================


def test_bridge_error_classification_tipada_sin_substring_matching() -> None:
    """F3: bridge_error_event no debe hacer inferencia por strings en exc.

    - Un error ordinario con la palabra 'termination' NO debe clasificarse como termination_failed.
    - Un BridgeTerminationError tipado SIN la palabra 'termination' SÍ debe clasificarse como termination_failed.
    """
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.runtime import (
        BridgeCommandError,
        BridgeJobUnknownError,
        BridgeTerminationError,
        bridge_error_event,
    )

    # 1. Error ordinario que contiene 'termination' en el mensaje
    err_ordinario = BridgeCommandError("argumento termination_mode no soportado")
    event_ord = bridge_error_event(command="cancel", job_id="job-1", job_object="job-object", exc=err_ordinario)
    assert event_ord["kind"] == "rejected", f"Se esperaba 'rejected', pero dio {event_ord['kind']}"

    # 2. Error tipado de terminación sin la palabra termination en el mensaje
    err_term = BridgeTerminationError("el proceso no cerro en Win32")
    event_term = bridge_error_event(command="cancel", job_id="job-1", job_object="job-object", exc=err_term)
    assert event_term["kind"] == "termination_failed", (
        f"Se esperaba 'termination_failed', pero dio {event_term['kind']}"
    )

    # 3. Error tipado de job desconocido
    err_unknown = BridgeJobUnknownError("el identificador expiro")
    event_unk = bridge_error_event(command="cancel", job_id="job-1", job_object="job-object", exc=err_unknown)
    assert event_unk["kind"] == "job_unknown", f"Se esperaba 'job_unknown', pero dio {event_unk['kind']}"


# ==============================================================================
# F4: Carrera bridge_ready / bridge_lost ante deadline
# ==============================================================================


@pytest.mark.asyncio
async def test_race_bridge_ready_desconexion_aplica_contrato_bridge_loss_no_deadline_error(
    tmp_path: pathlib.Path,
) -> None:
    """F4: Si el bridge estaba ready, pero se desconecta antes/durante el deadline,

    debe aplicarse el contrato de pérdida de bridge (bridge-loss contract) y NO
    emitirse incorrectamente VfsTeardownDeadlineError.
    """
    broker = VfsExecutionBroker(instance_id="inst-f4", state_dir=tmp_path, fence_grace_seconds=0.1)
    loop = asyncio.get_running_loop()
    exit_future: asyncio.Future[int | None] = loop.create_future()

    # Bridge inicialmente ready
    broker._bridge_ready.set()
    broker._bridge_lost.clear()

    # En el checkpoint, el bridge se cae
    now = loop.time()
    deadline = now + 0.05

    async def _desconectar_en_checkpoint() -> None:
        await asyncio.sleep(0.01)
        broker._bridge_ready.clear()
        broker._bridge_lost.set()

    task_desc = asyncio.create_task(_desconectar_en_checkpoint())
    try:
        # Ejecutar _await_worker_exit. Si sigue el contrato de pérdida de bridge, al expirar la gracia sin
        # reconexión falla con el error de PÉRDIDA (no con el de deadline conectado). F1: ya no se asume el
        # worker muerto; la terminalidad queda desconocida y la instancia en cuarentena.
        with pytest.raises(vfs_broker.VfsBridgeLostTeardownError):
            await broker._await_worker_exit(
                exit_future,
                job_id="job-race",
                deadline=deadline,
            )
        assert exit_future.done()
        assert broker.quarantine_reason is not None
    finally:
        task_desc.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task_desc


# ==============================================================================
# Cross-Process Quarantine & Persistence Failure Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_quarantine_cross_process_file_lock_serializa_brokers(tmp_path: pathlib.Path) -> None:
    """Verifica que el file lock interproceso serialice Broker A y Broker B.

    Demuestra que Broker B no puede pasar start() ni leer estado inconsistente
    mientras Broker A retiene el lock. Al liberar A, B adquiere el lock y
    observa la cuarentena de forma determinista.
    """
    state_dir = tmp_path / "vfs_state"

    broker_a = VfsExecutionBroker(instance_id="inst-cross", state_dir=state_dir)
    broker_b = VfsExecutionBroker(instance_id="inst-cross", state_dir=state_dir)

    await broker_a.start()

    # Broker B intenta start() mientras A tiene el lock
    with pytest.raises(VfsBrokerError, match="ya esta poseida por otro broker"):
        await broker_b.start()

    # Broker A pone la instancia en cuarentena
    broker_a._quarantine_instance("job-123", "terminalidad desconocida demostrada")

    # Broker A se cierra
    await broker_a.close()

    # Ahora Broker B sí puede iniciar, y DEBE cargar la cuarentena
    await broker_b.start()
    try:
        assert broker_b.quarantine_reason is not None
        assert "terminalidad desconocida demostrada" in broker_b.quarantine_reason
    finally:
        await broker_b.close()


@pytest.mark.asyncio
async def test_quarantine_persistence_failure_mantiene_instancia_fail_closed(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si la persistencia del marcador de cuarentena falla en disco,

    el broker NO debe liberar el lock limpiamente permitiendo que otro broker
    inicie y mutee sin saber que hubo terminalidad desconocida. Debe ser fail-closed.
    """
    state_dir = tmp_path / "vfs_state"

    broker_a = VfsExecutionBroker(instance_id="inst-fail-io", state_dir=state_dir)
    broker_b = VfsExecutionBroker(instance_id="inst-fail-io", state_dir=state_dir)

    await broker_a.start()

    import os

    real_replace = os.replace

    # Inyectar fallo al escribir el archivo de cuarentena
    def _failing_replace(src: Any, dst: Any) -> None:
        if "quarantine" in pathlib.Path(dst).name:
            raise OSError("Fallo simulado de E/S en disco al reemplazar cuarentena")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _failing_replace)

    broker_a._quarantine_instance("job-failed-io", "terminalidad indeterminada con error de disco")

    # Cerrar broker A
    await broker_a.close()

    from sky_claw.local.mo2.vfs_broker import VfsInstanceQuarantinedError

    # Broker B intenta iniciar: debe fallar o detectar cuarentena fail-closed,
    # NUNCA iniciar como si nada hubiera pasado con quarantine_reason == None
    with pytest.raises((VfsBrokerError, VfsInstanceQuarantinedError)):
        await broker_b.start()
        if broker_b.quarantine_reason is None:
            # Si inició sin razón de cuarentena, violó fail-closed
            raise AssertionError("Broker B inició sin detectar cuarentena tras falla de persistencia!")


@pytest.mark.asyncio
async def test_release_quarantine_tras_falla_de_persistencia_reconcilia_lock_y_permite_rearranque(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blocker A: Si la cuarentena entró por falla de persistencia (poison lock),

    un release_quarantine autorizado con evidencia debe:
    1. Reconciliar el payload del file lock en disco (quitar quarantined=True).
    2. Limpiar _quarantine_persistence_failed y _quarantine_reason.
    3. Permitir que close() libere el file lock.
    4. Permitir que un segundo broker pueda iniciar limpiamente sin cuarentena.
    """
    state_dir = tmp_path / "vfs_state"
    broker_a = VfsExecutionBroker(instance_id="inst-poison-rel", state_dir=state_dir)
    await broker_a.start()

    import os

    real_replace = os.replace

    def _failing_replace(src: Any, dst: Any) -> None:
        if "quarantine" in pathlib.Path(dst).name:
            raise OSError("Fallo simulado de E/S en disco al reemplazar cuarentena")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _failing_replace)
    broker_a._quarantine_instance("job-p1", "falla de persistencia")
    assert broker_a._quarantine_persistence_failed is True
    assert broker_a.quarantine_reason is not None

    # Restaurar replace normal
    monkeypatch.setattr(os, "replace", real_replace)

    # Operador autoriza levantamiento con evidencia
    await broker_a.release_quarantine(evidence="verificado por operador que job-p1 murio")

    assert broker_a.quarantine_reason is None
    assert broker_a._quarantine_persistence_failed is False
    assert broker_a._quarantined_job_id is None

    await broker_a.close()

    # Segundo broker debe poder iniciar y NO estar en cuarentena
    broker_b = VfsExecutionBroker(instance_id="inst-poison-rel", state_dir=state_dir)
    await broker_b.start()
    try:
        assert broker_b.quarantine_reason is None
    finally:
        await broker_b.close()


@pytest.mark.asyncio
async def test_release_quarantine_falla_closed_si_cleanup_de_disco_falla(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blocker A (variante fail-closed): Si durante release_quarantine la

    reconciliación en disco falla (p.ej. OSError al escribir el lock reconciliado),
    release_quarantine DEBE propagar el error y mantener la instancia fail-closed
    (_quarantine_persistence_failed sigue True, razón sigue activa).
    """
    state_dir = tmp_path / "vfs_state"
    broker = VfsExecutionBroker(instance_id="inst-poison-fail-cleanup", state_dir=state_dir)
    await broker.start()

    import os

    real_replace = os.replace

    def _failing_replace(src: Any, dst: Any) -> None:
        if "quarantine" in pathlib.Path(dst).name:
            raise OSError("Fallo simulado de E/S")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _failing_replace)
    broker._quarantine_instance("job-p2", "falla de persistencia")
    assert broker._quarantine_persistence_failed is True

    # Restaurar replace normal pero provocar error al reconciliar el file lock en disco
    monkeypatch.setattr(os, "replace", real_replace)

    real_write_bytes = pathlib.Path.write_bytes

    def _failing_write_bytes(path_obj: pathlib.Path, data: bytes) -> int:
        if path_obj.name == broker._instance_lock_path.name:
            raise OSError("Fallo de E/S al escribir el lock reconciliado")
        return real_write_bytes(path_obj, data)

    monkeypatch.setattr(pathlib.Path, "write_bytes", _failing_write_bytes)

    with pytest.raises(OSError, match="Fallo de E/S al escribir el lock"):
        await broker.release_quarantine(evidence="evidencia valida pero disco falla")

    # Debe mantenerse fail-closed
    assert broker._quarantine_persistence_failed is True
    assert broker.quarantine_reason is not None

    # Al cerrar, el lock debe retenerse fail-closed
    monkeypatch.undo()
    await broker.close()
    assert broker._instance_lock_path.exists()


@pytest.mark.asyncio
async def test_sin_marcador_ningun_worker_exit_libera_la_cuarentena_solo_el_operador(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blocker B: Si la persistencia del marcador falló (poison lock activo),

    un worker_exit para un job distinto (job-B) NO debe tocar la cuarentena
    del job original (job-A). Desde RC6 (decisión del dueño) tampoco la libera el
    worker_exit del job-A: sin marcador legible no hay dónde registrar la prueba,
    la cuarentena sigue y sólo el operador la levanta y reconcilia el lock.
    """
    state_dir = tmp_path / "vfs_state"
    broker = VfsExecutionBroker(instance_id="inst-wrong-job", state_dir=state_dir)
    await broker.start()

    import os

    real_replace = os.replace

    def _failing_replace(src: Any, dst: Any) -> None:
        if "quarantine" in pathlib.Path(dst).name:
            raise OSError("Fallo simulado de E/S")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _failing_replace)
    broker._job_objects["job-A"] = "job-object-A"
    broker._quarantine_instance("job-A", "terminalidad indeterminada job-A")
    assert broker.quarantine_reason is not None
    assert broker._quarantine_persistence_failed is True

    # 1. Llega worker_exit para un job-B ajeno:
    broker._registrar_prueba_terminal_tardia("job-B", "job-object-B", 0)
    # DEBE seguir en cuarentena!
    assert broker.quarantine_reason is not None
    assert broker._quarantined_job_id == "job-A"
    assert broker._quarantine_persistence_failed is True

    # 2. Llega worker_exit para el job-A correcto: tampoco libera (no hay liberación automática).
    broker._registrar_prueba_terminal_tardia("job-A", "job-object-A", 0)
    assert broker.quarantine_reason is not None
    assert broker._quarantined_job_id == "job-A"
    assert broker._quarantine_persistence_failed is True

    # 3. Sólo el operador, con evidencia, levanta la cuarentena y reconcilia el lock.
    monkeypatch.undo()
    await broker.release_quarantine(evidence="fixture descartable: operador verificó integridad")
    assert broker.quarantine_reason is None
    assert broker._quarantined_job_id is None
    assert broker._quarantine_persistence_failed is False

    await broker.close()

    # Y tras close, broker_b puede iniciar limpiamente porque el operador reconcilió el lock:
    broker_b = VfsExecutionBroker(instance_id="inst-wrong-job", state_dir=state_dir)
    await broker_b.start()
    try:
        assert broker_b.quarantine_reason is None
    finally:
        await broker_b.close()


@pytest.mark.asyncio
async def test_result_cancel_caller_preserva_cancelled_error_y_anota_teardown_deadline(
    tmp_path: pathlib.Path,
) -> None:
    """Blocker A: Si el caller cancela result() mientras espera el driver, y luego el

    teardown fence falla con VfsTeardownDeadlineError (terminalidad desconocida),
    result() DEBE propagar CancelledError (la cancelación del caller gana),
    pero anotado con terminality_unknown=True, teardown_error y __cause__ preservada.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=8888)

        # El caller espera result()
        result_task = asyncio.create_task(sesion.result())
        await asyncio.sleep(0.05)

        # El caller cancela su tarea
        result_task.cancel()

        # Teardown fence arranca; el bridge recibe cancel pero worker_exit NO llega
        cancel_req = await bridge.recv()
        assert cancel_req["type"] == "cancel"

        # Esperamos a que la tarea termine
        with pytest.raises(asyncio.CancelledError) as exc_info:
            await result_task

        err = exc_info.value
        assert getattr(err, "terminality_unknown", False) is True
        assert isinstance(getattr(err, "teardown_error", None), VfsTeardownDeadlineError)
        assert isinstance(err.__cause__, VfsTeardownDeadlineError)
        assert not sesion.confirmed_terminal
        assert sesion.terminality_unknown is True
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        with contextlib.suppress(Exception):
            await broker.close()


@pytest.mark.asyncio
async def test_result_cancel_caller_con_fence_limpio_propaga_cancelled_error_puro(
    tmp_path: pathlib.Path,
) -> None:
    """Blocker A (variante limpia): Si el caller cancela result() y el teardown

    confirma salida con worker_exit, se propaga CancelledError puro sin
    atributos de terminalidad desconocida ni cause.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=2.0)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=8889)

        result_task = asyncio.create_task(sesion.result())
        await asyncio.sleep(0.05)

        result_task.cancel()

        cancel_req = await bridge.recv()
        assert cancel_req["type"] == "cancel"

        # El bridge cierra el Job y lo confirma vacío
        await bridge.worker_exit(job.job_id)

        with pytest.raises(asyncio.CancelledError) as exc_info:
            await result_task

        err = exc_info.value
        assert getattr(err, "terminality_unknown", False) is False
        assert getattr(err, "teardown_error", None) is None
        assert err.__cause__ is None
        assert sesion.confirmed_terminal is True
        assert sesion.terminality_unknown is False
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        with contextlib.suppress(Exception):
            await broker.close()


@pytest.mark.asyncio
async def test_late_worker_exit_reconciliation_failure_retiene_cuarentena_y_emite_log(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Hardening: Si llega un worker_exit tardío pero la reconciliación en disco

    falla (p.ej. unlink del marcador o reescritura del lock lanza OSError),
    la cuarentena DEBE permanecer activa (fail-closed) y emitirse un log de warning.
    """
    state_dir = tmp_path / "vfs_state"
    broker = VfsExecutionBroker(instance_id="inst-late-fail", state_dir=state_dir)
    await broker.start()

    broker._job_objects["job-late-1"] = "job-object-late-1"
    broker._quarantine_instance("job-late-1", "terminalidad desconocida previa")
    assert broker.quarantine_reason is not None
    assert broker._quarantined_job_id == "job-late-1"

    # Provocar fallo al reescribir el marcador (registro de la prueba terminal tardía)
    marcador_antes = broker._quarantine_path.read_bytes()

    def _failing_replace(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("Fallo simulado de disco al reemplazar el marcador")

    monkeypatch.setattr(vfs_broker.os, "replace", _failing_replace)

    import logging

    with caplog.at_level(logging.WARNING):
        broker._registrar_prueba_terminal_tardia("job-late-1", "job-object-late-1", 0)
    monkeypatch.undo()
    assert broker._quarantine_path.read_bytes() == marcador_antes

    # Cuarentena DEBE permanecer activa
    assert broker.quarantine_reason is not None
    assert broker._quarantined_job_id == "job-late-1"
    # Log visible emitido
    assert any(
        "la cuarentena sigue" in rec.message or "la cuarentena permanece activa" in rec.message
        for rec in caplog.records
    )

    await broker.close()


@pytest.mark.asyncio
async def test_doble_falla_de_persistencia_de_cuarentena_impide_admision_tras_rearranque(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blocker B: Si falla TANTO la persistencia del marcador de cuarentena (.quarantine)

    COMO la persistencia del envenenamiento del lock de instancia (.lock),
    un nuevo broker que inicie sobre el mismo state_dir tras la terminación del anterior
    NO debe admitir silenciosamente mutaciones ni nuevas sesiones.
    """
    state_dir = tmp_path / "vfs_state"
    broker_a = VfsExecutionBroker(instance_id="portable-main", state_dir=state_dir)
    await broker_a.start()

    import os

    real_replace = os.replace

    # 1. Inyectar fallo al escribir marcador de cuarentena
    def _failing_replace(src: Any, dst: Any) -> None:
        if "quarantine" in pathlib.Path(dst).name:
            raise OSError("Fallo simulado al reemplazar marcador de cuarentena")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _failing_replace)

    real_write_bytes = pathlib.Path.write_bytes

    # 2. Inyectar fallo al envenenar el lock de instancia
    def _failing_write_bytes(path_obj: pathlib.Path, data: bytes) -> int:
        if path_obj.name == broker_a._instance_lock_path.name:
            raise OSError("Fallo simulado al escribir lock de instancia")
        return real_write_bytes(path_obj, data)

    monkeypatch.setattr(pathlib.Path, "write_bytes", _failing_write_bytes)

    # broker_a entra en cuarentena por terminalidad indeterminada
    broker_a._quarantine_instance("job-double-fail", "terminalidad indeterminada con doble falla de disco")
    assert broker_a._quarantine_persistence_failed is True
    assert broker_a.quarantine_reason is not None

    # Cerrar broker_a (retiene el lock en disco fail-closed)
    await broker_a.close()

    # Restaurar operaciones normales de disco para el nuevo broker
    monkeypatch.undo()

    # Simular que el PID del broker_a pertenecía a un proceso previo que murió
    raw_lock = json.loads(broker_a._instance_lock_path.read_text(encoding="utf-8"))
    raw_lock["pid"] = os.getpid() + 10000
    broker_a._instance_lock_path.write_text(json.dumps(raw_lock), encoding="utf-8")

    # Simular que el PID del broker_a ya no existe (stale PID)
    import psutil

    real_process = psutil.Process

    class _DeadProcessMock:
        def __init__(self, pid: int) -> None:
            if pid == os.getpid():
                self._real = real_process(pid)
            else:
                raise psutil.NoSuchProcess(pid)

        def create_time(self) -> float:
            return self._real.create_time()

    monkeypatch.setattr(psutil, "Process", _DeadProcessMock)

    # Iniciar broker_b sobre el mismo state_dir
    broker_b = VfsExecutionBroker(instance_id="portable-main", state_dir=state_dir)
    from sky_claw.local.mo2.vfs_broker import VfsInstanceQuarantinedError

    # El arranque o la admisión DEBE detectar que la instancia no es segura para mutar:
    # No puede admitir silenciosamente mutaciones con quarantine_reason == None
    mo2, data, challenge, job = _entorno(tmp_path)

    try:
        await broker_b.start()
        # Si start() no levantó excepción, la admisión DEBE fallar con VfsInstanceQuarantinedError
        with pytest.raises(VfsInstanceQuarantinedError):
            await broker_b.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
    except VfsInstanceQuarantinedError:
        pass  # VfsInstanceQuarantinedError en start() es igualmente fail-closed válido
    finally:
        with contextlib.suppress(Exception):
            await broker_b.close()


async def test_reconciliar_lock_limpio_preserva_create_time_y_detecta_pid_reusado(tmp_path: pathlib.Path) -> None:
    """Finding A: _reconciliar_lock_de_instancia_limpio DEBE conservar create_time en el lock.

    Si se omite create_time, un PID reciclado por otro proceso del SO se confunde
    con el dueño original y el lock huérfano no se puede reclamar tras un crash.
    """

    state_dir = tmp_path / "vfs_state"
    broker = VfsExecutionBroker(instance_id="portable-main", state_dir=state_dir)
    await broker.start()
    try:
        raw_lock_inicial = json.loads(broker._instance_lock_path.read_text(encoding="utf-8"))
        assert "create_time" in raw_lock_inicial
        expected_create_time = psutil.Process(os.getpid()).create_time()
        assert raw_lock_inicial["create_time"] == expected_create_time

        # Poner en cuarentena y liberar POR OPERADOR (único camino que reconcilia el lock desde RC6)
        broker._job_objects["job-reconcile-test"] = "job-object-reconcile-test"
        broker._quarantine_instance("job-reconcile-test", "terminalidad indeterminada transitoria")
        await broker.release_quarantine(evidence="fixture descartable: reconciliación del lock")

        # Leer lock reconciliado
        raw_lock_reconciliado = json.loads(broker._instance_lock_path.read_text(encoding="utf-8"))
        assert "create_time" in raw_lock_reconciliado, "El lock reconciliado perdió create_time (Finding A)"
        assert raw_lock_reconciliado["create_time"] == expected_create_time

        # Caso de PID reciclado: si otro proceso tiene el mismo PID pero distinto create_time,
        # _instance_lock_owner_alive() DEBE retornar False para permitir la reclamación del lock huérfano.
        class _ProcessConOtroCreateTime:
            def __init__(self, pid: int) -> None:
                self.pid = pid

            def create_time(self) -> float:
                return expected_create_time + 1000.0

        with pytest.MonkeyPatch.context() as mp:
            raw_lock_reconciliado["pid"] = os.getpid() + 99999
            broker._instance_lock_path.write_text(json.dumps(raw_lock_reconciliado), encoding="utf-8")
            mp.setattr(psutil, "Process", _ProcessConOtroCreateTime)
            assert broker._instance_lock_owner_alive() is False
    finally:
        await broker.close()


async def test_reconnect_after_connected_deadline_grants_bounded_replay_window_and_preserves_result(
    tmp_path: pathlib.Path,
) -> None:
    """Finding B: Bridge reconnection tras vencer el connected deadline otorga replay window.

    Evita falso TERMINALITY_UNKNOWN permitiendo que el frame worker_exit reemitido
    sea procesado en vez de fallar inmediatamente con VfsTeardownDeadlineError.
    """
    state_dir = tmp_path / "vfs_state"
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=state_dir,
        connected_worker_exit_deadline_seconds=0.1,
        fence_grace_seconds=5.0,
    )
    await broker.start()
    bridge1 = await _BridgeFalso.conectar(broker)

    submit_task = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    launch_msg = await bridge1.recv()
    assert launch_msg["type"] == "launch_worker"

    worker = await _WorkerFalso.conectar(broker, job.job_id)
    await worker.report_result(success=True, challenge=challenge)

    # Desconectar el bridge antes de que expire el deadline
    await bridge1.cerrar()
    await asyncio.sleep(0.02)
    assert broker._bridge_lost.is_set()

    # Avanzar hasta después del connected deadline (0.1s)
    await asyncio.sleep(0.15)

    # Reconectar bridge (bridge2)
    bridge2 = await _BridgeFalso.conectar(broker)
    assert broker._bridge_ready.is_set()
    assert not broker._bridge_lost.is_set()

    # CHECKPOINT: bridge2 conectado pero worker_exit todavía no emitido.
    # PRE-FIX: fallaba inmediatamente con VfsTeardownDeadlineError y cuarentena.
    # POST-FIX: el fence permanece pendiente durante la replay window.
    await asyncio.sleep(0.05)
    assert not submit_task.done(), "El fence venció inmediatamente sin otorgar replay window"
    assert broker.quarantine_reason is None

    # Liberar worker_exit durante la replay window
    await bridge2.worker_exit(job.job_id)

    result = await asyncio.wait_for(submit_task, timeout=2.0)
    assert result.success is True
    assert broker.quarantine_reason is None
    assert not broker._instance_lock.locked()

    await worker.cerrar()
    await bridge2.cerrar()
    await broker.close()


async def test_reconnect_after_connected_deadline_expires_if_no_worker_exit_replayed(
    tmp_path: pathlib.Path,
) -> None:
    """Finding B Negativo (M2/M4): Si la replay window expira sin worker_exit, falla acotado.

    Demuestra que la replay window no espera indefinidamente: produce VfsTeardownDeadlineError
    y aísla la instancia en cuarentena fail-closed.
    """
    state_dir = tmp_path / "vfs_state"
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=state_dir,
        connected_worker_exit_deadline_seconds=0.1,
        fence_grace_seconds=5.0,
        bridge_reconnect_replay_grace_seconds=0.2,
    )
    await broker.start()
    bridge1 = await _BridgeFalso.conectar(broker)

    submit_task = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    launch_msg = await bridge1.recv()
    assert launch_msg["type"] == "launch_worker"

    worker = await _WorkerFalso.conectar(broker, job.job_id)
    await worker.report_result(success=True, challenge=challenge)

    # Desconectar bridge y esperar a que venza el connected deadline original
    await bridge1.cerrar()
    await asyncio.sleep(0.15)

    # Reconectar bridge pero NUNCA enviar worker_exit
    bridge2 = await _BridgeFalso.conectar(broker)

    # Debe vencer acotadamente al expirar la replay window (0.2s)
    with pytest.raises(VfsTeardownDeadlineError):
        await asyncio.wait_for(submit_task, timeout=2.0)

    assert broker.quarantine_reason is not None
    assert "teardown sin confirmación de worker_exit" in broker.quarantine_reason

    await worker.cerrar()
    await bridge2.cerrar()
    await broker.close()


async def test_reconnect_storm_after_deadline_enforces_bounded_total_ceiling(
    tmp_path: pathlib.Path,
) -> None:
    """M3: Una tormenta de reconexiones no extiende indefinidamente la replay window.

    Múltiples reconexiones sucesivas respetan el techo total fijado en el primer reconnect.
    """
    state_dir = tmp_path / "vfs_state"
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=state_dir,
        connected_worker_exit_deadline_seconds=0.1,
        fence_grace_seconds=5.0,
        bridge_reconnect_replay_grace_seconds=0.3,
    )
    await broker.start()
    bridge1 = await _BridgeFalso.conectar(broker)

    submit_task = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    await bridge1.recv()

    worker = await _WorkerFalso.conectar(broker, job.job_id)
    await worker.report_result(success=True, challenge=challenge)

    # Desconectar y pasar deadline original
    await bridge1.cerrar()
    await asyncio.sleep(0.15)

    # Primer reconnect fija el techo
    bridge2 = await _BridgeFalso.conectar(broker)
    await asyncio.sleep(0.05)

    # Tormenta de desconexiones y reconexiones
    await bridge2.cerrar()
    await asyncio.sleep(0.05)

    bridge3 = await _BridgeFalso.conectar(broker)
    await asyncio.sleep(0.05)

    await bridge3.cerrar()
    await asyncio.sleep(0.05)

    bridge4 = await _BridgeFalso.conectar(broker)

    # A pesar de los repetidos reconnects, debe vencer por el techo original (~0.3s desde bridge2)
    with pytest.raises(VfsTeardownDeadlineError):
        await asyncio.wait_for(submit_task, timeout=2.0)

    assert broker.quarantine_reason is not None

    await worker.cerrar()
    await bridge4.cerrar()
    await broker.close()


async def test_race_bridge_lost_between_snapshot_and_recheck_enters_bridge_loss_contract(
    tmp_path: pathlib.Path,
) -> None:
    """PR-Agent Busy Loop: Comprueba que caer entre snapshot y recheck entra al contrato de bridge-loss.

    Si bridge_connected era True pero cae antes del recheck interno, no retorna prematuramente
    sin acción ni gira en busy loop: entra al bloque '# Bridge caído:' y espera.
    """
    state_dir = tmp_path / "vfs_state"
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=state_dir,
        fence_grace_seconds=0.2,
    )
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)

    exit_future: asyncio.Future[int | None] = asyncio.get_running_loop().create_future()
    broker._worker_exit["race-job"] = exit_future

    # Emular que el bridge cae justo cuando _await_exit_or_bridge_loss evalúa
    await bridge.cerrar()
    await asyncio.sleep(0.02)
    assert broker._bridge_lost.is_set()

    # Si se invoca con remaining <= 0 pero con el bridge caído:
    # No debe girar en busy loop ni levantar error de bridge conectado:
    # debe esperar la gracia de pérdida de bridge (0.2s) y conservar la incertidumbre.
    start_time = asyncio.get_running_loop().time()
    await broker._await_exit_or_bridge_loss(exit_future, deadline=start_time - 1.0, job_id="race-job")
    elapsed = asyncio.get_running_loop().time() - start_time

    assert exit_future.done()
    assert isinstance(exit_future.exception(), vfs_broker.VfsBridgeLostTeardownError), (
        "Debe resolver con el error de pérdida de bridge sin entrar en busy loop"
    )
    assert elapsed >= 0.15, "Debió esperar la gracia de pérdida de bridge en vez de un retorno inmediato"

    await broker.close()


# ==============================================================================
# Política de teardown TRAS el resultado: la cola lenta del proceso lanzado
# ==============================================================================
#
# El informe de identidad del Job (§11.2) midió con un MO2 real que entre ``job_result`` y ``worker_exit`` lo normal son
# 0,23–0,75 s, pero hubo colas de ~22 s y 43 s: 1 de 24 corridas terminó en CUARENTENA por esto, con el resultado ya recibido.
# La política: si el resultado ya llegó y el cierre se demora, el broker le pide al bridge cerrar el Job (el ``cancel`` de
# siempre) y espera ``worker_exit`` hasta el MISMO plazo duro. ``worker_exit`` solo se emite con el Job vacío, así que
# liberar al recibirlo no cambia lo que garantiza; si el bridge no puede cerrar el Job, la cuarentena sigue igual.

_SUPERFICIES = ("submit", "sesion")


async def _hasta_el_resultado(
    superficie: str,
    broker: VfsExecutionBroker,
    bridge: _BridgeFalso,
    job: VfsJob,
    challenge,
    mo2: pathlib.Path,
    data: pathlib.Path,
):
    """Lleva el job hasta que el worker REPORTÓ su resultado: el broker queda esperando el ``worker_exit``.

    Devuelve ``(desenlace, worker, sesion)``: ``desenlace`` es la tarea que termina con el resultado (o con la causa del
    fallo) y ``sesion`` es ``None`` salvo en la superficie de sesiones.
    """
    if superficie == "submit":
        desenlace = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        launch = await bridge.recv()
        assert launch["type"] == "launch_worker"
        worker = await _WorkerFalso.conectar(broker, job.job_id)
        await worker.report_result(challenge=challenge)
        return desenlace, worker, None
    sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data)
    await worker.report_result(challenge=challenge)
    return asyncio.create_task(sesion.result()), worker, sesion


def _envios_de_cancel_pendientes() -> list[str]:
    """Tareas de envío del cancel posterior al resultado que siguen vivas: no debe quedar ninguna."""
    return [
        tarea.get_name()
        for tarea in asyncio.all_tasks()
        if tarea.get_name().startswith("vfs-post-result-cancel-") and not tarea.done()
    ]


async def _cerrar_escenario(desenlace, worker, bridge: _BridgeFalso, broker: VfsExecutionBroker) -> None:
    if desenlace is not None and not desenlace.done():
        desenlace.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await desenlace
    if worker is not None:
        await worker.cerrar()
    await bridge.cerrar()
    await broker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_tras_el_resultado_y_una_demora_el_broker_pide_cerrar_el_job_y_libera_sin_cuarentena(
    tmp_path: pathlib.Path, superficie: str
) -> None:
    # Arrange
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=5.0, post_result_cancel_grace_seconds=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Act: el worker ya reportó; el proceso lanzado (el bootloader) tarda en salir, así que no llega worker_exit.
        desenlace, worker, sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)
        pedido = await bridge.recv(timeout=2.0)
        nombre_job = broker._job_objects[job.job_id]
        # El bridge cierra el Job, lo confirma VACÍO y recién entonces emite worker_exit.
        await bridge.worker_exit(job.job_id)
        resultado = await asyncio.wait_for(desenlace, timeout=3.0)

        # Assert: se pidió el cierre con el cancel de siempre, y el job termina bien SIN cuarentena.
        assert pedido == {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "cancel",
            "job_id": job.job_id,
            "job_object": nombre_job,
        }
        assert resultado.success is True
        assert broker.quarantine_reason is None
        if sesion is not None:
            assert sesion.confirmed_terminal is True
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


class _JobQueSeVaciaAlTerminar:
    """Job que, como el real, vacía el árbol al terminarlo y con eso destraba la espera del proceso lanzado."""

    def __init__(self, nombre: str | None, destrabar_espera: threading.Event) -> None:
        self.nombre = nombre
        self._destrabar_espera = destrabar_espera
        self.terminado = False
        self.cerrado = False

    def esperar_al_proceso_lanzado(self, _handle: int) -> tuple[bool, int]:
        """La espera Win32 del monitor: un proceso terminado con su Job informa el código de ese cierre, no 0."""
        return self._destrabar_espera.wait(timeout=10.0), _CODIGO_DEL_CIERRE if self.terminado else 0

    def assign(self, handle: int) -> None:
        pass

    def adopt_descendants(self, process_handle: int) -> int:
        return 0

    def terminate(self) -> None:
        self.terminado = True
        self._destrabar_espera.set()

    def active_processes(self) -> int:
        return 0 if self.terminado else 1

    def close(self) -> None:
        self.cerrado = True


@pytest.mark.asyncio
async def test_con_el_bridge_real_el_pedido_de_cierre_libera_a_un_proceso_lanzado_que_no_sale(
    tmp_path: pathlib.Path,
) -> None:
    """Cierra el eslabón que los dobles no prueban: ``cancel`` del broker -> el bridge REAL termina el Job -> worker_exit.

    El proceso lanzado (el bootloader) NO sale por su cuenta: es la cola lenta que dejaba la instancia en cuarentena.
    """
    # Arrange
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=5.0, post_result_cancel_grace_seconds=0.3)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    destrabar_espera = threading.Event()
    job_del_bridge = _JobQueSeVaciaAlTerminar(None, destrabar_espera)
    binario = tmp_path / "mock_worker.exe"
    binario.write_bytes(b"binary")
    loop = asyncio.get_running_loop()

    def _reenviar_al_broker(evento: dict[str, object]) -> None:
        # Lo emiten el hilo de ``launch`` y el del monitor: se envían por el socket del bridge, en el loop.
        asyncio.run_coroutine_threadsafe(
            write_authenticated_message(bridge.writer, evento, bridge.secret), loop
        ).result(timeout=5.0)

    controlador = BridgeLaunchController(
        organizer=_OrganizerFake(),
        worker_executable=binario,
        worker_prefix=["--dummy"],
        descriptor_path=broker.descriptor_path,
        jobs_root=broker._jobs_dir,
        send_event=_reenviar_al_broker,
        job_factory=lambda _nombre: job_del_bridge,
        process_waiter=job_del_bridge.esperar_al_proceso_lanzado,
        native_launcher=LanzadorNativoFalso(),  # RC6: la contención la abre el lanzador nativo JobList
        process_handle_closer=lambda _handle: None,  # HANDLE ficticio del organizer falso: no es un handle Win32
    )
    desenlace = worker = None
    try:
        desenlace = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        launch = await bridge.recv()
        assert launch["type"] == "launch_worker"
        await asyncio.to_thread(controlador.launch, launch)
        worker = await _WorkerFalso.conectar(broker, job.job_id)

        # Act: el worker reporta; el proceso lanzado sigue vivo; la gracia vence y el broker pide el cierre.
        await worker.report_result(challenge=challenge)
        pedido = await bridge.recv(timeout=3.0)
        controlador.cancel(pedido)
        resultado = await asyncio.wait_for(desenlace, timeout=5.0)

        # Assert: el Job se cerró por el pedido y el job termina bien SIN cuarentena.
        assert pedido["type"] == "cancel"
        assert job_del_bridge.terminado is True
        assert resultado.success is True
        assert broker.quarantine_reason is None
    finally:
        destrabar_espera.set()
        await asyncio.to_thread(controlador.wait_for_monitors, timeout=5.0)
        await _cerrar_escenario(desenlace, worker, bridge, broker)


class _OrganizadorConProcesoReal:
    """``startApplication`` lanza un proceso de verdad que no sale solo, como el lanzador del ``.exe`` cuando se demora."""

    def __init__(self) -> None:
        self.proceso: subprocess.Popen[bytes] | None = None

    def startApplication(self, *_args: object) -> int:  # noqa: N802
        import _winapi

        # El intérprete base: el ``python.exe`` de un venv es otro lanzador, con un Job propio.
        python = getattr(sys, "_base_executable", sys.executable)
        self.proceso = subprocess.Popen([python, "-I", "-S", "-c", "import time; time.sleep(60)"])  # noqa: S603
        propio = _winapi.GetCurrentProcess()
        # El bridge cierra el HANDLE que recibe; el de ``Popen`` sigue siendo de este test.
        return int(
            _winapi.DuplicateHandle(propio, int(self.proceso._handle), propio, 0, False, _winapi.DUPLICATE_SAME_ACCESS)
        )


@pytest.mark.skipif(sys.platform != "win32", reason="Job Objects de Windows")
@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_con_un_proceso_y_un_job_reales_el_cierre_pedido_no_descarta_la_corrida(
    tmp_path: pathlib.Path, superficie: str
) -> None:
    """Sin dobles en lo que decide: el código sale de Windows. Reproduce el FAIL del rig 2026-12-27 (C1), sin MO2."""
    # Arrange
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=20.0, post_result_cancel_grace_seconds=0.3)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker, launch_provider=HandleAssignLauncher.containment)
    binario = tmp_path / "worker.exe"
    binario.write_bytes(b"binary")
    organizador = _OrganizadorConProcesoReal()
    eventos: list[dict[str, object]] = []
    loop = asyncio.get_running_loop()

    def _reenviar_al_broker(evento: dict[str, object]) -> None:
        eventos.append(evento)
        asyncio.run_coroutine_threadsafe(
            write_authenticated_message(bridge.writer, evento, bridge.secret), loop
        ).result(timeout=5.0)

    controlador = BridgeLaunchController(
        organizer=organizador,
        worker_executable=binario,
        worker_prefix=["--dummy"],
        descriptor_path=broker.descriptor_path,
        jobs_root=broker._jobs_dir,
        send_event=_reenviar_al_broker,
        job_factory=Win32JobObject,
        native_launcher=HandleAssignLauncher(),
        breakaway_checker=lambda: None,  # pytest puede correr dentro de otro Job; acá no hay MO2 que verificar
    )
    desenlace = apertura = worker = None
    try:
        # Act: el worker reporta que terminó bien, el proceso lanzado sigue vivo y el broker pide cerrarlo.
        if superficie == "submit":
            desenlace = asyncio.create_task(
                broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
            )
        else:
            apertura = asyncio.create_task(
                broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
            )
        await asyncio.to_thread(controlador.launch, await bridge.recv())
        worker = await _WorkerFalso.conectar(broker, job.job_id)
        if apertura is not None:
            await worker.started(4242)
            desenlace = asyncio.create_task((await asyncio.wait_for(apertura, timeout=3.0)).result())
        await worker.report_result(challenge=challenge)
        await asyncio.to_thread(controlador.cancel, await bridge.recv(timeout=5.0))
        resultado = await asyncio.wait_for(desenlace, timeout=15.0)

        # Assert
        assert eventos[-1]["event"] == "worker_exit"
        assert eventos[-1]["exit_code"] == _CODIGO_DEL_CIERRE, "el doble dejó de parecerse a Windows"
        assert eventos[-1]["job_empty_without_termination"] is False
        assert resultado.success is True
        assert broker.quarantine_reason is None
    finally:
        await asyncio.to_thread(controlador.stop)
        await asyncio.to_thread(controlador.wait_for_monitors, timeout=10.0)
        if organizador.proceso is not None:
            if organizador.proceso.poll() is None:
                organizador.proceso.kill()
            organizador.proceso.wait(timeout=10)
        await _cerrar_escenario(desenlace if desenlace is not None else apertura, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exit_code", "sin_terminacion"),
    [
        pytest.param(3, False, id="otro_codigo"),
        pytest.param(3, True, id="otro_codigo_y_salio_solo"),
        # Mismo código que el cierre, pero el bridge dice que no terminó nada: el error es del worker.
        pytest.param(_CODIGO_DEL_CIERRE, True, id="mismo_codigo_pero_salio_solo"),
    ],
)
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_un_error_propio_del_worker_justo_cuando_se_pide_el_cierre_se_sigue_rechazando(
    tmp_path: pathlib.Path, superficie: str, exit_code: int, sin_terminacion: bool
) -> None:
    """La carrera: el worker sale solo con error mientras viaja el pedido de cierre. Haberlo pedido no alcanza."""
    # Arrange
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=5.0, post_result_cancel_grace_seconds=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Act
        desenlace, worker, _sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)
        assert (await bridge.recv(timeout=2.0))["type"] == "cancel"
        await bridge.worker_exit(job.job_id, exit_code=exit_code, sin_terminacion=sin_terminacion)

        # Assert: el control de siempre, y sin cuarentena porque el Job sí quedó vacío.
        with pytest.raises(VfsResultValidationError, match=f"worker: {exit_code}"):
            await asyncio.wait_for(desenlace, timeout=3.0)
        assert broker.quarantine_reason is None
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_si_el_job_lo_cerro_otro_el_codigo_de_error_se_sigue_rechazando(
    tmp_path: pathlib.Path, superficie: str
) -> None:
    """Cerrar MO2 también termina el Job con 1 (``BridgeLaunchController.stop``), pero el broker no lo pidió."""
    # Arrange: gracia larga, así el broker no llega a pedir nada.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=5.0, post_result_cancel_grace_seconds=3.0)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Act
        desenlace, worker, _sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)
        await _hasta_que(lambda: broker._pending[job.job_id].done())
        await bridge.worker_exit(job.job_id, exit_code=_CODIGO_DEL_CIERRE, sin_terminacion=False)

        # Assert
        with pytest.raises(VfsResultValidationError):
            await asyncio.wait_for(desenlace, timeout=2.0)
        assert bridge.cierres_atendidos == set()
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_si_el_bridge_dice_que_no_cerro_nada_el_codigo_de_error_se_sigue_rechazando(
    tmp_path: pathlib.Path, superficie: str
) -> None:
    """``job_unknown``: el pedido llegó cuando el worker ya había salido. Que el bridge haya barrido un descendiente
    (``job_empty_without_termination=False``) no convierte ese código en el del pedido."""
    # Arrange
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=5.0, post_result_cancel_grace_seconds=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Act
        desenlace, worker, _sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)
        assert (await bridge.recv(timeout=2.0))["type"] == "cancel"
        await bridge.bridge_error(job.job_id, command="cancel", message="job desconocido", kind="job_unknown")
        await bridge.worker_exit(job.job_id, exit_code=_CODIGO_DEL_CIERRE, sin_terminacion=False)

        # Assert
        with pytest.raises(VfsResultValidationError):
            await asyncio.wait_for(desenlace, timeout=3.0)
        assert broker.quarantine_reason is None
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
async def test_un_cierre_pedido_antes_del_resultado_no_lo_convierte_en_exito(tmp_path: pathlib.Path) -> None:
    """Se canceló la corrida y el resultado llegó con el cierre ya en marcha: ese código no se perdona."""
    # Arrange
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=8.0, post_result_cancel_grace_seconds=5.0)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    cancelacion = worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data)
        cancelacion = asyncio.create_task(sesion.cancel())
        assert (await bridge.recv())["type"] == "cancel"

        # Act
        await worker.report_result(challenge=challenge)
        await _hasta_que(lambda: broker._pending[job.job_id].done())
        await bridge.worker_exit(job.job_id)
        await asyncio.wait_for(cancelacion, timeout=3.0)

        # Assert
        with pytest.raises(VfsResultValidationError):
            await sesion.result()
        assert sesion.confirmed_terminal is True
        assert sesion.returncode is None
    finally:
        await _cerrar_escenario(cancelacion, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("superficie", "quien_cierra"),
    [("submit", "close_del_broker"), ("sesion", "close_del_broker"), ("sesion", "cancel_de_la_sesion")],
)
async def test_los_otros_pedidos_de_cierre_del_broker_tampoco_descartan_un_resultado_ya_recibido(
    tmp_path: pathlib.Path, superficie: str, quien_cierra: str
) -> None:
    """Hermanos del pedido por demora: cerrar Sky-Claw o la sesión manda el mismo ``cancel`` y vuelve el mismo código."""
    # Arrange: gracia larga, así el único pedido es el de ``quien_cierra``.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=8.0, post_result_cancel_grace_seconds=5.0)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = cierre = None
    try:
        desenlace, worker, sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)
        await _hasta_que(lambda: broker._pending[job.job_id].done())

        # Act
        cierre = asyncio.create_task(broker.close() if quien_cierra == "close_del_broker" else sesion.cancel())
        assert (await bridge.recv())["type"] == "cancel"
        await bridge.worker_exit(job.job_id)
        await asyncio.wait_for(cierre, timeout=5.0)

        # Assert
        assert (await asyncio.wait_for(desenlace, timeout=3.0)).success is True
        assert broker.quarantine_reason is None
        assert broker._cierres_tras_resultado == set(), "la marca tiene que morir con el job"
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


def test_el_codigo_que_el_broker_reconoce_es_el_unico_con_el_que_el_bridge_termina_un_job() -> None:
    """El plugin no puede importar ``sky_claw``: si allá cambia el código, acá se volverían a descartar corridas buenas."""
    fuente = pathlib.Path(inspect.getfile(Win32JobObject)).read_text(encoding="utf-8")
    codigos = [
        ast.literal_eval(llamada.args[1])
        for llamada in ast.walk(ast.parse(fuente))
        if isinstance(llamada, ast.Call) and getattr(llamada.func, "attr", None) == "TerminateJobObject"
    ]

    assert codigos == [vfs_broker._CODIGO_DEL_CIERRE_DEL_BRIDGE] == [_CODIGO_DEL_CIERRE]


def test_todo_cancel_al_bridge_se_anota_donde_se_escribe() -> None:
    """Enumera, no muestrea: ``_send_bridge`` es el único que anota, y nadie más escribe por el canal del bridge.

    Un camino nuevo que mande el ``cancel`` queda anotado por construcción; si escribiera por su cuenta, rompe el ancla.
    """
    arbol = ast.parse(pathlib.Path(vfs_broker.__file__).read_text(encoding="utf-8"))

    assert _funciones_que_llaman_a(arbol, "_anotar_cierre_tras_resultado") == {"_send_bridge"}
    assert _funciones_que_llaman_a(arbol, "_mensaje_cancel_al_bridge") == {
        "_pedir_cierre_si_el_worker_exit_se_demora",
        "_enviar_cancel_diferido",
        "_dispatch_cancel",
    }
    escritores = {
        funcion.name
        for funcion in ast.walk(arbol)
        if isinstance(funcion, ast.AsyncFunctionDef)
        and any(
            isinstance(llamada, ast.Call) and getattr(llamada.func, "id", None) == "write_authenticated_message"
            for llamada in ast.walk(funcion)
        )
    }
    # Los otros tres escriben al worker (o el ``hello_ack``), nunca un ``cancel`` al bridge.
    assert escritores == {
        "_send_bridge",
        "_dispatch_cancel",
        "_autorizar_worker_si_corresponde",
        "_handle_connection",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_si_el_worker_exit_llega_a_tiempo_no_se_pide_cerrar_el_job(
    tmp_path: pathlib.Path, superficie: str
) -> None:
    # Arrange: el caso normal (0,23-0,75 s) no debe pagar ningún costo ni terminar nada.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=5.0, post_result_cancel_grace_seconds=0.6)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Act
        desenlace, worker, _sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)
        await bridge.worker_exit(job.job_id)
        resultado = await asyncio.wait_for(desenlace, timeout=3.0)

        # Assert: pasada de sobra la gracia, el bridge no recibió ningún pedido de cierre.
        assert resultado.success is True
        with pytest.raises(TimeoutError):
            await bridge.recv(timeout=0.9)
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_si_el_cierre_no_se_confirma_antes_del_plazo_duro_se_conserva_la_cuarentena(
    tmp_path: pathlib.Path, superficie: str
) -> None:
    # Arrange: el bridge recibe el pedido pero nunca confirma (el Job NO se demuestra vacío): fail-closed como siempre.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=0.8, post_result_cancel_grace_seconds=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Act
        desenlace, worker, _sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)
        pedido = await bridge.recv(timeout=2.0)

        # Assert
        assert pedido["type"] == "cancel"
        with pytest.raises(VfsTeardownDeadlineError):
            await asyncio.wait_for(desenlace, timeout=5.0)
        assert broker.quarantine_reason is not None
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_pedir_el_cierre_no_extiende_el_plazo_duro(tmp_path: pathlib.Path, superficie: str) -> None:
    # Arrange: gracia 1,0 s y plazo duro 1,5 s. Si el plazo se midiera DESPUÉS de la espera blanda vencería a ~2,5 s.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=1.5, post_result_cancel_grace_seconds=1.0)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Act
        desenlace, worker, _sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)
        inicio = asyncio.get_running_loop().time()
        with pytest.raises(VfsTeardownDeadlineError):
            await asyncio.wait_for(desenlace, timeout=6.0)
        transcurrido = asyncio.get_running_loop().time() - inicio

        # Assert: el plazo duro sigue siendo el de siempre (~1,5 s desde el resultado), con margen para el runner.
        assert transcurrido < 2.2, f"el plazo duro se extendió: {transcurrido:.2f}s"
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_si_el_envio_del_cancel_se_traba_el_plazo_duro_se_sigue_haciendo_cumplir(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, superficie: str
) -> None:
    # Arrange: un bridge cuyo socket no drena: el envío del cancel no vuelve nunca. La política corre en el camino
    # FELIZ (un job exitoso), así que un envío sin cota dejaría colgado a un job que antes terminaba por el plazo duro.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=1.5, post_result_cancel_grace_seconds=0.3)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    liberar_envio = asyncio.Event()
    try:
        desenlace, worker, _sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)

        async def _envio_trabado(_mensaje: object) -> None:
            await liberar_envio.wait()

        monkeypatch.setattr(broker, "_send_bridge", _envio_trabado)

        # Act
        inicio = asyncio.get_running_loop().time()
        # ``asyncio.wait`` y no ``wait_for``: este último CANCELARÍA el job al vencer y esperaría a que termine de
        # cancelarse, que vuelve a pasar por el envío trabado (el test colgaría en vez de fallar).
        terminados, _pendientes = await asyncio.wait({desenlace}, timeout=6.0)
        transcurrido = asyncio.get_running_loop().time() - inicio

        # Assert: el plazo duro sigue siendo el de siempre (~1,5 s desde el resultado), y con cuarentena.
        assert terminados, "el job quedó colgado: el envío trabado impidió que venciera el plazo duro"
        with pytest.raises(VfsTeardownDeadlineError):
            desenlace.result()
        assert transcurrido < 2.3, f"el envío trabado extendió el plazo duro: {transcurrido:.2f}s"
        assert broker.quarantine_reason is not None
        assert _envios_de_cancel_pendientes() == [], "quedó una tarea de envío colgada"
    finally:
        # Sin esto, la limpieza (que cancela el job y vuelve a pasar por el envío parcheado) quedaría colgada.
        liberar_envio.set()
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_si_el_envio_del_cancel_esta_trabado_un_worker_exit_que_llega_no_espera_al_envio(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, superficie: str
) -> None:
    # Arrange: el envío del cancel está pendiente (socket que no drena) y el plazo duro queda lejos (6 s).
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=6.0, post_result_cancel_grace_seconds=0.3)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    liberar_envio = asyncio.Event()
    try:
        desenlace, worker, _sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)

        async def _envio_trabado(_mensaje: object) -> None:
            await liberar_envio.wait()

        monkeypatch.setattr(broker, "_send_bridge", _envio_trabado)

        # Act: ya pasó la gracia (el cancel quedó pendiente) y el bridge confirma por su canal de lectura.
        await asyncio.sleep(0.8)
        await bridge.worker_exit(job.job_id)
        terminados, _pendientes = await asyncio.wait({desenlace}, timeout=2.0)

        # Assert: el evento terminal no espera al envío trabado (ni al plazo duro de 6 s) y no hay cuarentena.
        assert terminados, "el worker_exit quedó esperando al envío trabado del cancel"
        assert desenlace.result().success is True
        assert broker.quarantine_reason is None
        assert _envios_de_cancel_pendientes() == [], "quedó una tarea de envío colgada"
    finally:
        liberar_envio.set()
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_un_error_inesperado_del_envio_se_propaga_y_no_se_traga(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, superficie: str
) -> None:
    # Arrange: convención del repo (``test_await_worker_exit_propaga_type_error_interno_sin_reintento``): solo se tolera
    # lo que el camino hermano ya toleraba (error del broker, de conexión o de SO); un bug interno NO se vuelve un warning.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=1.5, post_result_cancel_grace_seconds=0.3)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        desenlace, worker, _sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)

        async def _envio_roto(_mensaje: object) -> None:
            raise TypeError("bug interno simulado")

        monkeypatch.setattr(broker, "_send_bridge", _envio_roto)

        # Act
        terminados, _pendientes = await asyncio.wait({desenlace}, timeout=6.0)

        # Assert: el error llega al llamador, y como el worker_exit no llegó la instancia queda en cuarentena.
        assert terminados
        with pytest.raises(TypeError, match="bug interno simulado"):
            desenlace.result()
        assert broker.quarantine_reason is not None
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_si_el_bridge_no_pudo_cerrar_el_job_hay_cuarentena_sin_esperar_el_plazo_duro(
    tmp_path: pathlib.Path, superficie: str
) -> None:
    # Arrange
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=30.0, post_result_cancel_grace_seconds=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Act: el bridge responde que NO pudo terminar el Job.
        desenlace, worker, _sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)
        pedido = await bridge.recv(timeout=2.0)
        await bridge.bridge_error(
            job.job_id, command="cancel", message="no se pudo terminar el Job", kind="termination_failed"
        )

        # Assert: cuarentena inmediata con error tipado; no se espera el plazo duro de 30 s.
        assert pedido["type"] == "cancel"
        with pytest.raises(VfsBridgeTerminationError):
            await asyncio.wait_for(desenlace, timeout=2.0)
        assert broker.quarantine_reason is not None
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_si_el_job_ya_se_cerro_cuando_llega_el_pedido_es_una_carrera_benigna(
    tmp_path: pathlib.Path, superficie: str
) -> None:
    # Arrange: el bridge ya sacó al job de su tabla (``job_unknown``) y su worker_exit está en tránsito.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=5.0, post_result_cancel_grace_seconds=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Act
        desenlace, worker, _sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)
        pedido = await bridge.recv(timeout=2.0)
        await bridge.bridge_error(
            job.job_id, command="cancel", message="cancel apunta a un job desconocido", kind="job_unknown"
        )
        await asyncio.sleep(0.05)
        sin_cuarentena_todavia = broker.quarantine_reason is None
        await bridge.worker_exit(job.job_id)
        resultado = await asyncio.wait_for(desenlace, timeout=3.0)

        # Assert: sin cuarentena falsa; el worker_exit en tránsito resuelve el fence y el resultado válido se preserva.
        assert pedido["type"] == "cancel"
        assert sin_cuarentena_todavia
        assert resultado.success is True
        assert broker.quarantine_reason is None
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_si_el_bridge_cae_tras_el_resultado_el_pedido_de_cierre_no_rompe_el_contrato_de_perdida(
    tmp_path: pathlib.Path, superficie: str
) -> None:
    # Arrange: el pedido de cierre no puede enviarse (bridge caído); rige el contrato de pérdida de bridge. F1: ese
    # contrato ya no es «kill-on-close, se asume muerto» sino terminalidad desconocida con cuarentena.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=2.0, fence_grace_seconds=0.4, post_result_cancel_grace_seconds=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Act
        desenlace, worker, _sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)
        await bridge.cerrar()

        # Assert: el desenlace es el de pérdida de bridge, no una excepción de desconexión escapando del camino nuevo
        # (el envío fallido del pedido de cierre se loguea y no reemplaza al contrato).
        with pytest.raises(vfs_broker.VfsBridgeLostTeardownError):
            await asyncio.wait_for(desenlace, timeout=30.0)
        assert broker.quarantine_reason is not None
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
async def test_con_una_gracia_mayor_o_igual_que_el_plazo_duro_la_politica_no_se_activa(tmp_path: pathlib.Path) -> None:
    # Arrange: con plazos cortos (los de los demás tests de este archivo) el comportamiento de siempre no cambia.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=0.4, post_result_cancel_grace_seconds=5.0)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Act
        desenlace, worker, _sesion = await _hasta_el_resultado("submit", broker, bridge, job, challenge, mo2, data)

        # Assert: vence el plazo duro y nunca se pidió el cierre.
        with pytest.raises(VfsTeardownDeadlineError):
            await asyncio.wait_for(desenlace, timeout=5.0)
        with pytest.raises(TimeoutError):
            await bridge.recv(timeout=0.3)
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.parametrize("gracia", [0, -1.0, float("inf"), float("nan")])
def test_la_gracia_posterior_al_resultado_debe_ser_un_numero_positivo_y_finito(
    tmp_path: pathlib.Path, gracia: float
) -> None:
    # Act / Assert: un valor absurdo no puede dejar la política apagada ni disparada por error sin que nadie se entere.
    with pytest.raises(VfsBrokerError):
        _kw_broker(tmp_path, post_result_cancel_grace_seconds=gracia)


def _funciones_que_llaman_a(arbol: ast.AST, nombre_del_metodo: str) -> set[str]:
    return {
        funcion.name
        for funcion in ast.walk(arbol)
        if isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(
            isinstance(llamada, ast.Call) and getattr(llamada.func, "attr", None) == nombre_del_metodo
            for llamada in ast.walk(funcion)
        )
    }


def test_quien_espera_el_worker_exit_esta_congelado_para_que_ninguna_espera_se_saltee_la_politica() -> None:
    """Enumera, no muestrea: una espera nueva de ``worker_exit`` rompe este ancla hasta que se decida su política."""
    arbol = ast.parse(pathlib.Path(vfs_broker.__file__).read_text(encoding="utf-8"))

    # Ambas superficies comparten el plazo de envío y la espera posterior al resultado.
    assert _funciones_que_llaman_a(arbol, "_lanzar_y_esperar_resultado") == {"submit", "_conducir_sesion"}
    assert _funciones_que_llaman_a(arbol, "_await_job_completion") == {"_lanzar_y_esperar_resultado"}
    # Las únicas esperas de bajo nivel del worker_exit.
    assert _funciones_que_llaman_a(arbol, "_await_exit_or_bridge_loss") == {
        "_await_job_completion",
        "_await_worker_exit",
    }
    # Las esperas que NO son posteriores a un resultado válido y por eso quedan fuera de la política: la rama de
    # excepción de submit() y de las sesiones (resultado inválido o fallo de lifecycle) y el camino de cancel/timeout.
    # Escribir el porqué no las verifica: se congelan, y una espera nueva de worker_exit rompe el ancla.
    assert _funciones_que_llaman_a(arbol, "_await_worker_exit") == {
        "submit",
        "_conducir_sesion",
        "_request_termination_and_wait",
    }


# ==============================================================================
# F1: perder el bridge sin reconexión NO es una confirmación terminal
# ==============================================================================
#
# Auditoría de código sobre 3f8547c8 (F1 🔴). Antes, si el bridge MO2 se desconectaba y no volvía dentro de la gracia,
# el broker resolvía el fence con ``set_result(None)`` y «asumía el worker muerto por kill-on-close». La premisa no se
# sostiene: el bridge puede no volver con MO2 y el Job VIVOS (el descriptor vencía a las 24 h y el plugin lo rechaza sin
# tocar el Job). La propiedad: el fence solo libera rollback y lock con un ``worker_exit`` (que el bridge emite con el
# Job VACÍO); sin bridge que lo emita, la terminalidad es DESCONOCIDA: cuarentena persistida y veto de rollback.
#
# Enumera, no muestrea: cada superficie por cada entrada al fence (timeout, cancelación, resultado ya recibido). El
# desenlace esperado se nombra por clase para que el test colecte aunque la clase nueva todavía no exista.

_CASOS_F1: tuple[tuple[str, str, str], ...] = (
    ("submit", "timeout", "VfsJobTimeoutError"),
    ("submit", "cancelacion_externa", "CancelledError"),
    ("submit", "resultado", "VfsBridgeLostTeardownError"),
    ("sesion", "timeout", "VfsJobTimeoutError"),
    ("sesion", "cancel_de_la_sesion", "VfsBridgeLostTeardownError"),
    ("sesion", "cancelacion_externa", "CancelledError"),
    ("sesion", "resultado", "VfsBridgeLostTeardownError"),
)


async def _hasta_que(condicion, *, timeout: float = 3.0) -> None:
    limite = asyncio.get_running_loop().time() + timeout
    while not condicion():
        if asyncio.get_running_loop().time() > limite:
            raise AssertionError("la condición no se cumplió a tiempo")
        await asyncio.sleep(0.01)


async def _perder_el_bridge_en(
    superficie: str,
    entrada: str,
    broker: VfsExecutionBroker,
    bridge: _BridgeFalso,
    job: VfsJob,
    challenge,
    mo2: pathlib.Path,
    data: pathlib.Path,
):
    """Lleva el job a ``entrada`` del fence con el bridge MO2 perdido para siempre.

    Devuelve ``(desenlace, worker, sesion)``: ``desenlace`` es la tarea cuyo final se audita.
    """
    if entrada == "resultado":
        desenlace, worker, sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)
        await bridge.cerrar()
        return desenlace, worker, sesion
    if superficie == "submit":
        desenlace = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        launch = await bridge.recv()
        assert launch["type"] == "launch_worker"
        worker = await _WorkerFalso.conectar(broker, job.job_id)
        sesion = None
    else:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data)
        desenlace = asyncio.create_task(sesion.cancel() if entrada == "cancel_de_la_sesion" else sesion.result())
    await bridge.cerrar()
    await _hasta_que(broker._bridge_lost.is_set)
    if entrada == "cancelacion_externa":
        await asyncio.sleep(0.05)  # el desenlace ya está esperando: la cancelación entra al fence, no lo esquiva
        desenlace.cancel()
    return desenlace, worker, sesion


# Presupuesto para detectar un fence colgado. Holgado a propósito: el marcador de cuarentena se escribe de forma
# síncrona en el event loop (``_quarantine_instance``) y en Windows se midió una escritura de 14,4 s (antivirus o disco
# cargado). Sacar esa escritura del loop es un pendiente propio, fuera de F1.
_PRESUPUESTO_DEL_FENCE_S = 30.0


async def _desenlace_de(tarea: asyncio.Task[Any]) -> BaseException | None:
    # Sin ``shield``: sobre una tarea cancelada crea un ``CancelledError`` NUEVO y perdería las marcas de terminalidad.
    _hechas, pendientes = await asyncio.wait({tarea}, timeout=_PRESUPUESTO_DEL_FENCE_S)
    assert not pendientes, "el fence colgó: el desenlace no llegó a tiempo"
    try:
        tarea.result()
    except BaseException as exc:  # noqa: BLE001 - el test audita el desenlace, sea cual sea
        return exc
    return None


def test_los_casos_f1_cubren_cada_superficie_por_cada_entrada_al_fence() -> None:
    """Un caso nuevo no puede faltar en silencio: cada superficie entra al fence por timeout, cancelación y resultado."""
    assert {superficie for superficie, _entrada, _clase in _CASOS_F1} == set(_SUPERFICIES)
    for superficie in _SUPERFICIES:
        entradas = {entrada for s, entrada, _clase in _CASOS_F1 if s == superficie}
        assert {"timeout", "resultado"} <= entradas
        assert any(entrada.startswith("cancel") for entrada in entradas)


async def _entrar_al_fence_con_bridge(
    superficie: str,
    entrada: str,
    broker: VfsExecutionBroker,
    bridge: _BridgeFalso,
    job: VfsJob,
    challenge,
    mo2: pathlib.Path,
    data: pathlib.Path,
):
    """Hermana de ``_perder_el_bridge_en``: mismas entradas, pero el bridge sigue conectado al entrar al fence."""
    if entrada == "resultado":
        desenlace, worker, _sesion = await _hasta_el_resultado(superficie, broker, bridge, job, challenge, mo2, data)
        assert (await bridge.recv())["type"] == "cancel", "el broker debía haber pasado a la espera dura"
        return desenlace, worker
    if superficie == "submit":
        desenlace = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        assert (await bridge.recv())["type"] == "launch_worker"
        worker = await _WorkerFalso.conectar(broker, job.job_id)
    else:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data)
        desenlace = asyncio.create_task(sesion.cancel() if entrada == "cancel_de_la_sesion" else sesion.result())
    if entrada == "cancelacion_externa":
        await asyncio.sleep(0.05)
        desenlace.cancel()
    assert (await bridge.recv())["type"] == "cancel", "el broker debía estar esperando el worker_exit"
    return desenlace, worker


@pytest.mark.asyncio
@pytest.mark.parametrize(("superficie", "entrada"), [(s, e) for s, e, _clase in _CASOS_F1])
async def test_un_corte_tardio_del_bridge_conserva_toda_la_gracia_de_reconexion(
    tmp_path: pathlib.Path, superficie: str, entrada: str
) -> None:
    """La gracia mide la AUSENCIA del bridge: empieza cuando se pierde, no cuando empezó la espera.

    Contada desde el resultado, un corte posterior a la gracia ponía la instancia en cuarentena en el acto, aunque
    MO2 volviera al instante con el ``worker_exit``.
    """
    gracia = 1.0
    mo2, data, challenge, job = _entorno(tmp_path, timeout=0.8 if entrada == "timeout" else 10.0)
    # Pedido de cierre casi inmediato: el corte tiene que caer en la espera DURA, que es la que pone cuarentena.
    broker = _kw_broker(tmp_path, deadline=15.0, fence_grace_seconds=gracia, post_result_cancel_grace_seconds=0.05)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Arrange: el fence lleva esperando, con el bridge conectado, más que la gracia entera.
        desenlace, worker = await _entrar_al_fence_con_bridge(
            superficie, entrada, broker, bridge, job, challenge, mo2, data
        )
        await asyncio.sleep(gracia * 1.2)
        assert not desenlace.done()

        # Act: un corte breve, y el bridge vuelve con la confirmación.
        await bridge.cerrar()
        await _hasta_que(broker._bridge_lost.is_set)
        await asyncio.sleep(0.05)
        cierres_atendidos = bridge.cierres_atendidos
        bridge = await _BridgeFalso.conectar(broker)
        bridge.cierres_atendidos = cierres_atendidos  # es el mismo plugin, que solo perdió la conexión
        await bridge.worker_exit(job.job_id)
        exc = await _desenlace_de(desenlace)

        # Assert
        assert broker.quarantine_reason is None
        assert not broker._quarantine_path.exists()
        assert not isinstance(exc, VfsBridgeLostTeardownError)
        assert (exc is None) == (entrada in {"resultado", "cancel_de_la_sesion"}), repr(exc)
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
async def test_cancelar_muchas_veces_tras_un_corte_tardio_no_extiende_la_gracia(tmp_path: pathlib.Path) -> None:
    gracia = 0.5
    broker = _kw_broker(tmp_path, deadline=30.0, fence_grace_seconds=gracia)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    salida: asyncio.Future[int | None] = asyncio.get_running_loop().create_future()
    espera = asyncio.create_task(broker._await_worker_exit(salida, job_id="job"))
    try:
        await asyncio.sleep(gracia * 1.2)
        await bridge.cerrar()
        await _hasta_que(broker._bridge_lost.is_set)
        corte = asyncio.get_running_loop().time()
        while not espera.done() and asyncio.get_running_loop().time() - corte < gracia * 6:
            espera.cancel()
            await asyncio.sleep(0.02)
        transcurrido = asyncio.get_running_loop().time() - corte
        assert espera.done(), "las cancelaciones absorbidas extendieron el fence"
        assert gracia * 0.8 <= transcurrido < gracia * 4
        assert isinstance(espera.exception(), VfsBridgeLostTeardownError)
        assert broker.quarantine_reason is not None
    finally:
        espera.cancel()
        await asyncio.gather(espera, return_exceptions=True)
        await broker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("superficie", "entrada", "clase_esperada"), _CASOS_F1)
async def test_f1_sin_reconexion_del_bridge_hay_cuarentena_y_veto_de_rollback(
    tmp_path: pathlib.Path, superficie: str, entrada: str, clase_esperada: str
) -> None:
    from sky_claw.app.db.rollback_veto import exception_forbids_rollback

    # Arrange: gracia corta de pérdida de bridge; el plazo conectado no interviene (el bridge está caído).
    mo2, data, challenge, job = _entorno(tmp_path, timeout=0.8 if entrada == "timeout" else 10.0)
    broker = _kw_broker(tmp_path, deadline=2.0, fence_grace_seconds=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Act: el bridge se va y no vuelve.
        desenlace, worker, sesion = await _perder_el_bridge_en(
            superficie, entrada, broker, bridge, job, challenge, mo2, data
        )
        exc = await _desenlace_de(desenlace)

        # Assert: nada de «se asume el worker muerto»: fallo tipado, veto de rollback y cuarentena PERSISTIDA.
        assert exc is not None, "perder el bridge no puede terminar en éxito sin worker_exit"
        assert type(exc).__name__ == clase_esperada
        assert exception_forbids_rollback(exc), "la terminalidad es desconocida: el rollback debe quedar vetado"
        assert broker.quarantine_reason is not None
        assert broker._quarantined_job_id == job.job_id
        marcador = json.loads(broker._quarantine_path.read_text(encoding="utf-8"))
        assert marcador["job_id"] == job.job_id
        if sesion is not None:
            assert not sesion.confirmed_terminal
        if entrada == "cancel_de_la_sesion":
            assert sesion is not None and sesion.terminality_unknown
        # El lock de la instancia se libera (no cuelga), pero la cuarentena veta el job siguiente.
        assert not broker._instance_lock.locked()
        with pytest.raises(vfs_broker.VfsInstanceQuarantinedError):
            await broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
async def test_f1_si_el_bridge_vuelve_y_reenvia_el_worker_exit_se_registra_la_prueba_y_sigue_la_cuarentena(
    tmp_path: pathlib.Path,
) -> None:
    # Arrange: el job quedó en cuarentena porque el bridge se fue tras el resultado.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=2.0, fence_grace_seconds=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    vuelto: _BridgeFalso | None = None
    try:
        desenlace, worker, _sesion = await _perder_el_bridge_en(
            "submit", "resultado", broker, bridge, job, challenge, mo2, data
        )
        await _desenlace_de(desenlace)
        assert broker.quarantine_reason is not None

        # Act: el bridge reconecta (el descriptor sigue vigente) y reenvía el worker_exit, emitido con el Job VACÍO.
        vuelto = await _BridgeFalso.conectar(broker)
        await vuelto.worker_exit(job.job_id)
        await _hasta_que(lambda: b"late_terminal_proof" in broker._quarantine_path.read_bytes())

        # Assert (decisión del dueño, RC6): la confirmación terminal queda REGISTRADA en el marcador, pero la instancia
        # sigue en cuarentena hasta que el operador la libere con evidencia; antes de RC6 esto la liberaba sola.
        assert broker._quarantine_path.exists()
        assert broker.quarantine_reason is not None
    finally:
        if vuelto is not None:
            await vuelto.cerrar()
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
async def test_f1_close_con_un_job_activo_y_el_bridge_perdido_persiste_la_cuarentena(tmp_path: pathlib.Path) -> None:
    # Arrange: un job en vuelo y el bridge caído; la app se cierra.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=2.0, fence_grace_seconds=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    pendiente = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    worker = None
    siguiente: VfsExecutionBroker | None = None
    try:
        await bridge.recv()
        worker = await _WorkerFalso.conectar(broker, job.job_id)
        await bridge.cerrar()
        await _hasta_que(broker._bridge_lost.is_set)

        # Act: close() cancela el job activo; sin bridge que confirme, el teardown falla tipado.
        with pytest.raises(VfsTeardownError):
            await asyncio.wait_for(broker.close(), timeout=_PRESUPUESTO_DEL_FENCE_S)

        # Assert: el próximo arranque sobre el mismo estado nace en cuarentena (no se olvida al reiniciar).
        siguiente = _kw_broker(tmp_path, deadline=2.0)
        await siguiente.start()
        assert siguiente.quarantine_reason is not None
    finally:
        if worker is not None:
            await worker.cerrar()
        if not pendiente.done():
            pendiente.cancel()
        with contextlib.suppress(BaseException):
            await pendiente
        if siguiente is not None:
            await siguiente.close()
        with contextlib.suppress(BaseException):
            await broker.close()


def _funciones_con_set_result_none(arbol: ast.AST) -> list[str]:
    return sorted(
        funcion.name
        for funcion in ast.walk(arbol)
        if isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef))
        for llamada in ast.walk(funcion)
        if isinstance(llamada, ast.Call)
        and getattr(llamada.func, "attr", None) == "set_result"
        and len(llamada.args) == 1
        and isinstance(llamada.args[0], ast.Constant)
        and llamada.args[0].value is None
    )


def test_f1_ningun_camino_del_broker_resuelve_el_fence_asumiendo_el_worker_muerto() -> None:
    """Censo de ``set_result(None)``: resolver un futuro de salida sin código es «asumir el worker muerto».

    Queda uno solo, y no es un fence: el ``bridge_error`` de ``launch_worker`` (el bridge no lanzó). Una resolución
    nueva sin ``worker_exit`` rompe el ancla hasta que se decida su política.
    """
    arbol = ast.parse(pathlib.Path(vfs_broker.__file__).read_text(encoding="utf-8"))

    assert _funciones_con_set_result_none(arbol) == ["_handle_bridge_message"]


# ------------------------------------------------------------------------------
# Corte por bridge perdido con el job EN VUELO (BodySlide Activación, PR B)
# ------------------------------------------------------------------------------
#
# Hallazgo A2 del rig de BodySlide (2026-12-04): el fence F1 acota la espera del ``worker_exit``, pero la del RESULTADO
# solo la acotaba el plazo del job. Con MO2 cerrado a mitad de un build, el HOLD tardaba hasta 600 s. Decisión del
# propietario (2026-12-14): cortar a ~30 s (la gracia de siempre), SOLO en los jobs de BodySlide.


def _job_de(job: VfsJob, tool_id: str, **cambios: Any) -> VfsJob:
    """El job del entorno con otro ``tool_id``: el broker no mira el payload, que valida el worker."""
    return dataclasses.replace(job, tool_id=tool_id, **cambios)


def test_solo_bodyslide_corta_al_perder_el_bridge() -> None:
    """Igualdad literal: sumar otra herramienta al corte es una decisión del propietario, no un efecto lateral."""
    assert frozenset({"bodyslide"}) == vfs_broker.TOOLS_QUE_CORTAN_SIN_BRIDGE
    assert vfs_broker.TOOLS_QUE_CORTAN_SIN_BRIDGE <= ALLOWED_VFS_TOOL_IDS


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_bodyslide_corta_la_espera_del_resultado_al_vencer_la_gracia_sin_bridge(
    tmp_path: pathlib.Path, superficie: str
) -> None:
    from sky_claw.app.db.rollback_veto import exception_forbids_rollback

    # Arrange: el plazo del job (600 s, el de producción) no puede vencer dentro del presupuesto del test.
    mo2, data, challenge, base = _entorno(tmp_path)
    job = _job_de(base, "bodyslide", timeout_seconds=600.0)
    broker = _kw_broker(tmp_path, deadline=2.0, fence_grace_seconds=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Act: MO2 se cierra con BodySlide construyendo y no vuelve.
        desenlace, worker, _sesion = await _perder_el_bridge_en(
            superficie, "en_vuelo", broker, bridge, job, challenge, mo2, data
        )
        exc = await _desenlace_de(desenlace)

        # Assert: mismo desenlace que cualquier pérdida del bridge (F1), sin esperar el plazo del job.
        assert type(exc).__name__ == "VfsBridgeLostTeardownError"
        assert exception_forbids_rollback(exc), "nadie confirmó el Job vacío: el rollback queda vetado"
        assert broker._quarantined_job_id == job.job_id
        assert json.loads(broker._quarantine_path.read_text(encoding="utf-8"))["job_id"] == job.job_id
        assert not broker._instance_lock.locked()
        # El worker que siga vivo recibe el cancel de siempre: cortar la espera no lo deja construyendo sin dueño.
        pedido = await asyncio.wait_for(read_authenticated_message(worker.reader, worker.secret), timeout=3.0)
        while pedido.get("type") != "cancel":
            pedido = await asyncio.wait_for(read_authenticated_message(worker.reader, worker.secret), timeout=3.0)
        assert pedido["job_id"] == job.job_id
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_id", sorted(ALLOWED_VFS_TOOL_IDS - {"bodyslide", "ngio"}))
async def test_las_demas_herramientas_conservan_su_plazo_al_perder_el_bridge(
    tmp_path: pathlib.Path, tool_id: str
) -> None:
    # Arrange: la gracia vence mucho antes que el plazo del job; si cortara, la clase del error sería otra.
    mo2, data, challenge, base = _entorno(tmp_path)
    job = _job_de(base, tool_id, timeout_seconds=1.0)
    broker = _kw_broker(tmp_path, deadline=2.0, fence_grace_seconds=0.2)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        # Act
        desenlace, worker, _sesion = await _perder_el_bridge_en(
            "submit", "en_vuelo", broker, bridge, job, challenge, mo2, data
        )
        exc = await _desenlace_de(desenlace)
        # Assert
        assert type(exc).__name__ == "VfsJobTimeoutError"
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_ngio_no_tiene_espera_que_cortar(tmp_path: pathlib.Path, superficie: str) -> None:
    """La excluida del recorrido de arriba: el broker la rechaza sin lanzar. Si vuelve a lanzarse, hay que sumarla."""
    mo2, data, challenge, base = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=2.0)
    await broker.start()
    abrir = broker.submit if superficie == "submit" else broker.open_session
    try:
        with pytest.raises(vfs_broker.VfsBrokerError, match=re.escape(NGIO_BROKERED_UNAVAILABLE)):
            await abrir(_job_de(base, "ngio"), challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
    finally:
        await broker.close()


@pytest.mark.asyncio
async def test_bodyslide_con_un_plazo_menor_que_la_gracia_sigue_venciendo_por_plazo(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, base = _entorno(tmp_path)
    job = _job_de(base, "bodyslide", timeout_seconds=0.3)
    broker = _kw_broker(tmp_path, deadline=2.0, fence_grace_seconds=1.5)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        desenlace, worker, _sesion = await _perder_el_bridge_en(
            "submit", "en_vuelo", broker, bridge, job, challenge, mo2, data
        )
        exc = await _desenlace_de(desenlace)
        assert type(exc).__name__ == "VfsJobTimeoutError"
        assert broker.quarantine_reason is not None
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
async def test_bodyslide_no_corta_si_el_bridge_vuelve_dentro_de_la_gracia(tmp_path: pathlib.Path) -> None:
    """Una desconexión transitoria no invalida el build: el resultado y el ``worker_exit`` valen como siempre."""
    # Arrange
    mo2, data, challenge, base = _entorno(tmp_path)
    job = _job_de(base, "bodyslide", timeout_seconds=600.0)
    broker = _kw_broker(tmp_path, deadline=5.0, fence_grace_seconds=1.0)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    vuelto: _BridgeFalso | None = None
    try:
        desenlace, worker, _sesion = await _perder_el_bridge_en(
            "submit", "en_vuelo", broker, bridge, job, challenge, mo2, data
        )
        # Act: MO2 reconecta y el build sigue más allá de lo que duraba la gracia de esa pérdida.
        vuelto = await _BridgeFalso.conectar(broker)
        await asyncio.sleep(1.3)
        assert not desenlace.done()
        await worker.report_result(challenge=challenge)
        # El resultado y el ``worker_exit`` van por sockets distintos: sin esperar el acuse podrían llegar al revés.
        acuse = await asyncio.wait_for(read_authenticated_message(worker.reader, worker.secret), timeout=3.0)
        while acuse.get("type") != "job_result_ack":
            acuse = await asyncio.wait_for(read_authenticated_message(worker.reader, worker.secret), timeout=3.0)
        await vuelto.worker_exit(job.job_id)
        # Assert
        resultado = await asyncio.wait_for(desenlace, timeout=_PRESUPUESTO_DEL_FENCE_S)
        assert resultado.success is True
        assert broker.quarantine_reason is None
    finally:
        await _cerrar_escenario(desenlace, worker, vuelto or bridge, broker)


@pytest.mark.asyncio
async def test_bodyslide_corta_tambien_en_la_segunda_perdida_del_bridge(tmp_path: pathlib.Path) -> None:
    """Cada pérdida abre su propia gracia: haber vuelto una vez no apaga el corte."""
    mo2, data, challenge, base = _entorno(tmp_path)
    job = _job_de(base, "bodyslide", timeout_seconds=600.0)
    broker = _kw_broker(tmp_path, deadline=2.0, fence_grace_seconds=1.0)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        desenlace, worker, _sesion = await _perder_el_bridge_en(
            "submit", "en_vuelo", broker, bridge, job, challenge, mo2, data
        )
        vuelto = await _BridgeFalso.conectar(broker)
        await vuelto.cerrar()
        exc = await _desenlace_de(desenlace)
        assert type(exc).__name__ == "VfsBridgeLostTeardownError"
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


# ------------------------------------------------------------------------------
# F1: la renovación del descriptor no compite con un worker que arranca
# ------------------------------------------------------------------------------
#
# El worker lee el descriptor UNA vez, al arrancar y antes de su hello, y no reintenta (``vfs_worker.run_worker``). En
# Windows, leerlo justo mientras ``os.replace`` lo reemplaza da ``PermissionError`` y el job fallaría en el arranque. Dos
# mitades de la misma exclusión: no se renueva con un worker arrancando, y ningún job se registra (y por lo tanto ningún
# worker se lanza) con una renovación en vuelo. El bridge no la necesita: reintenta en su bucle de reconexión.


def _vencimiento(broker: VfsExecutionBroker) -> float:
    return float(_leer_descriptor(broker)["expires_at"])


def _abrir(superficie: str, broker: VfsExecutionBroker, job: VfsJob, challenge, mo2, data) -> asyncio.Task[Any]:
    if superficie == "submit":
        return asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    return asyncio.create_task(broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_f1_no_se_renueva_el_descriptor_con_un_worker_arrancando(tmp_path: pathlib.Path, superficie: str) -> None:
    # Arrange: renovación muy frecuente; el job ya se lanzó pero su worker todavía no dijo hello.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=0.3, descriptor_renewal_seconds=0.05)
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        desenlace = _abrir(superficie, broker, job, challenge, mo2, data)
        launch = await bridge.recv()
        assert launch["type"] == "launch_worker"

        # Act: el worker «arranca» durante varios intervalos de renovación y recién después dice hello.
        antes = _vencimiento(broker)
        await asyncio.sleep(0.4)
        durante = _vencimiento(broker)
        worker = await _WorkerFalso.conectar(broker, job.job_id)
        await _hasta_que(lambda: _vencimiento(broker) > durante)

        # Assert: mientras arrancaba no se tocó el descriptor; con el hello, la renovación sigue.
        assert durante == antes
    finally:
        await _cerrar_escenario(desenlace, worker, bridge, broker)


@pytest.mark.asyncio
@pytest.mark.parametrize("superficie", _SUPERFICIES)
async def test_f1_ningun_job_se_registra_con_una_renovacion_del_descriptor_en_vuelo(
    tmp_path: pathlib.Path, superficie: str
) -> None:
    # Arrange: una renovación queda trabada en su hilo, a mitad de la escritura.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=0.3, descriptor_renewal_seconds=0.05)
    en_vuelo = threading.Event()
    soltar = threading.Event()
    renovar_de_verdad = broker._renovar_descriptor

    def renovar_trabado() -> None:
        en_vuelo.set()
        soltar.wait(timeout=10)
        renovar_de_verdad()

    broker._renovar_descriptor = renovar_trabado  # type: ignore[method-assign]
    await broker.start()
    bridge = await _BridgeFalso.conectar(broker)
    desenlace = worker = None
    try:
        assert await asyncio.to_thread(en_vuelo.wait, 5)

        # Act: un job pide lanzarse con la escritura del descriptor todavía en curso. Su manifiesto ya está escrito: lo
        # único que queda entre él y el launch es el registro.
        desenlace = _abrir(superficie, broker, job, challenge, mo2, data)
        await _hasta_que((broker._jobs_dir / f"{job.job_id}.json").exists, timeout=_PRESUPUESTO_DEL_FENCE_S)
        await asyncio.sleep(0.2)

        # Assert: no se registró ni se lanzó nada; al terminar la escritura, el launch sale.
        assert job.job_id not in broker._worker_exit
        with pytest.raises(TimeoutError):
            await bridge.recv(timeout=0.1)
        soltar.set()
        launch = await bridge.recv(timeout=3.0)
        assert launch["type"] == "launch_worker"
    finally:
        soltar.set()
        await _cerrar_escenario(desenlace, worker, bridge, broker)


def _bloques_de_sentencias(nodo: ast.AST):
    for hijo in ast.walk(nodo):
        for campo in ("body", "orelse", "finalbody"):
            bloque = getattr(hijo, campo, None)
            if isinstance(bloque, list) and bloque and isinstance(bloque[0], ast.stmt):
                yield bloque
        for manejador in getattr(hijo, "handlers", []) or []:
            yield manejador.body


def _es_llamada_a(nodo: ast.AST, metodo: str) -> bool:
    return isinstance(nodo, ast.Call) and getattr(nodo.func, "attr", None) == metodo


def test_f1_todo_registro_de_job_espera_que_no_haya_renovacion_en_vuelo_sin_otro_await_en_medio() -> None:
    """Enumera, no muestrea: cada registro de job va precedido, en la sentencia anterior, por la espera de la renovación.

    Sin otra sentencia en medio no hay otro ``await``: la renovación no puede empezar entre la espera y el registro.
    """
    arbol = ast.parse(pathlib.Path(vfs_broker.__file__).read_text(encoding="utf-8"))
    registradores = _funciones_que_llaman_a(arbol, "_registrar_job")
    assert registradores == {"_preparar_y_registrar_job"}
    assert _funciones_que_llaman_a(arbol, "_preparar_y_registrar_job") == {"submit", "open_session"}
    assert _funciones_que_llaman_a(arbol, "_esperar_sin_renovacion_del_descriptor") == registradores

    registros = 0
    for funcion in ast.walk(arbol):
        if not isinstance(funcion, ast.AsyncFunctionDef) or funcion.name not in registradores:
            continue
        for bloque in _bloques_de_sentencias(funcion):
            for indice, sentencia in enumerate(bloque):
                if not (isinstance(sentencia, ast.Assign) and _es_llamada_a(sentencia.value, "_registrar_job")):
                    continue
                registros += 1
                previa = bloque[indice - 1] if indice > 0 else None
                assert (
                    isinstance(previa, ast.Expr)
                    and isinstance(previa.value, ast.Await)
                    and _es_llamada_a(previa.value.value, "_esperar_sin_renovacion_del_descriptor")
                ), f"{funcion.name}: el registro del job no va inmediatamente después de esperar la renovación"
    assert registros == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("persistido", [None, "otro-job"])
async def test_recibo_tardio_no_levanta_marcador_sin_identidad_coincidente(
    tmp_path: pathlib.Path,
    persistido: str | None,
) -> None:
    _, _, challenge, job = _entorno(tmp_path)
    broker = _kw_broker(tmp_path, deadline=0.2)
    await broker.start()
    try:
        result_future, exit_future = broker._registrar_job(job, challenge)
        identidad = broker._job_objects[job.job_id]
        broker._quarantine_instance(job.job_id, "zero active processes still unverified")
        marker = broker._quarantine_path
        payload = json.loads(marker.read_text(encoding="utf-8"))
        payload["job_object"] = persistido
        marker.write_text(json.dumps(payload), encoding="utf-8")

        broker._handle_bridge_message(
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "event",
                "event": "worker_exit",
                "job_id": job.job_id,
                "job_object": identidad,
                "wait_ok": True,
                "job_empty": True,
                "exit_code": 0,
            }
        )

        assert exit_future.result() == 0
        assert broker.quarantine_reason is not None
        assert json.loads(marker.read_text(encoding="utf-8")) == payload
        payload["job_object"] = identidad
        marker.write_text(json.dumps(payload), encoding="utf-8")
        broker._handle_bridge_message(
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "event",
                "event": "worker_exit",
                "job_id": job.job_id,
                "job_object": identidad,
                "wait_ok": True,
                "job_empty": True,
                "exit_code": 0,
            }
        )
        # Con la identidad coincidente se registra la prueba terminal, sin levantar el marcador (decisión RC6).
        assert marker.exists()
        assert broker.quarantine_reason is not None
        assert json.loads(marker.read_text(encoding="utf-8"))["late_terminal_proof"]["job_object"] == identidad
        result_future.cancel()
    finally:
        await broker.close()
