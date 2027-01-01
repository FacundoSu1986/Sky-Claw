"""Separar pedidos externos sin rearmar el cortacircuitos ni cambiar los argumentos de la tool."""

from __future__ import annotations

import json

from sky_claw.app.agent.tools.synthesis_tools import (
    TOOL_DEL_DISPATCHER,
    GestorDeTrabajosDeSynthesis,
    iniciar_run_synthesis,
)
from tests.test_loop_guardrail_middleware import _dispatcher_con_guardrail, _StrategyContadora


def _preparar():
    vistos = []

    class Synthesis(_StrategyContadora):
        async def execute(self, payload_dict):
            vistos.append(dict(payload_dict))
            return {
                "success": True,
                "activacion": {"disponible": True, "perfil_listo": True, "cambios_requeridos": []},
            }

    dispatcher = _dispatcher_con_guardrail(Synthesis(TOOL_DEL_DISPATCHER), _StrategyContadora("otra"))

    def proveedor():
        return lambda payload: dispatcher.dispatch(TOOL_DEL_DISPATCHER, payload)

    gestor = GestorDeTrabajosDeSynthesis(proveedor_de_entrada=proveedor)
    return gestor, dispatcher, vistos


async def _lanzar(gestor):
    enviado = json.loads(await iniciar_run_synthesis(gestor, patcher_ids=["A"], create_snapshot=True))
    assert enviado["success"]
    await gestor.actual.tarea
    return gestor.actual.resultado


async def test_diez_trabajos_explicitos_independientes_comparten_dispatcher():
    gestor, _, vistos = _preparar()
    for _ in range(10):
        resultado = await _lanzar(gestor)
        assert resultado["success"], resultado
        assert gestor.actual.estado == "exitoso"
    assert vistos == [{"patcher_ids": ["A"], "create_snapshot": True}] * 10


async def test_el_mismo_turno_sigue_cortando_la_tercera_y_un_nuevo_turno_no_rearma():
    from sky_claw.app.ambito_de_pedido import ambito_de_pedido

    gestor, dispatcher, vistos = _preparar()
    async with ambito_de_pedido():
        assert (await _lanzar(gestor))["success"]
        assert (await _lanzar(gestor))["success"]
        assert (await _lanzar(gestor))["reason"] == "CircuitBreakerTripped"
    async with ambito_de_pedido():
        assert (await _lanzar(gestor))["reason"] == "CircuitBreakerTripped"
    assert (await dispatcher.dispatch("otra", {}))["reason"] == "CircuitBreakerTripped"
    assert len(vistos) == 2


async def test_el_payload_no_puede_crear_un_turno_ni_alterar_el_historial():
    _, dispatcher, vistos = _preparar()
    for i in range(3):
        resultado = await dispatcher.dispatch(TOOL_DEL_DISPATCHER, {"patcher_ids": ["A"], "trabajo_id": i})
    assert resultado["reason"] == "CircuitBreakerTripped"
    assert len(vistos) == 2


async def test_el_ambito_es_solo_para_synthesis_y_no_salta_un_circuito_abierto():
    from sky_claw.app.ambito_de_pedido import ambito_de_pedido

    gestor, dispatcher, vistos = _preparar()
    for _ in range(3):
        async with ambito_de_pedido():
            resultado = await dispatcher.dispatch("otra", {})
    assert resultado["reason"] == "CircuitBreakerTripped"
    assert (await _lanzar(gestor))["reason"] == "CircuitBreakerTripped"
    assert not vistos


async def test_un_ciclo_alternado_en_el_mismo_pedido_sigue_bloqueado():
    from sky_claw.app.ambito_de_pedido import ambito_de_pedido

    gestor, dispatcher, vistos = _preparar()
    async with ambito_de_pedido():
        for _ in range(2):
            assert (await _lanzar(gestor))["success"]
            resultado = await dispatcher.dispatch("otra", {})
    assert resultado["reason"] == "CircuitBreakerTripped"
    assert len(vistos) == 2


async def test_cada_argumento_publico_cuenta_en_la_firma_de_synthesis():
    from sky_claw.app.agent.tools.schemas import RunSynthesisParams

    _, dispatcher, vistos = _preparar()
    alternativas = {"patcher_ids": ["B"], "create_snapshot": False}
    assert set(alternativas) == set(RunSynthesisParams.model_fields)
    for clave, valor in alternativas.items():
        assert (await dispatcher.dispatch(TOOL_DEL_DISPATCHER, {}))["success"]
        assert (await dispatcher.dispatch(TOOL_DEL_DISPATCHER, {}))["success"]
        assert (await dispatcher.dispatch(TOOL_DEL_DISPATCHER, {clave: valor}))["success"]
    assert len(vistos) == 6
