"""N1/N2: ninguna identidad observada por PID concede autoridad al worker."""

from __future__ import annotations

import ast
import asyncio
import pathlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from sky_claw.local.mo2 import vfs_arranque, vfs_job_identity, vfs_worker
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import runtime

ESCENARIOS_HISTORICOS = (
    "ppid-historico",
    "csrss.exe",
    "winlogon.exe",
    "query-minima-error5",
    "pid-reutilizado-despues-snapshot",
    "reapertura-worker-701-702",
)


@pytest.mark.parametrize("escenario", ESCENARIOS_HISTORICOS)
def test_la_identidad_del_worker_no_consulta_pids_ajenos(escenario):
    # Arrange: los ids del censo son hostiles aun cuando self sí está en su Job.
    trampa = Mock(side_effect=AssertionError(f"{escenario}: el censo no autoriza abrir procesos"))
    api = SimpleNamespace(
        abrir_job=Mock(return_value=801),
        proceso_actual_en_job=Mock(return_value=True),
        banderas_de_limite=Mock(return_value=8192),
        contabilidad=Mock(return_value=(2, 2)),
        descendientes_vivos=trampa,
        proceso_en_job=trampa,
        terminar_proceso=trampa,
        cerrar=Mock(),
    )

    # Act: la pertenencia propia complementa el lanzamiento nativo previo.
    proof = vfs_job_identity.verificar_identidad_del_job("Local\\SkyClawVfs-" + "ab" * 16, api=api)

    # Assert: sólo se adquiere/cierra el handle query del Job propio.
    assert proof.procesos_activos == 2
    api.cerrar.assert_called_once_with(801)
    trampa.assert_not_called()


def test_el_aborto_comun_no_intenta_mutar_descendientes_observados(monkeypatch, tmp_path):
    # El mismo aborto sirve al entry liviano y a worker_main.
    monkeypatch.setattr(vfs_arranque, "directorio_de_logs", lambda: tmp_path)
    trampa = Mock(side_effect=AssertionError("no delegar autoridad a PIDs"))
    monkeypatch.setattr(vfs_arranque, "terminar_descendientes_vivos", trampa, raising=False)

    code = vfs_arranque.abortar_por_identidad("kernel-abort", vfs_job_identity.JobIdentityError("Job incorrecto"))

    assert code == 72
    trampa.assert_not_called()
    texto = (tmp_path / "workers/vfs-worker-kernel-abort.log").read_text(encoding="utf-8")
    assert "Job incorrecto" in texto
    assert "bridge" in texto.lower()


async def test_el_reap_del_worker_usa_el_hijo_propio_sin_taskkill_o_pid():
    class HijoPropio:
        returncode = None

        def __init__(self):
            self._transport = SimpleNamespace(close=Mock())
            self.cierres = 0

        @property
        def pid(self):
            raise AssertionError("ni taskkill ni reapertura del PID del hijo")

        def kill(self):
            self.cierres += 1
            self.returncode = 72

        async def wait(self):
            return self.returncode

    hijo = HijoPropio()

    await vfs_worker._reap_sin_cancelables(hijo)

    assert hijo.cierres == 1
    assert hijo.returncode == 72
    hijo._transport.close.assert_called_once()


def test_el_modulo_de_identidad_no_tiene_aperturas_o_terminaciones_por_pid():
    path = pathlib.Path(vfs_job_identity.__file__)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    llamadas = {
        node.func.attr for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert llamadas.isdisjoint({"OpenProcess", "TerminateProcess", "children", "OpenThread"})


def test_el_bridge_retira_la_adopcion_y_no_dispone_de_aperturas_por_pid():
    tree = ast.parse(pathlib.Path(runtime.__file__).read_text(encoding="utf-8"))
    referencias = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert referencias.isdisjoint({"OpenProcess", "CreateToolhelp32Snapshot", "Process32FirstW", "Process32NextW"})
    assert not hasattr(runtime, "adopt_descendants")
    assert not hasattr(runtime, "_Win32AdoptionApi")


@pytest.mark.parametrize("fallo", [TimeoutError("espera agotada"), OSError("kill rechazado")])
async def test_el_reap_libera_transporte_aun_sin_terminacion_confirmada(monkeypatch, fallo):
    hijo = SimpleNamespace(returncode=None, kill=Mock(), wait=AsyncMock(), _transport=SimpleNamespace(close=Mock()))
    if type(fallo) is OSError:
        hijo.kill.side_effect = fallo
    monkeypatch.setattr(vfs_worker, "_esperar_salida_del_proceso_directo", AsyncMock(side_effect=fallo))

    with pytest.raises(type(fallo), match=str(fallo)):
        await vfs_worker._reap_sin_cancelables(hijo)

    assert hijo.returncode is None  # cerrar transporte no acredita terminalidad
    hijo._transport.close.assert_called_once()
    hijo.wait.assert_not_called()


async def test_cancelacion_con_reap_fallido_no_intenta_reap_dos_veces(monkeypatch, tmp_path):
    hijo = SimpleNamespace(pid=731, returncode=None, stdout=None, stderr=None, _transport=SimpleNamespace(close=Mock()))
    entered = asyncio.Event()

    async def esperar(_hijo):
        entered.set()
        await asyncio.Future()

    sink = SimpleNamespace(job_id="job", emit=AsyncMock())
    reap = AsyncMock(side_effect=OSError("reap incierto"))
    monkeypatch.setattr(vfs_worker.asyncio, "create_subprocess_exec", AsyncMock(return_value=hijo))
    monkeypatch.setattr(vfs_worker, "_esperar_salida_del_proceso_directo", esperar)
    monkeypatch.setattr(vfs_worker, "_reap_sin_cancelables", reap)
    task = asyncio.create_task(
        vfs_worker.run_brokered_process(vfs_worker.VfsProcessSpec(tmp_path / "tool.exe"), event_sink=sink)
    )
    await entered.wait()
    task.cancel()
    with pytest.raises(OSError, match="reap incierto"):
        await task
    reap.assert_awaited_once_with(hijo)
    hijo._transport.close.assert_called_once()


async def test_el_teardown_reapea_antes_de_esperar_drenajes_cancelados(monkeypatch, tmp_path):
    hijo = SimpleNamespace(
        pid=731, returncode=None, stdout=object(), stderr=object(), _transport=SimpleNamespace(close=Mock())
    )
    reaped = asyncio.Event()
    sink = SimpleNamespace(job_id="job", emit=AsyncMock(side_effect=RuntimeError("fallo del sink")))

    async def drenar(_stream, _capture):
        try:
            await asyncio.Future()
        finally:
            await reaped.wait()

    async def reap(_hijo):
        hijo.returncode = 1
        reaped.set()

    async def create(*_args, **_kwargs):
        return hijo

    # Hacer que los drenajes entren antes de que falle el sink evita un caso vacío.
    async def emit(_event):
        await asyncio.sleep(0)
        raise RuntimeError("fallo del sink")

    sink.emit.side_effect = emit
    monkeypatch.setattr(vfs_worker.asyncio, "create_subprocess_exec", create)
    monkeypatch.setattr(vfs_worker, "_drenar", drenar)
    monkeypatch.setattr(vfs_worker, "_reap_sin_cancelables", reap)
    with pytest.raises(RuntimeError, match="fallo del sink"):
        await asyncio.wait_for(
            vfs_worker.run_brokered_process(vfs_worker.VfsProcessSpec(tmp_path / "tool.exe"), event_sink=sink),
            timeout=1,
        )
    assert reaped.is_set()
