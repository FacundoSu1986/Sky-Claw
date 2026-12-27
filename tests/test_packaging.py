"""Packaging invariants for security-critical data files."""

from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from tests._spec_datas import leer_datas_del_spec, ruta_en_bundle

_RAIZ = Path(__file__).resolve().parent.parent

#: Tabla completa de ``force-include`` del wheel (igualdad literal): solo lo que ``packages`` no cubre,
#: más la YAML de seguridad (archivo único; hatchling no lo duplica).
_FORCE_INCLUDE_ESPERADO = {
    "sky_claw/app/security/security_policy.yaml": "sky_claw/app/security/security_policy.yaml",
    "LICENSE": "sky_claw/legal/LICENSE",
    "THIRD_PARTY_NOTICES.md": "sky_claw/legal/THIRD_PARTY_NOTICES.md",
    "licenses/third_party": "sky_claw/legal/licenses/third_party",
}

#: Directorios de datos no-Python que el runtime necesita y que viajan en el wheel por ``packages``.
_DATOS_NO_PYTHON_POR_PACKAGES = (
    "sky_claw/local/xedit/scripts",
    "sky_claw/local/tools/synthesis_shim_fuentes",
)


def _config_hatch_build() -> dict[str, Any]:
    pyproject = tomllib.loads((_RAIZ / "pyproject.toml").read_text(encoding="utf-8"))
    config: dict[str, Any] = pyproject["tool"]["hatch"]["build"]
    return config


def _raices_packages() -> list[PurePosixPath]:
    return [PurePosixPath(p) for p in _config_hatch_build()["targets"]["wheel"]["packages"]]


def _es_destino_legal(destino: str) -> bool:
    return destino == "sky_claw/legal" or destino.startswith("sky_claw/legal/")


def _ignorados_por_gitignore(rutas: list[str]) -> list[str]:
    """Rutas que las reglas de ``.gitignore`` excluirían (hatchling las aplica al armar sdist y wheel)."""
    if not (_RAIZ / ".git").exists():
        pytest.skip("distribución sin .git: no hay reglas de .gitignore que evaluar")
    try:
        proc = subprocess.run(
            ["git", "-C", str(_RAIZ), "check-ignore", "--no-index", "--stdin", "-z"],
            input="\0".join(rutas) + "\0",
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except OSError as exc:
        raise AssertionError(f"git no disponible para evaluar .gitignore: {exc}") from exc
    # 0: hay ignoradas; 1: ninguna; otro: error de git (falla cerrado)
    assert proc.returncode in (0, 1), proc.stderr
    return [r for r in proc.stdout.split("\0") if r]


def test_security_policy_yaml_is_forced_into_wheel() -> None:
    """Fail-closed sanitizer must ship its YAML policy in built wheels."""
    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))

    wheel_config = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]
    force_include = wheel_config.get("force-include", {})

    assert "sky_claw/app/security/security_policy.yaml" in force_include
    assert force_include["sky_claw/app/security/security_policy.yaml"] == "sky_claw/app/security/security_policy.yaml"


def test_security_policy_yaml_is_in_pyinstaller_datas() -> None:
    """Frozen builds must bundle policy YAML before sanitizer import."""
    spec = Path("sky_claw.spec").read_text(encoding="utf-8")

    assert '("sky_claw/app/security/security_policy.yaml", "sky_claw/app/security")' in spec


def test_force_include_del_wheel_congelado_por_igualdad() -> None:
    """Agregar o quitar una entrada de force-include obliga a actualizar esta ancla."""
    assert _config_hatch_build()["targets"]["wheel"]["force-include"] == _FORCE_INCLUDE_ESPERADO


def test_force_include_no_duplica_directorios_que_packages_ya_cubre() -> None:
    """hatchling 1.33 (requirements-build.lock) aborta el wheel si un directorio forzado ya está en ``packages``.

    Pasó con los .pas de xEdit y las fuentes del shim: "A second file is being added to the wheel archive".
    """
    raices = _raices_packages()
    duplicados = [
        origen
        for origen in _config_hatch_build()["targets"]["wheel"]["force-include"]
        if (_RAIZ / origen).is_dir() and any(PurePosixPath(origen).is_relative_to(r) for r in raices)
    ]
    assert duplicados == []


@pytest.mark.parametrize("directorio", _DATOS_NO_PYTHON_POR_PACKAGES)
def test_datos_no_python_viajan_en_el_wheel_por_packages(directorio: str) -> None:
    """Los .pas (el staging los copia a 'Edit Scripts'; sin ellos run_script falla con script-not-found) y
    las fuentes del shim de Synthesis viajan en el wheel por ``packages``: nada puede excluirlos."""
    config = _config_hatch_build()
    wheel = config["targets"]["wheel"]
    assert any(PurePosixPath(directorio).is_relative_to(r) for r in _raices_packages())
    assert directorio not in wheel["force-include"]
    for nivel in (config, wheel):
        assert not ({"only-include", "exclude", "sources"} & set(nivel)), "una regla de build podría sacarlos"
    archivos = sorted(
        p.relative_to(_RAIZ).as_posix()
        for p in (_RAIZ / directorio).rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    )
    assert archivos, f"{directorio} está vacío"
    assert _ignorados_por_gitignore(archivos) == []


