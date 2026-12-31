"""Ancla: el runner y el contrato headless de BodySlide se tipan con mypy (auditoría P2-1).

``sky_claw.local.tools.*`` estuvo exento de mypy (``ignore_errors = true``). Sin un opt-in
explícito, el núcleo de seguridad de BodySlide (gate ``quiet_verified``, veredicto, argv y
``BuildSelection``) quedaba sin red de tipos: un cambio de tipo en la evidencia del veredicto
pasaba el gate de CI. Este test congela el opt-in; el check de tipos en sí lo corre el job de
mypy de CI.
"""

from __future__ import annotations

import pathlib
import tomllib

import pytest

_PYPROJECT = pathlib.Path(__file__).resolve().parent.parent / "pyproject.toml"

_MODULOS_ESTRICTOS = (
    "sky_claw.local.tools.bodyslide_headless",
    "sky_claw.local.tools.bodyslide_runner",
)


def _veredictos_de(modulo: str) -> list[object]:
    """``ignore_errors`` de cada override de mypy que lista ``modulo`` por nombre exacto."""
    datos = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    veredictos: list[object] = []
    for override in datos["tool"]["mypy"]["overrides"]:
        modulos = override.get("module", [])
        lista = [modulos] if isinstance(modulos, str) else list(modulos)
        if modulo in lista:
            veredictos.append(override.get("ignore_errors"))
    return veredictos


@pytest.mark.parametrize("modulo", _MODULOS_ESTRICTOS)
def test_modulo_de_seguridad_de_bodyslide_tiene_opt_in_estricto(modulo: str) -> None:
    veredictos = _veredictos_de(modulo)
    assert veredictos, f"{modulo} perdió su opt-in en pyproject.toml: mypy volvería a ser ciego"
    assert all(v is False for v in veredictos), f"{modulo} no puede volver a ignore_errors: {veredictos}"
