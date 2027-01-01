"""Broker asíncrono: lifecycle, serialización y cancelación por instancia."""

from __future__ import annotations

import ast
import asyncio
import base64
import contextlib
import json
import logging
import pathlib
import subprocess
import sys
import threading
import time
from typing import Any
from unittest.mock import AsyncMock

import psutil
import pytest

from sky_claw.local.mo2 import vfs_broker
from sky_claw.local.mo2.bridge_bundle import digest_del_bundle_del_producto
from sky_claw.local.mo2.vfs_attestation import VfsAttestationChallenge, build_attestation_challenge
from sky_claw.local.mo2.vfs_broker import (
    VfsBrokerError,
    VfsExecutionBroker,
    VfsJobTimeoutError,
    VfsWorkerDisconnectedError,
    job_no_remitido,
    vfs_instance_id,
)
from sky_claw.local.mo2.vfs_contracts import VFS_PROTOCOL_VERSION, VfsJob, VfsJobResult
from sky_claw.local.mo2.vfs_ipc import read_authenticated_message, write_authenticated_message
from sky_claw.local.mo2.vfs_manifest import VfsManifestError, read_worker_manifest


def _entorno(tmp_path: pathlib.Path):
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
        timeout_seconds=10,
        expected_fingerprint=challenge.profile_fingerprint,
        mutation_targets=(),
    )
    return mo2, data, challenge, job


def test_instance_id_es_estable_y_no_expone_la_ruta(tmp_path: pathlib.Path) -> None:
    mo2 = tmp_path / "MO2 Portable"

    first = vfs_instance_id(mo2)
    second = vfs_instance_id(mo2 / ".")

    assert first == second
    assert first.startswith("mo2-")
    assert "MO2" not in first


async def test_un_solo_broker_puede_poseer_una_instancia(tmp_path: pathlib.Path) -> None:
    state = tmp_path / "state"
    first = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=state,
        descriptor_hardener=lambda _path: None,
    )
    second = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=state,
        descriptor_hardener=lambda _path: None,
    )
    await first.start()
    try:
        with pytest.raises(VfsBrokerError, match="ya esta poseida"):
            await second.start()
    finally:
        await first.close()

    await second.start()
    await second.close()


async def test_broker_reclama_lock_de_pid_inexistente(tmp_path: pathlib.Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    lock = state / ".portable-main.lock"
    lock.write_text(
        json.dumps({"pid": 2_147_483_647, "session_id": "crashed"}),
        encoding="utf-8",
    )
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=state,
        descriptor_hardener=lambda _path: None,
    )

    await broker.start()
    try:
        assert broker.descriptor_path.is_file()
    finally:
        await broker.close()

    assert not lock.exists()


async def test_broker_reclama_lock_de_pid_reusado(tmp_path: pathlib.Path) -> None:
    """PID vivo pero con create_time distinto (PID reciclado por el SO tras morir el
    dueño) → reclamable. Antes, os.kill(pid, 0) lo veía "vivo" y el lock jamás se
    liberaba: deadlock de arranque tras un crash del broker (smoke real PR #350)."""
    state = tmp_path / "state"
    state.mkdir()
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        real_ct = psutil.Process(proc.pid).create_time()
        lock = state / ".portable-main.lock"
        lock.write_text(
            json.dumps({"pid": proc.pid, "session_id": "crashed", "create_time": real_ct - 5000.0}),
            encoding="utf-8",
        )
        broker = VfsExecutionBroker(
            instance_id="portable-main",
            state_dir=state,
            descriptor_hardener=lambda _path: None,
        )
        await broker.start()
        try:
            assert broker.descriptor_path.is_file()
        finally:
            await broker.close()
        assert not lock.exists()
    finally:
        proc.kill()
        proc.wait()


async def test_broker_no_roba_lock_de_owner_vivo(tmp_path: pathlib.Path) -> None:
    """PID vivo y create_time coincidente → el dueño sigue vivo, no se reclama el lock
    (no robar la instancia de otro broker realmente activo)."""
    state = tmp_path / "state"
    state.mkdir()
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        real_ct = psutil.Process(proc.pid).create_time()
        lock = state / ".portable-main.lock"
        lock.write_text(
            json.dumps({"pid": proc.pid, "session_id": "vivo", "create_time": real_ct}),
            encoding="utf-8",
        )
        broker = VfsExecutionBroker(
            instance_id="portable-main",
            state_dir=state,
            descriptor_hardener=lambda _path: None,
        )
        with pytest.raises(VfsBrokerError, match="ya esta poseida"):
            await broker.start()
    finally:
        proc.kill()
        proc.wait()


def _leer_descriptor(broker: VfsExecutionBroker) -> dict[str, Any]:
    """Lee como el bridge: en Windows, leer justo mientras ``os.replace`` reemplaza el archivo da ``PermissionError``.

    El bridge lo tolera (reintenta en su bucle de reconexión); un lector de test hace lo mismo.
    """
    for _intento in range(200):
        try:
            return json.loads(broker.descriptor_path.read_text(encoding="utf-8"))
        except PermissionError:
            time.sleep(0.005)
    raise AssertionError("el descriptor siguió ilegible: no es una colisión transitoria con la renovación")


async def _conectar_bridge(broker: VfsExecutionBroker, *, proveedor: str | None = "job_list_v1", listo: bool = True):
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
            **({"launch_provider": proveedor} if proveedor is not None else {}),
        },
        secret,
    )
    ack = await read_authenticated_message(reader, secret)
    assert ack["type"] == "hello_ack"
    if listo:
        await broker.wait_until_ready(timeout=1)
    return reader, writer, secret


def _job_ngio(challenge: VfsAttestationChallenge, payload: dict[str, str]) -> VfsJob:
    return VfsJob.create(
        instance_id="portable-main",
        profile="Default",
        tool_id="ngio",
        payload=payload,
        timeout_seconds=10,
        expected_fingerprint=challenge.profile_fingerprint,
        mutation_targets=(),
    )


def _job_pandora(tmp_path: pathlib.Path, challenge: VfsAttestationChallenge) -> VfsJob:
    return VfsJob.create(
        instance_id="portable-main",
        profile=challenge.profile,
        tool_id="pandora",
        payload={
            "pandora_exe": str(tmp_path / "Pandora.exe"),
            "exe_sha256": "c" * 64,
            "settings_sha256": "d" * 64,
            "output_path": str(tmp_path / "Pandora_Output"),
            "expected_plugins": ["Skyrim.esm"],
        },
        timeout_seconds=10,
        expected_fingerprint=challenge.profile_fingerprint,
        mutation_targets=(),
    )


