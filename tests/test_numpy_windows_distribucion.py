"""El perfil opcional tiene que calcular sin depender de una DLL privada de NumPy."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import runtime_windows
from scripts import smoke_frozen_executable as smoke
from tests.test_release_smoke_wiring import _cargar_workflows

ROOT = Path(__file__).resolve().parents[1]


def test_el_filtro_rechaza_una_dependencia_renombrada_en_lugar_de_dejar_un_exe_incompleto() -> None:
    for key in ("msvcp140", "VCRUNTIME140_1"):
        dll = "numpy.libs/" + key + "-" + "a" * 32 + ".dll"
        for origen, destino in ((dll, "fichero.dll"), ("origen.dll", dll)):
            with pytest.raises(RuntimeError, match="compilar_numpy_windows"):
                runtime_windows.sin_runtime_windows([(destino, origen, "BINARY")])


def test_fuente_de_numpy_coincide_con_los_dos_locks_y_no_se_acepta_deriva() -> None:
    from scripts.compilar_numpy_windows import fuente_fijada

    uv = (ROOT / "uv.lock").read_text("utf-8")
    lock = (ROOT / "requirements-native-parallax.lock").read_text("utf-8")
    version, url = fuente_fijada(uv, lock)
    assert version == "2.4.6" and url.startswith("https://files.pythonhosted.org/packages/")
    assert url.split("#")[0].endswith(f"numpy-{version}.tar.gz")
    sha = url.split("#sha256=")[1]
    assert re.fullmatch("[0-9a-f]{64}", sha)
    assert "sha256:" + sha in lock
    for a, b in [
        (uv, lock.replace(sha, "a" * 64)),
        (uv, lock.replace("numpy==" + version, "numpy==8.1")),
        (uv.replace("https://files.pythonhosted.org/", "https://example.invalid/"), lock),
    ]:
        with pytest.raises(ValueError):
            fuente_fijada(a, b)


def test_dependencias_de_compilacion_tienen_version_y_hash_y_viajan_con_la_receta() -> None:
    from scripts.verificar_entrega import _OBLIGATORIOS

    assert {
        "uv.lock",
        "scripts/compilar_numpy_windows.py",
        "scripts/numpy_build_windows.txt",
        "scripts/smoke_frozen_executable.py",
    } <= _OBLIGATORIOS
    lineas = [
        s
        for s in (ROOT / "scripts/numpy_build_windows.txt").read_text("utf-8").splitlines()
        if s and not s.startswith("#")
    ]
    assert all(re.fullmatch(r"[\w-]+==[0-9.]+ --hash=sha256:[0-9a-f]{64}", s) for s in lineas)
    assert {s.split("==")[0].lower() for s in lineas} == {
        "cython",
        "meson",
        "meson-python",
        "ninja",
        "packaging",
        "pyproject-metadata",
    }


@pytest.mark.parametrize("perfil", ["base", "native-parallax"])
def test_el_smoke_nativo_suma_un_calculo_a_la_ayuda_y_propaga_el_rechazo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, perfil: str
) -> None:
    comandos = []

    def ejecutar(cmd, **kwargs):
        comandos.append(cmd[1:])
        assert kwargs["env"]["SKYCLAW_ISOLATED"] == "1"
        if len(comandos) == 2:
            raise smoke.FrozenExecutableSmokeError("error de cálculo")

    monkeypatch.setattr(smoke, "_run_smoke_command", ejecutar)
    archivo = tmp_path / "prueba.exe"
    archivo.write_bytes(b"simulado")
    rc = smoke.main([str(archivo), "--profile", perfil])
    if perfil == "native-parallax":
        assert comandos == [["--help"], ["--smoke-native-parallax"]]
        assert rc == 1
    else:
        assert comandos == [["--help"]]
        assert rc == 0


def test_calculo_de_la_app_incluye_fft_finitos_y_lectura_de_pixeles(monkeypatch: pytest.MonkeyPatch) -> None:
    from sky_claw import __main__ as app
    from sky_claw.local.native_parallax import _extra

    assert app._comprobar_parallax_nativo() == 0
    real = _extra.importar_numpy()
    falso = SimpleNamespace(**vars(real))
    falso.isfinite = lambda x: False
    monkeypatch.setattr(_extra, "importar_numpy", lambda: falso)
    with pytest.raises(SystemExit) as fallo:
        app.main(["--smoke-native-parallax"])
    assert fallo.value.code not in (0, None)


def test_ci_release_y_recombinacion_usan_el_perfil_declarado() -> None:
    ci = _cargar_workflows()["ci.yml"]["jobs"]["build"]
    (prueba,) = [p for p in ci["steps"] if p.get("id") == "smoke_frozen_executable"]
    assert prueba["env"]["SKYCLAW_SMOKE_PROFILE"] == "$" + "{{ matrix.profile }}"
    for archivo in ("build_controlado.py", "recombinar_lgpl.py"):
        txt = (ROOT / "scripts" / archivo).read_text("utf-8")
        assert txt.count("compilar_numpy_windows.py") == 1
        assert '"--profile"' in txt[txt.index("smoke_frozen_executable.py") :][:420]


def test_el_exe_no_infiere_parallax_de_un_entorno_de_desarrollo(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    spec = (ROOT / "sky_claw.spec").read_text("utf-8")
    bloque = spec[spec.index("_perfil_exe =") : spec.index("a = Analysis(")]
    for perfil in (None, "base", "native-parallax", "otro"):
        monkeypatch.delenv("SKYCLAW_BUILD_PROFILE", raising=False)
        if perfil:
            monkeypatch.setenv("SKYCLAW_BUILD_PROFILE", perfil)
        ns = {"os": os}
        if perfil == "otro":
            with pytest.raises(ValueError):
                exec(bloque, ns)
        else:
            exec(bloque, ns)
            assert ns["_excluir_extra"] == ([] if perfil == "native-parallax" else ["numpy", "PIL"])
    assert "*_excluir_extra," in spec[spec.index("excludes=[") : spec.index("noarchive=")]
    ci = _cargar_workflows()["ci.yml"]["jobs"]["build"]
    (build,) = [p for p in ci["steps"] if p.get("id") == "build_executable"]
    assert build["env"]["SKYCLAW_BUILD_PROFILE"] == "$" + "{{ matrix.profile }}"
    for archivo in ("build_controlado.py", "recombinar_lgpl.py"):
        assert '"SKYCLAW_BUILD_PROFILE"' in (ROOT / "scripts" / archivo).read_text("utf-8")
