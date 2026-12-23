"""Sesión de proceso brokered: PID vivo, liveness, resultado y cancelación (PR-586A).

Estos tests prueban la primitive —no la política de locking— con el harness real
de sockets del broker: un bridge falso y workers falsos que hablan el protocolo
autenticado. El caso end-to-end usa un worker REAL (``run_worker_session``) y un
proceso REAL benigno.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import gc
import json
import pathlib
import sys
import time

import psutil
import pytest

from sky_claw.local.mo2 import vfs_broker as vfs_broker_module
from sky_claw.local.mo2.bridge_bundle import digest_del_bundle_del_producto
from sky_claw.local.mo2.vfs_attestation import build_attestation_challenge
from sky_claw.local.mo2.vfs_broker import (
    VfsBridgeTerminationError,
    VfsBrokerError,
    VfsExecutionBroker,
    VfsInstanceQuarantinedError,
    VfsJobTimeoutError,
    VfsWorkerDisconnectedError,
    job_no_remitido,
)
from sky_claw.local.mo2.vfs_contracts import (
    VFS_PROTOCOL_VERSION,
    VfsJob,
    VfsToolExitEvent,
    VfsToolStartedEvent,
)
from sky_claw.local.mo2.vfs_ipc import read_authenticated_message, write_authenticated_message
from sky_claw.local.mo2.vfs_job_identity import PruebaDeJob
from sky_claw.local.mo2.vfs_session import (
    VfsJobCancelledError,
    VfsProcessSession,
    VfsSessionProtocolError,
)
from sky_claw.local.mo2.vfs_worker import (
    VfsProcessSpec,
    VfsToolExecution,
    run_brokered_process,
    run_worker_session,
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


def _entorno_end_to_end(tmp_path: pathlib.Path):
    """Entorno con vista virtual separada del Data físico (el canary vive ahí)."""
    mo2, data, challenge, job = _entorno(tmp_path)
    virtual = tmp_path / "virtual" / "Data"
    virtual.mkdir(parents=True)
    (virtual / "canary.txt").write_bytes(b"canary")
    return mo2, data, virtual, challenge, job


async def _broker(tmp_path: pathlib.Path, **kwargs: object) -> VfsExecutionBroker:
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
        **kwargs,  # type: ignore[arg-type]
    )
    await broker.start()
    return broker


def _resultado(
    job_id: str,
    challenge,
    *,
    success: bool = True,
    message: str = "",
    exit_code: int | None = 0,
) -> dict[str, object]:
    attestation = None
    if success:
        attestation = {
            "profile": "Default",
            "source_mod": challenge.source_mod,
            "relative_path": challenge.relative_path.as_posix(),
            "visible_sha256": challenge.sha256,
            "profile_fingerprint": challenge.profile_fingerprint,
            "grandchild_sha256": challenge.sha256,
        }
    return {
        "protocol_version": VFS_PROTOCOL_VERSION,
        "job_id": job_id,
        "success": success,
        "message": message,
        "exit_code": exit_code,
        "stdout": "",
        "stderr": "",
        "outputs": [],
        "rollback_state": "not_required" if success else "pending",
        "attestation": attestation,
        "tool_result": {},
    }


class _BridgeFalso:
    """Bridge autenticado mínimo: recibe launches/cancels y emite worker_exit."""

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, secret: bytes, broker: VfsExecutionBroker
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.secret = secret
        self.broker = broker

    @classmethod
    async def conectar(cls, broker: VfsExecutionBroker) -> _BridgeFalso:
        descriptor = json.loads(broker.descriptor_path.read_text(encoding="utf-8"))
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
                "launch_provider": "job_list_v1",
            },
            secret,
        )
        ack = await read_authenticated_message(reader, secret)
        assert ack["type"] == "hello_ack"
        await broker.wait_until_ready(timeout=1)
        return cls(reader, writer, secret, broker)

    async def recv(self, *, timeout: float = 3.0) -> dict[str, object]:
        return await asyncio.wait_for(read_authenticated_message(self.reader, self.secret), timeout=timeout)

    async def launch_ack(self, job_id: str) -> None:
        """Lo que el bridge real emite tras asignar el worker al Job Object: autoriza al worker a despachar."""
        await write_authenticated_message(
            self.writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "launch_ack",
                "job_id": job_id,
                "job_object": self.broker._job_objects[job_id],
                "containment": "job_list_v1",
            },
            self.secret,
        )

    async def worker_exit(self, job_id: str, *, exit_code: int = 0, job_empty: bool = True) -> None:
        await write_authenticated_message(
            self.writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "event",
                "event": "worker_exit",
                "job_id": job_id,
                "wait_ok": True,
                "job_empty": job_empty,
                "job_object": self.broker._job_objects.get(job_id) or self.broker._quarantined_job_object,
                "exit_code": exit_code,
            },
            self.secret,
        )

    async def cerrar(self) -> None:
        self.writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await self.writer.wait_closed()


class _WorkerFalso:
    """Worker autenticado mínimo: emite eventos de sesión y el job_result."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        secret: bytes,
        job_id: str,
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.secret = secret
        self.job_id = job_id

    @classmethod
    async def conectar(cls, broker: VfsExecutionBroker, job_id: str) -> _WorkerFalso:
        descriptor = json.loads(broker.descriptor_path.read_text(encoding="utf-8"))
        secret = base64.urlsafe_b64decode(descriptor["token"])
        reader, writer = await asyncio.open_connection(descriptor["host"], descriptor["port"])
        await write_authenticated_message(
            writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "hello",
                "role": "worker",
                "supervision_fence": True,  # un worker nuevo declara que espera la supervisión
                "job_object": broker._job_objects[job_id],  # y que se verificó dentro del Job que se pidió
                "instance_id": "portable-main",
                "session_id": descriptor["session_id"],
                "job_id": job_id,
            },
            secret,
        )
        ack = await read_authenticated_message(reader, secret)
        assert ack["type"] == "hello_ack"
        return cls(reader, writer, secret, job_id)

    async def evento(self, nombre: str, **campos: object) -> None:
        job_id = campos.pop("job_id", self.job_id)
        await write_authenticated_message(
            self.writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "event",
                "event": nombre,
                "job_id": job_id,
                **campos,
            },
            self.secret,
        )

    async def started(self, pid: int) -> None:
        await self.evento("tool_started", tool_pid=pid)

    async def exited(self, exit_code: int) -> None:
        await self.evento("tool_exit", exit_code=exit_code)

    async def resultado(self, resultado: dict[str, object]) -> None:
        await write_authenticated_message(
            self.writer,
            {"protocol_version": VFS_PROTOCOL_VERSION, "type": "job_result", "result": resultado},
            self.secret,
        )
        ack = await asyncio.wait_for(read_authenticated_message(self.reader, self.secret), timeout=2)
        assert ack["type"] == "job_result_ack"

    async def esperar_cierre(self, *, timeout: float = 3.0) -> None:
        """Espera el cierre del socket por rechazo del broker (EOF del lado server)."""
        try:
            data = await asyncio.wait_for(self.reader.read(1), timeout=timeout)
        except (ConnectionError, OSError):
            return
        if data == b"":
            return
        raise AssertionError("el broker no cerró la conexión del worker")

    async def cerrar(self) -> None:
        self.writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await self.writer.wait_closed()


