"""Worker desechable: attestation antes de dispatch y prueba de proceso nieto."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import pathlib
import sys
import time

import psutil
import pytest

from sky_claw.local.mo2.bridge_bundle import digest_del_bundle_del_producto
from sky_claw.local.mo2.vfs_attestation import build_attestation_challenge
from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker
from sky_claw.local.mo2.vfs_contracts import (
    ALLOWED_VFS_TOOL_IDS,
    VFS_PROTOCOL_VERSION,
    VfsJob,
    VfsToolExitEvent,
    VfsToolStartedEvent,
)
from sky_claw.local.mo2.vfs_ipc import read_authenticated_message, write_authenticated_message
from sky_claw.local.mo2.vfs_job_identity import PruebaDeJob
from sky_claw.local.mo2.vfs_manifest import VfsWorkerManifest
from sky_claw.local.mo2.vfs_worker import (
    VfsProcessSpec,
    VfsToolExecution,
    VfsWorkerBootstrapError,
    _default_handlers,
    _default_session_handlers,
    execute_worker_manifest,
    load_broker_descriptor,
    run_brokered_process,
    run_worker_session,
)


def _manifest(
    tmp_path: pathlib.Path,
    *,
    virtual: bool,
    expected_plugins: list[str] | None = None,
) -> tuple[VfsWorkerManifest, pathlib.Path]:
    mo2 = tmp_path / "MO2"
    profile = mo2 / "profiles" / "Default"
    mod = mo2 / "mods" / "CanaryMod"
    physical_data = tmp_path / "Skyrim" / "Data"
    profile.mkdir(parents=True)
    mod.mkdir(parents=True)
    physical_data.mkdir(parents=True)
    (profile / "modlist.txt").write_text("+CanaryMod\n", encoding="utf-8-sig")
    (mod / "canary.txt").write_bytes(b"canary")
    challenge = build_attestation_challenge(
        mo2_root=mo2,
        profile="Default",
        physical_data_dir=physical_data,
    )
    virtual_data = tmp_path / "virtual" / "Data" if virtual else physical_data
    if virtual:
        virtual_data.mkdir(parents=True)
        (virtual_data / "canary.txt").write_bytes(b"canary")
    job = VfsJob.create(
        instance_id="portable-main",
        profile="Default",
        tool_id="health",
        payload={} if expected_plugins is None else {"expected_plugins": expected_plugins},
        timeout_seconds=10,
        expected_fingerprint=challenge.profile_fingerprint,
        mutation_targets=(),
    )
    return (
        VfsWorkerManifest(
            protocol_version=VFS_PROTOCOL_VERSION,
            job=job,
            challenge=challenge,
            mo2_root=mo2,
            virtual_data_dir=virtual_data,
            descriptor_path=tmp_path / "descriptor.json",
        ),
        virtual_data / "canary.txt",
    )


async def test_worker_fuera_de_usvfs_falla_antes_del_handler(tmp_path: pathlib.Path) -> None:
    manifest, _canary = _manifest(tmp_path, virtual=False)
    called = False

    async def handler(_manifest: VfsWorkerManifest) -> VfsToolExecution:
        nonlocal called
        called = True
        return VfsToolExecution.ok()

    result = await execute_worker_manifest(
        manifest,
        handlers={"health": handler},
        grandchild_probe=lambda _path, _sha, _timeout: _probe_ok(),
    )

    assert result.success is False
    assert "canary no visible" in result.message
    assert result.attestation is None
    assert called is False


async def _probe_ok() -> str:
    return "grandchild-sha"


async def test_worker_attesta_worker_y_nieto_antes_del_handler(tmp_path: pathlib.Path) -> None:
    manifest, canary = _manifest(tmp_path, virtual=True)
    observed: list[pathlib.Path] = []

    async def probe(path: pathlib.Path, sha256: str, timeout: float) -> str:
        assert sha256 == manifest.challenge.sha256
        assert timeout > 0
        observed.append(path)
        return sha256

    async def handler(_manifest: VfsWorkerManifest) -> VfsToolExecution:
        return VfsToolExecution(
            success=True,
            message="",
            exit_code=0,
            stdout="health ok",
            stderr="",
            outputs=(),
        )

    result = await execute_worker_manifest(
        manifest,
        handlers={"health": handler},
        grandchild_probe=probe,
    )

    assert result.success is True
    assert result.stdout == "health ok"
    assert result.attestation is not None
    assert result.attestation["grandchild_sha256"] == manifest.challenge.sha256
    assert observed == [canary]


async def test_worker_falla_cerrado_si_el_nieto_no_ve_el_canary(tmp_path: pathlib.Path) -> None:
    manifest, _canary = _manifest(tmp_path, virtual=True)

    async def failed_probe(_path: pathlib.Path, _sha256: str, _timeout: float) -> str:
        raise RuntimeError("nieto sin overlay")

    result = await execute_worker_manifest(manifest, grandchild_probe=failed_probe)

    assert result.success is False
    assert "proceso nieto" in result.message


async def test_si_el_nieto_no_contesta_a_tiempo_el_motivo_no_queda_vacio(tmp_path: pathlib.Path) -> None:
    """``str(TimeoutError())`` es una cadena vacía: el operador leía «el proceso nieto falló:» y nada más."""

    async def lento(_path: pathlib.Path, _sha: str, _timeout: float) -> str:
        raise TimeoutError

    manifest, _canary = _manifest(tmp_path, virtual=True)
    result = await execute_worker_manifest(manifest, grandchild_probe=lento)

    assert result.success is False
    assert "proceso nieto" in result.message
    assert "no contestó en" in result.message
    assert result.exit_code is None


async def test_worker_bloquea_load_order_incompleto_antes_del_handler(tmp_path: pathlib.Path) -> None:
    """P1: un plugin activo ausente del Data virtual bloquea el dispatch."""
    manifest, _canary = _manifest(tmp_path, virtual=True, expected_plugins=["Skyrim.esm", "MiMod.esp"])
    (manifest.virtual_data_dir / "Skyrim.esm").write_bytes(b"TES4")
    called = False

    async def probe(_path: pathlib.Path, sha256: str, _timeout: float) -> str:
        return sha256

    async def handler(_manifest: VfsWorkerManifest) -> VfsToolExecution:
        nonlocal called
        called = True
        return VfsToolExecution.ok()

    result = await execute_worker_manifest(manifest, handlers={"health": handler}, grandchild_probe=probe)

    assert result.success is False
    assert "MiMod.esp" in result.message
    assert result.tool_result["missing_plugins"] == ["MiMod.esp"]
    assert called is False


async def test_worker_acepta_load_order_completo_y_reporta_evidencia(tmp_path: pathlib.Path) -> None:
    """P1 contracara: todos los plugins esperados visibles permiten dispatch."""
    manifest, _canary = _manifest(tmp_path, virtual=True, expected_plugins=["Skyrim.esm", "MiMod.esp"])
    (manifest.virtual_data_dir / "Skyrim.esm").write_bytes(b"TES4")
    (manifest.virtual_data_dir / "MiMod.esp").write_bytes(b"TES4")

    async def probe(_path: pathlib.Path, sha256: str, _timeout: float) -> str:
        return sha256

    async def handler(_manifest: VfsWorkerManifest) -> VfsToolExecution:
        return VfsToolExecution.ok()

    result = await execute_worker_manifest(manifest, handlers={"health": handler}, grandchild_probe=probe)

    assert result.success is True
    assert result.tool_result["missing_plugins"] == []
    assert result.tool_result["visible_plugins"] == ["Skyrim.esm", "MiMod.esp"]


def test_descriptor_rechaza_host_no_loopback(tmp_path: pathlib.Path) -> None:
    descriptor = tmp_path / "descriptor.json"
    descriptor.write_text(
        json.dumps(
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "host": "0.0.0.0",
                "port": 1234,
                "token": base64.urlsafe_b64encode(b"x" * 32).decode("ascii"),
                "instance_id": "portable-main",
                "session_id": "session",
                "expires_at": time.time() + 60,
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(VfsWorkerBootstrapError, match="loopback"):
        load_broker_descriptor(descriptor)


async def test_worker_reporta_resultado_por_su_canal_autenticado(tmp_path: pathlib.Path) -> None:
    manifest, _canary = _manifest(tmp_path, virtual=True)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _path: None,
    )
    await broker.start()
    descriptor = json.loads(broker.descriptor_path.read_text(encoding="utf-8"))
    secret = base64.urlsafe_b64decode(descriptor["token"])
    bridge_reader, bridge_writer = await asyncio.open_connection(descriptor["host"], descriptor["port"])
    await write_authenticated_message(
        bridge_writer,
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
    await read_authenticated_message(bridge_reader, secret)
    await broker.wait_until_ready(timeout=1)
    try:
        pending = asyncio.create_task(
            broker.submit(
                manifest.job,
                challenge=manifest.challenge,
                mo2_root=manifest.mo2_root,
                virtual_data_dir=manifest.virtual_data_dir,
            )
        )
        launch = await read_authenticated_message(bridge_reader, secret)
        # Lo que el bridge real emite tras asignar el worker al Job Object: sin esto el worker no despacha.
        await write_authenticated_message(
            bridge_writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "launch_ack",
                "job_id": manifest.job.job_id,
                "job_object": launch["job_object"],
                "containment": "job_list_v1",
            },
            secret,
        )
        worker = asyncio.create_task(
            run_worker_session(
                manifest_path=pathlib.Path(str(launch["manifest_path"])),
                descriptor_path=broker.descriptor_path,
                expected_job_id=manifest.job.job_id,
                job_identity=PruebaDeJob(nombre=launch["job_object"], pid=1, procesos_totales=1, procesos_activos=1),
                grandchild_probe=lambda _path, sha, _timeout: _return_sha(sha),
            )
        )

        worker_result = await asyncio.wait_for(worker, timeout=1)
        await write_authenticated_message(
            bridge_writer,
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "event",
                "event": "worker_exit",
                "job_id": manifest.job.job_id,
                "wait_ok": True,
                "job_empty": True,
                "job_object": launch["job_object"],
                "exit_code": 0,
            },
            secret,
        )
        result = await asyncio.wait_for(pending, timeout=1)
        assert result.success is True
        assert worker_result == result
    finally:
        bridge_writer.close()
        await bridge_writer.wait_closed()
        await broker.close()


async def _return_sha(sha256: str) -> str:
    return sha256


@pytest.mark.parametrize("absorbe_cancelacion", [False, True])
async def test_cancelacion_en_ejecucion_acredita_el_exit_dos_del_mismo_job(tmp_path, monkeypatch, absorbe_cancelacion):
    from sky_claw.local.mo2 import vfs_broker

    monkeypatch.setattr(vfs_broker, "_COOPERATIVE_CANCEL_GRACE_SECONDS", 2)
    manifest, _ = _manifest(tmp_path, virtual=True)
    entro = asyncio.Event()
    termino = asyncio.Event()

    async def handler(_manifest):
        entro.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if absorbe_cancelacion:
                return VfsToolExecution.ok()
            raise
        finally:
            termino.set()

    broker = VfsExecutionBroker(
        instance_id="portable-main", state_dir=tmp_path / "state", secret=b"x" * 32, descriptor_hardener=lambda _: None
    )
    await broker.start()
    desc = load_broker_descriptor(broker.descriptor_path)
    reader, writer = await asyncio.open_connection(desc.host, desc.port)
    job = manifest.job

    async def enviar(**body):
        await write_authenticated_message(writer, {"protocol_version": VFS_PROTOCOL_VERSION, **body}, desc.secret)

    try:
        await enviar(
            type="hello",
            role="bridge",
            instance_id=desc.instance_id,
            session_id=desc.session_id,
            bundle_digest=digest_del_bundle_del_producto(),
            launch_provider="job_list_v1",
        )
        await read_authenticated_message(reader, desc.secret)
        await broker.wait_until_ready(timeout=2)
        pending = asyncio.create_task(
            broker.submit(
                job,
                challenge=manifest.challenge,
                mo2_root=manifest.mo2_root,
                virtual_data_dir=manifest.virtual_data_dir,
            )
        )
        launch = await read_authenticated_message(reader, desc.secret)
        await enviar(type="launch_ack", job_id=job.job_id, job_object=launch["job_object"], containment="job_list_v1")
        worker = asyncio.create_task(
            run_worker_session(
                manifest_path=pathlib.Path(launch["manifest_path"]),
                descriptor_path=broker.descriptor_path,
                expected_job_id=job.job_id,
                job_identity=PruebaDeJob(nombre=launch["job_object"], pid=1, procesos_totales=1, procesos_activos=1),
                handlers={"health": handler},
                grandchild_probe=lambda _p, sha, _t: _return_sha(sha),
            )
        )
        await asyncio.wait_for(entro.wait(), timeout=2)
        pending.cancel()
        resultado = await asyncio.wait_for(worker, timeout=2)
        if absorbe_cancelacion:
            assert resultado is not None and resultado.success is True
        else:
            assert resultado is None
        assert termino.is_set()
        await enviar(
            type="event",
            event="worker_exit",
            job_id=job.job_id,
            job_object=launch["job_object"],
            job_empty=True,
            wait_ok=True,
            exit_code=0 if absorbe_cancelacion else 2,
            job_empty_without_termination=True,
        )
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, timeout=2)
        events = []
        while not broker._events.empty():
            events.append(broker._events.get_nowait())
        (exit_event,) = [event for event in events if event.get("event") == "worker_exit"]
        assert (exit_event.get("cooperative_cancel_confirmed") is True) is not absorbe_cancelacion
        if not absorbe_cancelacion:
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(read_authenticated_message(reader, desc.secret), timeout=0.04)
    finally:
        writer.close()
        await writer.wait_closed()
        await broker.close()


# ---------------------------------------------------------------------------
# Primitive de sesión de proceso (PR-586A)
# ---------------------------------------------------------------------------


class _SinkGrabador:
    """Sink de eventos de test: registra y prueba liveness del PID al emitir."""

    def __init__(self, job_id: str = "job-1") -> None:
        self._job_id = job_id
        self.eventos: list[object] = []
        self.started = asyncio.Event()
        self.pid_vivo_al_emitir: bool | None = None

    @property
    def job_id(self) -> str:
        return self._job_id

    async def emit(self, evento: object) -> None:
        if isinstance(evento, VfsToolStartedEvent):
            self.pid_vivo_al_emitir = psutil.pid_exists(evento.tool_pid)
            self.started.set()
        self.eventos.append(evento)


def _esperar_pid_muerto(pid: int, *, timeout: float = 5.0) -> None:
    inicio = time.monotonic()
    while time.monotonic() - inicio < timeout:
        if not psutil.pid_exists(pid):
            return
        time.sleep(0.05)
    raise AssertionError(f"el pid {pid} sobrevivió al cancel (proceso huérfano)")


def _leer_pid_de_archivo(path: pathlib.Path, *, timeout: float = 5.0) -> int:
    inicio = time.monotonic()
    while time.monotonic() - inicio < timeout:
        if path.is_file():
            texto = path.read_text(encoding="utf-8").strip()
            if texto:
                return int(texto)
        time.sleep(0.02)
    raise AssertionError(f"el helper no escribió su pid en {path}")


async def test_proceso_brokered_emite_started_con_pid_vivo_y_exit_con_codigo() -> None:
    sink = _SinkGrabador()
    spec = VfsProcessSpec(
        executable=pathlib.Path(sys.executable),
        arguments=("-c", "print('hola')"),
    )

    resultado = await run_brokered_process(spec, event_sink=sink)

    assert [type(evento) for evento in sink.eventos] == [VfsToolStartedEvent, VfsToolExitEvent]
    started = sink.eventos[0]
    salida = sink.eventos[1]
    assert isinstance(started, VfsToolStartedEvent)
    assert isinstance(salida, VfsToolExitEvent)
    assert started.tool_pid > 0
    assert sink.pid_vivo_al_emitir is True, "tool_started debe emitirse con el proceso todavía vivo"
    assert salida.exit_code == resultado.exit_code == 0
    assert resultado.stdout.strip() == "hola"
    assert resultado.stdout_truncated is False
    assert resultado.stderr_truncated is False


async def test_proceso_brokered_acota_la_captura_por_la_cola() -> None:
    sink = _SinkGrabador()
    programa = "import sys; sys.stdout.write('x' * 5000 + 'TAIL'); sys.stderr.write('y' * 5000)"
    spec = VfsProcessSpec(executable=pathlib.Path(sys.executable), arguments=("-c", programa))

    resultado = await run_brokered_process(spec, event_sink=sink, limite_captura_bytes=1024)

    assert len(resultado.stdout) == 1024
    assert resultado.stdout.endswith("TAIL")
    assert resultado.stdout_truncated is True
    assert len(resultado.stderr) == 1024
    assert resultado.stderr_truncated is True


async def test_proceso_brokered_cancelado_mata_y_recolecta_el_proceso() -> None:
    sink = _SinkGrabador()
    spec = VfsProcessSpec(
        executable=pathlib.Path(sys.executable),
        arguments=("-c", "import time; time.sleep(60)"),
    )
    tarea = asyncio.create_task(run_brokered_process(spec, event_sink=sink))
    try:
        await asyncio.wait_for(sink.started.wait(), timeout=5)
        pid = sink.eventos[0].tool_pid  # type: ignore[union-attr]
        assert psutil.pid_exists(pid)

        tarea.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tarea

        _esperar_pid_muerto(pid)
    finally:
        if not tarea.done():
            tarea.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tarea


async def test_proceso_brokered_no_espera_a_un_nieto_que_retiene_stdout(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El hijo directo termina: un nieto con el pipe heredado no extiende el job.

    El padre sale enseguida; el nieto hereda stdout y lo mantiene abierto 30 s.
    La captura debe cerrarse con la gracia de drenaje —y quedar marcada como
    INCOMPLETA—, no esperar al nieto ni cortar al padre por reloj.
    """
    sink = _SinkGrabador()
    pid_file = tmp_path / "nieto.pid"
    programa = (
        "import pathlib, subprocess, sys\n"
        "nieto = subprocess.Popen(\n"
        "    [sys.executable, '-c', 'import time; time.sleep(30)'],\n"
        "    stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,\n"
        ")\n"
        "pathlib.Path(sys.argv[1]).write_text(str(nieto.pid), encoding='utf-8')\n"
        "sys.exit(7)\n"
    )
    spec = VfsProcessSpec(
        executable=pathlib.Path(sys.executable),
        arguments=("-c", programa, str(pid_file)),
    )
    creados: list[asyncio.subprocess.Process] = []
    original = asyncio.create_subprocess_exec

    async def capturando(*args: object, **kwargs: object) -> asyncio.subprocess.Process:
        proc = await original(*args, **kwargs)  # type: ignore[arg-type]
        creados.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capturando)

    inicio = time.monotonic()
    resultado = await run_brokered_process(spec, event_sink=sink)
    transcurrido = time.monotonic() - inicio

    try:
        assert 1.0 <= transcurrido < 15, "debe cerrarse con la gracia, no con la vida del nieto"
        assert resultado.exit_code == 7
        assert resultado.stdout_truncated is True, "drenaje cancelado por gracia ⇒ captura incompleta"
        assert resultado.stderr_truncated is False, "el stream liberado llega a EOF normal"

        # La punta retenida no puede quedar como handle abierto: el transporte
        # (dueño de los pipes) se libera explícitamente antes de volver.
        transporte = getattr(creados[0], "_transport", None)
        assert transporte is not None and transporte.is_closing(), "los pipes del hijo deben liberarse"
    finally:
        with contextlib.suppress(psutil.Error, TimeoutError):
            psutil.Process(_leer_pid_de_archivo(pid_file)).kill()


