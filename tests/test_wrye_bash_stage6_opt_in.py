"""Selección Stage6: el operador decide; el modelo sólo elige una fase cerrada."""

from __future__ import annotations

import asyncio
import functools
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.agent.tools.schemas import GenerateBashedPatchParams
from sky_claw.app.agent.tools.system_tools import generate_bashed_patch
from sky_claw.app.orchestrator.dispatcher_dependencies import build_wrye_bash_pipeline
from sky_claw.app.orchestrator.supervisor import SupervisorAgent
from sky_claw.app.orchestrator.tool_state_machine import ToolStateMachine
from sky_claw.app.orchestrator.tool_strategies.middleware import IdempotencyMiddleware
from sky_claw.app.security.hitl import Decision
from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService

_GUARD_STAGE5_REAL = WryeBashPipelineService._stage_guard


@pytest.fixture(autouse=True)
def _guard_stage5_satisfecho(monkeypatch):
    """El guard LOOT→Wrye Bash (#1169) tiene su suite (test_wrye_bash_guard_loot); acá se da por
    satisfecho para que cada caso llegue a la selección Stage6 que prueba. Su efecto sobre el
    camino headless se fija abajo con el guard real."""

    async def _sin_bloqueo(self, *, profile):
        return None

    monkeypatch.setattr(WryeBashPipelineService, "_stage_guard", _sin_bloqueo)


async def test_sin_loot_commiteado_el_headless_no_llega_al_backend(monkeypatch, tmp_path):
    """Merge #1169 × RC6: el guard Stage 5→6 corre ANTES de bifurcar, así que el opt-in
    headless tampoco construye un parche sobre un load order que LOOT no estabilizó."""
    monkeypatch.setattr(WryeBashPipelineService, "_stage_guard", _GUARD_STAGE5_REAL)
    (tmp_path / "profiles" / "LAB").mkdir(parents=True)
    resolver = MagicMock()
    resolver.get_mo2_instance_data_root.return_value = tmp_path
    journal = AsyncMock()
    journal.get_last_operation.return_value = None
    backend = AsyncMock(return_value=verified())
    service = WryeBashPipelineService(
        path_resolver=resolver, stage6_options=grant(), headless_backend=backend, journal=journal
    )
    result = await service.ejecutar_fase_asistida(profile="LAB", aprobar_construccion=aprobado)
    assert result["success"] is False
    assert result["reason"] == "EtapaPreviaFaltante"
    backend.assert_not_awaited()
    journal.begin_transaction.assert_not_awaited()


async def aprobado(_perfil):
    """El permiso del operador tiene su suite (test_stage6_aprobacion_headless); acá se da por concedido."""
    return None


def grant(**overrides):
    return {"mode": "headless_experimental", "operator_opt_in": True, "profile": "LAB", **overrides}


def verified():
    return {
        "success": True,
        "message": "verificado e inactivo",
        "confirmed_terminal": True,
        "terminality_unknown": False,
        "terminal_state": "confirmed",
        "rollback_forbidden": False,
        "artifact_verified": True,
        "patch_inactive": True,
    }


@pytest.mark.parametrize("options", [None, {}, {"mode": "assisted"}])
async def test_ausencia_o_default_conserva_preparacion_asistida(options):
    backend = AsyncMock()
    service = WryeBashPipelineService(stage6_options=options, headless_backend=backend)
    service.preparar_etapa_asistida = AsyncMock(return_value={"success": False, "message": "asistida"})
    result = await service.ejecutar_fase_asistida(profile="LAB", aprobar_construccion=aprobado)
    assert result["message"] == "asistida"
    backend.assert_not_awaited()
    service.preparar_etapa_asistida.assert_awaited_once_with(profile="LAB", validate_limit=True)