async def _abrir_sesion(
    broker: VfsExecutionBroker,
    bridge: _BridgeFalso,
    job: VfsJob,
    challenge,
    mo2: pathlib.Path,
    data: pathlib.Path,
    *,
    pid: int = 4242,
) -> tuple[VfsProcessSession, _WorkerFalso]:
    """Abre una sesión y la deja con ``tool_started`` ya emitido."""
    apertura = asyncio.create_task(broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    launch = await bridge.recv()
    assert launch["type"] == "launch_worker"
    worker = await _WorkerFalso.conectar(broker, job.job_id)
    await worker.started(pid)
    sesion = await asyncio.wait_for(apertura, timeout=3)
    return sesion, worker


# ---------------------------------------------------------------------------
# PID antes del resultado
# ---------------------------------------------------------------------------


async def test_open_session_entrega_pid_antes_del_resultado(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=7777)

        assert isinstance(sesion, VfsProcessSession)
        assert sesion.job_id == job.job_id
        assert sesion.pid == 7777
        assert sesion.returncode is None, "el job todavía no terminó"
        assert not sesion._driver.done()  # type: ignore[union-attr]

        await worker.exited(0)
        await worker.resultado(_resultado(job.job_id, challenge))
        await bridge.worker_exit(job.job_id)

        resultado = await asyncio.wait_for(sesion.result(), timeout=3)
        assert resultado.success is True
        assert await sesion.result() is resultado, "result() es idempotente"
        assert sesion.returncode == 0
        assert await sesion.wait() == 0
        assert await sesion.wait() == 0, "wait() es idempotente"

        assert job.job_id not in broker._job_event_queues, "la suscripción no se filtra"
        assert job.job_id not in broker._session_drivers
        assert not broker._instance_lock.locked(), "el lock de instancia se libera al terminar"
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


async def test_sesion_conserva_el_job_nativo_si_el_driver_termina_antes_de_entregarla(tmp_path, monkeypatch):
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    esperar_tool_started = VfsProcessSession._esperar_tool_started

    async def esperar_hasta_el_cierre(session):
        await esperar_tool_started(session)
        assert (await session.result()).success

    monkeypatch.setattr(VfsProcessSession, "_esperar_tool_started", esperar_hasta_el_cierre)
    apertura = asyncio.create_task(broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    worker = None
    try:
        launch = await bridge.recv()
        worker = await _WorkerFalso.conectar(broker, job.job_id)
        await bridge.launch_ack(job.job_id)
        supervised = await asyncio.wait_for(read_authenticated_message(worker.reader, worker.secret), timeout=2)
        assert supervised["type"] == "supervised"
        await worker.started(4242)
        await worker.exited(0)
        await worker.resultado(_resultado(job.job_id, challenge))
        await bridge.worker_exit(job.job_id)

        session = await asyncio.wait_for(apertura, timeout=3)
        assert session.confirmed_terminal
        assert job.job_id not in broker._job_objects
        assert session.job_object == launch["job_object"]
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()
        await asyncio.gather(apertura, return_exceptions=True)


# ---------------------------------------------------------------------------
# Coherencia tool_exit ↔ resultado
# ---------------------------------------------------------------------------


async def test_tool_exit_incoherente_con_el_resultado_falla_cerrado(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=1001)

        await worker.exited(9)
        await worker.resultado(_resultado(job.job_id, challenge, exit_code=7))
        await bridge.worker_exit(job.job_id)

        with pytest.raises(VfsSessionProtocolError, match="tool_exit"):
            await asyncio.wait_for(sesion.result(), timeout=3)
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


async def test_tool_exit_sin_exit_code_en_el_resultado_no_es_incoherente(tmp_path: pathlib.Path) -> None:
    """La comparación sólo aplica cuando AMBAS señales declaran código."""
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=1002)

        await worker.exited(5)
        await worker.resultado(_resultado(job.job_id, challenge, success=False, message="post-check", exit_code=None))
        await bridge.worker_exit(job.job_id)

        resultado = await asyncio.wait_for(sesion.result(), timeout=3)
        assert resultado.success is False
        assert sesion.returncode is None
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


# ---------------------------------------------------------------------------
# Event routing por job
# ---------------------------------------------------------------------------


async def test_eventos_se_enrutan_por_job_y_no_se_mezclan(tmp_path: pathlib.Path) -> None:
    broker = await _broker(tmp_path)
    try:
        cola_a: asyncio.Queue[object] = asyncio.Queue(maxsize=8)
        cola_b: asyncio.Queue[object] = asyncio.Queue(maxsize=8)
        broker._job_event_queues["job-a"] = cola_a  # type: ignore[arg-type]
        broker._job_event_queues["job-b"] = cola_b  # type: ignore[arg-type]

        broker._publicar_evento_de_sesion(VfsToolStartedEvent(job_id="job-a", tool_pid=1))
        broker._publicar_evento_de_sesion(VfsToolExitEvent(job_id="job-b", exit_code=0))

        assert cola_a.get_nowait() == VfsToolStartedEvent(job_id="job-a", tool_pid=1)
        assert cola_b.get_nowait() == VfsToolExitEvent(job_id="job-b", exit_code=0)
        assert cola_a.empty() and cola_b.empty()
    finally:
        await broker.close()


async def test_evento_para_un_job_sin_sesion_registrada_es_rechazado(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    pending = None
    try:
        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        launch = await bridge.recv()
        assert launch["type"] == "launch_worker"
        worker = await _WorkerFalso.conectar(broker, job.job_id)

        # Un submit() no tiene sesión: los eventos de sesión no tienen a quién ir.
        await worker.started(99)
        await worker.esperar_cierre()
        await bridge.worker_exit(job.job_id)

        with pytest.raises(VfsWorkerDisconnectedError):
            await asyncio.wait_for(pending, timeout=3)
    finally:
        if worker is not None:
            await worker.cerrar()
        if pending is not None and not pending.done():
            with contextlib.suppress(ConnectionError, OSError):
                await bridge.worker_exit(job.job_id, exit_code=1)
        await bridge.cerrar()
        if pending is not None:
            if not pending.done():
                pending.cancel()
            with contextlib.suppress(BaseException):
                await pending
        await broker.close()


async def test_worker_no_puede_inyectar_eventos_atribuidos_a_otro_job(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=55)

        await worker.evento("tool_started", tool_pid=99, job_id="otro-job")
        await worker.esperar_cierre()

        await bridge.worker_exit(job.job_id)
        with pytest.raises(VfsWorkerDisconnectedError):
            await asyncio.wait_for(sesion.result(), timeout=3)
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


# ---------------------------------------------------------------------------
# Falla antes de tool_started
# ---------------------------------------------------------------------------


async def test_open_session_falla_con_la_causa_si_el_worker_muere_antes_de_tool_started(
    tmp_path: pathlib.Path,
) -> None:
    from sky_claw.app.db.rollback_veto import exception_confirms_terminality, exception_forbids_rollback

    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        apertura = asyncio.create_task(
            broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
        )
        launch = await bridge.recv()
        assert launch["type"] == "launch_worker"
        worker = await _WorkerFalso.conectar(broker, job.job_id)
        await worker.resultado(
            _resultado(
                job.job_id, challenge, success=False, message="attestation VFS falló: canary no visible", exit_code=None
            )
        )
        await bridge.worker_exit(job.job_id)

        with pytest.raises(VfsSessionProtocolError, match="attestation VFS falló") as fallo:
            await asyncio.wait_for(apertura, timeout=3)
        assert exception_confirms_terminality(fallo.value)
        assert not exception_forbids_rollback(fallo.value)
        assert not broker._instance_lock.locked()
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


async def test_apertura_fallida_tras_el_manifiesto_no_deja_artefactos(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un fallo entre el manifiesto y el driver no puede dejar tracking ni manifiesto.

    Sin driver no hay ``finally`` que limpie: esa ruta tiene que descartar el
    archivo firmado y los registros por su cuenta (hallazgo de review).
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    try:
        original = broker._escribir_manifiesto

        async def fallar_despues_de_escribir(*args: object, **kwargs: object) -> pathlib.Path:
            await original(*args, **kwargs)  # type: ignore[arg-type]
            raise VfsBrokerError("fallo simulado post-manifiesto")

        monkeypatch.setattr(broker, "_escribir_manifiesto", fallar_despues_de_escribir)
        with pytest.raises(VfsBrokerError, match="post-manifiesto") as fallo:
            await broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)

        # Sin driver no salió ningún launch: el broker lo deja probado en la excepción.
        assert job_no_remitido(fallo.value)
        assert not broker._instance_lock.locked()
        assert job.job_id not in broker._pending
        assert job.job_id not in broker._worker_exit
        assert job.job_id not in broker._job_event_queues
        assert not (broker._jobs_dir / f"{job.job_id}.json").exists()
    finally:
        await bridge.cerrar()
        await broker.close()


async def test_limpieza_fallida_sin_driver_libera_el_lock_y_conserva_la_marca(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si el descarte previo al driver falla, el lock de instancia igual se libera.

    Sin driver nadie más lo suelta: un ``PermissionError`` al borrar el manifiesto dejaba la
    instancia tomada para siempre y la excepción sin la prueba de «job no remitido».
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    try:
        original = broker._escribir_manifiesto

        async def fallar_despues_de_escribir(*args: object, **kwargs: object) -> pathlib.Path:
            await original(*args, **kwargs)  # type: ignore[arg-type]
            raise VfsBrokerError("fallo simulado post-manifiesto")

        async def descarte_que_falla(_job_id: str) -> None:
            raise PermissionError("manifiesto bloqueado")

        monkeypatch.setattr(broker, "_escribir_manifiesto", fallar_despues_de_escribir)
        monkeypatch.setattr(broker, "_descartar_apertura_sin_driver", descarte_que_falla)
        with pytest.raises(VfsBrokerError, match="post-manifiesto") as fallo:
            await broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)

        assert job_no_remitido(fallo.value)
        assert not broker._instance_lock.locked()
        assert any("manifiesto bloqueado" in nota for nota in getattr(fallo.value, "__notes__", []))
    finally:
        await bridge.cerrar()
        await broker.close()


async def test_apertura_fallida_despues_de_registrar_job_limpia_las_seis_superficies(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sonda post-``_registrar_job``: el fallo ocurre con el tracking ya cargado.

    El test hermano falla ANTES de registrar; éste cubre la ventana que señaló
    la revisión: manifiesto escrito, futuros registrados y suscripción de
    eventos creada, pero todavía sin driver. Se comparan las seis superficies
    contra un snapshot de igualdad (no sólo ``not in``: una entrada ajena
    también sería un leak).
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    try:
        instantaneas = {
            "_pending": dict(broker._pending),
            "_pending_context": dict(broker._pending_context),
            "_worker_exit": dict(broker._worker_exit),
            "_termination_tasks": dict(broker._termination_tasks),
            "_job_event_queues": dict(broker._job_event_queues),
            "_session_drivers": dict(broker._session_drivers),
        }

        class _SesionQueExplota:
            def __init__(self, **_kwargs: object) -> None:
                raise VfsBrokerError("fallo simulado post-registro")

        monkeypatch.setattr(vfs_broker_module, "VfsProcessSession", _SesionQueExplota)

        with pytest.raises(VfsBrokerError, match="post-registro"):
            await broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)

        assert dict(broker._pending) == instantaneas["_pending"]
        assert dict(broker._pending_context) == instantaneas["_pending_context"]
        assert dict(broker._worker_exit) == instantaneas["_worker_exit"]
        assert dict(broker._termination_tasks) == instantaneas["_termination_tasks"]
        assert dict(broker._job_event_queues) == instantaneas["_job_event_queues"]
        assert dict(broker._session_drivers) == instantaneas["_session_drivers"]
        assert not (broker._jobs_dir / f"{job.job_id}.json").exists()
        assert not broker._instance_lock.locked()
    finally:
        await bridge.cerrar()
        await broker.close()


async def test_apertura_fallida_sin_bridge_libera_el_lock(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Falla antes de registrar nada: el lock de instancia no queda tomado."""
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)

    async def sin_bridge(*_args: object, **_kwargs: object) -> None:
        raise VfsBrokerError("MO2 bridge no se conectó al broker")

    monkeypatch.setattr(broker, "wait_until_ready", sin_bridge)
    try:
        with pytest.raises(VfsBrokerError, match="no se conectó"):
            await broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)

        assert not broker._instance_lock.locked()
        assert job.job_id not in broker._pending
        assert job.job_id not in broker._worker_exit
        assert not (broker._jobs_dir / f"{job.job_id}.json").exists()
    finally:
        await broker.close()


async def test_open_session_falla_cerrado_si_el_worker_muere_sin_resultado(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    try:
        apertura = asyncio.create_task(
            broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
        )
        launch = await bridge.recv()
        assert launch["type"] == "launch_worker"
        await bridge.worker_exit(job.job_id, exit_code=70)

        with pytest.raises(VfsWorkerDisconnectedError):
            await asyncio.wait_for(apertura, timeout=3)
        assert not broker._instance_lock.locked()
    finally:
        await bridge.cerrar()
        await broker.close()


# ---------------------------------------------------------------------------
# Abandono: el desenlace del driver no puede quedar sin recuperar
# ---------------------------------------------------------------------------


async def _esperar_driver_terminado(sesion: VfsProcessSession, *, timeout: float = 3.0) -> None:
    """Espera que el driver complete sin consumir su desenlace por la API pública."""
    inicio = time.monotonic()
    while time.monotonic() - inicio < timeout:
        driver = sesion._driver
        if driver is not None and driver.done():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("el driver de la sesión no terminó")


async def test_sesion_abandonada_no_deja_la_excepcion_del_driver_sin_recuperar(tmp_path: pathlib.Path) -> None:
    """Una sesión que el caller abandona no puede ensuciar el event loop.

    El driver termina con la causa (worker caído) y nadie llama a
    ``result()``/``wait()``/``cancel()``: sin ownership explícito, la task queda
    con excepción no recuperada y asyncio reporta "Task exception was never
    retrieved" al recolectarla — ruido que tapa la causa real.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    loop = asyncio.get_running_loop()
    mensajes: list[str] = []
    anterior = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: mensajes.append(str(ctx.get("message", ""))))
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=1313)
        await bridge.worker_exit(job.job_id, exit_code=70)
        await _esperar_driver_terminado(sesion)
        # Ojo: NO tocar ``sesion.returncode`` acá. Esa property mira el desenlace
        # del driver (``driver.exception()``) y marcaría la excepción como
        # recuperada, destruyendo la condición que este test verifica.

        del sesion  # el caller abandona la sesión sin consumir result/wait/cancel
        gc.collect()
        await asyncio.sleep(0)

        assert not [m for m in mensajes if "Task exception was never retrieved" in m], mensajes
    finally:
        loop.set_exception_handler(anterior)
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


async def test_sesion_abandonada_conserva_la_causa_para_result(tmp_path: pathlib.Path) -> None:
    """El ownership de B1 recupera, no consume: ``result()`` levanta la causa original."""
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=1414)
        await bridge.worker_exit(job.job_id, exit_code=70)
        await _esperar_driver_terminado(sesion)

        with pytest.raises(VfsWorkerDisconnectedError):
            await asyncio.wait_for(sesion.result(), timeout=3)
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


