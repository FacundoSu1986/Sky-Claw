"""Contrato de WB sobre una copia. Un health de MO2 jamás es la salida del motor."""

import importlib
import importlib.util
import os
import pathlib
import sys

import pytest

RUN = "f14a4805-3759-4d5a-b407-c4e686ab9844"


def modulo():
    nombre = "sky_claw.local.mo2.wb315_job"
    assert importlib.util.find_spec(nombre), "falta la ejecución de WB sobre la copia privada"
    return importlib.import_module(nombre)


def recibo():
    return {
        "run": RUN,
        "inicio": "al_crear",
        "pertenencia": True,
        "raices": 1,
        "activos": 0,
        "total": 1,
        "exit_code": 0,
        "espera": True,
        "cierre_natural": True,
    }


def test_lectura_exacta():
    modulo().exigir_salida(recibo(), RUN)


@pytest.mark.parametrize(
    "clave,valor",
    [
        ("run", "otro"),
        ("inicio", "late_assign_v1"),
        ("raices", True),
        ("raices", 0),
        ("raices", 2),
        ("pertenencia", 1),
        ("pertenencia", False),
        ("exit_code", False),
        ("exit_code", 1),
        ("activos", False),
        ("activos", 1),
        ("espera", False),
        ("cierre_natural", False),
        ("total", 0),
        ("total", True),
        ("desconocido", None),
    ],
)
def test_falta_autoridad(clave, valor):
    api = modulo()
    with pytest.raises(ValueError):
        api.exigir_salida({**recibo(), clave: valor}, RUN)
    with pytest.raises(ValueError):
        api.exigir_salida({"event": "worker_exit", "job_empty": True, "exit_code": 0}, RUN)


@pytest.mark.skipif(sys.platform != "win32", reason="Job nativo")
def test_job_privado_inicio_y_fin_windows(tmp_path: pathlib.Path):
    api = modulo()
    comando = [sys.executable, "-I", "-B", "-c", "print('normal')"]
    prueba = api.ejecutar(comando, tmp_path, dict(os.environ), RUN)
    api.exigir_salida(prueba, RUN)
    assert (tmp_path / "motor.log").read_text().strip() == "normal"
    assert prueba["activos"] == 0 and prueba["total"] >= 1


@pytest.mark.skipif(sys.platform != "win32", reason="Job nativo")
def test_codigo_no_cero_no_avala_el_parche(tmp_path):
    api = modulo()
    with pytest.raises(ValueError):
        api.ejecutar([sys.executable, "-I", "-B", "-c", "raise SystemExit(2)"], tmp_path, dict(os.environ), RUN)
