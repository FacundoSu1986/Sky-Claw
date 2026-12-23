"""Dentro del worker brokered ningún hijo se contiene ni se mata por PID: hereda el Job ya verificado del worker.

RC6 lo cerró para Synthesis (``_capturar_synthesis_en_job``). BodySlide brokered (#1025) volvió a usar
``LanzadorStandalone`` → ``run_capture(require_job=True)``, que asigna un Job anidado con ``OpenProcess(pid)`` y mata
con ``taskkill /PID``. Es el hermano del mismo alcance. La propiedad es del MÓDULO entero, no del caso: el ancla
enumera las primitivas por PID y prohíbe toda referencia desde ``vfs_worker.py``.
"""

from __future__ import annotations

import ast
import pathlib
from typing import Any
from unittest.mock import patch

from sky_claw.local.mo2 import vfs_worker
from tests.test_brokered_bodyslide import _escenario, _manifiesto, _payload, _RunCaptureFalso

#: Primitivas que contienen o terminan procesos por PID. Ninguna puede usarse dentro del worker brokered.
PRIMITIVAS_POR_PID = frozenset(
    {
        "run_capture",
        "assign_kill_on_close_job",
        "_kill_tree_windows",
        "LanzadorStandalone",
        "process_iter",
        "proceso_atribuido_al_job",
        "OpenProcess",
    }
)


def test_el_worker_no_referencia_ninguna_primitiva_de_contencion_por_pid() -> None:
    arbol = ast.parse(pathlib.Path(vfs_worker.__file__).read_text(encoding="utf-8"))
    usados = {n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)}
    usados |= {n.attr for n in ast.walk(arbol) if isinstance(n, ast.Attribute)}
    usados |= {a.name for n in ast.walk(arbol) if isinstance(n, ast.ImportFrom) for a in n.names}

    assert usados & PRIMITIVAS_POR_PID == set()


async def test_bodyslide_en_el_worker_hereda_el_job_del_worker_y_no_usa_run_capture(tmp_path: pathlib.Path) -> None:
    rutas = _escenario(tmp_path)
    captura = _RunCaptureFalso((b"stdout", b"", 0))

    async def _prohibido(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("run_capture asigna por PID: no puede usarse dentro del worker")

    with (
        patch("sky_claw.local.tools.bodyslide_runner.run_capture", _prohibido),
        patch("sky_claw.local.tools._process.run_capture", _prohibido),
        patch("sky_claw.local.mo2.vfs_worker._capturar_en_el_job_del_worker", captura),
    ):
        ejecucion = await vfs_worker._bodyslide_handler(_manifiesto(rutas, _payload(rutas)))

    assert ejecucion.success is True
    ((_argv, kwargs),) = captura.llamadas
    assert kwargs["require_job"] is True
    assert kwargs["herramienta"] == "BodySlide"
