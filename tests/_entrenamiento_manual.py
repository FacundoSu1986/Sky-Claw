"""Las pruebas que ajustan pesos requieren una solicitud local explícita y nunca corren en CI."""

import os

import pytest

from sky_claw.local.native_parallax.research._entrenamiento import entrenamiento_bloqueado

solo_entrenamiento_manual = pytest.mark.skipif(
    entrenamiento_bloqueado() or os.environ.get("SKYCLAW_PRUEBAS_ENTRENAMIENTO") != "1",
    reason="El entrenamiento está fuera de la suite automática",
)