async def test_proceso_brokered_no_corta_a_un_padre_que_sigue_vivo() -> None:
    """La gracia de drenaje no es un timeout de proceso: el padre manda."""
    sink = _SinkGrabador()
    spec = VfsProcessSpec(
        executable=pathlib.Path(sys.executable),
        arguments=("-c", "import time; time.sleep(2.5); print('fin', flush=True)"),
    )

    inicio = time.monotonic()
    resultado = await run_brokered_process(spec, event_sink=sink)
    transcurrido = time.monotonic() - inicio

    assert transcurrido >= 2.2, "un proceso vivo no puede ser cortado por la gracia de drenaje"
    assert resultado.exit_code == 0
    assert resultado.stdout.strip() == "fin"
    assert resultado.stdout_truncated is False


async def test_proceso_brokered_exige_ejecutable_absoluto() -> None:
    spec = VfsProcessSpec(executable=pathlib.Path("python"), arguments=("-c", "pass"))

    with pytest.raises(ValueError, match="absoluta"):
        await run_brokered_process(spec, event_sink=_SinkGrabador())


async def test_dispatch_de_handler_de_sesion_recibe_el_sink(tmp_path: pathlib.Path) -> None:
    manifest, _canary = _manifest(tmp_path, virtual=True)
    sink = _SinkGrabador(manifest.job.job_id)
    visto: list[object] = []

    async def handler_sesion(_manifest: VfsWorkerManifest, event_sink: object) -> VfsToolExecution:
        visto.append(event_sink)
        return VfsToolExecution.ok()

    resultado = await execute_worker_manifest(
        manifest,
        session_handlers={"health": handler_sesion},  # type: ignore[dict-item]
        grandchild_probe=lambda _path, sha, _timeout: _return_sha(sha),
        event_sink=sink,
    )

    assert resultado.success is True
    assert visto == [sink]


