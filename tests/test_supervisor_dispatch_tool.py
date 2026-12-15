"""Characterization tests for SupervisorAgent.dispatch_tool.

These tests lock in the EXACT behavior of the public dispatch_tool contract
(signature, error shapes, tool routing) independently of implementation.
They serve as the regression net for the Strangler Fig extraction to
OrchestrationToolDispatcher + tool_strategies/.

Construction strategy: SupervisorAgent.__new__ skips __init__ (which is heavy:
DB, journal, lock manager, services). Tests only inject the attributes
dispatch_tool actually reads.
"""

from __future__ import annotations

import dataclasses
import pathlib
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.core.models import HitlApprovalRequest, LootExecutionParams
from sky_claw.app.core.schemas import ScrapingQuery
from sky_claw.app.orchestrator.supervisor import SupervisorAgent
from sky_claw.app.orchestrator.tool_dispatcher import build_orchestration_dispatcher
from sky_claw.app.orchestrator.tool_strategies.middleware import HitlGateMiddleware
from sky_claw.local.validators.etapas_previas_lods import EvidenciaDeEtapasPrevias
from sky_claw.local.xedit.conflict_analyzer import ConflictReport
from tests._orchestration_dispatcher_dependencies import crear_dependencias_desde_doble


@pytest.fixture
def supervisor() -> SupervisorAgent:
    """SupervisorAgent sin construcción real, solo con los colaboradores de dispatch_tool."""
    sup = SupervisorAgent.__new__(SupervisorAgent)
    sup.scraper = MagicMock()
    sup.scraper.query_nexus = AsyncMock()
    sup.tools = MagicMock()
    sup._loot_service = MagicMock()
    sup._loot_service.sort_load_order = AsyncMock()
    sup.interface = MagicMock()
    sup.interface.request_hitl = AsyncMock()
    sup._synthesis_service = MagicMock()
    sup._synthesis_service.execute_pipeline = AsyncMock()
    sup._xedit_service = MagicMock()
    sup._xedit_service.execute_patch = AsyncMock()
    sup._dyndolod_service = MagicMock()
    sup._dyndolod_service.execute = AsyncMock()
    # P1-C: el guard de etapas previas exige evidencia TIPADA; un MagicMock suelto es VERIFICACION_FALLIDA.
    sup._dyndolod_service.verificar_etapas_previas = MagicMock(return_value=EvidenciaDeEtapasPrevias(faltantes=()))
    sup._pandora_service = MagicMock()
    sup._pandora_service.generate_animations = AsyncMock()
    sup._grass_cache_service = MagicMock()
    sup._xedit_service.quick_auto_clean = AsyncMock()
    sup.profile_name = "TestProfile"
    sup.journal = AsyncMock()
    # allow_unattended: estos tests caracterizan el routing del dispatcher,
    # no la gate HITL (cubierta en test_hitl_destructive_gate.py).
    sup._dispatcher_dependencies = crear_dependencias_desde_doble(sup)
    sup._tool_dispatcher = build_orchestration_dispatcher(
        sup._dispatcher_dependencies,
        hitl_gate=HitlGateMiddleware(allow_unattended=True),
    )
    return sup


# ---------------------------------------------------------------------------
# query_mod_metadata
# ---------------------------------------------------------------------------


async def test_query_mod_metadata_validates_with_pydantic(supervisor):
    """Invalid payload raises pydantic.ValidationError; valid payload calls scraper.query_nexus
    with a ScrapingQuery instance and returns model_dump() of the result."""
    fake_metadata = MagicMock()
    fake_metadata.model_dump.return_value = {"mod_id": 42, "name": "TestMod"}
    supervisor.scraper.query_nexus.return_value = fake_metadata

    result = await supervisor.dispatch_tool("query_mod_metadata", {"query": "skyrim cool mod"})

    supervisor.scraper.query_nexus.assert_awaited_once()
    call_args = supervisor.scraper.query_nexus.await_args.args
    assert isinstance(call_args[0], ScrapingQuery)
    assert call_args[0].query == "skyrim cool mod"
    assert result == {"mod_id": 42, "name": "TestMod"}


