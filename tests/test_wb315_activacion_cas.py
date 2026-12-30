"""CAS real de activación WB315 en el mismo slot que la vía asistida."""

from __future__ import annotations

import ast
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from sky_claw.local.tools import etapa6_testigos as store
from sky_claw.local.tools.stage_readiness import huella_de_captura
from sky_claw.local.tools.wrye_bash_asistida import TestigoPrevio


def _reserva() -> store.ReservaWB315:
    return store.ReservaWB315(
        generacion=store.nueva_generacion(),
        corrida=str(uuid.uuid4()),
        tx_loot=2,
        tx_calculo=3,
        tx_activacion=4,
        sha256_salida="a" * 64,
        informe="b" * 64,
        contexto_loot="c" * 64,
        entradas="d" * 64,
        respaldo="e" * 64,
    )


def _clave(raiz: Path) -> store.ClaveDeTestigo:
    return store.clave_de_testigo(plugins_txt=raiz / "plugins.txt", destino_data=raiz / "Data/Bashed Patch, 0.esp")


def _foto() -> dict[str, bytes | None]:
    return {
        "plugins.txt": b"*Base.esp\n*Bashed Patch, 0.esp\n",
        "loadorder.txt": b"Base.esp\nBashed Patch, 0.esp\n",
        "modlist.txt": b"+Sky-Claw WB315\n+Base\n",
    }


def test_ancla_solo_dos_caminos_publican_el_recibo() -> None:
    """Activar coteja el perfil completo. Reconciliar exige las reservas liberadas, después de ese cotejo.

    Un tercer publicador rompe acá hasta que se decida qué comprueba antes de escribir.
    """
    raiz = Path(store.__file__).parents[2]
    publican = {
        p.relative_to(raiz).as_posix()
        for p in raiz.rglob("*.py")
        if any(
            isinstance(n, ast.Attribute) and n.attr == "confirmar_wb315" for n in ast.walk(ast.parse(p.read_bytes()))
        )
    }
    assert publican == {"local/mo2/wb315_activacion.py", "local/mo2/wb315_recuperacion.py"}


def test_reserva_no_es_testigo_ni_recibo_y_los_escritores_compiten(tmp_path: Path) -> None:
    ruta = tmp_path / "estado.json"
    a = store.AlmacenJSON(ruta)
    clave, otra = _clave(tmp_path), _clave(tmp_path / "otro")
    candidatas = [_reserva(), _reserva()]
    with ThreadPoolExecutor(max_workers=2) as pool:
        exito = list(pool.map(lambda r: store.AlmacenJSON(ruta).reservar_wb315(clave, r), candidatas))

    assert sorted(exito) == [False, True]
    vigente, perdida = candidatas[exito.index(True)], candidatas[exito.index(False)]
    assert a.leer(clave) is a.leer_recibo(clave) is None
    assert store.AlmacenJSON(ruta).pendiente_wb315(clave) == vigente
    with pytest.raises(OSError):
        a.sincronizar_preparacion(clave, lambda: TestigoPrevio(existia=False, sha256=None))
    assert not a.confirmar_wb315(clave, perdida, _foto())
    assert not a.cancelar_wb315(clave, perdida)
    assert a.reservar_wb315(otra, perdida)
    assert a.cancelar_wb315(otra, perdida)

    assert a.confirmar_wb315(clave, vigente, _foto())
    recibo = store.AlmacenJSON(ruta).leer_recibo(clave)
    assert recibo == store.ReciboEtapa6(
        huella_de_captura(_foto(), outputs_plugins=()), vigente.sha256_salida, vigente.generacion, _foto(), vigente
    )
    assert a.pendiente_wb315(clave) is None
    assert not a.cancelar_wb315(clave, vigente)
    assert not a.confirmar_wb315(clave, vigente, _foto())
    assert not a.reservar_wb315(clave, perdida)
    with pytest.raises(OSError):
        a.guardar(clave, TestigoPrevio(existia=False, sha256=None))
    assert a.leer_recibo(clave) == recibo


def test_nunca_sustituye_testigo_asistido_ni_recibo_o_slot_ilegible(tmp_path: Path) -> None:
    a = store.AlmacenJSON(tmp_path / "estado.json")
    clave, intento = _clave(tmp_path), _reserva()
    previo = TestigoPrevio(existia=False, sha256=None)
    testigo = a.guardar(clave, previo, huella_contexto="c" * 64)

    assert not a.reservar_wb315(clave, intento)
    assert a.consumir_y_emitir_recibo(
        clave, testigo=previo, generacion=testigo.generacion, huella_contexto="c" * 64, sha256_salida="f" * 64
    )
    assert not a.reservar_wb315(clave, intento)
    a.ruta.write_text(json.dumps({"recibo:" + clave.como_texto(): None}))
    assert not a.reservar_wb315(clave, intento)


@pytest.mark.parametrize(
    "campo,valor",
    [("tx_calculo", True), ("tx_loot", 3), ("tx_activacion", 0), ("corrida", "../otro"), ("entradas", "abc")],
)
def test_reserva_cerrada_y_correlacion_estricta(campo: str, valor: object) -> None:
    with pytest.raises(ValueError):
        replace(_reserva(), **{campo: valor})


def test_reemplazo_fallido_no_da_recibo_y_alterar_captura_o_slot_no_da_verde(tmp_path: Path, monkeypatch) -> None:
    a = store.AlmacenJSON(tmp_path / "estado.json")
    clave, intento = _clave(tmp_path), _reserva()
    assert a.reservar_wb315(clave, intento)

    def fallo(*args, **kwargs):
        raise OSError("disco")

    with monkeypatch.context() as m:
        m.setattr(store.os, "replace", fallo)
        with pytest.raises(OSError):
            a.confirmar_wb315(clave, intento, _foto())
    assert a.leer_recibo(clave) is None
    assert a.pendiente_wb315(clave) == intento
    assert a.confirmar_wb315(clave, intento, _foto())
    datos = json.loads(a.ruta.read_text("utf-8"))
    otra = _clave(tmp_path / "inválida")
    datos["recibo:" + otra.como_texto()] = datos["recibo:" + clave.como_texto()]
    a.ruta.write_text(json.dumps(datos), encoding="utf-8")
    assert a.leer_recibo(otra) is None
    assert a.leer_recibo(clave) is not None
    datos["recibo:" + clave.como_texto()]["captura"]["plugins.txt"] = "KkJhc2UuZXNwCg=="
    a.ruta.write_text(json.dumps(datos), encoding="utf-8")
    assert a.leer_recibo(clave) is None
