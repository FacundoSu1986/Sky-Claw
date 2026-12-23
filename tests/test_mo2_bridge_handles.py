"""Cada HANDLE devuelto por MO2 tiene un único cierre, incluso sin monitor."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import runtime
from tests._native_launcher import LanzadorNativoFalso


def _escenario(tmp_path, *, fallo=None, enviar=None, waiter=None, cerrar=None):
    worker = tmp_path / "worker.exe"
    worker.write_bytes(b"fixture")
    manifest = tmp_path / "job.json"
    manifest.write_text("{}", encoding="utf-8")
    cierres = []
    eventos = []
    liberado = threading.Event()
    job = SimpleNamespace(
        assign=Mock(side_effect=AssertionError("no asignar después del spawn")),
        falla_nativa=RuntimeError("recibo nativo falló") if fallo == "recibo" else None,
        terminate=Mock(side_effect=lambda: liberado.set()),
        active_processes=Mock(return_value=0),
        close=Mock(),
    )
    organizer = SimpleNamespace(startApplication=Mock(return_value=123))

    def esperar(_handle):
        assert liberado.wait(2), "el test debe liberar la espera del proceso"
        return True, 0

    def crear(_nombre):
        if fallo == "crear":
            raise runtime.BridgeCommandError("crear")
        return job

    def enviar_evento(evento):
        if fallo == "ack" and evento.get("type") == "launch_ack":
            raise RuntimeError("ack")
        eventos.append(evento)
        if enviar is not None:
            enviar(evento)

    controller = runtime.BridgeLaunchController(
        organizer=organizer,
        worker_executable=worker,
        worker_prefix=("--vfs-worker",),
        descriptor_path=tmp_path / "descriptor.json",
        jobs_root=tmp_path,
        send_event=enviar_evento,
        job_factory=crear,
        process_waiter=waiter or esperar,
        process_handle_closer=cerrar or cierres.append,
        job_empty_timeout_s=0.05,
        native_launcher=LanzadorNativoFalso(),
    )
    mensaje = dict(
        protocol_version=1,
        type="launch_worker",
        job_id="job",
        profile="Prueba",
        manifest_path=str(manifest),
        overwrite_mod=None,
        job_object="Local\\SkyClawVfs-" + "ab" * 16,
    )
    return SimpleNamespace(
        controller=controller,
        mensaje=mensaje,
        cierres=cierres,
        eventos=eventos,
        liberado=liberado,
        job=job,
        organizer=organizer,
    )


@pytest.mark.parametrize("fallo", ["crear", "spawn", "handle_invalido", "recibo", "ack", "monitor"])
def test_fallos_de_launch_cierran_solo_el_handle_que_mo2_entrego(tmp_path, monkeypatch, fallo):
    rig = _escenario(tmp_path, fallo=fallo)
    if fallo == "spawn":
        rig.organizer.startApplication.side_effect = RuntimeError("spawn")
    elif fallo == "handle_invalido":
        rig.organizer.startApplication.return_value = -1
    elif fallo == "monitor":
        monkeypatch.setattr(runtime.threading.Thread, "start", Mock(side_effect=RuntimeError("monitor")))

    with pytest.raises(runtime.BridgeCommandError):
        rig.controller.launch(rig.mensaje)

    assert rig.controller.wait_for_monitors(timeout=0.1) is True
    assert rig.cierres == ([] if fallo in {"crear", "spawn", "handle_invalido"} else [123])
    if fallo == "crear":
        assert rig.organizer.startApplication.call_count == 0
    else:
        assert rig.job.close.call_count == 1
    assert rig.controller._jobs == {}


@pytest.mark.parametrize("terminal", ["natural", "cancel", "timeout", "bridge_loss", "wait_error", "wait_false"])
def test_monitor_es_dueno_unico_del_cierre_en_todas_las_salidas(tmp_path, terminal):
    waiter = None
    if terminal == "wait_error":
        waiter = Mock(side_effect=OSError("espera falló"))
    elif terminal == "wait_false":
        waiter = Mock(return_value=(False, -1))
    rig = _escenario(tmp_path, waiter=waiter)
    rig.controller.launch(rig.mensaje)
    if terminal in {"cancel", "timeout"}:
        rig.controller.cancel(
            dict(protocol_version=1, type="cancel", job_id="job", job_object=rig.mensaje["job_object"])
        )
    elif terminal == "bridge_loss":
        rig.controller.stop()
    else:
        rig.liberado.set()

    assert rig.controller.wait_for_monitors(timeout=1) is True
    assert rig.controller.wait_for_monitors(timeout=0) is True
    assert rig.cierres == [123]
    assert rig.job.close.call_count == 1
    assert rig.eventos[-1]["event"] == ("bridge_error" if terminal.startswith("wait_") else "worker_exit")


def test_fallo_del_cierre_del_proceso_no_autoriza_terminalidad_ni_reintenta(tmp_path):
    cerrar = Mock(side_effect=OSError("CloseHandle falló"))
    rig = _escenario(tmp_path, cerrar=cerrar)
    rig.controller.launch(rig.mensaje)
    rig.liberado.set()

    assert rig.controller.wait_for_monitors(timeout=1) is True
    assert cerrar.call_args_list == [((123,),)]
    assert rig.eventos[-1]["event"] == "bridge_error"
    assert rig.eventos[-1]["kind"] == "termination_failed"
    assert "CloseHandle" in rig.eventos[-1]["message"]


def test_drenaje_espera_el_envio_terminal_aunque_job_ya_no_este_activo(tmp_path):
    enviando, permitir_envio = threading.Event(), threading.Event()

    def enviar(evento):
        if evento.get("event") == "worker_exit":
            enviando.set()
            assert permitir_envio.wait(2)

    rig = _escenario(tmp_path, enviar=enviar)
    rig.controller.launch(rig.mensaje)
    rig.liberado.set()
    assert enviando.wait(1)
    try:
        assert rig.controller._jobs == {}
        assert rig.controller.wait_for_monitors(timeout=0.01) is False
    finally:
        permitir_envio.set()
    assert rig.controller.wait_for_monitors(timeout=1) is True


def test_fallo_antes_del_monitor_no_espera_al_job_en_hilo_de_launch(tmp_path):
    rig = _escenario(tmp_path, fallo="ack")
    rig.job.active_processes.side_effect = AssertionError("consultar/pollear aquí bloquearía Qt")

    with pytest.raises(runtime.BridgeTerminationError):
        rig.controller.launch(rig.mensaje)

    assert rig.cierres == [123]
    assert rig.job.active_processes.call_count == 0
    assert rig.job.terminate.call_count == 1
    assert rig.job.close.call_count == 1


def test_drenaje_tiene_un_presupuesto_total_y_conserva_hilos_pendientes(tmp_path):
    rig = _escenario(tmp_path)
    rig.controller.launch(rig.mensaje)
    inicio = time.monotonic()
    try:
        assert rig.controller.wait_for_monitors(timeout=0.01) is False
        assert time.monotonic() - inicio < 0.5
        assert rig.cierres == []
    finally:
        rig.liberado.set()
    assert rig.controller.wait_for_monitors(timeout=1) is True
    assert rig.cierres == [123]


def test_drenaje_incluye_un_spawn_en_curso_que_stop_desautoriza(tmp_path):
    rig = _escenario(tmp_path)
    creando, permitir_spawn = threading.Event(), threading.Event()
    errores = []

    def spawn(*_args):
        creando.set()
        assert permitir_spawn.wait(2)
        return 123

    def lanzar():
        try:
            rig.controller.launch(rig.mensaje)
        except runtime.BridgeTerminationError as exc:
            errores.append(exc)

    rig.organizer.startApplication.side_effect = spawn
    hilo = threading.Thread(target=lanzar)
    hilo.start()
    assert creando.wait(1)
    try:
        rig.controller.stop()
        assert rig.controller.wait_for_monitors(timeout=0.01) is False
    finally:
        permitir_spawn.set()
        hilo.join(1)
    assert rig.controller.wait_for_monitors(timeout=1) is True
    assert errores
    assert rig.cierres == [123]
    assert rig.eventos == []


@pytest.mark.parametrize("fallo", [None, "wait", "exit"])
def test_espera_nativa_presta_handle_y_nunca_lo_cierra(tmp_path, monkeypatch, fallo):
    def codigo_de_salida(_handle, salida):
        salida._obj.value = 7
        return fallo != "exit"

    kernel = SimpleNamespace(
        WaitForSingleObject=Mock(return_value=0xFFFFFFFF if fallo == "wait" else 0),
        GetExitCodeProcess=Mock(side_effect=codigo_de_salida),
        CloseHandle=Mock(return_value=True),
    )
    monkeypatch.setattr(runtime.sys, "platform", "win32")
    monkeypatch.setattr(runtime.ctypes, "WinDLL", lambda *_a, **_k: kernel, raising=False)
    monkeypatch.setattr(runtime.ctypes, "get_last_error", lambda: 6, raising=False)

    if fallo is not None:
        with pytest.raises(runtime.BridgeCommandError):
            runtime.wait_for_process_handle(123)
    else:
        assert runtime.wait_for_process_handle(123) == (True, 7)
    kernel.CloseHandle.assert_not_called()
    runtime.close_process_handle(123)
    kernel.CloseHandle.assert_called_once_with(123)


def test_cierre_nativo_false_no_puede_pasar_por_exito(monkeypatch):
    kernel = SimpleNamespace(CloseHandle=Mock(return_value=False))
    monkeypatch.setattr(runtime.sys, "platform", "win32")
    monkeypatch.setattr(runtime.ctypes, "WinDLL", lambda *_a, **_k: kernel, raising=False)
    monkeypatch.setattr(runtime.ctypes, "get_last_error", lambda: 6, raising=False)

    with pytest.raises(runtime.BridgeTerminationError, match="CloseHandle.*6"):
        runtime.close_process_handle(123)
    kernel.CloseHandle.assert_called_once_with(123)


def test_un_segundo_cierre_no_oculta_el_fallo_del_primero(tmp_path):
    cerrar = Mock(side_effect=OSError("CloseHandle falló"))
    rig = _escenario(tmp_path, cerrar=cerrar)
    running = runtime._RunningJob(request=SimpleNamespace(), process_handle=123, job_object=rig.job)

    primero = rig.controller._close_process_handle(running)
    segundo = rig.controller._close_process_handle(running)

    assert primero is not None
    assert segundo == primero
    cerrar.assert_called_once_with(123)