async def test_query_mod_metadata_invalid_payload_raises(supervisor):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        await supervisor.dispatch_tool("query_mod_metadata", {"query": ""})  # min_length=1


# ---------------------------------------------------------------------------
# execute_loot_sorting (HITL-gated)
# ---------------------------------------------------------------------------


async def test_execute_loot_sorting_validates_params_and_sorts_via_service(supervisor):
    """The strategy validates the payload into LootExecutionParams and sorts via
    the locked service path. HITL ownership lives in the shared dispatcher gate
    (unattended here), so the legacy gateway HITL must never be consulted —
    request_hitl is primed to "denied" as a tripwire: if the legacy path were
    still wired, this test would fail with a denial.
    """
    supervisor.interface.request_hitl.return_value = "denied"
    supervisor._loot_service.sort_load_order.return_value = {"status": "ok"}

    result = await supervisor.dispatch_tool(
        "execute_loot_sorting",
        {"profile_name": "MyProfile", "update_masterlist": False},
    )

    supervisor.interface.request_hitl.assert_not_awaited()
    supervisor._loot_service.sort_load_order.assert_awaited_once()
    loot_params = supervisor._loot_service.sort_load_order.await_args.args[0]
    assert isinstance(loot_params, LootExecutionParams)
    assert loot_params.profile_name == "MyProfile"
    assert loot_params.update_masterlist is False
    assert result == {"status": "ok"}


async def test_execute_loot_sorting_propagates_update_masterlist_true(supervisor):
    """Distinct from the test above: update_masterlist=True must reach the
    service params. Same legacy-HITL tripwire (a disconnected gateway returning
    "denied" must not veto a sort already approved by the shared gate).
    """
    supervisor.interface.request_hitl.return_value = "denied"
    supervisor._loot_service.sort_load_order.return_value = {"status": "ok"}

    result = await supervisor.dispatch_tool(
        "execute_loot_sorting",
        {"profile_name": "Default", "update_masterlist": True},
    )

    assert result == {"status": "ok"}
    supervisor.interface.request_hitl.assert_not_awaited()
    loot_params = supervisor._loot_service.sort_load_order.await_args.args[0]
    assert isinstance(loot_params, LootExecutionParams)
    assert loot_params.profile_name == "Default"
    assert loot_params.update_masterlist is True


async def test_execute_loot_sorting_envuelve_fallo_vfs_previo_a_hitl(supervisor):
    supervisor._loot_service.prepare_vfs_attestation = AsyncMock(side_effect=RuntimeError("perfil sin canary VFS"))
    supervisor._tool_dispatcher = build_orchestration_dispatcher(
        supervisor._dispatcher_dependencies,
        hitl_gate=HitlGateMiddleware(hitl_guard=MagicMock()),
    )

    result = await supervisor.dispatch_tool(
        "execute_loot_sorting",
        {"profile_name": "Default", "update_masterlist": False},
    )

    assert result == {
        "status": "error",
        "reason": "LootExecutionFailed",
        "details": "perfil sin canary VFS",
    }


# ---------------------------------------------------------------------------
# execute_synthesis_pipeline (sandbox flow + try/except + dict guard — T-27b·2)
# ---------------------------------------------------------------------------


class _SynthesisFlowFake:
    """SandboxPromotionFlow fake: corre el ritual contra un clon fake y anota.

    Permite caracterizar el routing del dispatcher sin MO2 real; el contrato
    completo del flow se cubre en ``test_sandbox_promotion.py``.
    """

    def __init__(self, overwrite_copy) -> None:
        from types import SimpleNamespace

        self.clone = SimpleNamespace(overwrite_copy=overwrite_copy)
        self.runs: list[str] = []

    async def run(self, *, ritual_name, ritual):
        self.runs.append(ritual_name)
        result = await ritual(self.clone)
        if isinstance(result, dict):
            result = dict(result)
            result["sandbox"] = {"promoted": True, "decision": "approved"}
        return result