@pytest.mark.parametrize("entrada", ["submit", "open_session"])
@pytest.mark.parametrize("proveedor", ["late_assign_v1", "job_list_v1"])
async def test_pandora_no_se_remite_durante_el_apagado(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, entrada: str, proveedor: str
) -> None:
    """Aunque el broker siga listo para el drenado, no publica otra ejecución de Pandora."""
    mo2, data, challenge, _ = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main", state_dir=tmp_path / "state", descriptor_hardener=lambda _p: None
    )
    job = _job_pandora(tmp_path, challenge)
    preparar = AsyncMock(side_effect=AssertionError("Se publicó Pandora durante el apagado"))
    monkeypatch.setattr(broker, "_preparar_y_registrar_job", preparar)
    await broker.start()
    _, writer, _ = await _conectar_bridge(broker, proveedor=proveedor)
    try:
        broker.avisar_cierre_de_sky_claw()
        with pytest.raises(VfsBrokerError, match="No se inicia Pandora") as error:
            await getattr(broker, entrada)(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
        assert job_no_remitido(error.value)
        preparar.assert_not_awaited()
        assert job.job_id not in broker._job_objects
        assert broker.quarantine_reason is None
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


@pytest.mark.parametrize("entrada", ["submit", "open_session"])
@pytest.mark.parametrize("proveedor", ["late_assign_v1", "job_list_v1"])
@pytest.mark.parametrize("cerrar_transporte", [False, True])
async def test_pandora_en_cola_no_se_envia_si_empieza_el_apagado(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, entrada: str, proveedor: str, cerrar_transporte: bool
) -> None:
    """M4. El aviso llega con el trabajo registrado, mientras espera el último lock antes de la escritura."""
    mo2, data, challenge, _ = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        descriptor_hardener=lambda _p: None,
        connected_worker_exit_deadline_seconds=2,
    )
    job = _job_pandora(tmp_path, challenge)
    await broker.start()
    _, writer, _ = await _conectar_bridge(broker, proveedor=proveedor)
    en_cola = asyncio.Event()
    cancelando = asyncio.Event()
    enviar = broker._send_bridge

    async def observar(mensaje, **kwargs):
        if mensaje["type"] == "launch_worker":
            en_cola.set()
        elif mensaje["type"] == "cancel":
            cancelando.set()
        await enviar(mensaje, **kwargs)

    # Si la barrera falla, el doble corta en la escritura sin esperar un proceso que no existe.
    escribir = AsyncMock(side_effect=vfs_broker.VfsBridgeProviderError("se intentó escribir al bridge"))
    monkeypatch.setattr(broker, "_send_bridge", observar)
    monkeypatch.setattr(vfs_broker, "write_authenticated_message", escribir)
    cierre = None
    try:
        async with broker._write_lock:
            pendiente = asyncio.create_task(
                getattr(broker, entrada)(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
            )
            await asyncio.wait_for(en_cola.wait(), timeout=10)
            assert job.job_id in broker._pending_context
            broker.avisar_cierre_de_sky_claw()
            if cerrar_transporte:
                cierre = asyncio.create_task(broker.close())
                await asyncio.wait_for(cancelando.wait(), timeout=5)
        with pytest.raises(VfsBrokerError) as error:
            await pendiente
        if cierre is not None:
            await cierre
        escribir.assert_not_awaited()
        assert "No se inicia Pandora" in str(error.value)
        assert job_no_remitido(error.value)
        assert broker.quarantine_reason is None and not broker._instance_lock.locked()
        assert job.job_id not in broker._pending_context and job.job_id not in broker._worker_exit
        assert not tuple(broker._jobs_dir.glob("*.json"))
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


@pytest.mark.parametrize("proveedor", ["late_assign_v1", "job_list_v1"])
@pytest.mark.parametrize("entrada", ["submit", "open_session"])
@pytest.mark.parametrize("payload", [{}, {"run_id": "a" * 32, "mode": "resume", "flag_sha256": "b" * 64}])
async def test_con_la_atribucion_apagada_ngio_se_rechaza_antes_de_remitir(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, proveedor: str, entrada: str, payload: dict[str, str]
) -> None:
    """El corte de #1246 sigue a una línea: con el interruptor en ``False`` no se publica ni un manifiesto."""
    mo2, data, challenge, _ = _entorno(tmp_path)
    monkeypatch.setattr(vfs_broker, "ATRIBUCION_DE_SKYRIM_VERIFICADA", False)
    broker = VfsExecutionBroker(
        instance_id="portable-main", state_dir=tmp_path / "state", descriptor_hardener=lambda _p: None
    )
    job = _job_ngio(challenge, payload)
    preparar = AsyncMock(side_effect=AssertionError("NGIO sin autoridad B4 llegó a la publicación"))
    monkeypatch.setattr(broker, "_preparar_y_registrar_job", preparar)
    await broker.start()
    _, writer, _ = await _conectar_bridge(broker, proveedor=proveedor)
    try:
        assert broker.admite_ngio is False
        with pytest.raises(VfsBrokerError, match="NGIO.*B4") as error:
            await getattr(broker, entrada)(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
        assert job_no_remitido(error.value)
        preparar.assert_not_awaited()
        assert job.job_id not in broker._job_objects
        assert broker.quarantine_reason is None
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


@pytest.mark.parametrize("proveedor", ["late_assign_v1", "job_list_v1"])
async def test_ngio_se_publica_con_cualquiera_de_los_dos_proveedores(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, proveedor: str
) -> None:
    """MO2 stock (``late_assign_v1``) es el de toda instalación normal: exigir el de laboratorio lo dejaría sin uso."""

    class _PublicadoError(Exception):
        pass

    mo2, data, challenge, _ = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main", state_dir=tmp_path / "state", descriptor_hardener=lambda _p: None
    )
    preparar = AsyncMock(side_effect=_PublicadoError)
    monkeypatch.setattr(broker, "_preparar_y_registrar_job", preparar)
    await broker.start()
    _, writer, _ = await _conectar_bridge(broker, proveedor=proveedor)
    try:
        assert broker.admite_ngio is True
        with pytest.raises(_PublicadoError):
            await broker.open_session(
                _job_ngio(challenge, {}), challenge=challenge, mo2_root=mo2, virtual_data_dir=data
            )
        preparar.assert_awaited_once()
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


@pytest.mark.parametrize(
    ("proveedor", "motivo"),
    [
        ("unconfigured", "sin configurar"),
        ("incompatible", "incompatible"),
        ("altered", "integridad"),
        ("job_list_v2", "capacidad"),
        (None, "capacidad"),
    ],
)
async def test_capacidad_del_proveedor_se_exige_antes_de_admitir(
    tmp_path: pathlib.Path, proveedor: str | None, motivo: str
) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main", state_dir=tmp_path / "state", descriptor_hardener=lambda _p: None
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker, proveedor=proveedor, listo=False)
    try:
        with pytest.raises(VfsBrokerError, match=motivo):
            await broker.wait_until_ready(timeout=1)
        for admitir in (broker.submit, broker.open_session):
            with pytest.raises(VfsBrokerError, match=motivo):
                await admitir(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(read_authenticated_message(reader, secret), timeout=0.05)
        assert not broker._job_objects
        assert not list(broker._jobs_dir.glob("*.json"))
        assert broker.quarantine_reason is None
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def _reportar_como_worker(
    broker: VfsExecutionBroker,
    *,
    job_id: str,
    result: dict[str, object],
    expect_ack: bool = True,
) -> None:
    descriptor = _leer_descriptor(broker)
    secret = base64.urlsafe_b64decode(descriptor["token"])
    reader, writer = await asyncio.open_connection(descriptor["host"], descriptor["port"])
    try:
        await write_authenticated_message(
            writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "hello",
                "role": "worker",
                "supervision_fence": True,  # un worker nuevo declara que espera la supervisión
                "job_object": broker._job_objects.get(job_id),  # y el Job (pedido por el broker) donde se verificó
                "instance_id": "portable-main",
                "session_id": descriptor["session_id"],
                "job_id": job_id,
            },
            secret,
        )
        ack = await read_authenticated_message(reader, secret)
        assert ack["type"] == "hello_ack"
        await write_authenticated_message(
            writer,
            {"protocol_version": VFS_PROTOCOL_VERSION, "type": "job_result", "result": result},
            secret,
        )
        if expect_ack:
            result_ack = await asyncio.wait_for(
                read_authenticated_message(reader, secret),
                timeout=1,
            )
            assert result_ack == {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "job_result_ack",
                "job_id": job_id,
            }
    finally:
        writer.close()
        await writer.wait_closed()


async def _reportar_salida_bridge(
    writer: asyncio.StreamWriter,
    secret: bytes,
    *,
    job_id: str,
    broker: VfsExecutionBroker,
    exit_code: int = 0,
) -> None:
    await write_authenticated_message(
        writer,
        {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "event",
            "event": "worker_exit",
            "job_id": job_id,
            "wait_ok": True,
            "job_empty": True,
            "job_object": broker._job_objects.get(job_id) or broker._quarantined_job_object,
            "exit_code": exit_code,
        },
        secret,
    )


def _resultado(job_id: str, challenge) -> dict[str, object]:
    return {
        "protocol_version": VFS_PROTOCOL_VERSION,
        "job_id": job_id,
        "success": True,
        "message": "",
        "exit_code": 0,
        "stdout": "ok",
        "stderr": "",
        "outputs": [],
        "rollback_state": "not_required",
        "attestation": {
            "profile": "Default",
            "source_mod": challenge.source_mod,
            "relative_path": challenge.relative_path.as_posix(),
            "visible_sha256": challenge.sha256,
            "profile_fingerprint": challenge.profile_fingerprint,
            "grandchild_sha256": challenge.sha256,
        },
        "tool_result": {},
    }


