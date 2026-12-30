"""El build base debe ejecutar los catorce casos con insumos reales, sin aceptar omisiones."""

from __future__ import annotations

import hashlib
import os
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]


def test_el_build_base_exige_las_integraciones_despues_de_verificar_el_exe() -> None:
    flujo = yaml.safe_load((RAIZ / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    build = flujo["jobs"]["build"]
    pasos = build["steps"]
    (control,) = [p for p in pasos if "--require-legal-gate" in p.get("run", "")]
    (integraciones,) = [p for p in pasos if "scripts.ci_integraciones_windows" in p.get("run", "")]

    assert build["runs-on"] == "windows-latest"
    assert pasos.index(control) < pasos.index(integraciones)
    assert integraciones["if"] == "matrix.profile == 'base'"
    assert not build.get("continue-on-error") and not integraciones.get("continue-on-error")
    assert "skyclaw-build-venv" not in integraciones["run"]
    assert (
        integraciones["run"]
        .strip()
        .endswith('python -m pytest -v -rA -p scripts.ci_integraciones_windows "@tests/integraciones_windows.txt"')
    )


def test_los_catorce_casos_son_distintos_y_solo_dos_usan_mo2_stock() -> None:
    from tests import test_texconv_real

    casos = (RAIZ / "tests/integraciones_windows.txt").read_text(encoding="utf-8").splitlines()

    assert len(set(casos)) == 14
    assert Counter(caso.split("::")[0] for caso in casos) == {
        "tests/test_texconv_real.py": 9,
        "tests/test_wb315_candidate_lab.py": 1,
        "tests/test_wb315_compilacion_windows.py": 1,
        "tests/test_vfs_job_identity_e2e_windows.py": 3,
    }
    assert "tests/test_wb315_candidate_lab.py::test_instrumentacion_funciona_sobre_la_fuente_real_de_wrye_bash" in casos
    assert {c.split("::")[1].split("[")[0] for c in casos if "test_texconv_real" in c} == {
        nombre for nombre in vars(test_texconv_real) if nombre.startswith("test_")
    }
    assert {c.split("::")[1] for c in casos if "test_vfs_job_identity" in c} == {
        "test_congelado_verifica_el_worker_efectivo_dentro_del_job[mo2_stock]",
        "test_congelado_fuera_del_job_falla_cerrado_sin_residuos[mo2_stock]",
        "test_congelado_un_fallo_no_interactivo_sale_con_codigo_1_y_no_abre_un_dialogo",
    }


@pytest.mark.parametrize("defecto", ["ninguno", "ausente", "duplicado", "reemplazado", "skip", "xfail", "teardown"])
def test_solo_se_aceptan_los_casos_previstos_completos(defecto: str) -> None:
    from scripts import ci_integraciones_windows as ci

    control = ci.ControlDeCasos()
    casos = list(ci.CASOS)
    if defecto == "ausente":
        casos.pop()
    elif defecto == "duplicado":
        casos.append(casos[0])
    elif defecto == "reemplazado":
        casos[0] = "tests/test_otro.py::test_otro"

    for caso in casos:
        for fase in ("setup", "call", "teardown"):
            informe = SimpleNamespace(nodeid=caso, when=fase, passed=True)
            if caso == casos[0] and fase == "call":
                if defecto == "skip":
                    informe.passed = False
                if defecto == "xfail":
                    informe.wasxfail = "esperado"
            if caso == casos[0] and fase == "teardown" and defecto == "teardown":
                informe.passed = False
            control.pytest_runtest_logreport(informe)
    sesion = SimpleNamespace(exitstatus=0)
    control.pytest_sessionfinish(sesion, 0)

    assert sesion.exitstatus == (0 if defecto == "ninguno" else 1)


def test_se_rechaza_una_fuente_distinta_antes_de_usarla(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import ci_integraciones_windows as ci

    monkeypatch.setattr(ci, "_descargar", lambda url: b"otros bytes")
    with pytest.raises(ValueError, match="Wrye Bash"):
        ci.preparar_mopy(tmp_path)
    assert not list(tmp_path.rglob("*.py"))


def test_el_plugin_limita_los_insumos_y_el_control_a_su_sesion(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import ci_integraciones_windows as ci
    from sky_claw.local.native_parallax import export

    pin = export.TEXCONV_PIN_VIGENTE
    assert pin is not None
    datos = b"binario de prueba"
    monkeypatch.setattr(
        export, "TEXCONV_PIN_VIGENTE", export.TexconvPin(pin.version, hashlib.sha256(datos).hexdigest(), pin.origen)
    )
    monkeypatch.setattr(ci, "_descargar", lambda url: {pin.origen: datos}[url])
    monkeypatch.setattr(ci, "verificar", lambda registro, exe: 0)
    monkeypatch.setattr(ci, "preparar_mopy", lambda ruta: ruta.mkdir())
    variables = ("WB315_TEST_MOPY", "SKYCLAW_TEXCONV_EXE", "SKYCLAW_FROZEN_EXE", "WB315_TEST_TRABAJO")
    antes = [os.getenv(nombre) for nombre in variables]
    registrados = []

    with ExitStack() as sesion:
        config = SimpleNamespace(
            add_cleanup=sesion.callback, pluginmanager=SimpleNamespace(register=registrados.append)
        )
        ci.pytest_configure(config)
        mopy, texconv, exe, trabajo = (Path(os.environ[nombre]) for nombre in variables)
        assert mopy.is_absolute() and mopy.is_dir()
        assert texconv.read_bytes() == datos
        assert exe == RAIZ / "dist/SkyClawApp.exe"
        assert trabajo.parent == mopy.parent and not trabajo.exists()
        assert len(registrados) == 1 and isinstance(registrados[0], ci.ControlDeCasos)

    assert [os.getenv(nombre) for nombre in variables] == antes
    assert not mopy.exists() and not texconv.exists()