def _wire_fake_synthesis_flow(supervisor, *, side_effect=None, return_value=None):
    """Inyecta providers fake por la frontera explícita del dispatcher."""
    import pathlib

    flow = _SynthesisFlowFake(overwrite_copy=pathlib.Path("clone") / "overwrite")
    service = MagicMock()
    service.execute_pipeline = AsyncMock(side_effect=side_effect, return_value=return_value)
    factory_calls: list[pathlib.Path] = []

    def _fake_service_factory(output_path, journal):
        factory_calls.append(output_path)
        return service

    supervisor._dispatcher_dependencies = dataclasses.replace(
        supervisor._dispatcher_dependencies,
        synthesis_flow_provider=lambda: flow,
        synthesis_service_factory=_fake_service_factory,
    )
    supervisor._tool_dispatcher = build_orchestration_dispatcher(
        supervisor._dispatcher_dependencies,
        hitl_gate=HitlGateMiddleware(allow_unattended=True),
    )
    return flow, service, factory_calls


async def test_execute_synthesis_pipeline_runs_sandboxed_and_filters_payload(supervisor):
    """El dispatch pasa por el flow de sandbox: el servicio se construye
    apuntando al overwrite del clon y el payload se filtra a las claves válidas."""
    flow, service, factory_calls = _wire_fake_synthesis_flow(
        supervisor, return_value={"success": True, "message": "", "patches": 3}
    )

    result = await supervisor.dispatch_tool(
        "execute_synthesis_pipeline", {"patcher_ids": ["a"], "tool_name": "basura_del_llm"}
    )

    assert flow.runs == ["synthesis"]
    service.execute_pipeline.assert_awaited_once_with(patcher_ids=["a"])
    assert factory_calls == [flow.clone.overwrite_copy]
    assert result["patches"] == 3
    assert result["sandbox"]["promoted"] is True


async def test_execute_synthesis_pipeline_exception_wrapped(supervisor):
    _wire_fake_synthesis_flow(supervisor, side_effect=RuntimeError("boom"))

    result = await supervisor.dispatch_tool("execute_synthesis_pipeline", {"patcher_ids": ["a"]})

    assert result["status"] == "error"
    assert result["reason"] == "SynthesisPipelineExecutionFailed"
    assert "boom" in result["details"]


async def test_execute_synthesis_pipeline_non_dict_result(supervisor):
    _wire_fake_synthesis_flow(supervisor, return_value="oops not a dict")

    result = await supervisor.dispatch_tool("execute_synthesis_pipeline", {"patcher_ids": ["a"]})

    assert result == {"status": "error", "reason": "InvalidSynthesisPipelineResult"}


