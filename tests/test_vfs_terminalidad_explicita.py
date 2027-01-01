"""La muerte del worker no sustituye una prueba de terminalidad de su árbol."""

from __future__ import annotations

import asyncio
import json
import pathlib
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import runtime
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.runtime import (
    BridgeLaunchController,
    BridgeTerminationError,
    Win32JobObject,
    _RunningJob,
)
from sky_claw.local.mo2.vfs_broker import (
    VfsBridgeLostTeardownError,
    VfsBridgeTerminationError,
    VfsExecutionBroker,
    VfsResultValidationError,
)
from sky_claw.local.mo2.vfs_contracts import ALLOWED_VFS_TOOL_IDS, VFS_PROTOCOL_VERSION, VfsJob, VfsJobResult
from tests._native_launcher import LanzadorNativoFalso


def _controller(tmp_path, *, waiter, job):
    worker = tmp_path / "worker.exe"
    worker.write_bytes(b"fixture")
    events = []
    controller = BridgeLaunchController(
        organizer=SimpleNamespace(),
        worker_executable=worker,
        worker_prefix=("--vfs-worker",),
        descriptor_path=tmp_path / "descriptor.json",
        jobs_root=tmp_path / "jobs",
        send_event=events.append,
        job_factory=lambda _name: job,
        process_waiter=waiter,
        process_handle_closer=lambda _handle: None,
        native_launcher=LanzadorNativoFalso(),
    )
    return controller, events


@pytest.mark.parametrize("waiter", [lambda _h: (False, -1), Mock(side_effect=OSError("espera falló"))])
def test_monitor_no_afirma_terminalidad_si_falla_la_espera(tmp_path, waiter):
    job = SimpleNamespace(active_processes=lambda: 0, close=lambda: None)
    controller, events = _controller(tmp_path, waiter=waiter, job=job)
    running = _RunningJob(SimpleNamespace(job_id="job", job_object="Local\\prueba"), 12, job)
    controller._monitor(running)
    assert events[-1]["event"] == "bridge_error"
    assert events[-1]["command"] == "terminate"


def test_job_vacio_no_oculta_un_error_al_cerrar_handle(tmp_path):
    job = SimpleNamespace(active_processes=lambda: 0, close=Mock(side_effect=OSError("cierre falló")))
    controller, _events = _controller(tmp_path, waiter=lambda _h: (True, 0), job=job)
    error, empty_on_first_check = controller._terminate_and_confirm_empty(job)
    assert error is not None
    assert empty_on_first_check is False


def test_closehandle_false_conserva_handle_y_reporta_error(monkeypatch):
    # El doble de CloseHandle también necesita el código de error de Win32 en POSIX.
    if runtime.sys.platform != "win32":
        monkeypatch.setattr(runtime.ctypes, "get_last_error", lambda: 6, raising=False)
    job = object.__new__(Win32JobObject)
    job._handle = 12
    job._kernel32 = SimpleNamespace(CloseHandle=Mock(return_value=False))
    with pytest.raises(BridgeTerminationError, match="CloseHandle"):
        job.close()
    assert job._handle == 12


def _job(tmp_path, tool_id):
    payloads = {
        "health": {},
        "loot_sort": {},
        "synthesis": {},
        "ngio": {},
        "texgen": {"executable": str(tmp_path / "TexGenx64.exe"), "argv": [], "cwd": str(tmp_path)},
        "dyndolod": {"executable": str(tmp_path / "DynDOLODx64.exe"), "argv": [], "cwd": str(tmp_path)},
        "wrye_bash": {"run_root": str(tmp_path), "request_sha256": "b" * 64, "expected_plugins": ["Skyrim.esm"]},
        "xedit_grass": {
            "xedit_exe": str(tmp_path / "SSEEdit.exe"),
            "script_name": "list_grass_worldspaces.pas",
            "plugins": ["Skyrim.esm"],
            "expected_plugins": ["Skyrim.esm"],
        },
        # #1025: BodySlide brokered (dormido) entra a la enumeración con su payload cerrado.
        "bodyslide": {
            "bodyslide_exe": str(tmp_path / "BodySlide x64.exe"),
            "exe_sha256": "c" * 64,
            "group": "CBBE",
            "target": str(tmp_path / "meshes"),
            "preset": None,
            "preset_verified": False,
            "build_morphs": False,
            "quiet_verified": True,
            "expected_plugins": ["Skyrim.esm"],
        },
        "pandora": {
            "pandora_exe": str(tmp_path / "Pandora.exe"),
            "exe_sha256": "c" * 64,
            "settings_sha256": "d" * 64,
            "output_path": str(tmp_path / "Pandora_Output"),
            "expected_plugins": ["Skyrim.esm"],
        },
    }
    assert set(payloads) == ALLOWED_VFS_TOOL_IDS
    return VfsJob.create(
        instance_id="instancia",
        profile="Prueba",
        tool_id=tool_id,
        payload=payloads[tool_id],
        timeout_seconds=1,
        expected_fingerprint="a" * 64,
        mutation_targets=(),
    )