@pytest.mark.parametrize("surface", ["dispatcher", "supervisor"])
async def test_opt_in_explicito_llega_al_backend_por_superficie_legitima(surface):
    backend = AsyncMock(return_value=verified())
    service = WryeBashPipelineService(stage6_options=grant(), headless_backend=backend)
    if surface == "dispatcher":
        invoke = build_wrye_bash_pipeline(service=service, default_profile="LAB", aprobar_construccion=aprobado)
    else:
        supervisor = SupervisorAgent.__new__(SupervisorAgent)
        supervisor._wrye_bash_service = service
        supervisor.profile_name = "LAB"
        supervisor._hitl_guard = MagicMock(request_approval=AsyncMock(return_value=Decision.APPROVED))
        invoke = supervisor.execute_wrye_bash_pipeline
    result = await invoke()
    assert result["success"] is False
    assert result["build_success"] is True and result["pendiente"] is True
    assert result["stage6_mode"] == "headless_experimental"
    backend.assert_awaited_once_with(profile="LAB", fase="preparar")


@pytest.mark.parametrize(
    "options",
    [
        {"mode": "inventado"},
        grant(operator_opt_in=False),
        grant(operator_opt_in="true"),
        grant(profile="../OTRO"),
        grant(profile=""),
        grant(exe="arbitrario.exe"),
        [],
    ],
)
async def test_configuracion_invalida_no_ejecuta_ningun_camino(options):
    backend = AsyncMock()
    service = WryeBashPipelineService(stage6_options=options, headless_backend=backend)
    service.preparar_etapa_asistida = AsyncMock()
    result = await service.ejecutar_fase_asistida(profile="LAB", aprobar_construccion=aprobado)
    assert result["success"] is False
    assert result["reason"] == "Stage6ConfigInvalida"
    backend.assert_not_awaited()
    service.preparar_etapa_asistida.assert_not_awaited()


@pytest.mark.parametrize("agent_opt_in", [False, True])
async def test_origen_agente_exige_consentimiento_adicional(agent_opt_in):
    backend = AsyncMock(return_value=verified())
    service = WryeBashPipelineService(stage6_options=grant(agent_opt_in=agent_opt_in), headless_backend=backend)
    result = await service.ejecutar_fase_asistida(profile="LAB", from_agent=True, aprobar_construccion=aprobado)
    assert bool(result.get("build_success")) is agent_opt_in
    assert backend.await_count == int(agent_opt_in)


async def test_perfil_distinto_del_autorizado_no_lanza():
    backend = AsyncMock()
    service = WryeBashPipelineService(stage6_options=grant(), headless_backend=backend)
    result = await service.ejecutar_fase_asistida(profile="OTHER")
    assert result["success"] is False
    assert result["reason"] == "Stage6PerfilNoAutorizado"
    backend.assert_not_awaited()


async def test_backend_ausente_no_degrada_a_otro_ejecutor():
    service = WryeBashPipelineService(stage6_options=grant())
    service.preparar_etapa_asistida = AsyncMock()
    result = await service.ejecutar_fase_asistida(profile="LAB", aprobar_construccion=aprobado)
    assert result["reason"] == "Stage6HandlerNoDisponible"
    service.preparar_etapa_asistida.assert_not_awaited()


async def test_seleccion_no_cambia_si_se_muta_el_dict_original():
    options = grant()
    backend = AsyncMock(return_value=verified())
    service = WryeBashPipelineService(stage6_options=options, headless_backend=backend)
    options["profile"] = "OTHER"
    assert (await service.ejecutar_fase_asistida(profile="LAB", aprobar_construccion=aprobado))["build_success"] is True


async def test_verificar_no_se_convierte_en_otra_construccion():
    backend = AsyncMock(return_value=verified())
    service = WryeBashPipelineService(stage6_options=grant(), headless_backend=backend)
    await service.ejecutar_fase_asistida(profile="LAB", fase="verificar")
    backend.assert_awaited_once_with(profile="LAB", fase="verificar")


@pytest.mark.parametrize("agent_opt_in", [False, True])
async def test_handler_llm_respeta_el_mismo_servicio_sin_poder_elegir_modo(agent_opt_in):
    backend = AsyncMock(return_value=verified())
    service = WryeBashPipelineService(stage6_options=grant(agent_opt_in=agent_opt_in), headless_backend=backend)
    result = json.loads(await generate_bashed_patch(profile="LAB", service=service, aprobar_construccion=aprobado))
    assert bool(result.get("build_success")) is agent_opt_in
    assert backend.await_count == int(agent_opt_in)
    assert set(GenerateBashedPatchParams.model_fields) == {"fase"}