async def test_execute_synthesis_pipeline_sin_guard_deniega_fail_closed(supervisor, tmp_path):
    """Builder REAL: sin HITLGuard el ritual se deniega sin ejecutarse — nadie
    podría aprobar la promoción del diff (fail-closed, ADR 0005).

    El assert ancla observa la frontera real nueva del dispatcher: el
    ``synthesis_service_factory`` inyectado vía ``OrchestrationDispatcherDependencies``.
    La estrategia ``ExecuteSynthesisPipelineStrategy`` no consulta
    ``supervisor._synthesis_service``; consulta ``self._service_factory`` que
    recibe desde el dataclass. Si el factory se invocara aunque el flow
    rechace la promoción, se estaría construyendo un servicio sandbox y
    arrancando una ejecución productiva sin gate — el fail-closed exige
    detectar esa regresión.
    """
    supervisor._hitl_guard = None
    supervisor._path_resolver = MagicMock()
    supervisor._path_resolver.get_mo2_path.return_value = tmp_path
    # El provider del sandbox consume la raíz de DATOS, no install.
    supervisor._path_resolver.get_mo2_instance_data_root.return_value = tmp_path
    from sky_claw.app.orchestrator.dispatcher_dependencies import build_synthesis_flow_provider

    factory_calls: list[tuple[pathlib.Path, object]] = []

    def _factory_espia(output_path, journal):
        factory_calls.append((output_path, journal))
        raise AssertionError("synthesis_service_factory no debe invocarse sin HITLGuard")

    supervisor._dispatcher_dependencies = dataclasses.replace(
        supervisor._dispatcher_dependencies,
        synthesis_flow_provider=build_synthesis_flow_provider(
            path_resolver=supervisor._path_resolver,
            profile_name=supervisor.profile_name,
            hitl_guard=None,
        ),
        synthesis_service_factory=_factory_espia,
    )
    supervisor._tool_dispatcher = build_orchestration_dispatcher(
        supervisor._dispatcher_dependencies,
        hitl_gate=HitlGateMiddleware(allow_unattended=True),
    )

    result = await supervisor.dispatch_tool("execute_synthesis_pipeline", {"patcher_ids": ["a"]})

    assert result["success"] is False
    assert result["reason"] == "SandboxPromotionUnavailable"
    assert factory_calls == []


# ---------------------------------------------------------------------------
# resolve_conflict_with_patch (try/except + dict guard + ConflictReport ctor)
# ---------------------------------------------------------------------------


async def test_resolve_conflict_with_patch_success(supervisor):
    import pathlib

    supervisor._xedit_service.execute_patch.return_value = {"status": "ok"}
    payload = {
        "target_plugin": "Skyrim.esm",
        "report": {"total_conflicts": 5, "critical_conflicts": 2},
    }

    result = await supervisor.dispatch_tool("resolve_conflict_with_patch", payload)

    supervisor._xedit_service.execute_patch.assert_awaited_once()
    kwargs = supervisor._xedit_service.execute_patch.await_args.kwargs
    assert isinstance(kwargs["target_plugin"], pathlib.Path)
    assert str(kwargs["target_plugin"]) == "Skyrim.esm"
    assert isinstance(kwargs["report"], ConflictReport)
    assert kwargs["report"].total_conflicts == 5
    assert kwargs["report"].critical_conflicts == 2
    assert result == {"status": "ok"}


async def test_resolve_conflict_with_patch_exception_wrapped(supervisor):
    supervisor._xedit_service.execute_patch.side_effect = RuntimeError("xedit crashed")
    payload = {
        "target_plugin": "Skyrim.esm",
        "report": {"total_conflicts": 0, "critical_conflicts": 0},
    }

    result = await supervisor.dispatch_tool("resolve_conflict_with_patch", payload)

    assert result["status"] == "error"
    assert result["reason"] == "XEditPatchExecutionFailed"
    assert "xedit crashed" in result["details"]


async def test_resolve_conflict_with_patch_non_dict_result(supervisor):
    supervisor._xedit_service.execute_patch.return_value = ["not", "a", "dict"]
    payload = {
        "target_plugin": "Skyrim.esm",
        "report": {"total_conflicts": 0, "critical_conflicts": 0},
    }

    result = await supervisor.dispatch_tool("resolve_conflict_with_patch", payload)

    assert result == {"status": "error", "reason": "InvalidXEditPatchResult"}


# ---------------------------------------------------------------------------
# generate_lods
# ---------------------------------------------------------------------------


async def test_generate_lods_delegates(supervisor):
    supervisor._dyndolod_service.execute.return_value = {"status": "ok", "lods": 1234}

    result = await supervisor.dispatch_tool("generate_lods", {"preset": "High", "run_texgen": False})

    supervisor._dyndolod_service.execute.assert_awaited_once_with(preset="High", run_texgen=False)
    assert result == {"status": "ok", "lods": 1234}


