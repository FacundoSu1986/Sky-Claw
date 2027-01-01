"""Cada herramienta de gate da el mismo resultado en todo lugar donde corre: sus tres instaladores fijan
la misma versión exacta.

Las herramientas de gate (hoy ruff y mypy) llegan al repo por tres caminos, y los tres tienen que
instalar la misma versión:

1. el extra ``dev`` de ``pyproject.toml``. Lo usa CI (``pip install -e ".[dev]"``), así que con un rango
   se instala la última versión publicada el día de la corrida;
2. ``uv.lock``, que usa ``uv sync --extra dev`` en local;
3. el hook de ``.pre-commit-config.yaml``, que corre en cada commit de quien lo tenga instalado.

Dos casos reales de este desfase:

- mypy: con el rango ``mypy>=1.10``, CI corría 2.5.0 mientras el venv local tenía 1.20.2 y pre-commit
  1.15.0, y esas versiones no reportan los mismos errores (``sky_claw.app.security.sanitize`` tenía uno
  solo en 1.20.2). Con ruff ya había pasado lo mismo en CI (CI-FIX-003 en ``pyproject.toml``).
- ruff: el extra y ``uv.lock`` fijaban 0.15.11, pero el hook seguía en 0.11.2. Sobre
  ``sky_claw/``, ``scripts/`` y ``tests/``, donde CI no encuentra nada, el hook reportaba 338 errores
  (275 de UP038) y reformateaba 3 archivos. Como corre con ``--fix``, reescribía código que CI no pide
  cambiar, y su formato rompía el ``ruff format --check`` de CI.

El test enumera las herramientas y sus hooks, y no los muestrea:
``test_cada_hook_externo_de_pre_commit_es_un_gate_fijado`` exige que el conjunto de hooks externos sea
exactamente el de ``HOOKS_DE_GATES``. Un hook nuevo rompe el test hasta que se lo clasifica acá.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml
from packaging.requirements import Requirement

REPO_ROOT = Path(__file__).parent.parent

# Herramienta de gate → repositorio de su hook en ``.pre-commit-config.yaml``.
HOOKS_DE_GATES = {
    "mypy": "https://github.com/pre-commit/mirrors-mypy",
    "ruff": "https://github.com/astral-sh/ruff-pre-commit",
}


# Librerías cuyos tipos necesita el hook de mypy. pre-commit lo corre en un entorno propio donde solo está
# lo que se declara: lo que falta se resuelve como ``Any`` y, con los flags estrictos, da errores que CI no da.
DEPENDENCIAS_DEL_HOOK_DE_MYPY = {"aiohttp", "aiosqlite", "keyring", "nicegui", "numpy", "pydantic", "tenacity"}


def _version_exacta(requisito: Requirement) -> str | None:
    """Versión de un requisito ``nombre==X``; ``None`` si admite más de una versión."""
    especificadores = list(requisito.specifier)
    if len(especificadores) != 1:
        return None
    unico = especificadores[0]
    if unico.operator != "==" or "*" in unico.version:
        return None
    return unico.version


def _config_pre_commit() -> dict[str, Any]:
    config: dict[str, Any] = yaml.safe_load((REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    return config


def _del_extra_dev(herramienta: str) -> list[Requirement]:
    with (REPO_ROOT / "pyproject.toml").open("rb") as archivo:
        pyproject = tomllib.load(archivo)
    return [
        r for d in pyproject["project"]["optional-dependencies"]["dev"] if (r := Requirement(d)).name == herramienta
    ]


def _de_uv_lock(herramienta: str) -> list[str]:
    with (REPO_ROOT / "uv.lock").open("rb") as archivo:
        lock = tomllib.load(archivo)
    return [p["version"] for p in lock["package"] if p["name"] == herramienta]


def _del_hook_de_pre_commit(herramienta: str) -> list[str]:
    repo = HOOKS_DE_GATES[herramienta]
    return [str(r["rev"]).removeprefix("v") for r in _config_pre_commit()["repos"] if r.get("repo") == repo]


def test_cada_hook_externo_de_pre_commit_es_un_gate_fijado() -> None:
    """Igualdad literal: un hook externo nuevo no puede entrar sin decidir si su versión se ancla acá."""
    externos = {r["repo"] for r in _config_pre_commit()["repos"] if r.get("repo") not in ("local", "meta")}
    assert externos == set(HOOKS_DE_GATES.values())


@pytest.mark.parametrize("herramienta", sorted(HOOKS_DE_GATES))
def test_el_extra_dev_fija_la_herramienta_con_version_exacta(herramienta: str) -> None:
    """CI instala desde este extra: con un rango, la versión la elige el día de la corrida."""
    declarados = _del_extra_dev(herramienta)
    assert len(declarados) == 1, f"se esperaba exactamente un {herramienta} en el extra dev, hay {declarados}"
    assert _version_exacta(declarados[0]) is not None, f"{herramienta} no está fijado con `==`: {declarados[0]}"


@pytest.mark.parametrize("herramienta", sorted(HOOKS_DE_GATES))
def test_los_tres_instaladores_fijan_la_misma_version(herramienta: str) -> None:
    lock = _de_uv_lock(herramienta)
    hook = _del_hook_de_pre_commit(herramienta)
    assert len(lock) == 1, f"se esperaba exactamente un {herramienta} en uv.lock, hay {lock}"
    assert len(hook) == 1, f"se esperaba exactamente un hook {HOOKS_DE_GATES[herramienta]}, hay {hook}"
    versiones = {
        "pyproject.toml [dev]": _version_exacta(_del_extra_dev(herramienta)[0]),
        "uv.lock": lock[0],
        ".pre-commit-config.yaml": hook[0],
    }
    assert len(set(versiones.values())) == 1, (
        f"{herramienta} no es la misma versión en todos los instaladores: {versiones}"
    )


def test_el_hook_de_mypy_ve_los_mismos_tipos_que_ci() -> None:
    """Sin estas librerías, el hook daba 35 errores falsos en 16 archivos con el árbol en verde en CI."""
    with (REPO_ROOT / "pyproject.toml").open("rb") as archivo:
        proyecto = tomllib.load(archivo)["project"]
    declarados = {Requirement(d) for d in (*proyecto["dependencies"], *proyecto["optional-dependencies"]["dev"])}
    hooks = [
        hook for r in _config_pre_commit()["repos"] if r.get("repo") == HOOKS_DE_GATES["mypy"] for hook in r["hooks"]
    ]
    assert len(hooks) == 1, f"se esperaba exactamente un hook de mypy, hay {len(hooks)}"
    del_hook = {Requirement(d) for d in hooks[0]["additional_dependencies"]}

    assert {r.name for r in del_hook} == DEPENDENCIAS_DEL_HOOK_DE_MYPY
    distintos = sorted(str(r) for r in del_hook - declarados)
    assert not distintos, f"rangos del hook que no coinciden con pyproject.toml: {distintos}"


def test_el_detector_de_version_exacta_rechaza_rangos() -> None:
    """Regresión del detector: un rango o un comodín no cuentan como pin."""
    assert _version_exacta(Requirement("mypy==2.5.0")) == "2.5.0"
    for laxo in ("mypy>=1.10", "mypy", "mypy==2.*", "mypy~=2.5.0", "mypy>=2.5,<2.6", "mypy===2.5.0"):
        assert _version_exacta(Requirement(laxo)) is None, laxo