async def test_handler_de_sesion_sin_sink_falla_cerrado(tmp_path: pathlib.Path) -> None:
    """Un handler de sesión sin sink perdería sus eventos: falla cerrado y NO corre.

    Un sink no-op aparentaría éxito con el PID y el exit code perdidos — el falso
    verde que la primitive existe para evitar.
    """
    manifest, _canary = _manifest(tmp_path, virtual=True)
    ejecutado = False

    async def handler_sesion(_manifest: VfsWorkerManifest, _event_sink: object) -> VfsToolExecution:
        nonlocal ejecutado
        ejecutado = True
        return VfsToolExecution.ok()

    resultado = await execute_worker_manifest(
        manifest,
        session_handlers={"health": handler_sesion},  # type: ignore[dict-item]
        grandchild_probe=lambda _path, sha, _timeout: _return_sha(sha),
    )

    assert resultado.success is False
    assert "sink" in resultado.message
    assert ejecutado is False


async def test_dispatch_ambiguo_entre_handlers_y_session_handlers_falla_cerrado(tmp_path: pathlib.Path) -> None:
    """Mismo tool_id en ambos mapas: dispatch explícito, no un override silencioso."""
    manifest, _canary = _manifest(tmp_path, virtual=True)
    llamado: list[str] = []

    async def handler_plano(_manifest: VfsWorkerManifest) -> VfsToolExecution:
        llamado.append("plano")
        return VfsToolExecution.ok()

    async def handler_sesion(_manifest: VfsWorkerManifest, _event_sink: object) -> VfsToolExecution:
        llamado.append("sesion")
        return VfsToolExecution.ok()

    resultado = await execute_worker_manifest(
        manifest,
        handlers={"health": handler_plano},
        session_handlers={"health": handler_sesion},  # type: ignore[dict-item]
        grandchild_probe=lambda _path, sha, _timeout: _return_sha(sha),
        event_sink=_SinkGrabador(manifest.job.job_id),
    )

    assert resultado.success is False
    assert "ambiguo" in resultado.message
    assert llamado == []