@pytest.mark.parametrize("tool_id", sorted(ALLOWED_VFS_TOOL_IDS))
@pytest.mark.parametrize("defecto", ["legacy", "espera", "arbol", "codigo"])
async def test_todos_los_tools_exigen_prueba_terminal_ligada_al_launch(tmp_path, tool_id, defecto):
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    await broker.start()
    job = _job(tmp_path, tool_id)
    future = asyncio.get_running_loop().create_future()
    broker._worker_exit[job.job_id] = future
    broker._job_objects[job.job_id] = "Local\\propio"
    event = {
        "protocol_version": VFS_PROTOCOL_VERSION,
        "type": "event",
        "event": "worker_exit",
        "job_id": job.job_id,
        "wait_ok": True,
        "exit_code": 0,
        "job_empty": True,
        "job_object": "Local\\propio",
    }
    if defecto == "legacy":
        del event["job_empty"]
    elif defecto == "espera":
        event["wait_ok"] = False
    elif defecto == "arbol":
        event["job_empty"] = False
    else:
        event["exit_code"] = None
    try:
        broker._handle_bridge_message(event)
        assert broker.quarantine_reason is not None
        assert future.done() and isinstance(future.exception(), VfsBridgeTerminationError)
    finally:
        if future.done():
            future.exception()
        await broker.close()


@pytest.mark.parametrize("evento", ["launch_ack", "launch_worker", "cancel", "terminate", "worker_exit"])
async def test_evento_reenviado_de_otro_intento_no_cambia_el_job_vigente(tmp_path, evento):
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    await broker.start()
    job = _job(tmp_path, "health")
    broker._bridge_launch_provider = "job_list_v1"  # lo que anunció el hello del bridge (el ack debe coincidir)
    pending, terminal = broker._registrar_job(job, Mock())
    actual = broker._job_objects[job.job_id]
    await broker._registrar_launch_ack(job.job_id, actual, containment="job_list_v1")
    anterior = "Local\\SkyClawVfs-" + "a" * 32
    try:
        if evento == "launch_ack":
            await broker._registrar_launch_ack(job.job_id, anterior, containment="job_list_v1")
        else:
            broker._handle_bridge_message(
                {
                    "protocol_version": VFS_PROTOCOL_VERSION,
                    "type": "event",
                    "event": "worker_exit" if evento == "worker_exit" else "bridge_error",
                    "command": evento,
                    "job_id": job.job_id,
                    "job_object": anterior,
                    "message": "intento anterior",
                    "launch_not_started": True,
                    "wait_ok": True,
                    "job_empty": True,
                    "exit_code": 0,
                }
            )
        assert job.job_id in broker._launch_acked
        assert not terminal.done()
        assert not pending.done()
        assert broker.quarantine_reason is None
        assert not broker._quarantine_path.exists()
    finally:
        for futuro in (terminal, pending):
            if futuro.done():
                futuro.exception()
            else:
                futuro.cancel()
        await broker.close()


@pytest.mark.parametrize("plazo_vencido", [True, False])
@pytest.mark.parametrize("registrado", [True, False])
async def test_perder_bridge_no_demuestra_muerte_del_worker(tmp_path, plazo_vencido, registrado):
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado", fence_grace_seconds=0.01)
    await broker.start()
    future = asyncio.get_running_loop().create_future()
    if registrado:
        broker._worker_exit["job"] = future
    broker._bridge_ready.clear()
    broker._bridge_lost.set()
    now = asyncio.get_running_loop().time()
    try:
        await broker._await_exit_or_bridge_loss(
            future,
            job_id="job",
            deadline=now + 1,
            bridge_loss_deadline=now - 1 if plazo_vencido else now + 0.01,
        )
        assert broker.quarantine_reason is not None
        assert future.done()
        assert isinstance(future.exception(), VfsBridgeLostTeardownError)
    finally:
        if future.done():
            future.exception()
        await broker.close()


