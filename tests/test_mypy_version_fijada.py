"""mypy da el mismo resultado en todo lugar donde corre: sus tres instaladores fijan la misma versión exacta.

mypy llega al repo por tres caminos, y los tres tienen que instalar la misma versión:

1. el extra ``dev`` de ``pyproject.toml``. Lo usa CI (``pip install -e ".[dev]"``), así que con un rango
   se instala la última versión publicada el día de la corrida;
2. ``uv.lock``, que usa ``uv sync --extra dev`` en local;
3. el hook ``mirrors-mypy`` de ``.pre-commit-config.yaml``.

Con el rango ``mypy>=1.10``, CI corría 2.5.0 mientras el venv local tenía 1.20.2 y pre-commit 1.15.0, y
esas versiones no reportan los mismos errores: ``sky_claw.app.security.sanitize`` tenía uno solo en
1.20.2. Desde #1236, los módulos que no figuran en la lista explícita de exentos se chequean con los
flags estrictos, así que un release nuevo de mypy puede poner el gate en rojo sin que cambie una línea
del producto. Con ruff ya pasó (CI-FIX-003 en ``pyproject.toml``).

El test enumera los tres instaladores. Si se agrega un cuarto (otro workflow o un script que instale
mypy por su cuenta), hay que sumarlo acá.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import yaml
from packaging.requirements import Requirement

REPO_ROOT = Path(__file__).parent.parent
REPO_DEL_HOOK = "https://github.com/pre-commit/mirrors-mypy"


def _version_exacta(requisito: Requirement) -> str | None:
    """Versión de un requisito ``nombre==X``; ``None`` si admite más de una versión."""
    especificadores = list(requisito.specifier)
    if len(especificadores) != 1:
        return None
    unico = especificadores[0]
    if unico.operator != "==" or "*" in unico.version:
        return None
    return unico.version


def _mypy_del_extra_dev() -> list[Requirement]:
    with (REPO_ROOT / "pyproject.toml").open("rb") as archivo:
        pyproject = tomllib.load(archivo)
    return [r for d in pyproject["project"]["optional-dependencies"]["dev"] if (r := Requirement(d)).name == "mypy"]


def _mypy_de_uv_lock() -> list[str]:
    with (REPO_ROOT / "uv.lock").open("rb") as archivo:
        lock = tomllib.load(archivo)
    return [p["version"] for p in lock["package"] if p["name"] == "mypy"]


def _mypy_del_hook_de_pre_commit() -> list[str]:
    config = yaml.safe_load((REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    return [str(r["rev"]).removeprefix("v") for r in config["repos"] if r.get("repo") == REPO_DEL_HOOK]


def test_el_extra_dev_fija_mypy_con_version_exacta() -> None:
    """CI instala desde este extra: con un rango, la versión la elige el día de la corrida."""
    declarados = _mypy_del_extra_dev()
    assert len(declarados) == 1, f"se esperaba exactamente un mypy en el extra dev, hay {declarados}"
    assert _version_exacta(declarados[0]) is not None, f"mypy no está fijado con `==`: {declarados[0]}"


def test_los_tres_instaladores_fijan_la_misma_version_de_mypy() -> None:
    lock = _mypy_de_uv_lock()
    hook = _mypy_del_hook_de_pre_commit()
    assert len(lock) == 1, f"se esperaba exactamente un mypy en uv.lock, hay {lock}"
    assert len(hook) == 1, f"se esperaba exactamente un hook {REPO_DEL_HOOK}, hay {hook}"
    versiones = {
        "pyproject.toml [dev]": _version_exacta(_mypy_del_extra_dev()[0]),
        "uv.lock": lock[0],
        ".pre-commit-config.yaml": hook[0],
    }
    assert len(set(versiones.values())) == 1, f"mypy no es la misma versión en todos los instaladores: {versiones}"


def test_el_detector_de_version_exacta_rechaza_rangos() -> None:
    """Regresión del detector: un rango o un comodín no cuentan como pin."""
    assert _version_exacta(Requirement("mypy==2.5.0")) == "2.5.0"
    for laxo in ("mypy>=1.10", "mypy", "mypy==2.*", "mypy~=2.5.0", "mypy>=2.5,<2.6", "mypy===2.5.0"):
        assert _version_exacta(Requirement(laxo)) is None, laxo