def test_carga_legal_del_wheel_coincide_con_la_del_exe() -> None:
    """Wheel y exe son hermanos: la misma carga legal, en el mismo lugar bajo ``sky_claw/legal``.

    ``--export-licenses`` resuelve ``<raíz>/sky_claw/legal/<ruta del manifiesto>``; la raíz es
    ``sys._MEIPASS`` en el exe y ``site-packages`` en el wheel.
    """
    wheel = {
        o: d for o, d in _config_hatch_build()["targets"]["wheel"]["force-include"].items() if _es_destino_legal(d)
    }
    exe = {
        origen: ruta_en_bundle(_RAIZ, origen, destino)
        for origen, destino in leer_datas_del_spec(_RAIZ / "sky_claw.spec")
        if _es_destino_legal(destino)
    }
    assert wheel == exe
    assert all(destino == f"sky_claw/legal/{origen}" for origen, destino in wheel.items())
    assert set(wheel) == {"LICENSE", "THIRD_PARTY_NOTICES.md", "licenses/third_party"}


def test_todo_documento_del_manifiesto_viaja_en_el_wheel() -> None:
    """Cada documento del manifiesto (y el manifiesto mismo) llega al wheel por la carga legal o por ``packages``."""
    legales = [
        PurePosixPath(o)
        for o, d in _config_hatch_build()["targets"]["wheel"]["force-include"].items()
        if _es_destino_legal(d)
    ]
    raices = _raices_packages()
    manifiesto = json.loads((_RAIZ / "licenses" / "third_party" / "manifest.json").read_text(encoding="utf-8"))
    rutas = ["licenses/third_party/manifest.json", *(doc["path"] for doc in manifiesto["documents"])]
    sin_camino = [
        ruta for ruta in rutas if not any(PurePosixPath(ruta).is_relative_to(base) for base in (*legales, *raices))
    ]
    assert sin_camino == []


def test_xedit_scripts_en_pyinstaller_datas() -> None:
    """El exe congelado también necesita los .pas (mismo patrón que la YAML)."""
    spec = Path("sky_claw.spec").read_text(encoding="utf-8")

    assert '("sky_claw/local/xedit/scripts", "sky_claw/local/xedit/scripts")' in spec


def test_bridge_mo2_en_pyinstaller_datas() -> None:
    """El instalador runtime necesita archivos físicos del plugin, no solo PYZ."""
    spec = Path("sky_claw.spec").read_text(encoding="utf-8")

    assert (
        '("sky_claw/local/mo2/plugin_bundle/skyclaw_bridge", "sky_claw/local/mo2/plugin_bundle/skyclaw_bridge")'
    ) in spec
    assert '"sky_claw.local.mo2.vfs_worker"' in spec
    assert '"sky_claw.local.mo2.vfs_broker"' in spec


_FUENTES_SHIM_SYNTHESIS = "sky_claw/local/tools/synthesis_shim_fuentes"


def test_fuentes_del_shim_synthesis_en_las_dos_distribuciones() -> None:
    """PR-3b: la Fase 1 compila el shim desde estas fuentes; sin ellas no hay Synthesis.

    Las dos distribuciones son hermanas (wheel y exe congelado): se verifican juntas para que
    agregar una sin la otra rompa el test. En el wheel viajan por ``packages``
    (``test_datos_no_python_viajan_en_el_wheel_por_packages``), no por force-include.
    """
    spec = Path("sky_claw.spec").read_text(encoding="utf-8")

    assert _FUENTES_SHIM_SYNTHESIS in _DATOS_NO_PYTHON_POR_PACKAGES
    assert f'("{_FUENTES_SHIM_SYNTHESIS}", "{_FUENTES_SHIM_SYNTHESIS}")' in spec


def test_pr_lic_03b_hook_analysis_toc_y_lock_de_build_presentes() -> None:
    """PR-LIC-03B: sky_claw.spec exporta el Analysis TOC real opt-in y requirements-build.lock existe con hashes."""
    spec = Path("sky_claw.spec").read_text(encoding="utf-8")
    build_lock = Path("requirements-build.lock")

    assert "SKYCLAW_EXPORT_ANALYSIS_TOC" in spec
    assert build_lock.is_file()
    contenido = build_lock.read_text(encoding="utf-8")
    assert "pyinstaller==" in contenido
    assert "--hash=sha256:" in contenido


def test_la_receta_separada_de_wb315_no_se_reparte_con_la_aplicacion() -> None:
    """Hatch añade por defecto las fuentes de otro producto al sdist, aunque no estén en el wheel."""
    targets = _config_hatch_build()["targets"]
    excluidos = set(targets.get("sdist", {}).get("exclude", []))
    assert {"/auxiliares/wb315/", "/tests/test_wb315_fuentes_publicas.py"} <= excluidos
    assert targets["wheel"]["packages"] == ["sky_claw"]
    assert not any(p.startswith("auxiliares/") for p in targets["wheel"]["force-include"])