@pytest.mark.parametrize("modo", ["operador", "salida_tardia"])
async def test_fallo_de_reconciliacion_no_borra_cuarentena_antes_del_reinicio(tmp_path, monkeypatch, modo):
    state = tmp_path / "estado"
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=state)
    await broker.start()
    broker._job_objects["job"] = "job-object"
    broker._quarantine_instance("job", "terminación incierta")
    monkeypatch.setattr(broker, "_reconciliar_lock_de_instancia_limpio", Mock(side_effect=OSError("disco")))
    try:
        if modo == "operador":
            with pytest.raises(OSError):
                await broker.release_quarantine(evidence="inspección explícita")
        else:
            broker._registrar_prueba_terminal_tardia("job", "job-object", 0)
        assert broker._quarantine_path.exists()
    finally:
        await broker.close()
    restarted = VfsExecutionBroker(instance_id="instancia", state_dir=state)
    await restarted.start()
    try:
        assert restarted.quarantine_reason is not None
    finally:
        await restarted.close()


async def test_broker_sin_guardia_no_puede_borrar_la_cuarentena_de_otro(tmp_path):
    state = tmp_path / "estado"
    dueno = VfsExecutionBroker(instance_id="instancia", state_dir=state)
    ajeno = VfsExecutionBroker(instance_id="instancia", state_dir=state)
    await dueno.start()
    dueno._quarantine_instance("job-descartable", "terminalidad desconocida")
    marcador = dueno._quarantine_path.read_bytes()
    lock = dueno._instance_lock_path.read_bytes()
    try:
        with pytest.raises(RuntimeError, match="ownership|guardia"):
            await ajeno.release_quarantine(evidence="fixture de cuarentena descartable")
        assert dueno._quarantine_path.read_bytes() == marcador
        assert dueno._instance_lock_path.read_bytes() == lock
    finally:
        await ajeno.close()
        await dueno.close()


async def test_reconciliar_no_reemplaza_un_lock_de_otro_dueno(tmp_path):
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    await broker.start()
    broker._quarantine_instance("job", "terminación incierta")
    foreign = b'{"pid": 123, "session_id": "otro-dueno"}'
    broker._instance_lock_path.write_bytes(foreign)
    try:
        with pytest.raises(RuntimeError, match="dueño|owner|lock"):
            await broker.release_quarantine(evidence="inspección explícita")
        assert broker._instance_lock_path.read_bytes() == foreign
        assert broker._quarantine_path.exists()
    finally:
        await broker.close()
    assert broker._instance_lock_path.read_bytes() == foreign


@pytest.mark.parametrize("fase", ["start", "recibo", "monitor", "carrera"])
def test_fallo_tras_intentar_spawn_nunca_se_anuncia_como_rechazo_previo(tmp_path, monkeypatch, fase):
    job = SimpleNamespace(
        active_processes=lambda: 0,
        close=Mock(),
        terminate=Mock(),
        assign=Mock(side_effect=AssertionError("asignación tardía prohibida")),
        falla_nativa=OSError("recibo") if fase == "recibo" else None,
        adopt_descendants=lambda _h: 0,
    )
    controller, _events = _controller(tmp_path, waiter=lambda _h: (True, 0), job=job)
    controller._organizer = SimpleNamespace(
        startApplication=Mock(side_effect=OSError("start") if fase == "start" else None, return_value=12),
        waitForApplication=Mock(return_value=(True, 0)),
    )
    if fase == "monitor":
        monkeypatch.setattr(runtime.threading.Thread, "start", Mock(side_effect=OSError("monitor")))
    elif fase == "carrera":

        def factory(_name):
            controller._jobs["otro"] = SimpleNamespace()
            return job

        controller._job_factory = factory
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    manifest = jobs / "job.json"
    manifest.write_text("{}", encoding="utf-8")
    message = {
        "protocol_version": VFS_PROTOCOL_VERSION,
        "type": "launch_worker",
        "job_id": "job",
        "profile": "Prueba",
        "manifest_path": str(manifest),
        "overwrite_mod": None,
        "job_object": "Local\\SkyClawVfs-" + "a" * 32,
    }
    with pytest.raises(BridgeTerminationError):
        controller.launch(message)


