"""Un bucle que espera tareas hasta vaciar su conjunto tiene que ceder el control en cada vuelta.

Quien saca la tarea del conjunto es su ``add_done_callback``, que corre en la vuelta siguiente del event loop. Desde
Python 3.12, ``asyncio.gather`` sobre tareas ya terminadas vuelve sin suspender: sin una cesión explícita el callback
no corre nunca y el bucle gira para siempre, con toda la aplicación colgada.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sky_claw.app.comms.golden_master_hitl import CoordinadorTelegramGoldenMaster
from sky_claw.app.orchestrator.sandbox_promotion import SandboxPromotionFlow
from sky_claw.app.orchestrator.tool_strategies.execute_synthesis import ExecuteSynthesisPipelineStrategy

_RAIZ = Path(__file__).resolve().parents[1]
_DRENAJES = {
    ("sky_claw/app/comms/golden_master_hitl.py", "_tareas_activas"): (
        CoordinadorTelegramGoldenMaster.esperar_idle,
        {"_drenar_entregas_en_vuelo": AsyncMock()},
    ),
    ("sky_claw/app/orchestrator/sandbox_promotion.py", "_cleanup_tasks"): (
        SandboxPromotionFlow.desenlace_promocion,
        {"_promote_task": None},
    ),
    ("sky_claw/app/orchestrator/tool_strategies/execute_synthesis.py", "_resoluciones_pendientes"): (
        ExecuteSynthesisPipelineStrategy.drain_pendientes,
        {},
    ),
}


def _llama_a(nodo: ast.AST, nombre: str) -> bool:
    return any(
        isinstance(hijo, ast.Call) and isinstance(hijo.func, ast.Attribute) and hijo.func.attr == nombre
        for hijo in ast.walk(nodo)
    )


def test_todo_bucle_que_vacia_un_conjunto_de_tareas_esta_enumerado() -> None:
    encontrados = {
        (ruta.relative_to(_RAIZ).as_posix(), nodo.test.attr)
        for ruta in (_RAIZ / "sky_claw").rglob("*.py")
        for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8")))
        if isinstance(nodo, ast.While) and isinstance(nodo.test, ast.Attribute) and _llama_a(nodo, "gather")
    }
    assert encontrados == set(_DRENAJES), "Un bucle nuevo necesita su caso en _DRENAJES"


@pytest.mark.timeout(20)
@pytest.mark.parametrize("clave", _DRENAJES, ids=lambda clave: clave[1])
async def test_drenar_una_tarea_recien_terminada_no_cuelga_el_event_loop(clave: tuple[str, str]) -> None:
    drenar, atributos = _DRENAJES[clave]
    vueltas = 0

    class _Conjunto(set[asyncio.Task[None]]):
        def __bool__(self) -> bool:
            nonlocal vueltas
            vueltas += 1
            if vueltas > 50:
                raise AssertionError("El bucle gira sin dejar correr los callbacks")
            return len(self) > 0

    async def terminar() -> None:
        return None

    pendientes = _Conjunto()
    dueno = SimpleNamespace(**{clave[1]: pendientes}, **atributos)
    # Las dos tareas corren en la misma vuelta: la primera termina y su callback queda agendado para la siguiente.
    tarea = asyncio.create_task(terminar())
    pendientes.add(tarea)
    tarea.add_done_callback(pendientes.discard)
    await asyncio.create_task(drenar(dueno))

    assert len(pendientes) == 0