async def test_generate_lods_filters_extra_llm_keys(supervisor):
    """VULN-2 fix: Extra keys injected by the LLM (e.g. 'tool_name') are filtered out."""
    supervisor._dyndolod_service.execute.return_value = {"status": "ok"}

    result = await supervisor.dispatch_tool(
        "generate_lods",
        {"preset": "Medium", "tool_name": "generate_lods", "spurious": 42},
    )

    # Only valid keys should be forwarded
    supervisor._dyndolod_service.execute.assert_awaited_once_with(preset="Medium")
    assert result == {"status": "ok"}


async def test_generate_lods_exception_wrapped(supervisor):
    supervisor._dyndolod_service.execute.side_effect = RuntimeError("dyndolod crashed")

    result = await supervisor.dispatch_tool("generate_lods", {"preset": "High"})

    assert result["status"] == "error"
    assert result["reason"] == "DynDOLODPipelineExecutionFailed"
    assert "dyndolod crashed" in result["details"]


async def test_generate_lods_non_dict_result(supervisor):
    supervisor._dyndolod_service.execute.return_value = ["not", "a", "dict"]

    result = await supervisor.dispatch_tool("generate_lods", {"preset": "High"})

    assert result == {"status": "error", "reason": "InvalidDynDOLODResult"}


# ---------------------------------------------------------------------------
# generate_animations (Pandora) — Follow-up A
# ---------------------------------------------------------------------------


async def test_generate_animations_delegates(supervisor):
    supervisor._pandora_service.generate_animations.return_value = {"status": "success", "success": True}

    result = await supervisor.dispatch_tool("generate_animations", {})

    supervisor._pandora_service.generate_animations.assert_awaited_once_with()
    assert result == {"status": "success", "success": True}


# ---------------------------------------------------------------------------
# quick_auto_clean (SSEEdit QuickAutoClean) — Follow-up B
# ---------------------------------------------------------------------------


async def test_quick_auto_clean_delegates(supervisor):
    supervisor._xedit_service.quick_auto_clean.return_value = {
        "status": "success",
        "success": True,
        "cleaned": ["Update.esm"],
    }

    result = await supervisor.dispatch_tool("quick_auto_clean", {})

    supervisor._xedit_service.quick_auto_clean.assert_awaited_once_with()
    assert result["success"] is True


async def test_execute_synthesis_pipeline_filters_extra_llm_keys(supervisor):
    """VULN-2 fix: Extra keys injected by the LLM are filtered out."""
    _, service, _ = _wire_fake_synthesis_flow(supervisor, return_value={"success": True, "message": ""})

    await supervisor.dispatch_tool(
        "execute_synthesis_pipeline",
        {"patcher_ids": ["a"], "tool_name": "execute_synthesis_pipeline", "extra": True},
    )

    service.execute_pipeline.assert_awaited_once_with(patcher_ids=["a"])


# ---------------------------------------------------------------------------
# scan_asset_conflicts (raw + JSON variants)
# ---------------------------------------------------------------------------


async def test_scan_asset_conflicts_returns_dataclass_dicts(supervisor):
    """El dispatcher enruta ``scan_asset_conflicts`` a la strategy y serializa
    los reportes a dicts.

    Se inyecta un callable EXPLÍCITO (el que producción obtiene de
    ``AssetConflictScanner.scan``) en las deps del dispatcher, en lugar de
    monkeypatchear el método del supervisor — el wiring productivo post-PR4 ya
    no late-binda ``supervisor.scan_asset_conflicts``.
    """

    @dataclasses.dataclass
    class FakeConflict:
        path: str
        severity: str

    fake = [FakeConflict(path="a.dds", severity="warn"), FakeConflict(path="b.nif", severity="info")]
    scan_callable = MagicMock(return_value=fake)
    supervisor._dispatcher_dependencies = dataclasses.replace(
        supervisor._dispatcher_dependencies,
        scan_asset_conflicts=scan_callable,
    )
    supervisor._tool_dispatcher = build_orchestration_dispatcher(
        supervisor._dispatcher_dependencies,
        hitl_gate=HitlGateMiddleware(allow_unattended=True),
    )

    result = await supervisor.dispatch_tool("scan_asset_conflicts", {})

    scan_callable.assert_called_once_with()
    assert result["status"] == "success"
    assert result["conflicts"] == [
        {"path": "a.dds", "severity": "warn"},
        {"path": "b.nif", "severity": "info"},
    ]


