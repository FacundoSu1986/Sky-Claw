"""La edición para copias físicas sólo acepta la corrida sellada y pide cierre normal a MO2."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_portable as port
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import portable
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.runtime import BridgeLaunchController

ID = "50445043-0296-44c8-b637-07a684d2f3c7"
OTRA = "50445043-0296-44c8-b637-07a684d2f3c8"


@pytest.fixture
def copia(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    parent = tmp_path / "copias"
    parent.mkdir()
    monkeypatch.setattr(portable, "PADRE", parent)
    raiz = parent / "wb315-g43-01"
    raiz.mkdir()
    return raiz


def test_la_edicion_fisica_no_abre_el_laboratorio_de_vm(copia: Path) -> None:
    with pytest.raises(ValueError, match="VM"):
        lab.admit(copia, frozen=True, machine="host", executable=copia / "candidate/mit/SkyClawApp.exe")
    with pytest.raises(ValueError):
        lab.scoped(copia)
    with pytest.raises(ValueError):
        lab.write(copia / "fuera.json", {})
    with port.preparacion(copia, ID):
        assert lab.ruta_de_sesion(copia / "runs" / ID) == copia / "runs" / ID
        with pytest.raises(ValueError):
            lab.scoped(copia)
        with pytest.raises(ValueError):
            lab.ruta_de_sesion(copia.parent / "wb315-g43-02" / "runs" / ID)
        with pytest.raises(ValueError):
            lab.ruta_de_sesion(copia / "runs" / OTRA)
    with pytest.raises(ValueError):
        lab.ruta_de_sesion(copia)


@pytest.mark.parametrize("nombre", ["wb315-rc-00", "WB315-g43-01", "wb315-g43-x1", "wb315-g43-099", "otro"])
def test_la_raiz_no_se_elige_por_configuracion(copia: Path, nombre: str) -> None:
    with pytest.raises(ValueError), port.preparacion(copia.with_name(nombre), ID):
        pytest.fail("no debe instalarse el contexto")


@pytest.mark.parametrize("caso", ["timeout", "drift", "cancel", "disconnect", "profile-drift", "unexpected-write"])
def test_en_host_no_se_admiten_inyecciones(copia: Path, caso: str) -> None:
    with pytest.raises(ValueError, match="build"):
        port.exigir_operacion(copia, ID, caso, "WB315RC")


def test_autorizacion_de_instancia_y_perfil(copia: Path) -> None:
    port.exigir_operacion(copia, ID, "build", "WB315RC")
    for uid, perfil in [(ID, "Default"), (ID.upper(), "WB315RC"), ("..", "WB315RC")]:
        with pytest.raises(ValueError):
            port.exigir_operacion(copia, uid, "build", perfil)


def test_proveedor_nativo_solo_en_la_copia_con_juego_sin_steam(copia: Path) -> None:
    mo2 = copia / "instances" / ID / "mo2"
    juego = copia / "runs" / ID / "game"
    mo2.mkdir(parents=True)
    juego.mkdir(parents=True)
    (mo2 / "portable.txt").write_bytes(b"")
    (mo2 / "ModOrganizer.exe").write_bytes(b"MO2")
    (juego / "SkyrimSE.exe").write_bytes(b"juego")
    for ruta, game in ((mo2, juego), (mo2, copia / "runs" / OTRA / "game"), (mo2.parent, juego)):
        with pytest.raises(ValueError):
            portable.verificar_instancia(copia, ruta, game)
    (juego / "steam_api64.dll").write_bytes(b"testigo")
    with pytest.raises(ValueError, match="Steam"):
        portable.verificar_instancia(copia, mo2, juego)


def test_no_inicia_si_no_esta_congelado_o_si_el_exe_es_otro(copia: Path) -> None:
    with pytest.raises(ValueError, match="congelad"):
        port.admitir(copia, ID, frozen=False, executable=copia / "candidate/mit/SkyClawApp.exe")
    with pytest.raises(ValueError, match="imagen"):
        port.admitir(copia, ID, frozen=True, executable=copia / "otro.exe")


def test_cierre_solo_consume_la_solicitud_de_su_lanzamiento(copia: Path) -> None:
    (copia / "controller").mkdir()
    ticket = portable.Salida(copia, ID, OTRA)
    assert not ticket.solicitada()
    proceso = Mock()
    proceso.poll.return_value = None

    def salida_qt(*, timeout: int) -> int:
        assert timeout == 30 and ticket.solicitada()
        ticket.confirmar()
        return 0

    proceso.wait.side_effect = salida_qt
    port.cerrar_lanzador(proceso, ticket)
    proceso.terminate.assert_not_called()
    proceso.kill.assert_not_called()
    proceso.wait.assert_called_once()
    assert ticket.solicitada() and ticket.confirmada()
    assert not portable.Salida(copia, ID, ID).solicitada()
    assert not portable.Salida(copia, OTRA, OTRA).solicitada()


def test_qt_solo_se_puede_cerrar_si_no_quedan_jobs_ni_monitores() -> None:
    import threading

    controller = object.__new__(BridgeLaunchController)
    controller._lock = threading.Lock()
    controller._stopping = False
    controller._launching = 0
    controller._terminalidad_incierta = False
    controller._jobs = {"trabajo": Mock()}
    controller._monitors = set()
    assert not controller.preparar_salida_normal()
    assert not controller._stopping
    controller._jobs.clear()
    monitor = Mock()
    monitor.is_alive.return_value = True
    controller._monitors.add(monitor)
    assert not controller.preparar_salida_normal()
    monitor.is_alive.return_value = False
    assert controller.preparar_salida_normal()
    assert controller._stopping


@pytest.mark.asyncio
async def test_preparacion_en_frio_no_habilita_el_motor(copia: Path) -> None:
    import asyncio

    with port.preparacion(copia, ID):
        assert await asyncio.to_thread(lab.ruta_de_sesion, copia / "runs" / ID) == copia / "runs" / ID
        with pytest.raises(ValueError, match="bajo reserva"):
            await lab.execute(copia, "merge", "build", prepared_run_id=ID)
        with pytest.raises(ValueError, match="anidada"), port.preparacion(copia, OTRA):
            pytest.fail("dos sesiones en el mismo contexto")
    assert not list(copia.iterdir())
    assert port.actual() is None


def test_sin_salida_normal_no_se_declara_cerrado_ni_se_termina(copia: Path) -> None:
    import subprocess

    (copia / "controller").mkdir()
    proceso = Mock()
    proceso.poll.return_value = None
    proceso.wait.side_effect = subprocess.TimeoutExpired("MO2", 30)
    with pytest.raises(subprocess.TimeoutExpired):
        port.cerrar_lanzador(proceso, portable.Salida(copia, ID, OTRA))
    proceso.terminate.assert_not_called()
    proceso.kill.assert_not_called()


def test_el_catalogo_de_la_copia_conserva_los_cinco_pines_de_joblist() -> None:
    assert portable.MO2_AUDIT_SHA256 == lab.MO2_AUDIT_SHA256
    assert portable.USVFS_AUDIT_SHA256 == lab.USVFS_AUDIT_SHA256
    assert len(portable.USVFS_AUDIT_SHA256) == 4


@pytest.mark.parametrize("desvio", ["otra_corrida", "fuera", "otro_mo2", "otra_raiz", "instrumentado"])
def test_preparar_valida_destinos_antes_de_acceder_al_material(
    copia: Path, monkeypatch: pytest.MonkeyPatch, desvio: str
) -> None:
    lectura = Mock(side_effect=AssertionError("se leyó material antes de validar los destinos"))
    copiar = Mock(side_effect=AssertionError("no se debe copiar"))
    monkeypatch.setattr(lab, "read", lectura)
    monkeypatch.setattr(lab.shutil, "copytree", copiar)
    root = copia if desvio != "otra_raiz" else copia.parent / "wb315-g43-02"
    run = copia / "runs" / (OTRA if desvio == "otra_corrida" else ID)
    if desvio == "fuera":
        run = copia.parent / "ajena"
    mo = copia / "instances" / (OTRA if desvio == "otro_mo2" else ID) / "mo2"
    with port.preparacion(copia, ID), pytest.raises(ValueError, match="preparación"):
        lab.prepare(root, "merge", run, mo, instrumented=desvio == "instrumentado")
    lectura.assert_not_called()
    copiar.assert_not_called()
    assert not run.exists() and not mo.exists()


@pytest.mark.parametrize("estado", ["sin_proceso", "cerrado", "sin_confirmacion"])
def test_cierre_sin_acuse_de_qt_no_es_salida_normal(copia: Path, estado: str) -> None:
    (copia / "controller").mkdir()
    ticket = portable.Salida(copia, ID, OTRA)
    proceso = Mock()
    proceso.poll.return_value = None if estado == "sin_confirmacion" else 0
    proceso.wait.return_value = 0
    with pytest.raises(OSError):
        port.cerrar_lanzador(None if estado == "sin_proceso" else proceso, ticket)
    assert ticket.solicitada() == (estado == "sin_confirmacion")
    proceso.terminate.assert_not_called()
    proceso.kill.assert_not_called()


def _controller(tmp_path: Path, events: list) -> BridgeLaunchController:
    worker = tmp_path / "worker.exe"
    worker.write_bytes(b"doble")
    return BridgeLaunchController(
        organizer=Mock(),
        worker_executable=worker,
        worker_prefix=("--vfs-worker",),
        descriptor_path=tmp_path / "control.json",
        jobs_root=tmp_path,
        send_event=events.append,
        job_factory=Mock(),
        process_waiter=lambda h: (True, 0),
        process_handle_closer=lambda h: None,
        job_empty_timeout_s=0,
    )


@pytest.mark.parametrize("caso", ["supervivientes", "espera", "cierre", "vacio"])
def test_monitor_exige_terminalidad_antes_de_salida_qt(tmp_path: Path, caso: str) -> None:
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.runtime import LaunchRequest, _RunningJob

    events = []
    control = _controller(tmp_path, events)
    job = Mock()
    job.active_processes.return_value = 1 if caso == "supervivientes" else 0
    if caso == "cierre":
        job.close.side_effect = OSError("cierre indeterminado")
    if caso == "espera":
        control._process_waiter = lambda h: (False, -1)
    rq = LaunchRequest(ID, "WB315RC", tmp_path / "datos.json", None, "Job-propio")
    work = _RunningJob(rq, 1, job)
    control._jobs[ID] = work
    control._monitor(work)
    assert not control._jobs and len(events) == 1
    if caso == "vacio":
        assert events[0]["event"] == "worker_exit" and control.preparar_salida_normal()
    else:
        assert events[0]["kind"] == "termination_failed"
        assert not control.preparar_salida_normal()
        assert not control.preparar_salida_normal() and not control._stopping


def test_lanzamiento_en_curso_o_fallido_tras_spawn_impide_salida_qt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.runtime import BridgeTerminationError

    control = _controller(tmp_path, [])
    permisos = []

    def fallar(mensaje, iniciar):
        permisos.append(control.preparar_salida_normal())
        iniciar()
        raise OSError("sin acuse")

    monkeypatch.setattr(control, "_launch", fallar)
    with pytest.raises(BridgeTerminationError):
        control.launch({})
    assert not control.preparar_salida_normal()
    assert permisos == [False]