async def test_dispatch_sin_interseccion_no_se_ve_afectado(tmp_path: pathlib.Path) -> None:
    """Mapas disjuntos: cada tool_id llega a su handler por su vía natural."""
    manifest, _canary = _manifest(tmp_path, virtual=True)
    llamado: list[str] = []

    async def handler_plano(_manifest: VfsWorkerManifest) -> VfsToolExecution:
        llamado.append("plano")
        return VfsToolExecution.ok()

    async def handler_sesion(_manifest: VfsWorkerManifest, _event_sink: object) -> VfsToolExecution:
        llamado.append("sesion")
        return VfsToolExecution.ok()

    resultado = await execute_worker_manifest(
        manifest,
        handlers={"health": handler_plano},
        session_handlers={"loot_sort": handler_sesion},  # type: ignore[dict-item]
        grandchild_probe=lambda _path, sha, _timeout: _return_sha(sha),
    )

    assert resultado.success is True
    assert llamado == ["plano"]


def test_registra_handlers_de_sesion_y_submit_sin_exec_generico() -> None:
    """xEdit Grass usa submit; TexGen, DynDOLOD, NGIO y Wrye Bash usan sesiones."""
    assert set(_default_session_handlers()) == {"texgen", "dyndolod", "ngio", "wrye_bash"}
    assert set(_default_handlers()) == {"health", "loot_sort", "synthesis", "bodyslide", "pandora", "xedit_grass"}
    assert set(_default_session_handlers()) | set(_default_handlers()) == ALLOWED_VFS_TOOL_IDS