async def test_exit_success_sin_prueba_del_artefacto_no_es_un_build_valido():
    backend = AsyncMock(return_value={"success": True, "message": "exit 0"})
    service = WryeBashPipelineService(stage6_options=grant(), headless_backend=backend)
    result = await service.ejecutar_fase_asistida(profile="LAB", aprobar_construccion=aprobado)
    assert result["success"] is False
    assert result["reason"] == "Stage6ResultadoInvalido"


@pytest.mark.parametrize("agent_opt_in", [False, True])
async def test_registry_real_inyecta_servicio_y_no_acepta_modo_desde_el_modelo(agent_opt_in):
    backend = AsyncMock(return_value=verified())
    service = WryeBashPipelineService(stage6_options=grant(agent_opt_in=agent_opt_in), headless_backend=backend)
    registry = AsyncToolRegistry(
        registry=MagicMock(),
        mo2=MagicMock(),
        sync_engine=MagicMock(),
        mo2_profile="LAB",
        wrye_bash_service=service,
        hitl=MagicMock(request_approval=AsyncMock(return_value=Decision.APPROVED)),
    )
    result = json.loads(await registry.execute("generate_bashed_patch", {"fase": "preparar"}))
    assert bool(result.get("build_success")) is agent_opt_in
    assert backend.await_count == int(agent_opt_in)
    for forbidden in ["mode", "operator_opt_in", "agent_opt_in", "profile", "exe", "args", "service"]:
        with pytest.raises(ValidationError) as failure:
            await registry.execute("generate_bashed_patch", {"fase": "preparar", forbidden: "injected"})
        assert "validation" in str(failure.value).lower() or "extra" in str(failure.value).lower()
    assert backend.await_count == int(agent_opt_in)


async def test_build_inactivo_no_completa_el_ritual_ni_deja_idempotencia_bloqueada():
    backend = AsyncMock(return_value=verified())
    service = WryeBashPipelineService(stage6_options=grant(), headless_backend=backend)
    state = ToolStateMachine()
    middleware = IdempotencyMiddleware(state_machine=state)
    await middleware(
        SimpleNamespace(name="generate_bashed_patch"),
        {},
        lambda: service.ejecutar_fase_asistida(profile="LAB", aprobar_construccion=aprobado),
    )
    task = next(iter(state._tasks.values()))
    assert task.state == "AWAITING_OPERATOR"
    assert state.active_task_count == 0
    assert state.guard.is_active(task.idempotency_key) is False


def test_accion_gui_no_pide_reconstruir_manualmente_un_build_headless():
    from sky_claw.app.gui.controllers.ritual_runner import _accion_etapa6_asistida

    result = {
        **verified(),
        "success": False,
        "build_success": True,
        "pendiente": True,
        "stage6_mode": "headless_experimental",
        "profile": "LAB",
    }
    action = _accion_etapa6_asistida(result)
    assert action["label"] == "Verificar parche inactivo"
    assert action["payload"] == {"fase": "verificar"}
    assert "LAB" in action["detail"]


@pytest.mark.parametrize(
    "payload",
    [
        {"success": False, "message": "unknown", "build_success": True, "pendiente": True},
        {**verified(), "debug": object()},
        {**verified(), "artifact_verified": "true"},
        {**verified(), "artefacto": object()},
        {
            "success": False,
            "message": "estado contradictorio",
            "terminal_state": "confirmed",
            "confirmed_terminal": False,
            "terminality_unknown": False,
            "rollback_forbidden": False,
        },
        {
            "success": False,
            "message": "veto ausente",
            "terminal_state": "unknown",
            "confirmed_terminal": False,
            "terminality_unknown": True,
            "rollback_forbidden": False,
        },
        {"success": False, "message": "estado parcial", "terminal_state": "unknown"},
    ],
)
async def test_resultado_no_acreditado_o_no_json_no_fabrica_estado_pendiente(payload):
    service = WryeBashPipelineService(stage6_options=grant(), headless_backend=AsyncMock(return_value=payload))
    result = await service.ejecutar_fase_asistida(profile="LAB", aprobar_construccion=aprobado)
    assert result["success"] is False
    assert result["reason"] == "Stage6ResultadoInvalido"
    assert result["rollback_forbidden"] is True
    assert result["terminal_state"] == "unknown"
    assert not result.get("pendiente") and not result.get("build_success")
    json.dumps(result)