# ---------------------------------------------------------------------------
# Cancelación
# ---------------------------------------------------------------------------


async def test_cancel_detiene_el_job_y_espera_el_fence_de_worker_exit(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=6060)

        cancelacion = asyncio.create_task(sesion.cancel())
        cancel = await bridge.recv(timeout=4)
        assert cancel == {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "cancel",
            "job_id": job.job_id,
            "job_object": broker._job_objects[job.job_id],
        }
        await asyncio.sleep(0.05)
        assert not cancelacion.done(), "cancel no puede resolverse antes del worker_exit causal"

        await bridge.worker_exit(job.job_id, exit_code=1)
        await asyncio.wait_for(cancelacion, timeout=3)

        with pytest.raises(VfsJobCancelledError):
            await asyncio.wait_for(sesion.result(), timeout=3)
        assert sesion.returncode is None
        await asyncio.wait_for(sesion.cancel(), timeout=3)  # cancel repetido es idempotente
        assert not broker._instance_lock.locked()
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


async def test_cancel_tras_un_driver_exitoso_acredita_la_terminalidad(tmp_path: pathlib.Path) -> None:
    """Resultado válido + ``worker_exit`` antes del cierre: ``cancel()`` acredita la terminalidad.

    El runner NGIO cierra la sesión con ``cancel()`` y nunca llama a ``result()``. Si el driver ya
    terminó con éxito entre dos sondeos, la prueba de cierre del broker existía y se perdía: la corrida
    normal quedaba ``indeterminado`` y retenía perfil, fence y reserva B4.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=7171)
        await worker.exited(0)
        await worker.resultado(_resultado(job.job_id, challenge))
        assert not sesion.confirmed_terminal
        await bridge.worker_exit(job.job_id)
        await _esperar_driver_terminado(sesion)
        assert sesion.confirmed_terminal

        await asyncio.wait_for(sesion.cancel(), timeout=3)
        assert sesion.confirmed_terminal
        assert not sesion.terminality_unknown
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


@pytest.mark.parametrize("job_empty", [True, False])
async def test_cancel_tras_un_driver_fallido_depende_de_la_prueba_terminal(
    tmp_path: pathlib.Path, job_empty: bool
) -> None:
    """El fallo del tool persiste y sólo un recibo válido permite restaurar."""
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=7272)
        await bridge.worker_exit(job.job_id, exit_code=1, job_empty=job_empty)  # sin resultado
        await _esperar_driver_terminado(sesion)

        if job_empty:
            await asyncio.wait_for(sesion.cancel(), timeout=3)
            with pytest.raises(VfsWorkerDisconnectedError):
                await sesion.result()
        else:
            with pytest.raises(VfsBridgeTerminationError):
                await asyncio.wait_for(sesion.cancel(), timeout=3)
        assert sesion.confirmed_terminal is job_empty
        assert sesion.terminality_unknown is not job_empty
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


async def test_cancelar_la_apertura_antes_de_tool_started_teardown_sin_huerfanos(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    try:
        apertura = asyncio.create_task(
            broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
        )
        launch = await bridge.recv()
        assert launch["type"] == "launch_worker"

        apertura.cancel()
        cancel = await bridge.recv(timeout=4)
        assert cancel["type"] == "cancel"
        await asyncio.sleep(0.05)
        assert not apertura.done()

        await bridge.worker_exit(job.job_id, exit_code=1)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(apertura, timeout=3)
        assert not broker._instance_lock.locked()
    finally:
        await bridge.cerrar()
        await broker.close()


async def test_cancelar_al_que_espera_el_resultado_teardown_sin_huerfanos(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=9090)

        espera = asyncio.create_task(sesion.result())
        await asyncio.sleep(0.05)
        espera.cancel()

        cancel = await bridge.recv(timeout=4)
        assert cancel["type"] == "cancel"
        await bridge.worker_exit(job.job_id, exit_code=1)

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(espera, timeout=3)
        assert not broker._instance_lock.locked()
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


# ---------------------------------------------------------------------------
# Timeout y cierre del broker
# ---------------------------------------------------------------------------


async def test_timeout_de_la_sesion_cancela_y_resuelve_con_causa(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path, timeout=0.2)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=3030)

        cancel = await bridge.recv(timeout=4)
        assert cancel["type"] == "cancel"
        await asyncio.sleep(0.05)

        await bridge.worker_exit(job.job_id, exit_code=1)
        with pytest.raises(VfsJobTimeoutError):
            await asyncio.wait_for(sesion.result(), timeout=3)
        assert not broker._instance_lock.locked()
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


async def test_la_sesion_retiene_el_lock_de_instancia_hasta_el_terminal(tmp_path: pathlib.Path) -> None:
    """ADR 0007: un job mutante por instancia — una sesión viva bloquea a submit.

    El lock no se libera durante la sesión: un submit concurrente (mismo
    perfil/instancia) espera al terminal y recién entonces su launch sale al
    bridge. Es una decisión arquitectónica, no un bug.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    otro_mo2, otro_data, otro_challenge, otro_job = _entorno(tmp_path / "otro")
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    worker_b = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=2020)
        assert broker._instance_lock.locked(), "una sesión viva retiene el lock de instancia"

        envio = asyncio.create_task(
            broker.submit(otro_job, challenge=otro_challenge, mo2_root=otro_mo2, virtual_data_dir=otro_data)
        )
        with pytest.raises(TimeoutError):
            await bridge.recv(timeout=0.3)
        assert not envio.done()
        assert not (broker._jobs_dir / f"{otro_job.job_id}.json").exists(), "el submit ni siquiera escribió manifiesto"

        await worker.exited(0)
        await worker.resultado(_resultado(job.job_id, challenge))
        await bridge.worker_exit(job.job_id)
        await asyncio.wait_for(sesion.result(), timeout=3)

        launch_b = await bridge.recv(timeout=3)
        assert launch_b["type"] == "launch_worker"
        assert launch_b["job_id"] == otro_job.job_id
        worker_b = await _WorkerFalso.conectar(broker, otro_job.job_id)
        await worker_b.resultado(_resultado(otro_job.job_id, otro_challenge))
        await bridge.worker_exit(otro_job.job_id)
        resultado_b = await asyncio.wait_for(envio, timeout=3)
        assert resultado_b.success is True
    finally:
        if worker_b is not None:
            await worker_b.cerrar()
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


