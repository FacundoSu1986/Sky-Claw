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


@pytest.fixture
def admision_fisica(copia: Path, monkeypatch: pytest.MonkeyPatch):
    """Edición diminuta con manifiestos verificables. No ejecuta MO2 ni usa el perfil del operador."""
    import hashlib
    import json
    import os
    from types import SimpleNamespace

    def guardar(ruta, contenido):
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_bytes(contenido)

    paquete = copia / "candidate"
    exe = paquete / "mit/SkyClawApp.exe"
    guardar(exe, b"aplicacion")
    guardar(paquete / "fixtures/wb315-primary.json", json.dumps({"variant": lab.representativa.VARIANTE}).encode())
    aux = paquete / "gpl/SkyClawWB315LL"
    guardar(aux / "motor", b"auxiliar")
    indice = json.dumps(lab.hashes(aux), sort_keys=True, separators=(",", ":")).encode()
    monkeypatch.setattr(port, "_AUXILIAR", hashlib.sha256(indice).hexdigest())
    monkeypatch.setattr(portable, "verificar_instancia", lambda *a: ID)
    home = copia / "controller/home"
    home.mkdir(parents=True)
    for nombre in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
        monkeypatch.setenv(nombre, str(home))
    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    monkeypatch.setattr(port, "os", SimpleNamespace(name="nt", environ=os.environ, path=os.path))
    monkeypatch.setattr(lab, "sys", SimpleNamespace(executable=str(exe), frozen=True))
    mo = copia / "instances" / ID / "mo2"
    for carpeta in ("profiles/WB315RC", "mods", "overwrite", "plugins/skyclaw_bridge"):
        (mo / carpeta).mkdir(parents=True)
    guardar(mo / "ModOrganizer.ini", b"[General]\n")
    run = copia / "runs" / ID
    guardar(run / "personal/My Games/Skyrim Special Edition/Skyrim.ini", b"[General]\n")
    guardar(run / "game/Data/Skyrim.esm", b"base")
    guardar(run / "manifest.json", b"{}")
    (copia / "reports" / ID).mkdir(parents=True)

    def sellar():
        archivos = lab.hashes(paquete)
        archivos.pop("manifest.json", None)
        sello = paquete / "manifest.json"
        guardar(sello, json.dumps({"schema": 1, "files": archivos}).encode())
        datos = {"edition": "wb315-g43-v1", "run_id": ID, "manifest_sha256": lab.digest(sello)}
        guardar(copia / "portable.json", json.dumps(datos).encode())

    sellar()
    with port.vincular(port.admitir(copia, ID, frozen=True, executable=exe)):
        yield run, sellar


