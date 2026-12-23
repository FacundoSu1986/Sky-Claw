"""El bridge sólo admite el recibo del proveedor que asoció durante CreateProcess."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import kernel_launch, runtime
from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker


def recibo(**cambios):
    return {
        "size": 32,
        "version": 1,
        "providerEntries": 1,
        "error": 0,
        "createError": 0,
        "closeError": 0,
        "terminalityUnknown": 0,
        "containedBeforeInjection": 1,
        **cambios,
    }


def test_el_objeto_de_job_se_entrega_antes_del_callback_mo2(tmp_path):
    orden = []

    def native(job, executable, start):
        orden.append(("job-en-create", job, executable))
        handle = start()
        return 0, handle, recibo()

    start = Mock(side_effect=lambda: orden.append("MO2-beforeRun-spawn") or 701)
    launcher = kernel_launch.NativeJobListLauncher(native)

    handle = launcher.launch(
        start, job_object=SimpleNamespace(handle_for_native_launch=801), executable=tmp_path / "worker.exe"
    )

    assert handle == 701
    assert orden == [("job-en-create", 801, str(tmp_path / "worker.exe")), "MO2-beforeRun-spawn"]
    start.assert_called_once_with()


@pytest.mark.parametrize(
    "cambio",
    [
        {"version": 2},
        {"providerEntries": 0},
        {"providerEntries": 2},
        {"error": 5},
        {"createError": 740},
        {"closeError": 6},
        {"terminalityUnknown": 1},
        {"containedBeforeInjection": 0},
        {"containedBeforeInjection": True},
    ],
)
def test_un_recibo_incompleto_o_incierto_nunca_habilita_el_ack(cambio, tmp_path):
    launcher = kernel_launch.NativeJobListLauncher(lambda _j, _e, start: (0, start(), recibo(**cambio)))

    with pytest.raises(kernel_launch.NativeLaunchError) as result:
        launcher.launch(
            lambda: 701, job_object=SimpleNamespace(handle_for_native_launch=801), executable=tmp_path / "worker.exe"
        )

    assert result.value.process_handle == 701


def test_el_handle_ajeno_devuelto_por_proveedor_no_se_transfiere(tmp_path):
    launcher = kernel_launch.NativeJobListLauncher(lambda _j, _e, start: (0, (start(), 999)[1], recibo()))

    with pytest.raises(kernel_launch.NativeLaunchError) as result:
        launcher.launch(
            lambda: 701, job_object=SimpleNamespace(handle_for_native_launch=801), executable=tmp_path / "worker.exe"
        )

    assert result.value.process_handle == 701
    assert "999" not in str(result.value)


def test_un_segundo_callback_no_ejecuta_otro_start_application(tmp_path):
    start = Mock(return_value=701)

    def native(_j, _e, callback):
        handle = callback()
        callback()
        return 0, handle, recibo()

    with pytest.raises(kernel_launch.NativeLaunchError):
        kernel_launch.NativeJobListLauncher(native).launch(
            start, job_object=SimpleNamespace(handle_for_native_launch=801), executable=tmp_path / "worker.exe"
        )

    start.assert_called_once_with()


def test_la_excepcion_post_spawn_conserva_el_handle_propio_para_su_owner(tmp_path):
    def native(_j, _e, start):
        start()
        raise OSError("bridge-loss")

    with pytest.raises(kernel_launch.NativeLaunchError, match="bridge-loss") as result:
        kernel_launch.NativeJobListLauncher(native).launch(
            lambda: 701, job_object=SimpleNamespace(handle_for_native_launch=801), executable=tmp_path / "worker.exe"
        )

    assert result.value.process_handle == 701


def escenario_controller(tmp_path, native_launcher):
    worker = tmp_path / "worker.exe"
    worker.write_bytes(b"synthetic")
    manifest = tmp_path / "job.json"
    manifest.write_text("{}", encoding="utf-8")
    job = SimpleNamespace(
        handle_for_native_launch=801,
        assign=Mock(side_effect=AssertionError("no asignar después del spawn")),
        adopt_descendants=Mock(side_effect=AssertionError("no adoptar por PPID")),
        active_processes=Mock(return_value=0),
        terminate=Mock(),
        close=Mock(),
    )
    organizer = SimpleNamespace(startApplication=Mock(return_value=701))
    events, closes = [], []
    controller = runtime.BridgeLaunchController(
        organizer=organizer,
        worker_executable=worker,
        worker_prefix=("--vfs-worker",),
        descriptor_path=tmp_path / "descriptor.json",
        jobs_root=tmp_path,
        send_event=events.append,
        job_factory=lambda _: job,
        native_launcher=native_launcher,
        process_waiter=lambda _: (True, 0),
        process_handle_closer=closes.append,
    )
    request = dict(
        protocol_version=1,
        type="launch_worker",
        job_id="native",
        profile="Synthetic",
        manifest_path=str(manifest),
        overwrite_mod=None,
        job_object="Local\\SkyClawVfs-" + "ab" * 16,
    )
    return controller, request, job, organizer, events, closes


def test_el_controller_rechaza_antes_de_spawn_si_no_hay_capacidad_nativa(tmp_path):
    controller, request, _job, organizer, _events, closes = escenario_controller(tmp_path, None)

    with pytest.raises(runtime.BridgeCommandError, match="nativ"):
        controller.launch(request)

    organizer.startApplication.assert_not_called()
    assert closes == []


def test_el_controller_publica_ack_solo_con_nacimiento_en_job_y_sin_adopcion(tmp_path):
    launcher = kernel_launch.NativeJobListLauncher(lambda _j, _e, start: (0, start(), recibo()))
    controller, request, job, organizer, events, closes = escenario_controller(tmp_path, launcher)

    controller.launch(request)
    assert controller.wait_for_monitors(timeout=2)

    organizer.startApplication.assert_called_once()
    job.assign.assert_not_called()
    job.adopt_descendants.assert_not_called()
    assert events[0]["type"] == "launch_ack"
    assert events[0]["containment"] == "job_list_v1"
    assert events[-1]["event"] == "worker_exit"
    assert closes == [701]


def test_el_controller_cierra_el_original_post_spawn_si_falla_el_recibo(tmp_path):
    launcher = kernel_launch.NativeJobListLauncher(lambda _j, _e, start: (0, start(), recibo(closeError=6)))
    controller, request, job, _organizer, events, closes = escenario_controller(tmp_path, launcher)

    with pytest.raises(runtime.BridgeTerminationError):
        controller.launch(request)

    job.terminate.assert_called_once()
    job.close.assert_called_once()
    assert closes == [701]
    assert events == []


@pytest.mark.parametrize("proof", [None, "assign_after_spawn", "job_list_v0", 123])
async def test_el_broker_no_acepta_un_ack_de_contencion_legacy(proof):
    broker = VfsExecutionBroker.__new__(VfsExecutionBroker)
    broker._pending = {"job": SimpleNamespace(done=lambda: False)}
    broker._termination_tasks = {}
    broker._job_objects = {"job": "own-job"}
    broker._launch_acked = set()
    # El broker real siempre tiene el contexto del job y el proveedor que anunció el hello: el rechazo sale por la
    # contención del ack, no por un atributo ausente ni por un proveedor no anunciado.
    broker._pending_context = {"job": (SimpleNamespace(tool_id="health"), None)}
    broker._bridge_launch_provider = "job_list_v1"
    broker._denegar_supervision = Mock()
    broker._autorizar_worker_si_corresponde = AsyncMock()

    await broker._registrar_launch_ack("job", "own-job", containment=proof)

    broker._denegar_supervision.assert_called_once_with("job")
    broker._autorizar_worker_si_corresponde.assert_not_called()
    assert broker._launch_acked == set()


@pytest.mark.parametrize("interrupcion", [KeyboardInterrupt, SystemExit])
def test_interrupcion_post_callback_transfiere_original_al_owner(tmp_path, interrupcion):
    def native(_job, _executable, start):
        start()
        raise interrupcion("interrupcion sintetica")

    launcher = kernel_launch.NativeJobListLauncher(native)
    with pytest.raises(BaseException) as result:
        launcher.launch(
            lambda: 701, job_object=SimpleNamespace(handle_for_native_launch=801), executable=tmp_path / "worker.exe"
        )

    assert isinstance(result.value, kernel_launch.NativeLaunchError)
    assert result.value.process_handle == 701
    assert isinstance(result.value.__cause__, interrupcion)


@pytest.mark.parametrize("interrupcion", [KeyboardInterrupt, SystemExit])
def test_interrupcion_antes_de_ack_cierra_job_y_original(tmp_path, interrupcion):
    launcher = kernel_launch.NativeJobListLauncher(lambda _j, _e, start: (0, start(), recibo()))
    controller, request, job, _organizer, events, closes = escenario_controller(tmp_path, launcher)
    controller._send_event = Mock(side_effect=interrupcion("interrupcion sintetica"))

    with pytest.raises(BaseException) as result:
        controller.launch(request)

    assert isinstance(result.value, runtime.BridgeTerminationError)

    job.terminate.assert_called_once()
    job.close.assert_called_once()
    assert closes == [701]
    assert events == []
    assert controller.wait_for_monitors(timeout=0.1)


@pytest.mark.parametrize("interrupcion", [KeyboardInterrupt, RuntimeError])
def test_start_interrumpido_despues_de_crear_hilo_no_transfiere_handle(tmp_path, monkeypatch, interrupcion):
    launcher = kernel_launch.NativeJobListLauncher(lambda _j, _e, start: (0, start(), recibo()))
    controller, request, job, _organizer, events, closes = escenario_controller(tmp_path, launcher)
    waiter = Mock(return_value=(True, 0))
    controller._process_waiter = waiter
    start_real = runtime.threading.Thread.start
    hilos = []

    def start_e_interrumpir(hilo):
        start_real(hilo)
        hilos.append(hilo)
        raise interrupcion("start interrumpido tras crear hilo")

    monkeypatch.setattr(runtime.threading.Thread, "start", start_e_interrumpir)
    with pytest.raises(BaseException) as result:
        controller.launch(request)
    for hilo in hilos:
        hilo.join(timeout=2)
        assert not hilo.is_alive()

    assert isinstance(result.value, runtime.BridgeTerminationError)
    waiter.assert_not_called()
    assert closes == [701]
    job.terminate.assert_called_once()
    job.close.assert_called_once()
    assert [e["type"] for e in events] == ["launch_ack"]