async def test_close_durante_la_sesion_resuelve_la_sesion_y_libera_el_lock(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=7070)

        cierre = asyncio.create_task(broker.close())
        cancel = await bridge.recv(timeout=4)
        assert cancel["type"] == "cancel"
        await bridge.worker_exit(job.job_id, exit_code=1)
        await asyncio.wait_for(cierre, timeout=4)

        with pytest.raises(VfsBrokerError):
            await asyncio.wait_for(sesion.result(), timeout=3)
        assert not broker._instance_lock.locked()
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        if broker._server is not None:
            await broker.close()


async def test_worker_exit_sin_resultado_durante_la_sesion_falla_cerrado(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=8080)

        await bridge.worker_exit(job.job_id, exit_code=70)
        with pytest.raises(VfsWorkerDisconnectedError):
            await asyncio.wait_for(sesion.result(), timeout=3)
        assert not broker._instance_lock.locked()
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


# ---------------------------------------------------------------------------
# Secuencias incoherentes de eventos
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "eventos_extra",
    [
        pytest.param([("tool_started", {"tool_pid": 2})], id="segundo-started-otro-pid"),
        pytest.param([("tool_started", {"tool_pid": 4242})], id="segundo-started-mismo-pid"),
        pytest.param([("tool_exit", {"exit_code": 0}), ("tool_exit", {"exit_code": 0})], id="exit-duplicado"),
    ],
)
async def test_secuencias_incoherentes_de_eventos_fallan_cerrado(
    tmp_path: pathlib.Path,
    eventos_extra: list[tuple[str, dict[str, object]]],
) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        sesion, worker = await _abrir_sesion(broker, bridge, job, challenge, mo2, data, pid=4242)

        for nombre, campos in eventos_extra:
            await worker.evento(nombre, **campos)
        await bridge.worker_exit(job.job_id)

        with pytest.raises(VfsSessionProtocolError):
            await asyncio.wait_for(sesion.result(), timeout=3)
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