def test_mo2_separa_su_perfil_de_los_cinco_destinos_del_motor(admision_fisica, monkeypatch):
    run, _ = admision_fisica
    padre = {"USERPROFILE": "controlador", "HOMEPATH": "origen", "TMPDIR": "otro", "SKYCLAW_ISOLATED": "1"}
    ent = lab.mo2_environment(padre, run)
    mo2 = run.parents[1] / "instances" / ID / "mo2"
    perfil = mo2.parent / "launcher"
    assert padre["USERPROFILE"] == "controlador" and ent["SKYCLAW_ISOLATED"] == "1"
    inventario = lab.transaction.inventory(run)
    cache = Path(ent["USERPROFILE"]) / "AppData/Local/Video/cache"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(b"uso exclusivo del lanzador")
    abrir = Path.open

    def acceso(ruta, *args, **kwargs):
        if ruta == cache:
            raise PermissionError("el lanzador conserva la caché abierta")
        return abrir(ruta, *args, **kwargs)

    monkeypatch.setattr(Path, "open", acceso)
    assert lab.transaction.inventory(run) == inventario
    with pytest.raises(PermissionError):
        lab.transaction.inventory(cache)
    assert ent["HOMEDRIVE"] + ent["HOMEPATH"] == ent["HOME"] == ent["USERPROFILE"]
    assert ent["TMPDIR"] == ent["TMP"] == ent["TEMP"]
    for clave in ("HOME", "TEMP", "APPDATA", "LOCALAPPDATA", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        assert Path(ent[clave]).is_dir() and Path(ent[clave]).is_relative_to(perfil)
    for destino in lab.wrye_mutation_targets(run, mo2, "WB315RC"):
        assert not perfil.is_relative_to(destino) and not destino.is_relative_to(perfil)
    with pytest.raises((FileExistsError, ValueError)):
        lab.mo2_environment(padre, run)


def test_no_se_crea_el_perfil_para_otro_run_o_durante_la_preparacion(copia: Path):
    with port.preparacion(copia, ID), pytest.raises(ValueError):
        lab.mo2_environment({}, copia / "runs" / ID)
    with port.vincular(port.Sesion(copia, ID, portable.Salida(copia, ID, OTRA))), pytest.raises(ValueError):
        lab.mo2_environment({}, copia / "runs" / OTRA)
    assert not (copia / "instances").exists()


@pytest.mark.parametrize("cambio", ["sin_cambios", "sustitucion", "nuevo_manifiesto", "otro_run", "variante"])
def test_cierre_revalida_la_misma_edicion_sin_solicitar_otra_sesion(admision_fisica, cambio):
    run, sellar = admision_fisica
    raiz = run.parents[1]
    sesion = port.actual()
    if cambio in {"sustitucion", "nuevo_manifiesto"}:
        (raiz / "candidate/mit/SkyClawApp.exe").write_bytes(b"distinta")
        if cambio == "nuevo_manifiesto":
            sellar()
    if cambio == "sin_cambios":
        lab._revalidar_candidato(raiz, ID, variant=False)
    else:
        with pytest.raises(ValueError):
            lab._revalidar_candidato(raiz, OTRA if cambio == "otro_run" else ID, variant=cambio == "variante")
    assert port.actual() is sesion and not sesion.salida.solicitada()


@pytest.mark.parametrize("caso", ["integro", "sin_salida", "perdida", "no_vacio", "forzado", "otro_job", "al_abrir"])
async def test_error_de_captura_no_inicia_wb_ni_concede_rollback(admision_fisica, monkeypatch, caso):
    import asyncio
    import contextlib
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import psutil

    from sky_claw.local.mo2 import vfs_attestation

    run, _ = admision_fisica
    raiz = run.parents[1]
    receta = {
        "scenario": "merge",
        "baseline": {"path": "base", "sha256": "a" * 64},
        "order": ["Skyrim.esm"],
        "expected_inputs": {},
    }
    monkeypatch.setattr(lab, "resolve_prepared", lambda *a: receta)
    monkeypatch.setattr(lab, "install_native_bridge", Mock())
    monkeypatch.setattr(lab, "external_dll_search", contextlib.nullcontext)
    monkeypatch.setattr(psutil, "process_iter", lambda *_: ())
    monkeypatch.setattr(
        vfs_attestation, "build_attestation_challenge", lambda **k: SimpleNamespace(profile_fingerprint="a" * 64)
    )
    launcher, cerrar, restaurar = Mock(), Mock(), Mock()
    monkeypatch.setattr(lab.subprocess, "Popen", Mock(return_value=launcher))
    monkeypatch.setattr(port, "cerrar_lanzador", cerrar)
    monkeypatch.setattr(lab.transaction, "restore", restaurar)
    cola = asyncio.Queue()
    ack = dict(type="launch_ack", job_object="job-health", containment=lab.JOB_LIST_V1)
    salida = dict(
        type="event",
        event="worker_exit",
        job_object="job-health",
        exit_code=0,
        job_empty=caso != "no_vacio",
        wait_ok=True,
        job_empty_without_termination=caso != "forzado",
    )

    async def responder(job, **_):
        actual = job.job_id if caso != "otro_job" else OTRA
        cola.put_nowait({**ack, "job_id": actual})
        if caso != "sin_salida":
            cola.put_nowait({**salida, "job_id": actual})
        health = Mock(success=True)
        health.to_dict.return_value = dict(job_id=job.job_id, success=True, exit_code=0)
        return health

    broker = Mock(
        start=AsyncMock(),
        wait_until_ready=AsyncMock(),
        submit=responder,
        open_session=AsyncMock(side_effect=ValueError("apertura rechazada")),
        _events=cola,
        _instance_lock_path=raiz / "sin-lock",
        quarantine_reason=None,
        bridge_events_dropped=int(caso == "perdida"),
    )
    broker.cierre_para_recuperacion.return_value = AsyncMock()
    if caso == "al_abrir":
        mo = raiz / "instances" / ID / "mo2"
        mapa = {p: {} for p in lab.wrye_mutation_targets(run, mo, "WB315RC")}
        captura = SimpleNamespace(before=mapa, copies={run: run})
        monkeypatch.setattr(lab.transaction, "capture", Mock(return_value=captura))
        monkeypatch.setattr(lab, "_exigir_captura_local", Mock())
        monkeypatch.setattr(lab.transaction, "observe", Mock(return_value=mapa))
    else:
        monkeypatch.setattr(lab.transaction, "capture", Mock(side_effect=PermissionError("archivo en uso")))
    informe = dict(success=False, passed=False, rollback_forbidden=False)
    verificar_orden = AsyncMock()
    await lab._execute_owned(raiz, "merge", "build", ID, broker, informe, prepared=True, order_check=verificar_orden)
    if caso == "al_abrir":
        verificar_orden.assert_awaited_once()
        assert informe.get("error") == "apertura rechazada"
        broker.open_session.assert_awaited_once()
    else:
        verificar_orden.assert_not_awaited()
        assert informe.get("error_type") == "PermissionError", informe.get("error")
        broker.open_session.assert_not_awaited()
    if caso == "integro":
        cerrar.assert_called_once_with(launcher, port.actual().salida)
        assert informe["launcher_closed"] and informe["terminal_state"] == "not_started"
    else:
        cerrar.assert_not_called()
        assert not informe["launcher_closed"]
    assert informe["candidate_unchanged"] and not informe["passed"] and not informe["confirmed_terminal"]
    assert not lab.can_restore(informe)
    restaurar.assert_not_called()
