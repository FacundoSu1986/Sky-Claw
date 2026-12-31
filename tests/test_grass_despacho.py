"""La misma preparación, aprobación y ejecución de la etapa 8 para todas las entradas."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from sky_claw.app.gui.controllers.ritual_runner import make_gui_hitl_notify
from sky_claw.app.orchestrator.tool_dispatcher import build_orchestration_dispatcher
from sky_claw.app.orchestrator.tool_strategies.middleware import (
    DESTRUCTIVE_TOOL_PATTERNS,
    MAX_APPROVAL_DETAIL_LENGTH,
    HitlGateMiddleware,
    hitl_invocation_state,
)
from sky_claw.app.security.hitl import Decision
from sky_claw.local.tools.grass_preparacion import PlanDeGeneracion
from tests._orchestration_dispatcher_dependencies import crear_dependencias_dispatcher

GENERAR = "generate_grass_cache"
CAMBIOS = {"activate_grass_cache": "activar", "deactivate_grass_cache": "desactivar"}
LECTURAS = {"grass_status", "analyze_grass_prerequisites"}


def _armar():
    servicio = Mock(tiene_vfs_broker=True)
    servicio.rechazo_de_generacion.return_value = None
    servicio.preparar_generacion = AsyncMock(
        return_value=PlanDeGeneracion(("Tamriel", "Sovngarde"), "huella", ("Se conservará el INI.",))
    )
    servicio.preparar_conmutacion = AsyncMock(return_value=())
    for metodo in ("generate", "activar", "desactivar", "estado", "analyze_prerequisites"):
        setattr(servicio, metodo, AsyncMock(return_value={"success": True, "message": ""}))
    guard = AsyncMock()
    guard.request_approval.return_value = Decision.APPROVED
    dispatcher = build_orchestration_dispatcher(
        crear_dependencias_dispatcher(grass_cache_service=servicio), hitl_gate=HitlGateMiddleware(guard)
    )
    return dispatcher, servicio, guard


def test_censo_de_grass_y_efectos_protegidos():
    dispatcher, _, _ = _armar()
    todos = {nombre for nombre in dispatcher.registered_tools() if "grass" in nombre}
    assert todos == {GENERAR, *CAMBIOS, *LECTURAS}
    assert todos & DESTRUCTIVE_TOOL_PATTERNS == {GENERAR, *CAMBIOS}


@pytest.mark.parametrize("nombre", sorted(LECTURAS))
async def test_diagnosticos_compartidos_sin_aprobacion(nombre):
    dispatcher, servicio, guard = _armar()
    payload = {"plugins": ["Skyrim.esm"]} if nombre != "grass_status" else {}
    assert (await dispatcher.dispatch(nombre, payload))["success"] is True
    guard.request_approval.assert_not_awaited()
    if nombre == "grass_status":
        servicio.estado.assert_awaited_once_with()


@pytest.mark.parametrize("nombre", [GENERAR, *CAMBIOS])
@pytest.mark.parametrize("decision", [Decision.DENIED, Decision.APPROVED])
async def test_toda_mutacion_se_prepara_y_requiere_decision_explicita(nombre, decision):
    dispatcher, servicio, guard = _armar()
    guard.request_approval.return_value = decision
    await dispatcher.dispatch(nombre, {})
    guard.request_approval.assert_awaited_once()
    pedido = guard.request_approval.await_args.kwargs
    assert pedido["category"] == "grass_cache"
    assert "pasto" in pedido["detail"].lower()
    accion = servicio.generate if nombre == GENERAR else getattr(servicio, CAMBIOS[nombre])
    if nombre == GENERAR:
        servicio.preparar_generacion.assert_awaited_once_with({})
        assert "Tamriel" in pedido["detail"] and "Sovngarde" in pedido["detail"]
        assert "Se conservará el INI" in pedido["detail"]
    else:
        servicio.preparar_conmutacion.assert_awaited_once_with(activar=nombre == "activate_grass_cache")
        if nombre == "activate_grass_cache":
            assert "GrassControl.ini" in pedido["detail"] and "overwrite" in pedido["detail"]
    if decision is Decision.APPROVED:
        if nombre == GENERAR:
            accion.assert_awaited_once_with({}, plan=servicio.preparar_generacion.return_value)
        else:
            accion.assert_awaited_once_with()
    else:
        accion.assert_not_awaited()
    assert hitl_invocation_state() is None


@pytest.mark.parametrize("nombre", sorted(CAMBIOS))
@pytest.mark.parametrize("excepcion", [True, False])
async def test_el_fallo_identifica_la_operacion_de_consumo_y_el_tipo_de_error(nombre, excepcion):
    dispatcher, servicio, guard = _armar()
    accion = getattr(servicio, CAMBIOS[nombre])
    operacion = "Activation" if nombre == "activate_grass_cache" else "Deactivation"
    if excepcion:
        accion.side_effect = OSError("falló el acceso al perfil")
        motivo = f"Grass{operacion}Failed"
    else:
        accion.return_value = None
        motivo = f"InvalidGrass{operacion}Result"

    resultado = await dispatcher.dispatch(nombre, {})
    guard.request_approval.assert_awaited_once()
    accion.assert_awaited_once_with()
    assert resultado["status"] == "error"
    assert resultado["reason"] == motivo


async def test_el_pedido_de_activar_explica_lo_que_se_va_a_recuperar():
    dispatcher, servicio, guard = _armar()
    servicio.preparar_conmutacion.return_value = ("vuelve la versión anterior", "se borra la copia apartada")
    assert (await dispatcher.dispatch("activate_grass_cache", {}))["success"]
    detalle = guard.request_approval.await_args.kwargs["detail"]
    assert "recuperar" in detalle and "GrassControl.ini" in detalle
    assert "vuelve la versión anterior; se borra la copia apartada" in detalle

    servicio.preparar_conmutacion.return_value = ()
    assert (await dispatcher.dispatch("activate_grass_cache", {}))["success"]
    assert "recuperar" not in guard.request_approval.await_args.kwargs["detail"]
    assert hitl_invocation_state() is None


@pytest.mark.parametrize("nombre", [GENERAR, *CAMBIOS])
async def test_si_no_puede_arrancar_no_pregunta_ni_muta(nombre):
    dispatcher, servicio, guard = _armar()
    bloqueo = {"success": False, "message": "El perfil está ocupado."}
    servicio.preparar_generacion.return_value = servicio.preparar_conmutacion.return_value = bloqueo
    assert await dispatcher.dispatch(nombre, {}) == bloqueo
    guard.request_approval.assert_not_awaited()
    for accion in (servicio.generate, servicio.activar, servicio.desactivar):
        accion.assert_not_awaited()


@pytest.mark.parametrize(
    "payload",
    [
        {"worldspaces": [""]},
        {"worldspaces": ["     "]},
        {"worldspaces": ['Tamriel";Sovngarde']},
        {"worldspaces": ["A\nB"]},
        {"worldspaces": ["a", "A"]},
        {"max_runtime_s": float("inf")},
        {"max_restarts": -1},
        {"stall_threshold": 0},
    ],
)
async def test_no_se_inyectan_listas_ni_se_pierden_los_limites(payload):
    dispatcher, servicio, guard = _armar()
    resultado = await dispatcher.dispatch(GENERAR, payload)
    assert resultado.get("success") is not True
    guard.request_approval.assert_not_awaited()
    servicio.generate.assert_not_awaited()


async def test_cada_invocacion_conserva_su_plan_aunque_se_aprueben_en_orden_inverso():
    dispatcher, servicio, guard = _armar()
    primero, segundo = asyncio.Event(), asyncio.Event()

    async def preparar(payload):
        mundo = payload["worldspaces"][0]
        return PlanDeGeneracion((mundo,), mundo)

    async def preguntar(*, detail, **_):
        if "Tamriel" in detail:
            primero.set()
            await segundo.wait()
        else:
            segundo.set()
        return Decision.APPROVED

    guard.request_approval.side_effect = preguntar
    servicio.preparar_generacion.side_effect = preparar
    async with asyncio.timeout(5):
        async with asyncio.TaskGroup() as grupo:
            grupo.create_task(dispatcher.dispatch(GENERAR, {"worldspaces": ["Tamriel"]}))
            await primero.wait()
            grupo.create_task(dispatcher.dispatch(GENERAR, {"worldspaces": ["Sovngarde"]}))
    assert [c.kwargs["plan"].mundos for c in servicio.generate.await_args_list] == [("Sovngarde",), ("Tamriel",)]


async def test_una_lista_larga_no_oculta_la_escritura_del_ini_antes_de_aprobar():
    dispatcher, servicio, guard = _armar()
    mundos = tuple(f"Mundo{n}{'w' * 128}" for n in range(16))
    aviso = "Se va a pasar GrassControl.ini de overwrite al mod 'Ajustes de pasto'."
    servicio.preparar_generacion.return_value = PlanDeGeneracion(mundos, "huella", (aviso,))
    guard.request_approval.return_value = Decision.DENIED
    await dispatcher.dispatch(GENERAR, {})
    detalle = guard.request_approval.await_args.kwargs["detail"]
    assert len(detalle) <= MAX_APPROVAL_DETAIL_LENGTH
    assert aviso in detalle and "Mundos (16)" in detalle
    assert ".," not in detalle and aviso in detalle.splitlines()
    servicio.generate.assert_not_called()


async def test_el_payload_no_puede_cambiar_durante_la_aprobacion():
    dispatcher, servicio, guard = _armar()
    payload = {"worldspaces": ["Tamriel"]}

    async def sustituir(**_):
        payload.update(mode="rebuild", rebuild_approval="REBUILD")
        return Decision.APPROVED

    guard.request_approval.side_effect = sustituir
    resultado = await dispatcher.dispatch(GENERAR, payload)
    assert not resultado.get("success")
    servicio.generate.assert_not_awaited()


@pytest.mark.parametrize("tab_id", [None, "pestaña"])
async def test_el_modo_local_nunca_aprueba_grass_y_sin_canal_se_deniega(tab_id):
    pendientes = []
    responder = AsyncMock()
    avisar = make_gui_hitl_notify(
        respond=responder,
        set_pending=pendientes.append,
        auto_approve_getter=lambda: True,
        tab_id_getter=lambda: tab_id,
        delegate=None,
    )
    await avisar(SimpleNamespace(request_id="g", category="grass_cache", detail="Confirmar"))
    if tab_id is None:
        responder.assert_awaited_once_with("g", False)
        assert not pendientes
    else:
        responder.assert_not_awaited()
        assert pendientes[0]["request_id"] == "g"