@pytest.mark.parametrize("error", [OSError("fallo de disco"), RuntimeError("fallo de backend")])
@pytest.mark.parametrize("surface", ["service", "supervisor"])
async def test_error_de_backend_preserva_resultado_publico_sin_exito(error, surface):
    service = WryeBashPipelineService(stage6_options=grant(), headless_backend=AsyncMock(side_effect=error))
    if surface == "service":
        invoke = functools.partial(service.ejecutar_fase_asistida, aprobar_construccion=aprobado)
    else:
        supervisor = SupervisorAgent.__new__(SupervisorAgent)
        supervisor._wrye_bash_service = service
        supervisor.profile_name = "LAB"
        supervisor._hitl_guard = MagicMock(request_approval=AsyncMock(return_value=Decision.APPROVED))
        invoke = supervisor.execute_wrye_bash_pipeline
    result = await invoke(profile="LAB")
    assert result["success"] is False
    assert result["reason"] == "Stage6BackendError"
    assert not result.get("pendiente") and not result.get("build_success")
    json.dumps(result)


async def test_cancelacion_de_backend_se_propaga():
    service = WryeBashPipelineService(
        stage6_options=grant(), headless_backend=AsyncMock(side_effect=asyncio.CancelledError)
    )
    with pytest.raises(asyncio.CancelledError):
        await service.ejecutar_fase_asistida(profile="LAB", aprobar_construccion=aprobado)


@pytest.mark.parametrize(
    "state,confirmed,unknown", [("confirmed", True, False), ("unknown", False, True), ("not_started", False, False)]
)
async def test_estado_terminal_y_veto_del_backend_llegan_al_consumidor(state, confirmed, unknown):
    payload = {
        "success": False,
        "message": "build fallido",
        "rollback_forbidden": True,
        "terminal_state": state,
        "confirmed_terminal": confirmed,
        "terminality_unknown": unknown,
    }
    service = WryeBashPipelineService(stage6_options=grant(), headless_backend=AsyncMock(return_value=payload))
    result = await service.ejecutar_fase_asistida(profile="LAB", aprobar_construccion=aprobado)
    assert result["rollback_forbidden"] is True
    assert result["terminal_state"] == state
    assert result["confirmed_terminal"] is confirmed
    assert result["terminality_unknown"] is unknown
    assert result["success"] is False


@pytest.mark.parametrize("superficie", ["dispatcher", "supervisor", "agente"])
@pytest.mark.parametrize("fase", ["preparar", "verificar"])
async def test_un_exito_sin_terminalidad_no_acredita_construccion(superficie, fase):
    respuesta = {"success": True, "message": "sin terminalidad", "artifact_verified": True, "patch_inactive": True}
    backend = AsyncMock(return_value=respuesta)
    service = WryeBashPipelineService(stage6_options=grant(agent_opt_in=True), headless_backend=backend)
    if superficie == "supervisor":
        supervisor = SupervisorAgent.__new__(SupervisorAgent)
        supervisor._wrye_bash_service = service
        supervisor.profile_name = "LAB"
        supervisor._hitl_guard = MagicMock(request_approval=AsyncMock(return_value=Decision.APPROVED))
        result = await supervisor.execute_wrye_bash_pipeline(fase=fase)
    elif superficie == "dispatcher":
        result = await build_wrye_bash_pipeline(service=service, default_profile="LAB", aprobar_construccion=aprobado)(
            fase=fase
        )
    else:
        registry = AsyncToolRegistry(
            registry=MagicMock(),
            mo2=MagicMock(),
            sync_engine=MagicMock(),
            mo2_profile="LAB",
            wrye_bash_service=service,
            hitl=MagicMock(request_approval=AsyncMock(return_value=Decision.APPROVED)),
        )
        result = json.loads(await registry.execute("generate_bashed_patch", {"fase": fase}))
    backend.assert_awaited_once_with(profile="LAB", fase=fase)
    assert result["success"] is False and not result.get("build_success") and not result.get("pendiente")
    assert result["terminal_state"] == "unknown" and result["rollback_forbidden"] is True
