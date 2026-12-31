"""El nuevo orden de LOOT se incorpora en la sesión abierta sólo dentro de su operación."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import Mock

import pytest

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_activa as viva
from sky_claw.local.mo2.vfs_broker import VfsBrokerError
from tests.test_wb315_vista_activa import ID, PERFIL, RUTAS, escenario
from tests.test_wb315_vista_broker import instancia

JOB = "b5e865c0-b5c4-4639-aba4-36c130a8cc8c"


def _sesion(raiz):
    mo, juego, org, vista = escenario(raiz)
    vista["archivos"]["otro.esp"] = str(mo / "mods/Otro/Otro.esp")
    vista["orden"]["otro.esp"] = 1
    rutas = [*RUTAS, "Otro.esp"]
    previa = viva.huella(mo, juego, vista)
    futuro = {**vista, "orden": {"otro.esp": 0, "datos.esp": 1, "inactivo.esp": -1}}
    nueva = viva.huella(mo, juego, futuro)
    return mo, org, rutas, previa, nueva, vista["orden"], futuro["orden"]


@pytest.mark.parametrize(
    "caso",
    [
        "normal",
        "orden_incorrecto",
        "otro_perfil",
        "error",
        "ocupado",
        "vencida",
        "tercero",
        "sin_aviso",
        "otra_herramienta",
        "repeticion",
    ],
)
def test_solo_recarga_la_vista_vieja_del_sort_y_responde_tras_el_aviso_de_qt(tmp_path, caso):
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import orden_loot

    mo, org, rutas, previa, nueva, ram, esperado = _sesion(tmp_path)
    mensaje = orden_loot.solicitud(ID, PERFIL, rutas, JOB, previa, nueva, 4.0)
    assert mensaje["type"] == "asentar_orden_loot"
    respuestas, avisos, recargas, pendientes = [], [], [], []
    consumir = Mock(return_value=caso != "ocupado")

    def suscribir(callback, inmediato):
        assert inmediato is False
        avisos.append(callback)
        return caso != "sin_aviso"

    def recargar(guardar):
        assert guardar is False and avisos and not respuestas
        recargas.append(guardar)
        if caso == "error":
            raise RuntimeError("sin lectura")

    org.onNextRefresh, org.refresh = suscribir, recargar
    if caso == "vencida":
        mensaje["vence_ns"] = time.monotonic_ns() - 1
    if caso == "tercero":
        ram.update({"datos.esp": -1, "inactivo.esp": 0})
    if caso == "otra_herramienta":
        mensaje["tool"] = "otro"
    if caso == "repeticion":
        ram.update(esperado)
    orden_loot.asentar(mensaje, mo, org, consumir, respuestas.append, pendientes.append)
    if caso in ("normal", "orden_incorrecto", "otro_perfil"):
        assert recargas == [False] and not respuestas
        consumir.assert_called_once_with(JOB, PERFIL)
        if caso != "orden_incorrecto":
            ram.update(esperado)
        if caso == "otro_perfil":
            org.profileName = lambda: "Otro"
    elif caso != "error":
        assert not recargas
    if avisos:
        avisos[0]()
        avisos[0]()
    assert len(pendientes) <= 1
    for terminar in pendientes:
        terminar()
    assert len(respuestas) == 1
    assert respuestas[0]["wb315"] == {"id": ID, "huella": nueva if caso == "normal" else None}
    assert not any(tmp_path.iterdir())


async def test_un_asentamiento_exige_el_prestamo_y_conexion_del_mismo_turno(tmp_path):
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import orden_loot

    mo, org, rutas, previa, nueva, ram, esperado = _sesion(tmp_path)
    async with instancia(tmp_path, mo) as (broker, (leer, enviar, _)):

        async def asentar(turno):
            await broker.asentar_orden_loot(mo, PERFIL, rutas, turno, JOB, previa, nueva)

        with pytest.raises(VfsBrokerError):
            await asentar(1)
        async with broker.prestamo_etapa6(construir=False):
            with pytest.raises(VfsBrokerError):
                await asentar(2)

            async def atender():
                pendiente, eventos = [], []
                org.onNextRefresh = lambda funcion, _: pendiente.append(funcion) is None
                org.refresh = lambda _: ram.update(esperado)
                mensaje = await leer()
                assert mensaje["type"] == "asentar_orden_loot"
                orden_loot.asentar(
                    mensaje, mo, org, lambda j, p: (j, p) == (JOB, PERFIL), eventos.append, pendiente.append
                )
                assert not eventos
                pendiente[0]()
                assert not eventos
                pendiente[1]()
                await enviar(eventos[0])

            hilo = asyncio.create_task(atender())
            await asentar(1)
            await hilo
        assert not broker.trabajo_en_curso and broker.quarantine_reason is None


@pytest.mark.parametrize("caso", ["ok", "fallo", "otra", "inactivo", "perfil", "id", "invalido"])
def test_el_puente_solo_admite_una_recarga_del_ultimo_sort_cerrado(tmp_path, caso):
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import runtime
    from tests.test_mo2_bridge_plugin import JOB_OBJECT, LanzadorNativoFalso, _JobObject, _Organizer

    mo = _Organizer()
    archivos = tmp_path / "jobs"
    archivos.mkdir()
    manifiesto = archivos / "job.json"
    manifiesto.write_text("{}", encoding="utf-8")
    exe = tmp_path / "SkyClawApp.exe"
    exe.write_bytes(b"doble")
    eventos = []
    ctl = runtime.BridgeLaunchController(
        organizer=mo,
        worker_executable=exe,
        worker_prefix=("--vfs-worker",),
        descriptor_path=manifiesto,
        jobs_root=archivos,
        send_event=eventos.append,
        job_factory=lambda _: _JobObject(),
        process_waiter=lambda _: (mo.release.wait(2), 1 if caso == "fallo" else 0),
        process_handle_closer=lambda _: None,
        native_launcher=LanzadorNativoFalso(),
    )
    mensaje = {
        "protocol_version": runtime.PROTOCOL_VERSION,
        "type": "launch_worker",
        "job_id": JOB,
        "profile": PERFIL,
        "manifest_path": str(manifiesto),
        "overwrite_mod": None,
        "job_object": JOB_OBJECT,
    }
    if caso != "otra":
        mensaje["asentar_loot"] = 1 if caso == "invalido" else True
    if caso == "invalido":
        with pytest.raises(runtime.BridgeCommandError):
            ctl.launch(mensaje)
        assert not mo.calls and not ctl.consumir_orden_loot(JOB, PERFIL)
        return
    ctl.launch(mensaje)
    try:
        assert not ctl.consumir_orden_loot(JOB, PERFIL)
    finally:
        mo.release.set()
        assert ctl.wait_for_monitors(timeout=2)
    assert eventos[-1]["event"] == "worker_exit"
    if caso == "inactivo":
        ctl.stop()
    aceptado = ctl.consumir_orden_loot("otro" if caso == "id" else JOB, "otro" if caso == "perfil" else PERFIL)
    assert aceptado is (caso == "ok")
    assert not ctl.consumir_orden_loot(JOB, PERFIL)
    # Una recarga de LOOT no consume el permiso independiente para habilitar el mod.
    assert not ctl.admitir_wb315("otro", PERFIL, True)
    assert not ctl.admitir_wb315(JOB, "otro", True)
    vigente = caso in ("ok", "perfil", "id")
    assert ctl.admitir_wb315(JOB, PERFIL, False) is vigente
    assert ctl.admitir_wb315(JOB, PERFIL, True) is vigente
    assert not ctl.admitir_wb315(JOB, PERFIL, True)


@pytest.mark.parametrize(
    "caso", ["recargar", "ya_visible", "igual", "tercero", "perfil", "sesion", "cambio", "aviso_vacio", "tardia"]
)
async def test_solo_se_asienta_un_reordenamiento_de_la_misma_lista(tmp_path, monkeypatch, caso):
    from contextlib import asynccontextmanager

    from sky_claw.local.mo2 import wb315_orden as orden
    from tests.test_wb315_diagnostico_activo import componentes
    from tests.test_wb315_prevision import NOR, SUR

    _, mo, juego, perfil, _, _ = componentes(tmp_path, monkeypatch)
    directorio = mo / "profiles" / perfil

    class Sesion:
        turno = 1
        ocupada = False
        vista = ""
        llamadas = 0

        @asynccontextmanager
        async def prestamo_etapa6(self, *, construir):
            assert not construir and not self.ocupada
            self.ocupada = True
            try:
                yield
            finally:
                self.ocupada = False

        def exigir_vista_vigente_wb315(self, turno):
            assert self.ocupada
            if self.turno != turno:
                raise VfsBrokerError("sesión distinta")

        async def consultar_vista_wb315(self, raiz, nombre, rutas):
            assert self.ocupada and (raiz, nombre) == (mo, perfil)
            assert NOR in rutas and SUR in rutas
            return self.turno, self.vista

        async def asentar_orden_loot(self, raiz, nombre, rutas, turno, job_id, previa, nueva):
            assert self.ocupada and (raiz, nombre, job_id, turno) == (mo, perfil, JOB, self.turno)
            assert (self.vista, inicial.vista, final.vista) == (previa, previa, nueva)
            self.llamadas += 1
            if caso == "tardia":
                self.turno += 1
            if caso != "aviso_vacio":
                self.vista = nueva

    broker = Sesion()
    inicial = orden.capturar(mo, juego, perfil)
    broker.vista = inicial.vista
    entrega = await orden.antes(broker, mo, juego, perfil)
    if caso != "igual":
        for nombre in ("plugins.txt", "loadorder.txt"):
            ruta = directorio / nombre
            raw = ruta.read_text("utf8")
            ruta.write_text(raw.replace(NOR, "TEMPO").replace(SUR, NOR).replace("TEMPO", SUR), "utf8")
    final = orden.capturar(mo, juego, perfil)
    if caso == "ya_visible":
        broker.vista = final.vista
    if caso == "tercero":
        broker.vista = "e" * 64
    if caso == "sesion":
        broker.turno = 2
    if caso == "perfil":
        with (directorio / "modlist.txt").open("ab") as archivo:
            archivo.write(b"# comentario nuevo\n")
    if caso == "cambio":
        ruta = mo / "mods/Mayor" / NOR
        ruta.write_bytes(ruta.read_bytes() + b"cambio")
    if caso in ("recargar", "ya_visible", "igual"):
        assert await entrega.asentar(broker, JOB) is (caso == "recargar")
        assert broker.vista == final.vista
    else:
        with pytest.raises((ValueError, VfsBrokerError)):
            await entrega.asentar(broker, JOB)
    assert broker.llamadas == int(caso in ("recargar", "aviso_vacio", "tardia"))
    assert not broker.ocupada


@pytest.mark.parametrize("caso", ["privado", "error", "otro", "normal", "sin_vista"])
async def test_runner_solo_entrega_el_job_exitoso_del_perfil_optado(tmp_path, monkeypatch, caso):
    from unittest.mock import AsyncMock

    from sky_claw.local.loot.cli import LOOTPreconditionError
    from sky_claw.local.mo2 import wb315_orden as orden
    from tests.test_loot_visibilidad_brokered import _BrokerQueCaptura, _runner

    broker = _BrokerQueCaptura(success=caso != "error")
    runner = _runner(tmp_path, broker)
    if caso in ("privado", "error", "sin_vista"):
        (tmp_path / "MO2/profiles/Default/Skyrim.ini").write_bytes(b"[Launcher]\r\nbEnableFileSelection=1\r\n")
    if caso != "normal":
        broker.perfil_lectura_wb315 = "Distinto" if caso == "otro" else "Default"
    antes = AsyncMock()
    antes.return_value.asentar = AsyncMock(return_value=True)
    monkeypatch.setattr(orden, "antes", antes)
    if caso == "sin_vista":
        antes.side_effect = ValueError("MO2 no coincide")
        with pytest.raises(LOOTPreconditionError):
            await runner.sort()
        assert not broker.jobs
        return
    await runner.sort()
    [job] = broker.jobs
    assert antes.await_count == int(caso in ("privado", "error"))
    assert not antes.return_value.asentar.await_count
    assert await runner.asentar_tras_sort() is (caso == "privado")
    if caso == "privado":
        antes.return_value.asentar.assert_awaited_once_with(broker, job.job_id)
    else:
        antes.return_value.asentar.assert_not_awaited()
    assert await runner.asentar_tras_sort() is False


def test_mo2_252_notifica_antes_de_recalcular_plugins(tmp_path):
    """OrganizerCore::onDirectoryRefreshed invoca los callbacks antes de refreshLists."""
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import orden_loot

    mo, org, rutas, anterior, nueva, ram, esperado = _sesion(tmp_path)
    mensaje = orden_loot.solicitud(ID, PERFIL, rutas, JOB, anterior, nueva, 5)
    respuestas, tareas_qt, emitidas = [], [], []
    org.onNextRefresh = lambda avisar, _: emitidas.append(avisar) is None
    org.refresh = Mock()
    orden_loot.asentar(mensaje, mo, org, lambda *_: True, respuestas.append, tareas_qt.append)
    org.refresh.assert_called_once_with(False)
    [aviso] = emitidas
    aviso()
    assert not respuestas, "El aviso todavía expone la lista vieja de MO2"
    ram.update(esperado)
    [siguiente] = tareas_qt
    siguiente()
    assert [r["wb315"] for r in respuestas] == [{"id": ID, "huella": nueva}]


@pytest.mark.parametrize(
    "ini",
    [
        None,
        b"[General]\nsLanguage=ENGLISH\n",
        b"[Launcher]\nbEnableFileSelection=0\n",
        b"[DEFAULT]\nbEnableFileSelection=1\n[Launcher]\n",
        b"[Launcher]\nbEnableFileSelection=1\n[Launcher]\nbEnableFileSelection=1\n",
    ],
)
async def test_el_perfil_nuevo_se_diagnostica_antes_de_pedir_permiso_y_antes_del_job(tmp_path, monkeypatch, ini):
    from unittest.mock import AsyncMock

    from sky_claw.local.loot.cli import LOOTPreconditionError
    from sky_claw.local.mo2 import wb315_orden as orden
    from tests.test_loot_visibilidad_brokered import _BrokerQueCaptura, _runner

    broker = _BrokerQueCaptura()
    runner = _runner(tmp_path, broker)
    archivo = tmp_path / "MO2/profiles/Default/Skyrim.ini"
    if ini is not None:
        archivo.write_bytes(ini)
    assert await runner.motivo_si_el_backend_no_puede_servir() is None
    broker.perfil_lectura_wb315 = "Default"
    antes = AsyncMock()
    monkeypatch.setattr(orden, "antes", antes)
    motivo = await runner.motivo_si_el_backend_no_puede_servir()
    assert motivo and "bEnableFileSelection=1" in motivo and "Skyrim.ini" in motivo
    with pytest.raises(LOOTPreconditionError, match="Skyrim.ini"):
        await runner.sort()
    antes.assert_not_awaited()
    assert not broker.jobs
    assert (archivo.read_bytes() if archivo.exists() else None) == ini
    archivo.write_bytes(b"[Launcher]\r\nbEnableFileSelection=1\r\n")
    assert await runner.motivo_si_el_backend_no_puede_servir() is None
    archivo.write_bytes(b"[General]\n")
    with pytest.raises(LOOTPreconditionError, match="Skyrim.ini"):
        await runner.sort()
    antes.assert_not_awaited()
    assert not broker.jobs


@pytest.mark.parametrize("caso", ["sin_registro", "otro_registro", "sin_traspaso", "terminado_por_fuerza"])
def test_solo_el_monitor_del_lanzamiento_propio_puede_entregar_el_orden(tmp_path, caso):
    from types import SimpleNamespace

    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import runtime
    from tests.test_vfs_terminalidad_explicita import _controller

    job = SimpleNamespace(active_processes=lambda: 0, close=lambda: None)
    ctl, eventos = _controller(tmp_path, waiter=lambda _: (True, 0), job=job)
    solicitud = runtime.LaunchRequest(JOB, PERFIL, tmp_path / "job.json", None, "Local\\propio", asentar_loot=True)
    actual = runtime._RunningJob(solicitud, 12, job)
    actual.monitor_claimed = caso != "sin_traspaso"
    actual.forced_termination_requested = caso == "terminado_por_fuerza"
    otro = runtime._RunningJob(solicitud, 13, job)
    if caso != "sin_registro":
        ctl._jobs[JOB] = otro if caso == "otro_registro" else actual
    ctl._monitor(actual)
    if caso == "otro_registro":
        assert ctl._jobs[JOB] is otro
        ctl._jobs.pop(JOB)
    else:
        assert eventos[-1]["event"] == "worker_exit"
        assert eventos[-1]["job_empty_without_termination"] is (caso != "terminado_por_fuerza")
    assert not ctl.consumir_orden_loot(JOB, PERFIL)


async def test_el_runner_liga_el_sort_privado_a_una_sola_transaccion(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from sky_claw.local.mo2 import wb315_orden as orden
    from tests.test_loot_visibilidad_brokered import _BrokerQueCaptura, _runner

    broker = _BrokerQueCaptura(success=True)
    runner = _runner(tmp_path, broker)
    (tmp_path / "MO2/profiles/Default/Skyrim.ini").write_bytes(b"[Launcher]\r\nbEnableFileSelection=1\r\n")
    broker.perfil_lectura_wb315 = "Default"
    antes = AsyncMock()
    antes.return_value.asentar = AsyncMock(return_value=False)
    monkeypatch.setattr(orden, "antes", antes)
    await runner.sort()
    [job] = broker.jobs
    assert await runner.asentar_tras_sort_con_transaccion(73) is False
    assert await runner.asentar_tras_sort_con_transaccion(74) is False
    antes.return_value.asentar.assert_awaited_once_with(broker, job.job_id, tx_loot=73)