async def test_rechazo_de_launch_sin_prueba_no_libera_el_fence(tmp_path):
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    await broker.start()
    loop = asyncio.get_running_loop()
    result, terminal = loop.create_future(), loop.create_future()
    broker._pending["job"] = result
    broker._worker_exit["job"] = terminal
    broker._job_objects["job"] = "Local\\propio"
    try:
        broker._handle_bridge_message(
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "type": "event",
                "event": "bridge_error",
                "command": "launch_worker",
                "job_id": "job",
                "job_object": "Local\\propio",
                "kind": "rejected",
                "message": "falló después de crear el proceso",
            }
        )
        assert broker.quarantine_reason is not None
        assert isinstance(terminal.exception(), VfsBridgeTerminationError)
    finally:
        for future in (result, terminal):
            if future.done():
                future.exception()
        await broker.close()


@pytest.mark.parametrize("lock_ajeno", [False, True])
async def test_close_no_pierde_identidad_ni_pisa_lock_ajeno_tras_fallar_persistencia(tmp_path, lock_ajeno):
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    await broker.start()
    broker._job_objects["job"] = "Local\\propio"
    broker._hardener = Mock(side_effect=PermissionError("ACL indisponible"))
    broker._quarantine_instance("job", "incierto")
    broker._job_objects.clear()
    assert broker._quarantine_persistence_failed
    foreign = b'{"pid": 123, "session_id": "ajeno"}'
    if lock_ajeno:
        broker._instance_lock_path.write_bytes(foreign)
    await broker.close()
    if lock_ajeno:
        assert broker._instance_lock_path.read_bytes() == foreign
    else:
        assert json.loads(broker._instance_lock_path.read_text())["job_object"] == "Local\\propio"


async def test_fallo_al_limpiar_temporal_no_impide_veto_y_lock_envenenado(tmp_path, monkeypatch):
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    await broker.start()
    future = asyncio.get_running_loop().create_future()
    broker._worker_exit["job"] = future
    broker._job_objects["job"] = "Local\\propio"
    broker._hardener = Mock(side_effect=PermissionError("ACL indisponible"))
    original = pathlib.Path.unlink

    def unlink(path, *args, **kwargs):
        if path.parent == broker._state_dir and path.suffix == ".tmp":
            raise PermissionError("temporal retenido")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "unlink", unlink)
    try:
        broker._marcar_terminalidad_desconocida("job", "incierto")
        assert broker._quarantine_persistence_failed
        assert isinstance(future.exception(), VfsBridgeTerminationError)
    finally:
        if future.done():
            future.exception()
        await broker.close()
    assert json.loads(broker._instance_lock_path.read_text())["quarantined"] is True


async def test_evento_del_monitor_acreditado_resuelve_el_fence(tmp_path):
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    await broker.start()
    future = asyncio.get_running_loop().create_future()
    broker._worker_exit["job"] = future
    broker._job_objects["job"] = "Local\\propio"
    job = SimpleNamespace(active_processes=lambda: 0, close=lambda: None)
    controller, events = _controller(tmp_path, waiter=lambda _h: (True, 0), job=job)
    try:
        controller._monitor(_RunningJob(SimpleNamespace(job_id="job", job_object="Local\\propio"), 12, job))
        broker._handle_bridge_message(events[-1])
        assert future.result() == 0
        assert broker.quarantine_reason is None
    finally:
        await broker.close()


async def test_salida_tardia_tras_cleanup_y_reinicio_exige_job_persistido(tmp_path):
    state = tmp_path / "estado"
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=state)
    await broker.start()
    broker._job_objects["job"] = "Local\\propio"
    broker._quarantine_instance("job", "incierto")
    result = asyncio.get_running_loop().create_future()
    result.set_result(None)
    await broker._limpiar_registro("job", state / "no-existe.json", result)
    await broker.close()
    restarted = VfsExecutionBroker(instance_id="instancia", state_dir=state)
    await restarted.start()
    event = {
        "protocol_version": VFS_PROTOCOL_VERSION,
        "type": "event",
        "event": "worker_exit",
        "job_id": "job",
        "job_object": "Local\\ajeno",
        "job_empty": True,
        "wait_ok": True,
        "exit_code": 0,
    }
    try:
        restarted._handle_bridge_message(event)
        assert restarted.quarantine_reason is not None
        event["job_object"] = "Local\\propio"
        restarted._handle_bridge_message(event)
        # Identidad persistida coincidente: se registra la prueba terminal; la cuarentena sigue (decisión RC6).
        assert restarted.quarantine_reason is not None
        assert restarted._quarantine_path.exists()
        assert "late_terminal_proof" in restarted._quarantine_path.read_text(encoding="utf-8")
    finally:
        await restarted.close()