async def test_broker_envia_manifest_sin_executable_arbitrario(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    try:
        pending = asyncio.create_task(
            broker.submit(
                job,
                challenge=challenge,
                mo2_root=mo2,
                virtual_data_dir=data,
            )
        )
        launch = await asyncio.wait_for(read_authenticated_message(reader, secret), timeout=1)
        assert launch["type"] == "launch_worker"
        assert "executable" not in launch
        assert launch["profile"] == "Default"

        manifest = read_worker_manifest(pathlib.Path(str(launch["manifest_path"])), secret=secret)
        assert manifest.job == job
        assert manifest.challenge == challenge

        await _reportar_como_worker(broker, job_id=job.job_id, result=_resultado(job.job_id, challenge))
        await _reportar_salida_bridge(writer, secret, broker=broker, job_id=job.job_id)
        result = await asyncio.wait_for(pending, timeout=1)
        assert result.success is True
        assert result.stdout == "ok"
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_broker_rechaza_resultado_con_attestation_ajena_al_job(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    try:
        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        await read_authenticated_message(reader, secret)
        wrong = _resultado(job.job_id, challenge)
        assert isinstance(wrong["attestation"], dict)
        wrong["attestation"]["profile_fingerprint"] = "a" * 64
        await _reportar_como_worker(
            broker,
            job_id=job.job_id,
            result=wrong,
            expect_ack=False,
        )
        await _reportar_salida_bridge(writer, secret, broker=broker, job_id=job.job_id)

        with pytest.raises(VfsBrokerError, match="attestation"):
            await asyncio.wait_for(pending, timeout=1)
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_manifest_firma_detecta_manipulacion(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    try:
        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        launch = await read_authenticated_message(reader, secret)
        manifest_path = pathlib.Path(str(launch["manifest_path"]))
        raw: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
        raw["manifest"]["job"]["profile"] = "Otro"
        manifest_path.write_text(json.dumps(raw), encoding="utf-8")

        with pytest.raises(VfsManifestError, match="firma"):
            read_worker_manifest(manifest_path, secret=secret)

        await _reportar_como_worker(
            broker,
            job_id=job.job_id,
            result=_resultado(job.job_id, challenge),
        )
        await _reportar_salida_bridge(writer, secret, broker=broker, job_id=job.job_id)
        await pending
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_broker_serializa_dos_jobs_de_la_misma_instancia(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, first = _entorno(tmp_path)
    second = VfsJob.create(
        instance_id="portable-main",
        profile="Default",
        tool_id="health",
        payload={},
        timeout_seconds=10,
        expected_fingerprint=challenge.profile_fingerprint,
        mutation_targets=(),
    )
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    try:
        one = asyncio.create_task(broker.submit(first, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        two = asyncio.create_task(broker.submit(second, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        first_launch = await read_authenticated_message(reader, secret)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(read_authenticated_message(reader, secret), timeout=0.05)
        await _reportar_como_worker(
            broker,
            job_id=str(first_launch["job_id"]),
            result=_resultado(str(first_launch["job_id"]), challenge),
        )
        await _reportar_salida_bridge(writer, secret, broker=broker, job_id=str(first_launch["job_id"]))
        await one
        second_launch = await asyncio.wait_for(read_authenticated_message(reader, secret), timeout=1)
        await _reportar_como_worker(
            broker,
            job_id=str(second_launch["job_id"]),
            result=_resultado(str(second_launch["job_id"]), challenge),
        )
        await _reportar_salida_bridge(writer, secret, broker=broker, job_id=str(second_launch["job_id"]))
        await two
        assert first_launch["job_id"] != second_launch["job_id"]
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_cancelacion_envia_cancel_al_bridge(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    try:
        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        await read_authenticated_message(reader, secret)
        pending.cancel()
        cancel = await asyncio.wait_for(read_authenticated_message(reader, secret), timeout=1)
        assert cancel == {
            "job_id": job.job_id,
            "job_object": broker._job_objects[job.job_id],
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "cancel",
        }
        pending.cancel()
        await asyncio.sleep(0.1)
        assert not pending.done(), "rollback no puede empezar antes de confirmar worker_exit"

        await write_authenticated_message(
            writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "event",
                "event": "worker_exit",
                "job_id": job.job_id,
                "job_empty": True,
                "job_object": broker._job_objects[job.job_id],
                "wait_ok": True,
                "exit_code": 1,
            },
            secret,
        )
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, timeout=1)
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_cancel_completed_exige_token_vigente_del_mismo_job(tmp_path: pathlib.Path) -> None:
    _mo2, _data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(instance_id=job.instance_id, state_dir=tmp_path / "state")
    broker._registrar_job(job, challenge)
    ahora = asyncio.get_running_loop().time()
    mensaje = {
        "protocol_version": VFS_PROTOCOL_VERSION,
        "type": "cancel_completed",
        "job_id": job.job_id,
        "cancel_token": "correcto",
    }
    broker._worker_cancel_tokens[job.job_id] = ("correcto", ahora - 1)
    with pytest.raises(VfsBrokerError, match="cancelación vigente"):
        broker._handle_worker_message(mensaje, expected_job_id=job.job_id)

    broker._worker_cancel_tokens[job.job_id] = ("correcto", ahora + 60)
    for campo, valor in (("cancel_token", "incorrecto"), ("job_id", "ajeno")):
        with pytest.raises(VfsBrokerError, match="cancelación vigente"):
            broker._handle_worker_message({**mensaje, campo: valor}, expected_job_id=job.job_id)
    assert not broker._cooperative_cancellations
    assert broker._handle_worker_message(mensaje, expected_job_id=job.job_id)
    assert broker._cooperative_cancellations == {job.job_id}
    assert job.job_id not in broker._worker_cancel_tokens


async def test_bridge_no_puede_certificar_la_cancelacion_cooperativa(tmp_path: pathlib.Path) -> None:
    _mo2, _data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(instance_id=job.instance_id, state_dir=tmp_path / "state")
    broker._registrar_job(job, challenge)
    broker._worker_cancel_tokens[job.job_id] = ("correcto", asyncio.get_running_loop().time() + 60)
    broker._handle_bridge_message(
        {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "event",
            "event": "worker_exit",
            "job_id": job.job_id,
            "job_object": broker._job_objects[job.job_id],
            "job_empty": True,
            "wait_ok": True,
            "exit_code": 2,
            "cooperative_cancel_confirmed": True,
        }
    )
    assert "cooperative_cancel_confirmed" not in await broker.next_event()
    assert not broker._cooperative_cancellations


@pytest.mark.parametrize("superficie", ["submit", "open_session"])
async def test_timeout_del_launch_con_drain_trabado_espera_prueba_del_mismo_job(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, superficie: str
) -> None:
    mo2, data, challenge, _ = _entorno(tmp_path)
    job = VfsJob.create(
        instance_id="portable-main",
        profile="Default",
        tool_id="health",
        payload={},
        timeout_seconds=0.15,
        expected_fingerprint=challenge.profile_fingerprint,
        mutation_targets=(),
    )
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        descriptor_hardener=lambda _: None,
        connected_worker_exit_deadline_seconds=3,
    )
    await broker.start()
    _, writer, secret = await _conectar_bridge(broker)
    cancel_pedido = asyncio.Event()
    lanzamiento_emitido = asyncio.Event()
    liberar_drain = asyncio.Event()

    async def trabar_drain(message, **_kwargs):
        if message["type"] == "launch_worker":
            lanzamiento_emitido.set()
            await liberar_drain.wait()
        else:
            assert message["type"] == "cancel"
            cancel_pedido.set()

    monkeypatch.setattr(broker, "_send_bridge", trabar_drain)
    lanzar = getattr(broker, superficie)
    pendiente = asyncio.create_task(lanzar(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    try:
        await asyncio.wait_for(lanzamiento_emitido.wait(), timeout=3)
        await asyncio.wait_for(cancel_pedido.wait(), timeout=1.5)
        assert not pendiente.done()
        await _reportar_salida_bridge(writer, secret, job_id=job.job_id, broker=broker, exit_code=1)
        with pytest.raises(VfsJobTimeoutError, match="fase de lanzamiento"):
            await asyncio.wait_for(pendiente, timeout=3)
        assert broker.quarantine_reason is None
    finally:
        liberar_drain.set()
        if not pendiente.done():
            await _reportar_salida_bridge(writer, secret, job_id=job.job_id, broker=broker, exit_code=1)
        await asyncio.gather(pendiente, return_exceptions=True)
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_resultado_ya_resuelto_no_extiende_el_plazo_del_envio(tmp_path: pathlib.Path, monkeypatch) -> None:
    _, _, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(instance_id="portable-main", state_dir=tmp_path / "state")
    loop = asyncio.get_running_loop()
    tiempo = loop.time
    avance = 0.0
    result = loop.create_future()
    terminal = loop.create_future()

    async def envio_tardio(*_args, **_kwargs):
        nonlocal avance
        avance = 2.0
        result.set_result(VfsJobResult.from_dict(_resultado(job.job_id, challenge)))
        terminal.set_result(0)

    monkeypatch.setattr(broker, "_send_bridge", envio_tardio)
    with monkeypatch.context() as reloj:
        reloj.setattr(loop, "time", lambda: tiempo() + avance)
        with pytest.raises(TimeoutError):
            await broker._lanzar_y_esperar_resultado({}, result, terminal, job_id=job.job_id, timeout=1)


async def test_health_fallido_no_entrega_resultado_mientras_falta_el_cierre(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, _job = _entorno(tmp_path)
    job = VfsJob.create(
        instance_id="portable-main",
        profile="Default",
        tool_id="health",
        payload={},
        timeout_seconds=20,
        expected_fingerprint=challenge.profile_fingerprint,
        mutation_targets=(),
    )
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    try:
        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        await read_authenticated_message(reader, secret)
        result = _resultado(job.job_id, challenge)
        result.update(success=False, message="falló el health", exit_code=1)
        await _reportar_como_worker(broker, job_id=job.job_id, result=result)
        assert not pending.done()
        assert broker._instance_lock.locked()
        await _reportar_salida_bridge(writer, secret, job_id=job.job_id, broker=broker, exit_code=1)
        assert not (await asyncio.wait_for(pending, timeout=5)).success
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_timeout_espera_worker_exit_antes_de_propagarse(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, _job = _entorno(tmp_path)
    job = VfsJob.create(
        instance_id="portable-main",
        profile="Default",
        tool_id="health",
        payload={},
        timeout_seconds=0.05,
        expected_fingerprint=challenge.profile_fingerprint,
        mutation_targets=(),
    )
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    try:
        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        await read_authenticated_message(reader, secret)
        cancel = await asyncio.wait_for(read_authenticated_message(reader, secret), timeout=1)
        assert cancel["type"] == "cancel"
        await asyncio.sleep(0.1)
        assert not pending.done()

        await _reportar_salida_bridge(writer, secret, broker=broker, job_id=job.job_id, exit_code=1)
        with pytest.raises(VfsJobTimeoutError):
            await asyncio.wait_for(pending, timeout=1)
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_cancelacion_despues_del_resultado_preserva_confirmacion_terminal(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancelar DESPUÉS de que el resultado ya llegó igual exige worker_exit.

    La cancelación se dispara sobre el desenlace observado —``submit()`` ya
    entró a la segunda fase de ``_await_job_completion`` (resultado resuelto,
    esperando ``worker_exit``)— y no sobre una ventana de reloj. Entre que
    ``_reportar_como_worker`` confirma el ack (el resultado ya está en
    ``result_future``, ``vfs_broker.py:685`` corre antes que el ack) y que la
    task de ``submit()`` avanza hasta parquearse en
    ``_await_exit_or_bridge_loss`` hay varios saltos de scheduler encadenados
    (``wait_for`` → ``shield`` → segundo ``while`` → ``wait``). Un
    ``sleep(0.05)`` asumía que alcanzaban; si no alcanzan, el cancel cae ANTES
    de esa fase y el test deja de probar lo que su nombre promete. Mismo
    invariante que #402/#406/#415/#417.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    try:
        # Instrumentar el método real de producción ANTES de crear la task de
        # submit() (no un doble, y no después): `create_task` no corre el
        # cuerpo hasta el próximo `await` del caller, pero los `await` de acá
        # abajo (leer el launch, reportar el resultado) sí le dan turnos al
        # scheduler — si el patch se instala después de esos `await`, submit()
        # puede haber llamado YA a la versión original y sin parchear, y el
        # probe nunca dispara (se verificó en rojo: cuelga hasta el timeout,
        # exactamente por esta razón). Patchear antes de `create_task` no deja
        # ninguna ventana en la que la llamada pueda escaparle al probe.
        entro_a_esperar_worker_exit = asyncio.Event()
        await_original = broker._await_exit_or_bridge_loss

        async def _instrumentado(
            exit_future: asyncio.Future[int | None],
            deadline: float,
            *,
            job_id: str | None = None,
            bridge_loss_deadline: float | None = None,
        ) -> None:
            entro_a_esperar_worker_exit.set()
            await await_original(
                exit_future,
                deadline,
                job_id=job_id,
                bridge_loss_deadline=bridge_loss_deadline,
            )

        monkeypatch.setattr(broker, "_await_exit_or_bridge_loss", _instrumentado)

        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        await read_authenticated_message(reader, secret)
        await _reportar_como_worker(broker, job_id=job.job_id, result=_resultado(job.job_id, challenge))

        # Esperar el probe Y la task a la vez: si `submit()` termina sin llegar
        # a esa fase (regresión previa), `pending.result()` relanza la causa
        # real en vez de colgar hasta el `--timeout` global.
        espera_fase = asyncio.ensure_future(entro_a_esperar_worker_exit.wait())
        try:
            await asyncio.wait({pending, espera_fase}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            espera_fase.cancel()
            await asyncio.gather(espera_fase, return_exceptions=True)
        if not entro_a_esperar_worker_exit.is_set():
            pending.result()
            raise AssertionError("submit() no llegó a esperar worker_exit tras el resultado")

        pending.cancel()
        cancel = await asyncio.wait_for(read_authenticated_message(reader, secret), timeout=1)
        assert cancel["type"] == "cancel"
        await asyncio.sleep(0.1)
        assert not pending.done()

        # El bridge atendió ese cancel cerrando el Job: informa el código del cierre, no un 0.
        await _reportar_salida_bridge(writer, secret, broker=broker, job_id=job.job_id, exit_code=1)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, timeout=1)
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_worker_exit_sin_resultado_falla_sin_esperar_timeout(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    try:
        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        await read_authenticated_message(reader, secret)
        with caplog.at_level(logging.ERROR, logger="sky_claw.local.mo2.vfs_broker"):
            await write_authenticated_message(
                writer,
                {
                    "protocol_version": VFS_PROTOCOL_VERSION,
                    "type": "event",
                    "event": "worker_exit",
                    "job_id": job.job_id,
                    "job_empty": True,
                    "job_object": broker._job_objects[job.job_id],
                    "wait_ok": True,
                    "exit_code": 70,
                },
                secret,
            )

            with pytest.raises(VfsWorkerDisconnectedError, match="70"):
                await asyncio.wait_for(pending, timeout=1)

        record = next(item for item in caplog.records if getattr(item, "event", "") == "worker_exit")
        assert record.job_id == job.job_id
        assert record.tool == job.tool_id
        assert record.exit_code == 70
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_worker_exit_sin_ack_rechaza_resultado_tardio(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    try:
        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        await read_authenticated_message(reader, secret)
        await _reportar_salida_bridge(writer, secret, broker=broker, job_id=job.job_id)

        with pytest.raises(VfsWorkerDisconnectedError):
            await asyncio.wait_for(pending, timeout=1)
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_bridge_error_de_launch_falla_sin_esperar_timeout(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    try:
        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        await read_authenticated_message(reader, secret)
        await write_authenticated_message(
            writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "event",
                "event": "bridge_error",
                "command": "launch_worker",
                "job_id": job.job_id,
                # Protocolo vigente del bridge (bridge_error_event_for_command): nombra el Job del intento y
                # acredita que el rechazo fue antes del spawn; sólo así se puede fallar sin esperar terminalidad.
                "job_object": broker._job_objects[job.job_id],
                "launch_not_started": True,
                "message": "MO2 rechazó el launch",
            },
            secret,
        )

        with pytest.raises(VfsBrokerError, match="rechazó"):
            await asyncio.wait_for(pending, timeout=1)
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


@pytest.mark.parametrize(
    "campos", [{}, {"launch_not_started": True}, {"job_object": "ajeno"}], ids=["legado", "sin_job", "job_ajeno"]
)
async def test_bridge_error_de_launch_sin_identidad_del_intento_no_acredita_que_no_se_lanzo(
    tmp_path: pathlib.Path, campos: dict[str, object]
) -> None:
    # Un rechazo que no nombra el Job de ESTE intento no prueba que no haya proceso: no se falla al instante.
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
        connected_worker_exit_deadline_seconds=0.5,  # el teardown fail-safe del cierre no alarga el test
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    try:
        await read_authenticated_message(reader, secret)
        await write_authenticated_message(
            writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "event",
                "event": "bridge_error",
                "command": "launch_worker",
                "job_id": job.job_id,
                "message": "MO2 rechazó el launch",
                **campos,
            },
            secret,
        )
        await asyncio.sleep(0.5)
        assert not pending.done()
    finally:
        pending.cancel()
        with contextlib.suppress(BaseException):
            await pending
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_cancelacion_durante_fence_de_error_no_libera_antes_de_worker_exit(tmp_path: pathlib.Path) -> None:
    """Cancelar mientras el bridge está caído no libera antes de worker_exit.

    Se espera el desenlace observado —el broker ya notó la pérdida del
    bridge— y no una ventana de reloj. ``_bridge_lost`` no es un doble: es el
    ``asyncio.Event`` real de producción que ``_handle_connection`` prende en
    su ``finally`` al perder la conexión (``vfs_broker.py:566``), y es
    justamente la precondición que el nombre del test promete: que el fence
    de error corra contra un bridge ya SABIDO muerto, no contra un socket
    recién cerrado que el broker todavía no procesó. Mismo invariante que
    #402/#406/#415/#417.
    """
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    reader, writer, _secret = await _conectar_bridge(broker)
    pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    await read_authenticated_message(reader, _secret)
    writer.close()
    await writer.wait_closed()

    espera_bridge_perdido = asyncio.ensure_future(broker._bridge_lost.wait())
    try:
        await asyncio.wait({pending, espera_bridge_perdido}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        espera_bridge_perdido.cancel()
        await asyncio.gather(espera_bridge_perdido, return_exceptions=True)
    if not broker._bridge_lost.is_set():
        pending.result()
        raise AssertionError("el broker no detectó la pérdida del bridge")

    pending.cancel()
    pending.cancel()
    await asyncio.sleep(0.1)
    assert not pending.done()

    replacement_reader, replacement_writer, replacement_secret = await _conectar_bridge(broker)
    try:
        await _reportar_salida_bridge(
            replacement_writer, replacement_secret, broker=broker, job_id=job.job_id, exit_code=1
        )
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, timeout=1)
    finally:
        replacement_writer.close()
        await replacement_writer.wait_closed()
        del replacement_reader
        await broker.close()


async def test_close_cierra_conexiones_antes_de_esperar_listener(tmp_path: pathlib.Path) -> None:
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    _reader, writer, _secret = await _conectar_bridge(broker)
    servidor_real = broker._server
    assert servidor_real is not None

    class ServidorQueVerificaOrden:
        def close(self) -> None:
            servidor_real.close()

        async def wait_closed(self) -> None:
            bridge_writer = broker._bridge_writer
            assert bridge_writer is None or bridge_writer.is_closing(), (
                "las conexiones deben cerrarse antes de esperar el listener"
            )
            await servidor_real.wait_closed()

    broker._server = ServidorQueVerificaOrden()
    try:
        await broker.close()
    finally:
        writer.close()
        await writer.wait_closed()
        if broker._server is not None:
            broker._server = servidor_real
            await broker.close()


async def test_close_con_job_activo_espera_terminacion_y_resuelve_submit(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    writer: asyncio.StreamWriter | None = None
    closing: asyncio.Task[None] | None = None
    try:
        reader, writer, secret = await _conectar_bridge(broker)
        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        await read_authenticated_message(reader, secret)

        closing = asyncio.create_task(broker.close())
        cancel = await asyncio.wait_for(read_authenticated_message(reader, secret), timeout=1)
        assert cancel["type"] == "cancel"
        await asyncio.sleep(0.1)
        assert not closing.done()
        assert not pending.done()

        await _reportar_salida_bridge(writer, secret, broker=broker, job_id=job.job_id, exit_code=1)
        await asyncio.wait_for(closing, timeout=1)
        with pytest.raises(VfsBrokerError):
            await asyncio.wait_for(pending, timeout=1)
    finally:
        if writer is not None:
            writer.close()
            await writer.wait_closed()
        if closing is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await closing
        if broker._server is not None:
            await broker.close()


async def test_close_cancelado_durante_fence_limpia_antes_de_propagar(tmp_path: pathlib.Path) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    writer: asyncio.StreamWriter | None = None
    pending: asyncio.Task[Any] | None = None
    closing: asyncio.Task[None] | None = None
    try:
        reader, writer, secret = await _conectar_bridge(broker)
        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        await read_authenticated_message(reader, secret)

        closing = asyncio.create_task(broker.close())
        cancel = await asyncio.wait_for(read_authenticated_message(reader, secret), timeout=1)
        assert cancel["type"] == "cancel"

        closing.cancel()
        await asyncio.sleep(0)
        assert not closing.done()

        await _reportar_salida_bridge(writer, secret, broker=broker, job_id=job.job_id, exit_code=1)
        with pytest.raises(asyncio.CancelledError):
            await closing

        assert broker._server is None
        assert not broker.descriptor_path.exists()
        with pytest.raises(VfsBrokerError):
            await asyncio.wait_for(pending, timeout=1)
    finally:
        if writer is not None:
            writer.close()
            await writer.wait_closed()
        if closing is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await closing
        if broker._server is not None:
            await broker.close()
        if pending is not None:
            if not pending.done():
                pending.cancel()
            with contextlib.suppress(asyncio.CancelledError, VfsBrokerError):
                await pending


@pytest.mark.parametrize("superficie", ["submit", "open_session"])
async def test_close_rechaza_admision_anterior_a_un_reinicio(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, superficie: str
) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main", state_dir=tmp_path / "state", descriptor_hardener=lambda _: None
    )
    await broker.start()
    _, writer, _ = await _conectar_bridge(broker)
    manifest_listo = asyncio.Event()
    continuar = asyncio.Event()
    escribir = broker._escribir_manifiesto

    async def escribir_y_esperar(*args):
        manifest = await escribir(*args)
        manifest_listo.set()
        await continuar.wait()
        return manifest

    def no_registrar(*_args):
        pytest.fail("un manifiesto de la instancia cerrada intentó registrar un job tras el reinicio")

    monkeypatch.setattr(broker, "_escribir_manifiesto", escribir_y_esperar)
    monkeypatch.setattr(broker, "_registrar_job", no_registrar)
    admision = getattr(broker, superficie)
    pendiente = asyncio.create_task(admision(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    try:
        await asyncio.wait_for(manifest_listo.wait(), timeout=3)
        cierre = asyncio.create_task(broker.close())
        while not broker._admissions_closed:
            await asyncio.sleep(0)
        continuar.set()
        await cierre
        await broker.start()
        with pytest.raises(VfsBrokerError, match="cerró la admisión"):
            await asyncio.wait_for(pendiente, timeout=3)
        assert not tuple(broker._jobs_dir.glob("*.json"))
    finally:
        continuar.set()
        await asyncio.gather(pendiente, return_exceptions=True)
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_close_retiene_la_guardia_hasta_drenar_el_manifiesto(tmp_path: pathlib.Path, monkeypatch) -> None:
    mo2, data, challenge, job = _entorno(tmp_path)
    state = tmp_path / "state"
    broker = VfsExecutionBroker(instance_id="portable-main", state_dir=state, descriptor_hardener=lambda _: None)
    segundo = VfsExecutionBroker(instance_id="portable-main", state_dir=state, descriptor_hardener=lambda _: None)
    await broker.start()
    assert broker._jobs_dir != segundo._jobs_dir
    assert broker._jobs_root == segundo._jobs_root
    _, writer, _ = await _conectar_bridge(broker)
    publicando = asyncio.Event()
    continuar = asyncio.Event()
    publicar = broker._escribir_manifiesto

    async def publicar_tarde(*args):
        publicando.set()
        await continuar.wait()
        return await publicar(*args)

    monkeypatch.setattr(broker, "_escribir_manifiesto", publicar_tarde)
    admision = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    await asyncio.wait_for(publicando.wait(), timeout=3)
    cierre = asyncio.create_task(broker.close())
    try:
        terminadas, _ = await asyncio.wait({cierre}, timeout=0.25)
        assert not terminadas
        with pytest.raises(VfsBrokerError, match="poseida"):
            await segundo.start()
    finally:
        continuar.set()
        await asyncio.gather(admision, cierre, return_exceptions=True)
        writer.close()
        await writer.wait_closed()
        await segundo.close()
    with pytest.raises(VfsBrokerError, match="cerró la admisión"):
        await admision
    await segundo.start()
    await segundo.close()


@pytest.mark.parametrize("superficie", ["submit", "open_session"])
async def test_cancelar_publicacion_drena_el_hilo_y_recolecta_el_manifiesto(tmp_path, monkeypatch, superficie):
    from sky_claw.local.mo2 import vfs_broker

    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main", state_dir=tmp_path / "state", descriptor_hardener=lambda _: None
    )
    await broker.start()
    _, writer, _ = await _conectar_bridge(broker)
    loop = asyncio.get_running_loop()
    publicando = asyncio.Event()
    publicar = vfs_broker.write_worker_manifest
    continuar = threading.Event()

    def publicar_tarde(*args, **kwargs):
        loop.call_soon_threadsafe(publicando.set)
        assert continuar.wait(5)
        publicar(*args, **kwargs)

    monkeypatch.setattr(vfs_broker, "write_worker_manifest", publicar_tarde)
    admitir = getattr(broker, superficie)
    admision = asyncio.create_task(admitir(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
    try:
        await asyncio.wait_for(publicando.wait(), timeout=3)
        admision.cancel()
        terminadas, _ = await asyncio.wait({admision}, timeout=0.05)
        assert not terminadas
        continuar.set()
        with pytest.raises(asyncio.CancelledError):
            await admision
        assert not list(broker._jobs_dir.glob("*.json"))
        assert not broker._job_objects
    finally:
        continuar.set()
        await asyncio.gather(admision, return_exceptions=True)
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_close_concurrente_es_idempotente(tmp_path: pathlib.Path) -> None:
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()

    await asyncio.gather(broker.close(), broker.close())

    assert not broker.descriptor_path.exists()


async def test_fence_se_rompe_si_el_bridge_no_reconecta(tmp_path: pathlib.Path) -> None:
    """Perder el socket vence con veto de rollback; no demuestra que MO2 murió."""
    from sky_claw.app.db.rollback_veto import exception_forbids_rollback

    mo2, data, challenge, _job = _entorno(tmp_path)
    job = VfsJob.create(
        instance_id="portable-main",
        profile="Default",
        tool_id="health",
        payload={},
        timeout_seconds=0.1,
        expected_fingerprint=challenge.profile_fingerprint,
        mutation_targets=(),
    )
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
        fence_grace_seconds=0.2,
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    try:
        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        await asyncio.wait_for(read_authenticated_message(reader, secret), timeout=1)
        # Se pierde el socket sin confirmar salida del proceso ni del Job.
        writer.close()
        await writer.wait_closed()
        with pytest.raises(VfsJobTimeoutError) as captured:
            await asyncio.wait_for(pending, timeout=3)
        assert exception_forbids_rollback(captured.value)
        assert broker.quarantine_reason is not None
    finally:
        await broker.close()


async def test_resultado_sobrevive_desconexion_transitoria_del_bridge(tmp_path: pathlib.Path) -> None:
    """F-2: una caída transitoria del socket del bridge no debe descartar un
    resultado válido que el worker entrega por su propio socket."""
    mo2, data, challenge, job = _entorno(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
        fence_grace_seconds=5.0,
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    try:
        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        await asyncio.wait_for(read_authenticated_message(reader, secret), timeout=1)
        # Caída transitoria del bridge ANTES de que llegue el resultado.
        writer.close()
        await writer.wait_closed()
        await asyncio.sleep(0.2)  # el broker procesa la desconexión
        # El worker sigue vivo y entrega su resultado por su propio socket.
        await _reportar_como_worker(broker, job_id=job.job_id, result=_resultado(job.job_id, challenge))
        # El bridge reconecta (misma sesión) y confirma worker_exit.
        reader2, writer2, secret2 = await _conectar_bridge(broker)
        try:
            await _reportar_salida_bridge(writer2, secret2, broker=broker, job_id=job.job_id)
            result = await asyncio.wait_for(pending, timeout=3)
            assert result.success is True
        finally:
            writer2.close()
            await writer2.wait_closed()
    finally:
        await broker.close()


async def test_eventos_no_crecen_sin_limite(tmp_path: pathlib.Path) -> None:
    """F-3: la cola de eventos de lifecycle está acotada (sin consumidor en
    producción no puede crecer indefinidamente)."""
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    for i in range(5000):
        broker._emit_event(
            {"protocol_version": VFS_PROTOCOL_VERSION, "type": "event", "event": "worker_exit", "seq": i}
        )
    maxsize = broker._events.maxsize
    assert maxsize > 0
    assert broker._events.qsize() <= maxsize
    last: dict[str, Any] | None = None
    while not broker._events.empty():
        last = broker._events.get_nowait()
    assert last is not None and last["seq"] == 4999


# --- Atribución de fase del timeout del job -------------------------------------------------------------------------
# En el rig real un job que no entrega resultado a tiempo se reportaba igual (``excedió Ns``) tanto si el bridge nunca
# confirmó el lanzamiento, como si el worker no llegó a conectarse (arranque lento del ejecutable), como si ya estaba
# trabajando. El broker guarda los hitos del job y el timeout dice en cuál se quedó.


async def _provocar_timeout(
    tmp_path: pathlib.Path,
    *,
    enviar_launch_ack: bool,
    conectar_worker: bool,
    conectar_worker_tras_el_cancel: bool = False,
) -> tuple[VfsJobTimeoutError, VfsExecutionBroker]:
    mo2, data, challenge, _job = _entorno(tmp_path)
    job = VfsJob.create(
        instance_id="portable-main",
        profile="Default",
        tool_id="health",
        payload={},
        timeout_seconds=0.3,
        expected_fingerprint=challenge.profile_fingerprint,
        mutation_targets=(),
    )
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    reader, writer, secret = await _conectar_bridge(broker)
    worker_writer: asyncio.StreamWriter | None = None
    try:
        pending = asyncio.create_task(broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=data))
        launch = await asyncio.wait_for(read_authenticated_message(reader, secret), timeout=1)
        assert launch["type"] == "launch_worker"
        if enviar_launch_ack:
            await write_authenticated_message(
                writer,
                {
                    "protocol_version": VFS_PROTOCOL_VERSION,
                    "type": "launch_ack",
                    "job_id": job.job_id,
                    "job_object": launch["job_object"],
                    "containment": "job_list_v1",
                },
                secret,
            )

        async def _hello_del_worker() -> asyncio.StreamWriter:
            descriptor = _leer_descriptor(broker)
            w_reader, w_writer = await asyncio.open_connection(descriptor["host"], descriptor["port"])
            await write_authenticated_message(
                w_writer,
                {
                    "protocol_version": VFS_PROTOCOL_VERSION,
                    "type": "hello",
                    "role": "worker",
                    "supervision_fence": True,
                    "job_object": launch["job_object"],
                    "instance_id": "portable-main",
                    "session_id": descriptor["session_id"],
                    "job_id": job.job_id,
                },
                base64.urlsafe_b64decode(descriptor["token"]),
            )
            ack = await read_authenticated_message(w_reader, base64.urlsafe_b64decode(descriptor["token"]))
            assert ack["type"] == "hello_ack"
            return w_writer

        if conectar_worker:
            worker_writer = await _hello_del_worker()
        cancel = await asyncio.wait_for(read_authenticated_message(reader, secret), timeout=2)
        assert cancel["type"] == "cancel"
        if conectar_worker_tras_el_cancel:
            # El plazo ya venció y el broker espera el cierre: un worker lento que recién ahora se conecta NO cambia
            # la fase en la que el job se quedó.
            worker_writer = await _hello_del_worker()
        await _reportar_salida_bridge(writer, secret, job_id=job.job_id, broker=broker, exit_code=1)
        with pytest.raises(VfsJobTimeoutError) as excinfo:
            await asyncio.wait_for(pending, timeout=2)
        return excinfo.value, broker
    finally:
        if worker_writer is not None:
            worker_writer.close()
            await worker_writer.wait_closed()
        writer.close()
        await writer.wait_closed()
        await broker.close()


async def test_timeout_sin_launch_ack_informa_la_fase_de_lanzamiento(tmp_path: pathlib.Path) -> None:
    error, _broker = await _provocar_timeout(tmp_path, enviar_launch_ack=False, conectar_worker=False)

    assert error.fase == "lanzamiento"
    assert "fase de lanzamiento" in str(error)
    assert "launch_ack" not in error.hitos


async def test_timeout_con_ack_y_sin_hello_informa_la_fase_de_arranque(tmp_path: pathlib.Path) -> None:
    error, _broker = await _provocar_timeout(tmp_path, enviar_launch_ack=True, conectar_worker=False)

    assert error.fase == "arranque"
    assert "fase de arranque" in str(error)
    assert "launch_ack" in error.hitos
    assert "worker_hello" not in error.hitos


async def test_timeout_con_hello_y_sin_resultado_informa_la_fase_de_ejecucion(tmp_path: pathlib.Path) -> None:
    error, _broker = await _provocar_timeout(tmp_path, enviar_launch_ack=True, conectar_worker=True)

    assert error.fase == "ejecucion"
    assert {"launch_ack", "worker_hello"} <= set(error.hitos)
    assert "job_result" not in error.hitos


async def test_un_hello_que_llega_durante_el_cierre_no_cambia_la_fase_del_timeout(tmp_path: pathlib.Path) -> None:
    """La fase se fotografía cuando vence el plazo, ANTES de esperar el cierre del worker.

    Un worker lento que se conecta mientras el broker espera el ``worker_exit`` no estaba trabajando al vencer el plazo:
    reportar ``ejecucion`` (y un ``worker_hello`` posterior al plazo) borraría justo la distinción que este
    diagnóstico existe para hacer en los arranques lentos.
    """
    error, _broker = await _provocar_timeout(
        tmp_path, enviar_launch_ack=True, conectar_worker=False, conectar_worker_tras_el_cancel=True
    )

    assert error.fase == "arranque"
    assert "fase de arranque" in str(error)
    assert "launch_ack" in error.hitos
    assert "worker_hello" not in error.hitos


async def test_el_timeout_conserva_el_prefijo_y_los_hitos_se_limpian_con_el_job(tmp_path: pathlib.Path) -> None:
    error, broker = await _provocar_timeout(tmp_path, enviar_launch_ack=True, conectar_worker=True)

    assert str(error).startswith("job ")
    assert " excedió 0,3s" in str(error).replace(".", ",") or " excedió 0.3s" in str(error)
    assert broker._hitos == {}


def _funciones_del_broker_con_llamadas() -> dict[str, list[ast.Call]]:
    ruta = pathlib.Path(sys.modules[VfsExecutionBroker.__module__].__file__ or "")
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    por_funcion: dict[str, list[ast.Call]] = {}
    for nodo in ast.walk(arbol):
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            por_funcion[nodo.name] = [n for n in ast.walk(nodo) if isinstance(n, ast.Call)]
    return por_funcion


def _es_llamada(nodo: ast.Call, *, nombre: str) -> bool:
    destino = nodo.func
    return (isinstance(destino, ast.Name) and destino.id == nombre) or (
        isinstance(destino, ast.Attribute) and destino.attr == nombre
    )


def test_todo_timeout_del_job_se_construye_con_sus_hitos() -> None:
    """Hay DOS superficies que esperan el resultado (``submit`` y la sesión): las dos deben informar la fase."""
    funciones = _funciones_del_broker_con_llamadas()

    constructores = {
        n for n, llamadas in funciones.items() if any(_es_llamada(c, nombre="VfsJobTimeoutError") for c in llamadas)
    }
    usuarios = {
        n for n, llamadas in funciones.items() if any(_es_llamada(c, nombre="_error_de_timeout") for c in llamadas)
    }

    assert constructores == {"_error_de_timeout"}
    assert len(usuarios) == 2


def test_la_fase_se_fotografia_antes_de_esperar_el_cierre_en_las_dos_superficies() -> None:
    """``submit`` y la sesión: la foto de los hitos precede al ``_send_cancel`` y éste al error que la usa.

    Enumera los manejadores ``except TimeoutError`` que construyen el timeout del job (no muestrea uno): un tercer sitio
    que espere el cierre antes de fotografiar vuelve a falsear la fase con los hitos que llegan durante el cierre.
    """
    ruta = pathlib.Path(sys.modules[VfsExecutionBroker.__module__].__file__ or "")
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))

    def _lineas(raiz: ast.AST, nombre: str) -> list[int]:
        return sorted(n.lineno for n in ast.walk(raiz) if isinstance(n, ast.Call) and _es_llamada(n, nombre=nombre))

    manejadores = [
        (funcion.name, nodo)
        for funcion in ast.walk(arbol)
        if isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef))
        for nodo in ast.walk(funcion)
        if isinstance(nodo, ast.ExceptHandler)
        and isinstance(nodo.type, ast.Name)
        and nodo.type.id == "TimeoutError"
        and _lineas(nodo, "_error_de_timeout")
    ]

    assert sorted(nombre for nombre, _ in manejadores) == ["_conducir_sesion", "submit"]
    for nombre, manejador in manejadores:
        foto = _lineas(manejador, "_instantanea_de_hitos")
        cierre = _lineas(manejador, "_send_cancel")
        error = _lineas(manejador, "_error_de_timeout")
        assert len(foto) == 1 and len(cierre) == 1 and len(error) == 1, nombre
        assert foto[0] < cierre[0] < error[0], nombre


def test_toda_limpieza_de_job_borra_tambien_sus_hitos() -> None:
    """La limpieza del registro existe en dos funciones hermanas: si una olvida los hitos, quedan colgados."""
    funciones = _funciones_del_broker_con_llamadas()

    def _llama_pop(nombre_atributo: str) -> set[str]:
        resultado: set[str] = set()
        for nombre, llamadas in funciones.items():
            for c in llamadas:
                if (
                    isinstance(c.func, ast.Attribute)
                    and c.func.attr == "pop"
                    and isinstance(c.func.value, ast.Attribute)
                    and c.func.value.attr == nombre_atributo
                ):
                    resultado.add(nombre)
        return resultado

    limpiezas = _llama_pop("_job_objects")
    assert len(limpiezas) == 2
    assert limpiezas == _llama_pop("_hitos")


# ==============================================================================
# F1: el descriptor no vence mientras el broker vive
# ==============================================================================
#
# El broker vive toda la sesión de la app (``AppContext``) y el descriptor se escribía UNA vez con 24 h de vida. Pasado
# ese plazo el bridge no podía reconectar (y traer el ``worker_exit`` que libera una cuarentena) y tampoco arrancaba un
# worker nuevo: los dos rechazan un descriptor vencido. La renovación vive en ``start()``/``close()`` del broker, así que
# todo constructor del broker participa por construcción.


def _broker_que_renueva(tmp_path: pathlib.Path, intervalo: float, **kwargs: Any) -> VfsExecutionBroker:
    return VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=kwargs.pop("descriptor_hardener", lambda _path: None),
        descriptor_renewal_seconds=intervalo,
        **kwargs,
    )


async def _hasta_que_se_renueve(broker: VfsExecutionBroker, vencimiento_previo: float) -> dict[str, Any]:
    limite = asyncio.get_running_loop().time() + 3.0
    while asyncio.get_running_loop().time() < limite:
        actual = _leer_descriptor(broker)
        if actual["expires_at"] > vencimiento_previo:
            return actual
        await asyncio.sleep(0.02)
    raise AssertionError("el descriptor no se renovó a tiempo")


def _renovaciones_vivas() -> list[str]:
    return [
        tarea.get_name()
        for tarea in asyncio.all_tasks()
        if tarea.get_name().startswith("vfs-descriptor-renewal-") and not tarea.done()
    ]


def test_f1_los_plazos_del_descriptor_estan_congelados() -> None:
    """Renovar cada hora un descriptor de 24 h deja siempre ~23 h de margen y 23 reintentos ante un fallo."""
    from sky_claw.local.mo2 import vfs_broker as modulo

    assert modulo._DESCRIPTOR_TTL_SECONDS == 24 * 60 * 60
    assert modulo._DESCRIPTOR_RENEWAL_SECONDS == 60 * 60


async def test_f1_el_descriptor_se_renueva_sin_cambiar_su_identidad(tmp_path: pathlib.Path) -> None:
    # Arrange
    broker = _broker_que_renueva(tmp_path, 0.05)
    await broker.start()
    writer: asyncio.StreamWriter | None = None
    try:
        inicial = _leer_descriptor(broker)

        # Act
        renovado = await _hasta_que_se_renueve(broker, inicial["expires_at"])

        # Assert: solo cambia el vencimiento; un bridge conecta con el descriptor renovado.
        assert {k: v for k, v in renovado.items() if k != "expires_at"} == {
            k: v for k, v in inicial.items() if k != "expires_at"
        }
        _reader, writer, _secret = await _conectar_bridge(broker)
    finally:
        if writer is not None:
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()
        await broker.close()


async def test_f1_tras_close_el_descriptor_no_reaparece(tmp_path: pathlib.Path) -> None:
    # Arrange: una renovación muy frecuente, para que una escritura en vuelo pueda cruzarse con el cierre.
    broker = _broker_que_renueva(tmp_path, 0.01)
    await broker.start()
    await asyncio.sleep(0.1)

    # Act
    await broker.close()
    await asyncio.sleep(0.2)

    # Assert: la renovación se detuvo ANTES de borrar el descriptor y no lo resucita.
    assert not broker.descriptor_path.exists()
    assert _renovaciones_vivas() == []


async def test_f1_un_fallo_al_renovar_no_tumba_al_broker_y_se_reintenta(tmp_path: pathlib.Path) -> None:
    # Arrange: el endurecimiento del temporal falla durante un rato (una ACL rota, un antivirus).
    fallo = {"activo": False, "veces": 0}

    def endurecer(path: pathlib.Path) -> None:
        if fallo["activo"] and path.name.endswith(".tmp"):
            fallo["veces"] += 1
            raise OSError("ACL simulada que no se pudo aplicar")

    broker = _broker_que_renueva(tmp_path, 0.05, descriptor_hardener=endurecer)
    await broker.start()
    try:
        inicial = _leer_descriptor(broker)

        # Act
        fallo["activo"] = True
        limite = asyncio.get_running_loop().time() + 3.0
        while fallo["veces"] < 2 and asyncio.get_running_loop().time() < limite:
            await asyncio.sleep(0.02)
        fallo["activo"] = False
        renovado = await _hasta_que_se_renueve(broker, inicial["expires_at"])

        # Assert: falló al menos dos veces, siguió intentando y no dejó temporales.
        assert fallo["veces"] >= 2
        assert renovado["session_id"] == inicial["session_id"]
        assert _renovaciones_vivas() != []
        assert not list((tmp_path / "state").glob(".*.tmp"))
    finally:
        await broker.close()


@pytest.mark.parametrize("intervalo", [0, -1.0, float("inf"), float("nan"), 24 * 60 * 60, 24 * 60 * 60 + 1])
def test_f1_la_renovacion_debe_ser_positiva_finita_y_menor_que_la_vida_del_descriptor(
    tmp_path: pathlib.Path, intervalo: float
) -> None:
    # Act / Assert: un intervalo absurdo dejaría vencer el descriptor (o lo reescribiría sin pausa) sin que nadie se entere.
    with pytest.raises(VfsBrokerError):
        _broker_que_renueva(tmp_path, intervalo)


def _funciones_que_leen_el_descriptor(arbol: ast.AST) -> list[str]:
    """Funciones que hacen ``<algo>.descriptor_path.read_text(...)``, en orden de aparición (con repetidos)."""
    nombres: list[str] = []
    for funcion in ast.walk(arbol):
        if not isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for nodo in ast.walk(funcion):
            if (
                isinstance(nodo, ast.Attribute)
                and nodo.attr == "read_text"
                and isinstance(nodo.value, ast.Attribute)
                and nodo.value.attr == "descriptor_path"
            ):
                nombres.append(funcion.name)
    return nombres


def test_f1_con_renovacion_rapida_el_descriptor_solo_se_lee_reintentando() -> None:
    """Un lector de test que choca con el ``os.replace`` de la renovación da ``PermissionError`` en Windows (flaky).

    La familia se detecta por propiedad, no por lista: todo archivo de ``tests/`` que active la renovación rápida
    (``descriptor_renewal_seconds``) lee el descriptor solo desde ``_leer_descriptor``, que reintenta como el bridge.
    Un lector directo nuevo, o un archivo nuevo que active la renovación sin el helper, rompe el ancla.
    """
    raiz = pathlib.Path(__file__).parent
    familia = sorted(p.name for p in raiz.glob("test_*.py") if "descriptor_renewal_seconds" in p.read_text("utf-8"))
    assert familia == ["test_vfs_broker.py", "test_vfs_teardown_deadline.py"]
    for nombre in familia:
        lectores = set(_funciones_que_leen_el_descriptor(ast.parse((raiz / nombre).read_text(encoding="utf-8"))))
        assert lectores == {"_leer_descriptor"}, nombre


def test_c4_los_plazos_del_teardown_estan_congelados_y_el_broker_de_produccion_usa_el_de_90s(
    tmp_path: pathlib.Path,
) -> None:
    """Condición 4 del HOLD (política de teardown), decidida por el propietario el 2026-11-21.

    En el rig real la cola entre ``job_result`` y ``worker_exit`` (Job vacío) fue de 0,45-0,70 s en lo normal, con colas
    ocasionales de 35 s (R0 ronda 7, serie de control: corrida 23) y 43 s (identidad del Job, corrida 8). Con 30 s esas
    colas caían en cuarentena con el worker ya terminado. 90 s cubre las colas medidas con más de 2x de margen y conserva
    el fail-closed: pasado el plazo, sigue habiendo cuarentena y ``VfsTeardownDeadlineError``. Los plazos vecinos son
    otros mecanismos y no cambian: la gracia por pérdida del bridge espera una RECONEXIÓN (F1) y el pedido de cierre
    tras el resultado es lo que dispara el cierre del Job.
    """
    from sky_claw.local.mo2 import vfs_broker as modulo

    assert modulo._CONNECTED_WORKER_EXIT_DEADLINE_SECONDS == 90.0
    assert modulo._BRIDGE_LOSS_FENCE_GRACE_SECONDS == 30.0
    assert modulo._POST_RESULT_CANCEL_GRACE_SECONDS == 5.0
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    assert broker._connected_worker_exit_deadline == 90.0


# ---------------------------------------------------------------------------
# P2 (rig 2026-12-07): el bridge instalado busca el descriptor bajo OTRO perfil de usuario
# ---------------------------------------------------------------------------
#
# El instalador fija ``descriptor_path`` en ``bridge_config.json`` con el HOME del que instaló (``Path.home()``, que en
# Windows es ``USERPROFILE``); el broker lo publica bajo el HOME del que corre. Si el perfil cambió entre instalar y
# correr, el bridge nunca encuentra el descriptor y todo terminaba en "MO2 bridge no se conectó al broker" sin motivo.

_MOTIVO_DE_OTRO_PERFIL = "USERPROFILE"


def _mo2_con_bridge_config(tmp_path: pathlib.Path, contenido: str | None) -> pathlib.Path:
    """Una instancia MO2 cuyo ``plugins/skyclaw_bridge/bridge_config.json`` tiene *contenido* (``None`` = sin bridge)."""
    mo2 = tmp_path / "MO2"
    bridge = mo2 / "plugins" / "skyclaw_bridge"
    bridge.mkdir(parents=True)
    (mo2 / "ModOrganizer.exe").write_bytes(b"mo2")
    if contenido is not None:
        (bridge / "bridge_config.json").write_text(contenido, encoding="utf-8")
    return mo2


def _broker_de_la_instancia(tmp_path: pathlib.Path, mo2: pathlib.Path, home: pathlib.Path) -> VfsExecutionBroker:
    """El broker como lo arma producción: descriptor bajo ``<home>/.sky_claw/vfs_bridge/<instancia>``."""
    return VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=home / ".sky_claw" / "vfs_bridge" / "portable-main",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
        mo2_root=mo2,
    )


async def test_si_el_bridge_instalado_busca_el_descriptor_bajo_otro_perfil_la_espera_dice_por_que_y_como_arreglarlo(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    from sky_claw.local.mo2 import vfs_broker as modulo

    otro_perfil = (
        tmp_path / "Users" / "Instalador" / ".sky_claw" / "vfs_bridge" / "portable-main" / "portable-main.json"
    )
    mo2 = _mo2_con_bridge_config(tmp_path, json.dumps({"descriptor_path": str(otro_perfil)}))
    broker = _broker_de_la_instancia(tmp_path, mo2, home=tmp_path / "Users" / "Operador")

    with caplog.at_level(logging.WARNING, logger=modulo.logger.name):
        await broker.start()
    try:
        with pytest.raises(VfsBrokerError) as error:
            await broker.wait_until_ready(timeout=0.01)
    finally:
        await broker.close()

    mensaje = str(error.value)
    assert "no se conectó" in mensaje
    assert _MOTIVO_DE_OTRO_PERFIL in mensaje and "install-vfs-bridge" in mensaje and "reabr" in mensaje
    # Como el caso del digest: las rutas (con el nombre de usuario) van al log del operador, no al mensaje.
    assert "Instalador" not in mensaje and "Operador" not in mensaje
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert str(otro_perfil) in log and str(broker.descriptor_path) in log


async def test_si_el_descriptor_del_bridge_instalado_es_el_del_broker_no_hay_motivo(tmp_path: pathlib.Path) -> None:
    home = tmp_path / "Users" / "Operador"
    mo2 = _mo2_con_bridge_config(tmp_path, None)
    broker = _broker_de_la_instancia(tmp_path, mo2, home=home)
    (mo2 / "plugins" / "skyclaw_bridge" / "bridge_config.json").write_text(
        json.dumps({"descriptor_path": str(broker.descriptor_path)}), encoding="utf-8"
    )

    await broker.start()
    try:
        with pytest.raises(VfsBrokerError) as error:
            await broker.wait_until_ready(timeout=0.01)
    finally:
        await broker.close()

    assert _MOTIVO_DE_OTRO_PERFIL not in str(error.value)


@pytest.mark.parametrize(
    "contenido",
    [
        None,
        "{no es json",
        "[]",
        json.dumps({}),
        json.dumps({"descriptor_path": ""}),
        json.dumps({"descriptor_path": 7}),
    ],
    ids=["sin_bridge", "json_roto", "no_es_objeto", "sin_clave", "vacio", "no_es_str"],
)
async def test_sin_bridge_instalado_o_con_config_ilegible_el_broker_arranca_y_no_inventa_motivo(
    tmp_path: pathlib.Path, contenido: str | None
) -> None:
    """Es un diagnóstico, no un gate: una config que no se puede comparar no bloquea el arranque ni acusa al perfil."""
    mo2 = _mo2_con_bridge_config(tmp_path, contenido)
    broker = _broker_de_la_instancia(tmp_path, mo2, home=tmp_path / "Users" / "Operador")

    await broker.start()
    try:
        assert broker.descriptor_path.is_file()
        with pytest.raises(VfsBrokerError) as error:
            await broker.wait_until_ready(timeout=0.01)
    finally:
        await broker.close()

    assert _MOTIVO_DE_OTRO_PERFIL not in str(error.value)


@pytest.mark.parametrize("falla", ["json_roto", "sin_permiso"])
async def test_una_config_del_bridge_ilegible_da_un_motivo_accionable_sin_acusar_al_perfil(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, falla: str
) -> None:
    """Config presente pero ilegible (JSON roto, o endurecida por OTRA cuenta): la espera dice qué hacer.

    Antes terminaba en un «no se conectó» mudo. El motivo nombra el archivo y la reinstalación, no
    acusa al perfil (no se pudo comparar nada) y no lleva rutas (llevan el nombre de usuario).
    """
    mo2 = _mo2_con_bridge_config(tmp_path, "{no es json" if falla == "json_roto" else json.dumps({}))
    if falla == "sin_permiso":
        leer_original = pathlib.Path.read_text

        def leer(self: pathlib.Path, *args: object, **kwargs: object) -> str:
            if self.name == "bridge_config.json":
                raise PermissionError("acceso denegado")
            return leer_original(self, *args, **kwargs)

        monkeypatch.setattr(pathlib.Path, "read_text", leer)
    broker = _broker_de_la_instancia(tmp_path, mo2, home=tmp_path / "Users" / "Operador")

    await broker.start()
    try:
        with pytest.raises(VfsBrokerError) as error:
            await broker.wait_until_ready(timeout=0.01)
    finally:
        await broker.close()

    mensaje = str(error.value)
    assert "bridge_config.json" in mensaje and "install-vfs-bridge" in mensaje
    assert _MOTIVO_DE_OTRO_PERFIL not in mensaje
    assert str(tmp_path) not in mensaje


@pytest.mark.parametrize("mismo_perfil", [True, False], ids=["mismo_perfil", "perfil_distinto"])
async def test_el_instalador_y_el_broker_comparten_el_contrato_del_descriptor(
    tmp_path: pathlib.Path, mismo_perfil: bool
) -> None:
    """Contrato de punta a punta con el instalador REAL: dónde deja ``bridge_config.json`` y bajo qué clave."""
    from sky_claw.local.mo2.bridge_installer import MO2BridgeInstaller

    mo2 = tmp_path / "MO2"
    (mo2 / "plugins").mkdir(parents=True)
    (mo2 / "ModOrganizer.exe").write_bytes(b"mo2")
    worker = tmp_path / "SkyClawApp.exe"
    worker.write_bytes(b"worker")
    home_del_instalador = tmp_path / "Users" / "Operador"
    home_del_broker = home_del_instalador if mismo_perfil else tmp_path / "Users" / "OtraCuenta"
    MO2BridgeInstaller(hardener=lambda _path: None).install(
        mo2_root=mo2,
        worker_executable=worker,
        worker_prefix=("--vfs-worker",),
        descriptor_path=home_del_instalador / ".sky_claw" / "vfs_bridge" / "portable-main" / "portable-main.json",
        instance_id="portable-main",
    )
    broker = _broker_de_la_instancia(tmp_path, mo2, home=home_del_broker)

    await broker.start()
    try:
        with pytest.raises(VfsBrokerError) as error:
            await broker.wait_until_ready(timeout=0.01)
    finally:
        await broker.close()

    assert (_MOTIVO_DE_OTRO_PERFIL in str(error.value)) is not mismo_perfil


#: Sitios de producción que construyen el broker. Un sitio nuevo rompe la igualdad hasta que se decide si pasa
#: ``mo2_root`` (sin él, el broker no puede comparar el descriptor del bridge instalado y vuelve el "no se conectó" mudo).
_SITIOS_QUE_CONSTRUYEN_EL_BROKER = {
    "sky_claw/__main__.py",
    "sky_claw/app_context.py",
    # Laboratorio WB315 (RC6): instancia MO2 portátil propia de la corrida.
    "sky_claw/local/mo2/wb315_candidate_lab.py",
    # --sesion reserva el broker de la instancia indicada sin iniciar el worker.
    "sky_claw/local/mo2/wb315_externo.py",
}


def test_todo_sitio_de_produccion_que_construye_el_broker_le_pasa_mo2_root() -> None:
    raiz = pathlib.Path(__file__).resolve().parents[1]
    sitios: dict[str, list[bool]] = {}
    for ruta in sorted((raiz / "sky_claw").rglob("*.py")):
        arbol = ast.parse(ruta.read_text(encoding="utf-8"), filename=str(ruta))
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Call):
                continue
            nombre = nodo.func.attr if isinstance(nodo.func, ast.Attribute) else getattr(nodo.func, "id", None)
            if nombre == "VfsExecutionBroker":
                relativa = ruta.relative_to(raiz).as_posix()
                sitios.setdefault(relativa, []).append(any(kw.arg == "mo2_root" for kw in nodo.keywords))

    assert set(sitios) == _SITIOS_QUE_CONSTRUYEN_EL_BROKER
    assert all(all(pasa) for pasa in sitios.values()), f"sitios sin mo2_root: {sitios}"


async def test_si_el_bridge_instalado_es_de_otra_instancia_el_motivo_no_culpa_al_perfil(
    tmp_path: pathlib.Path,
) -> None:
    """Mismo perfil pero otro ``<instancia>.json``: el bridge se instaló con otro ``--mo2-root``. Culpar al USERPROFILE
    mandaría al operador a cambiar de cuenta sin arreglar nada."""
    home = tmp_path / "Users" / "Operador"
    otra_instancia = home / ".sky_claw" / "vfs_bridge" / "mo2-otra" / "mo2-otra.json"
    mo2 = _mo2_con_bridge_config(tmp_path, json.dumps({"descriptor_path": str(otra_instancia)}))
    broker = _broker_de_la_instancia(tmp_path, mo2, home=home)

    await broker.start()
    try:
        with pytest.raises(VfsBrokerError) as error:
            await broker.wait_until_ready(timeout=0.01)
    finally:
        await broker.close()

    mensaje = str(error.value)
    assert "otra instancia" in mensaje and "--mo2-root" in mensaje and "install-vfs-bridge" in mensaje
    assert _MOTIVO_DE_OTRO_PERFIL not in mensaje


async def test_un_error_inesperado_del_diagnostico_no_tumba_el_arranque(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sky_claw.local.mo2 import vfs_broker as modulo

    def comparacion_rota(_a: pathlib.Path, _b: pathlib.Path) -> bool:
        raise RecursionError("config patológica")

    monkeypatch.setattr(modulo, "_es_la_misma_ruta", comparacion_rota)
    mo2 = _mo2_con_bridge_config(tmp_path, json.dumps({"descriptor_path": "C:/otro/portable-main.json"}))
    broker = _broker_de_la_instancia(tmp_path, mo2, home=tmp_path / "Users" / "Operador")

    await broker.start()
    try:
        assert broker.descriptor_path.is_file()
    finally:
        await broker.close()