async def test_tool_exit_antes_de_tool_started_falla_cerrado(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    try:
        apertura = asyncio.create_task(
            broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
        )
        launch = await bridge.recv()
        assert launch["type"] == "launch_worker"
        worker = await _WorkerFalso.conectar(broker, job.job_id)

        await worker.exited(3)
        await bridge.worker_exit(job.job_id)

        with pytest.raises(VfsSessionProtocolError, match="tool_exit"):
            await asyncio.wait_for(apertura, timeout=3)
        assert not broker._instance_lock.locked()
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()


# ---------------------------------------------------------------------------
# End-to-end: worker real + proceso real bajo el protocolo completo
# ---------------------------------------------------------------------------


async def _lanzar_worker_end_to_end(
    broker: VfsExecutionBroker,
    *,
    manifest_path: pathlib.Path,
    job_id: str,
    comando: str,
) -> asyncio.Task:
    """Arranca un worker REAL con un handler de sesión que corre un proceso real."""

    async def handler_sesion(manifest, event_sink) -> VfsToolExecution:
        resultado = await run_brokered_process(
            VfsProcessSpec(executable=pathlib.Path(sys.executable), arguments=("-c", comando)),
            event_sink=event_sink,
        )
        return VfsToolExecution(
            success=True,
            message="",
            exit_code=resultado.exit_code,
            stdout=resultado.stdout,
            stderr=resultado.stderr,
            outputs=(),
        )

    async def probar(path: pathlib.Path, sha256: str, _timeout: float) -> str:
        assert path.is_file()
        return sha256

    return asyncio.create_task(
        run_worker_session(
            manifest_path=manifest_path,
            descriptor_path=broker.descriptor_path,
            expected_job_id=job_id,
            job_identity=PruebaDeJob(nombre=broker._job_objects[job_id], pid=1, procesos_totales=1, procesos_activos=1),
            session_handlers={"health": handler_sesion},  # type: ignore[dict-item]
            grandchild_probe=probar,
        )
    )


async def test_sesion_end_to_end_con_worker_real_y_proceso_real(tmp_path: pathlib.Path) -> None:
    mo2, _data, virtual, challenge, job = _entorno_end_to_end(tmp_path)
    broker = await _broker(tmp_path, fence_grace_seconds=0.3)
    bridge = await _BridgeFalso.conectar(broker)
    worker_task = None
    try:
        apertura = asyncio.create_task(
            broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=virtual)
        )
        launch = await bridge.recv()
        await bridge.launch_ack(job.job_id)  # el worker REAL no despacha sin la supervisión confirmada
        worker_task = await _lanzar_worker_end_to_end(
            broker,
            manifest_path=pathlib.Path(str(launch["manifest_path"])),
            job_id=job.job_id,
            comando="print('lods')",
        )

        sesion = await asyncio.wait_for(apertura, timeout=5)
        assert sesion.pid > 0

        await asyncio.wait_for(worker_task, timeout=5)
        await bridge.worker_exit(job.job_id)

        resultado = await asyncio.wait_for(sesion.result(), timeout=5)
        assert resultado.success is True
        assert resultado.exit_code == 0
        assert resultado.stdout.strip() == "lods"
        assert sesion.returncode == 0
    finally:
        if worker_task is not None and not worker_task.done():
            worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker_task
        await bridge.cerrar()
        await broker.close()