async def test_scan_asset_conflicts_json(supervisor):
    """Mismo enrutamiento para la variante JSON: callable explícito, contrato
    de passthrough del string tal cual."""
    scan_json_callable = MagicMock(return_value='{"foo": "bar"}')
    supervisor._dispatcher_dependencies = dataclasses.replace(
        supervisor._dispatcher_dependencies,
        scan_asset_conflicts_json=scan_json_callable,
    )
    supervisor._tool_dispatcher = build_orchestration_dispatcher(
        supervisor._dispatcher_dependencies,
        hitl_gate=HitlGateMiddleware(allow_unattended=True),
    )

    result = await supervisor.dispatch_tool("scan_asset_conflicts_json", {})

    scan_json_callable.assert_called_once_with()
    assert result == {"status": "success", "json_report": '{"foo": "bar"}'}


# ---------------------------------------------------------------------------
# generate_bashed_patch (delegates to supervisor method)
# ---------------------------------------------------------------------------


async def test_generate_bashed_patch_delegates(supervisor):
    supervisor.execute_wrye_bash_pipeline = AsyncMock(return_value={"success": True, "return_code": 0})

    result = await supervisor.dispatch_tool(
        "generate_bashed_patch",
        {"profile": "MyProfile", "validate_limit": False},
    )

    # ADR 0016 (PR B): el dispatch normal viaja en fase `preparar` y sin testigo.
    supervisor.execute_wrye_bash_pipeline.assert_awaited_once_with(
        profile="MyProfile",
        validate_limit=False,
        fase="preparar",
        testigo_previo=None,
    )
    assert result == {"success": True, "return_code": 0}


async def test_generate_bashed_patch_filters_extra_llm_keys(supervisor):
    """VULN-2 fix: Extra keys injected by the LLM are filtered out."""
    supervisor.execute_wrye_bash_pipeline = AsyncMock(return_value={"success": True})

    result = await supervisor.dispatch_tool(
        "generate_bashed_patch",
        {"profile": "P", "validate_limit": True, "tool_name": "generate_bashed_patch", "extra": 42},
    )

    supervisor.execute_wrye_bash_pipeline.assert_awaited_once_with(
        profile="P",
        validate_limit=True,
        fase="preparar",
        testigo_previo=None,
    )
    assert result == {"success": True}


async def test_generate_bashed_patch_reenvia_la_fase_de_verificacion(supervisor):
    """ADR 0016: `fase` y `testigo_previo` dejaron de ser claves descartadas.

    Antes del PR B el filtro de la estrategia sólo conocía ``profile`` y
    ``validate_limit``, así que un pedido de verificación se convertía en SILENCIO en una
    segunda preparación. La fase 2 del ritual era inalcanzable por diseño accidental.
    """
    supervisor.execute_wrye_bash_pipeline = AsyncMock(return_value={"success": True})

    result = await supervisor.dispatch_tool(
        "generate_bashed_patch",
        {
            "fase": "verificar",
            "testigo_previo": {"sha256": "b" * 64, "existia": True},
            "profile": "P",
        },
    )

    supervisor.execute_wrye_bash_pipeline.assert_awaited_once_with(
        profile="P",
        validate_limit=True,
        fase="verificar",
        testigo_previo={"sha256": "b" * 64, "existia": True},
    )
    assert result == {"success": True}


# ---------------------------------------------------------------------------
# validate_plugin_limit (default + explicit profile)
# ---------------------------------------------------------------------------