async def test_resultado_exitoso_no_oculta_exit_real_no_cero_del_worker(tmp_path):
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    result, terminal = asyncio.get_running_loop().create_future(), asyncio.get_running_loop().create_future()
    result.set_result(
        VfsJobResult.from_dict(
            {
                "protocol_version": VFS_PROTOCOL_VERSION,
                "job_id": "job",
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
    )
    terminal.set_result(7)
    with pytest.raises(VfsResultValidationError, match="worker.*7"):
        await broker._await_job_completion(result, terminal, job_id="job", timeout=1)
    assert broker.quarantine_reason is None


@pytest.mark.parametrize("herramienta", sorted(ALLOWED_VFS_TOOL_IDS))
@pytest.mark.parametrize("cierre_mo2", [False, True, None, 0, "false"])
@pytest.mark.parametrize("apagando", [False, True])
async def test_pandora_necesita_dos_ventanas_sin_cierre_y_un_job_vacio(tmp_path, herramienta, cierre_mo2, apagando):
    """M4/M5. El éxito y el proceso ya vacío no prueban que se haya conservado la sesión."""
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    job = _job(tmp_path, herramienta)
    pendiente, terminal = broker._registrar_job(job, Mock())
    identidad = broker._job_objects[job.job_id]
    resultado = VfsJobResult.from_dict(
        {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "job_id": job.job_id,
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
    pendiente.set_result(resultado)
    if apagando:
        broker.avisar_cierre_de_sky_claw()
    salida = {
        "protocol_version": VFS_PROTOCOL_VERSION,
        "type": "event",
        "event": "worker_exit",
        "job_id": job.job_id,
        "job_object": identidad,
        "wait_ok": True,
        "job_empty": True,
        "exit_code": 0,
    }
    # Ni un evento de otro intento ni un segundo evento pueden sustituir el primero válido.
    favorable = dict(salida, mo2_close_requested=False)
    broker._handle_bridge_message(dict(favorable, job_object="otro"))
    assert not terminal.done()
    if cierre_mo2 is not None:
        salida["mo2_close_requested"] = cierre_mo2
    broker._handle_bridge_message(salida)
    broker._handle_bridge_message(favorable)
    assert terminal.result() == 0
    terminar = broker._await_job_completion(pendiente, terminal, job_id=job.job_id, timeout=1)
    if herramienta == "pandora" and (apagando or cierre_mo2 is not False):
        with pytest.raises(VfsResultValidationError, match="Pandora"):
            await terminar
    else:
        assert await terminar is resultado
    assert broker.quarantine_reason is None
    await broker._limpiar_registro(job.job_id, tmp_path / "manifest.json", pendiente)


@pytest.mark.parametrize("con_id", [False, True])
async def test_un_resultado_sin_contexto_no_acredita_el_exito(tmp_path, con_id):
    """Una respuesta ya separada del registro no permite comprobar qué veto corresponde."""
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    job = _job(tmp_path, "pandora")
    pendiente, terminal = broker._registrar_job(job, Mock())
    pendiente.set_result(Mock(success=True))
    terminal.set_result(0)
    await broker._limpiar_registro(job.job_id, tmp_path / "manifest.json", pendiente)
    broker.avisar_cierre_de_sky_claw()

    with pytest.raises(VfsResultValidationError, match="contexto"):
        await broker._await_job_completion(pendiente, terminal, job_id=job.job_id if con_id else None, timeout=1)


@pytest.mark.parametrize("apertura_fallida", [False, True])
async def test_un_reintento_de_pandora_no_hereda_un_cierre_favorable(tmp_path, apertura_fallida):
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    job = _job(tmp_path, "pandora")
    pendiente, terminal = broker._registrar_job(job, Mock())
    pendiente.set_result(Mock(success=True))
    broker._handle_bridge_message(
        {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "event",
            "event": "worker_exit",
            "job_id": job.job_id,
            "job_object": broker._job_objects[job.job_id],
            "wait_ok": True,
            "job_empty": True,
            "exit_code": 0,
            "mo2_close_requested": False,
        }
    )
    assert terminal.result() == 0
    if apertura_fallida:
        await broker._descartar_apertura_sin_driver(job.job_id)
    else:
        await broker._limpiar_registro(job.job_id, tmp_path / "manifest.json", pendiente)
    pendiente, terminal = broker._registrar_job(job, Mock())
    pendiente.set_result(Mock(success=True))
    terminal.set_result(0)
    with pytest.raises(VfsResultValidationError, match="Pandora"):
        await broker._await_job_completion(pendiente, terminal, job_id=job.job_id, timeout=1)
    await broker._limpiar_registro(job.job_id, tmp_path / "manifest.json", pendiente)