async def test_sesion_end_to_end_cancel_mata_el_proceso_real(tmp_path: pathlib.Path) -> None:
    mo2, _data, virtual, challenge, job = _entorno_end_to_end(tmp_path)
    broker = await _broker(tmp_path, fence_grace_seconds=0.3)
    bridge = await _BridgeFalso.conectar(broker)
    worker_task = None
    try:
        apertura = asyncio.create_task(
            broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=virtual)
        )
        launch = await bridge.recv()
        await bridge.launch_ack(job.job_id)  # el worker REAL no despacha sin la supervisión confirmada
        worker_task = await _lanzar_worker_end_to_end(
            broker,
            manifest_path=pathlib.Path(str(launch["manifest_path"])),
            job_id=job.job_id,
            comando="import time; time.sleep(60)",
        )

        sesion = await asyncio.wait_for(apertura, timeout=5)
        pid = sesion.pid
        assert psutil.pid_exists(pid)

        cancelacion = asyncio.create_task(sesion.cancel())
        # El worker real cierra su socket al cancelarse; el bridge falso confirma
        # el worker_exit cuando el proceso del worker terminó.
        await asyncio.wait_for(worker_task, timeout=5)
        await bridge.worker_exit(job.job_id, exit_code=2)
        await asyncio.wait_for(cancelacion, timeout=5)

        with pytest.raises(VfsJobCancelledError):
            await asyncio.wait_for(sesion.result(), timeout=3)

        inicio = time.monotonic()
        while psutil.pid_exists(pid) and time.monotonic() - inicio < 5:
            await asyncio.sleep(0.05)
        assert not psutil.pid_exists(pid), "el proceso del tool debe morir con la cancelación"
    finally:
        if worker_task is not None and not worker_task.done():
            worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker_task
        await bridge.cerrar()
        await broker.close()


