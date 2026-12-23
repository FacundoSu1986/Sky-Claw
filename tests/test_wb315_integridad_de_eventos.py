"""La cobertura del canal del bridge se verifica por separado de las escrituras del sistema operativo."""

from __future__ import annotations

import ast
import pathlib

import pytest

from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wrye_bash_binding as binding
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import JOB_LIST_V1
from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker


def test_desborde_cuenta_cada_evento_perdido_incluso_tras_vaciar_la_cola(tmp_path):
    broker = VfsExecutionBroker(
        instance_id="lab", state_dir=tmp_path / "instancia", secret=b"x" * 32, descriptor_hardener=lambda _p: None
    )
    limite = broker._events.maxsize
    for i in range(limite + 7):
        broker._emit_event({"seq": i})
    assert broker._events.qsize() == limite > 0
    assert broker._events.get_nowait()["seq"] == 7
    while not broker._events.empty():
        broker._events.get_nowait()
    assert broker.bridge_events_dropped == 7
    broker._emit_event({"seq": limite + 7})
    assert broker.bridge_events_dropped == 7


@pytest.mark.parametrize("codigo", [0, 1, 2, 0xFFFFFFFF])
def test_espera_y_job_vacio_son_del_mismo_arranque_que_acredito_el_broker(codigo):
    identificacion = {"job_id": "corrida", "job_object": "objeto"}
    ack = {**identificacion, "type": "launch_ack", "containment": JOB_LIST_V1}
    salida = {
        **identificacion,
        "event": "worker_exit",
        "type": "event",
        "exit_code": codigo,
        "job_empty": True,
        "wait_ok": True,
    }
    eventos = [dict(ack, job_id="health"), ack, salida]

    def acreditar(registros, *, job="objeto", perdidos=0):
        return lab.salida_nativa(registros, run_id="corrida", job_object=job, descartados=perdidos)

    assert acreditar(eventos) == codigo
    assert acreditar(eventos, job=None) is None
    assert acreditar(eventos, job="ajeno") is None
    for ausentes in (True, False, None, -1, 1, 0.0):
        assert acreditar(eventos, perdidos=ausentes) is None
    for dudosos in (
        [],
        [salida],
        [ack],
        [salida, ack],
        [ack, ack, salida],
        [ack, salida, salida],
        [dict(ack, containment="late_assign_v1"), salida],
        [dict(ack, job_object="otro"), salida],
        [ack, dict(salida, job_id="otro")],
        [ack, dict(salida, job_object="otro")],
        [ack, dict(salida, type="launch_ack")],
        [ack, dict(salida, job_empty=1)],
        [ack, dict(salida, wait_ok=False)],
        [ack, dict(salida, exit_code=False)],
        [ack, dict(salida, exit_code=-1)],
        [ack, dict(salida, exit_code=0x100000000)],
        [ack, None, salida],
    ):
        assert acreditar(dudosos) is None


def test_el_rollback_y_el_lector_exigen_la_misma_prueba_de_salida():
    """No basta validar el lector después de haber restaurado recursos."""
    for modulo, nombre in [(lab, "_execute_owned"), (binding, "exigir_salida_del_job_elegido")]:
        fuente = pathlib.Path(modulo.__file__).read_text(encoding="utf-8")
        funcion = next(
            n
            for n in ast.parse(fuente).body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == nombre
        )
        llamadas = [n for n in ast.walk(funcion) if isinstance(n, ast.Call)]
        validar = [
            n for n in llamadas if ast.unparse(n.func) == ("salida_nativa" if modulo is lab else "lab.salida_nativa")
        ]
        assert len(validar) == 1
        if modulo is lab:
            restaurar = [
                n for n in ast.walk(funcion) if isinstance(n, ast.Attribute) and ast.unparse(n) == "transaction.restore"
            ]
            assert len(restaurar) == 1 and validar[0].lineno < restaurar[0].lineno
            assert "broker.bridge_events_dropped" in ast.unparse(funcion)