async def test_validate_plugin_limit_default_profile(supervisor):
    supervisor._run_plugin_limit_guard = AsyncMock(return_value={"valid": True})

    result = await supervisor.dispatch_tool("validate_plugin_limit", {})

    supervisor._run_plugin_limit_guard.assert_awaited_once_with("TestProfile")
    assert result == {"valid": True}


async def test_validate_plugin_limit_explicit_profile(supervisor):
    supervisor._run_plugin_limit_guard = AsyncMock(return_value={"valid": False, "error": "too many"})

    result = await supervisor.dispatch_tool("validate_plugin_limit", {"profile": "Other"})

    supervisor._run_plugin_limit_guard.assert_awaited_once_with("Other")
    assert result == {"valid": False, "error": "too many"}


# ---------------------------------------------------------------------------
# Unknown tool fallback
# ---------------------------------------------------------------------------


async def test_unknown_tool_returns_tool_not_found(supervisor):
    """LLM hallucinated tool name -> exact legacy error dict."""
    result = await supervisor.dispatch_tool("nonexistent_tool", {"anything": 1})

    assert result == {"status": "error", "reason": "ToolNotFound"}


# ---------------------------------------------------------------------------
# _create_hitl_request (VULN-1 fix: ghost method now exists)
# ---------------------------------------------------------------------------


def test_create_hitl_request_circuit_breaker_halt(supervisor):
    """Converts a circuit_breaker_halt dict from the graph to HitlApprovalRequest."""
    hitl_dict = {
        "action_type": "circuit_breaker_halt",
        "reason": "Loop detected: patch_plugin called 3 times",
    }
    result = supervisor._create_hitl_request(hitl_dict)

    assert isinstance(result, HitlApprovalRequest)
    assert result.action_type == "circuit_breaker_halt"
    assert "Loop detected" in result.reason


def test_create_hitl_request_destructive_xedit(supervisor):
    """Converts a destructive_xedit dict to HitlApprovalRequest."""
    hitl_dict = {
        "action_type": "destructive_xedit",
        "reason": "xEdit patch requires approval",
    }
    result = supervisor._create_hitl_request(hitl_dict)

    assert isinstance(result, HitlApprovalRequest)
    assert result.action_type == "destructive_xedit"


def test_create_hitl_request_defaults_to_circuit_breaker(supervisor):
    """When action_type is missing, defaults to circuit_breaker_halt."""
    hitl_dict = {"reason": "some reason"}
    result = supervisor._create_hitl_request(hitl_dict)

    assert isinstance(result, HitlApprovalRequest)
    assert result.action_type == "circuit_breaker_halt"
    assert result.reason == "some reason"


def test_create_hitl_request_empty_reason(supervisor):
    """When reason is missing, defaults to empty string."""
    hitl_dict = {"action_type": "download_external"}
    result = supervisor._create_hitl_request(hitl_dict)

    assert isinstance(result, HitlApprovalRequest)
    assert result.action_type == "download_external"
    assert result.reason == ""


def test_create_hitl_request_preserves_context_data(supervisor):
    """context_data from the graph callback is forwarded to HitlApprovalRequest."""
    hitl_dict = {
        "action_type": "circuit_breaker_halt",
        "reason": "guardrail tripped",
        "context_data": {"loop_count": 3, "tool_name": "patch_plugin"},
    }
    result = supervisor._create_hitl_request(hitl_dict)

    assert isinstance(result, HitlApprovalRequest)
    assert result.context_data == {"loop_count": 3, "tool_name": "patch_plugin"}


def test_create_hitl_request_defaults_context_data(supervisor):
    """When context_data is missing, defaults to empty dict."""
    hitl_dict = {"action_type": "circuit_breaker_halt", "reason": "test"}
    result = supervisor._create_hitl_request(hitl_dict)

    assert isinstance(result, HitlApprovalRequest)
    assert result.context_data == {}