async def test_apertura_cancelada_esperando_el_lock_de_instancia_prueba_que_no_se_remitio(
    tmp_path: pathlib.Path,
) -> None:
    """Cancelar mientras otra sesión retiene la instancia deja la prueba de «job no remitido».

    Sin esa marca, el runner NGIO trataba el vencimiento de su plazo de arranque
    como terminalidad desconocida y retenía fence, perfil y reserva B4 aunque no
    hubiera worker alguno.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    try:
        await broker._instance_lock.acquire()  # otra sesión de la instancia en vuelo
        marcas: list[bool] = []

        async def _abrir() -> None:
            # Se lee la marca sobre el MISMO CancelledError que levanta open_session.
            try:
                await broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
            except asyncio.CancelledError as exc:
                marcas.append(job_no_remitido(exc))
                raise

        tarea = asyncio.ensure_future(_abrir())
        await asyncio.sleep(0.05)
        assert not tarea.done()
        tarea.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tarea
        assert marcas == [True]
        assert not (broker._jobs_dir / f"{job.job_id}.json").exists()
        assert job.job_id not in broker._pending
        broker._instance_lock.release()
        assert not broker._instance_lock.locked()
    finally:
        await bridge.cerrar()
        await broker.close()


@pytest.mark.parametrize("superficie", ["open_session", "submit"])
@pytest.mark.parametrize(
    "caso",
    ["instancia_ajena", "perfil_distinto", "sin_raices", "en_cuarentena"],
)
async def test_validacion_previa_fallida_de_open_session_prueba_que_no_se_remitio(
    tmp_path: pathlib.Path, caso: str, superficie: str
) -> None:
    """Toda validación previa al manifiesto lleva la prueba de «job no remitido».

    Sin la marca, el runner NGIO no podía distinguir un rechazo de precondición
    (nada lanzado) de un fallo con worker en vuelo y retenía fence, perfil y
    reserva B4 como si la terminalidad fuera desconocida.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)

    async def no_debe_esperar_al_bridge(*_a: object, **_k: object) -> None:
        raise AssertionError("la validación previa no puede llegar a wait_until_ready")

    broker.wait_until_ready = no_debe_esperar_al_bridge  # type: ignore[method-assign]
    try:
        raices: dict[str, pathlib.Path | None] = {"mo2_root": mo2}
        esperado: tuple[type[Exception], str]
        if caso == "instancia_ajena":
            job = dataclasses.replace(job, instance_id="otra-instancia")
            esperado = (VfsBrokerError, "otra instancia")
        elif caso == "perfil_distinto":
            job = dataclasses.replace(job, profile="OtroPerfil")
            esperado = (VfsBrokerError, "perfil/fingerprint")
        elif caso == "sin_raices":
            raices = {"mo2_root": None}
            esperado = (VfsBrokerError, "data_root o mo2_root")
        else:
            broker._quarantine_reason = "prueba"
            esperado = (VfsInstanceQuarantinedError, "cuarentena")
        with pytest.raises(esperado[0], match=esperado[1]) as fallo:
            # Las dos superficies comparten `_precondiciones`/`_raices_efectivas`: ambas marcan.
            await getattr(broker, superficie)(job, challenge=challenge, virtual_data_dir=data, **raices)
        assert job_no_remitido(fallo.value)
        assert not broker._instance_lock.locked()
        assert not (broker._jobs_dir / f"{job.job_id}.json").exists()
    finally:
        broker._quarantine_reason = None
        await broker.close()


@pytest.mark.parametrize("entrada", ["submit", "open_session"])
async def test_sin_bridge_conectado_el_job_queda_marcado_como_no_remitido(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, entrada: str
) -> None:
    """Rig MVP 10/12 (P23): con MO2 cerrado no hay bridge, no sale ningún launch y no hay worker.

    Las dos entradas del broker (hermanas) marcan el rechazo como «no remitido»: sin esa marca, quien llama lo
    trataba como terminalidad desconocida, vetaba el rollback y dejaba la reserva de load-order trabada.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)
    original = broker.wait_until_ready

    async def espera_corta(**_kwargs: object) -> None:
        await original(timeout=0.01)

    monkeypatch.setattr(broker, "wait_until_ready", espera_corta)
    try:
        with pytest.raises(VfsBrokerError, match="no se conectó") as fallo:
            await getattr(broker, entrada)(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
    finally:
        await broker.close()

    assert job_no_remitido(fallo.value)
    assert "MO2 abierto" in str(fallo.value)
    assert not list((tmp_path / "state" / "jobs").glob("*.json"))


@pytest.mark.parametrize("entrada", ["submit", "open_session"])
async def test_cancelar_mientras_se_espera_al_bridge_tambien_es_no_remitido(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, entrada: str
) -> None:
    """Review #1152: cancelar antes del manifiesto y del launch deja el job sin remitir, como cancelar esperando el lock.

    La marca dice «no se remitió» (no hay worker cuya terminalidad probar), no «MO2 está cerrado»; y un
    ``CancelledError`` no pasa por la traducción a precondición de LOOT, que sólo mira ``VfsBrokerError``.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = await _broker(tmp_path)

    async def espera_cancelada(**_kwargs: object) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(broker, "wait_until_ready", espera_cancelada)
    try:
        with pytest.raises(asyncio.CancelledError) as fallo:
            await getattr(broker, entrada)(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
    finally:
        await broker.close()

    assert job_no_remitido(fallo.value)
    assert not list((tmp_path / "state" / "jobs").glob("*.json"))


@pytest.mark.parametrize("causa", ["timeout", "timeout-corto", "drift", "inconclusa"])
async def test_identidad_de_apertura_fallida_exige_salida_y_no_entrega_sesion_viva(tmp_path, causa):
    """El acuse repite el nombre pero nunca es la fuente del recibo de apertura."""
    from sky_claw.app.db.rollback_veto import exception_confirms_terminality, exception_forbids_rollback

    vence = causa.startswith("timeout")
    plazo = {"timeout-corto": 0.5, "timeout": 0.6}.get(causa, 10.0)
    mo2, data, challenge, job = _entorno(tmp_path, timeout=plazo)
    broker = await _broker(tmp_path)
    bridge = await _BridgeFalso.conectar(broker)
    worker = None
    apertura = asyncio.create_task(broker.open_session(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    try:
        launch = await bridge.recv()
        assert launch["type"] == "launch_worker"
        nombre = launch["job_object"]
        assert nombre == broker._job_objects[job.job_id]
        worker = await _WorkerFalso.conectar(broker, job.job_id)
        await bridge.launch_ack(job.job_id)
        autorizado = await asyncio.wait_for(read_authenticated_message(worker.reader, worker.secret), timeout=2)
        assert autorizado["type"] == "supervised"
        # Descartar el registro diagnóstico antes de que el broker devuelva la causa.
        while not broker._events.empty():
            broker._events.get_nowait()
        if vence:
            cancel = await asyncio.wait_for(read_authenticated_message(worker.reader, worker.secret), timeout=3)
            assert cancel["type"] == "cancel" and cancel["job_id"] == job.job_id
            codigo = 2
        else:
            await worker.resultado(
                _resultado(job.job_id, challenge, success=False, message="drift de bundle/inventory", exit_code=None)
            )
            codigo = 1
        await bridge.worker_exit(job.job_id, exit_code=codigo, job_empty=causa != "inconclusa")
        with pytest.raises((VfsSessionProtocolError, VfsBrokerError)) as fallo:
            await asyncio.wait_for(apertura, timeout=4)
        error = fallo.value
        assert not isinstance(error, TimeoutError)
        assert not broker._instance_lock.locked()
        assert job.job_id not in broker._job_objects
        assert hasattr(vfs_broker_module, "sesion_fallida_confirmada")
        leer = vfs_broker_module.sesion_fallida_confirmada
        if causa == "inconclusa":
            assert exception_forbids_rollback(error)
            assert leer(error, job_id=job.job_id) is None
            return
        assert isinstance(error, VfsJobTimeoutError if vence else VfsSessionProtocolError)
        assert exception_confirms_terminality(error)
        assert not exception_forbids_rollback(error)
        identidad = leer(error, job_id=job.job_id)
        assert identidad is not None
        assert (identidad.job_id, identidad.job_object) == (job.job_id, nombre)
        assert not any(hasattr(identidad, atributo) for atributo in ("pid", "cancel", "result", "wait"))
        with pytest.raises(dataclasses.FrozenInstanceError):
            identidad.job_object = "falso"
        assert leer(error, job_id="otra-corrida") is None
        assert leer(RuntimeError(str(error)), job_id=job.job_id) is None
        # Una prueba válida que más tarde recibe veto tampoco puede reutilizarse.
        from sky_claw.app.db.rollback_veto import mark_unknown_terminality

        mark_unknown_terminality(error)
        assert leer(error, job_id=job.job_id) is None
    finally:
        if worker is not None:
            await worker.cerrar()
        await bridge.cerrar()
        await broker.close()
        await asyncio.gather(apertura, return_exceptions=True)


def test_identidad_de_apertura_fallida_no_nace_de_una_excepcion_con_marca_terminal():
    from sky_claw.app.db.rollback_veto import mark_confirmed_terminality

    error = VfsSessionProtocolError("antes de tool_started")
    mark_confirmed_terminality(error)
    assert hasattr(vfs_broker_module, "sesion_fallida_confirmada")
    assert vfs_broker_module.sesion_fallida_confirmada(error, job_id="run") is None
