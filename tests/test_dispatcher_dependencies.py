"""Anclas de la frontera explícita de dependencias del dispatcher."""

from __future__ import annotations

import ast
import dataclasses
import inspect
import pathlib
from unittest.mock import AsyncMock, MagicMock, patch

from sky_claw.app.orchestrator.dispatcher_dependencies import (
    OrchestrationDispatcherDependencies,
    build_preview_chain_service_provider,
    build_synthesis_flow_provider,
    build_synthesis_service_factory,
    build_wrye_bash_pipeline,
)
from sky_claw.app.orchestrator.tool_dispatcher import build_orchestration_dispatcher
from tests._orchestration_dispatcher_dependencies import crear_dependencias_dispatcher

_CAMPOS_DEPENDENCIAS = [
    "scraper",
    "loot_service",
    "synthesis_flow_provider",
    "synthesis_service_factory",
    "real_journal_provider",
    "xedit_service",
    "dyndolod_service",
    "pandora_service",
    "grass_cache_service",
    "scan_asset_conflicts",
    "scan_asset_conflicts_json",
    "wrye_bash_pipeline",
    "plugin_limit_guard",
    "default_profile_getter",
    "preview_service_provider",
    "raices_mo2_provider",
    "xedit_bridge_service",
    "aprobar_sin_etapas_previas",
    "synthesis_backend",
    # PR 4b2a (D-L): el cableado de BodySlide del agente y el lock/snapshots del supervisor.
    "bodyslide_cableado",
    "lock_manager",
    "snapshot_manager",
    "rutas_de_la_sesion",
]

_TOOLS = [
    "query_mod_metadata",
    "execute_loot_sorting",
    "execute_synthesis_pipeline",
    "resolve_conflict_with_patch",
    "generate_lods",
    "generate_animations",
    "quick_auto_clean",
    "analyze_grass_prerequisites",
    "generate_grass_cache",
    "grass_status",
    "activate_grass_cache",
    "deactivate_grass_cache",
    # ADR 0018: xEdit Bridge (hermanas del AsyncToolRegistry).
    "auditar_plugin_nativo",
    "admitir_plugin_nativo",
    "xedit_status",
    "xedit_job",
    "xedit_capabilities",
    "xedit_resolve",
    "xedit_schema",
    "xedit_scan",
    "xedit_batch_read",
    "xedit_compare",
    "xedit_dependencies",
    "xedit_snapshot_diff",
    "xedit_list_cycles",
    "xedit_plugins",
    "xedit_plugin_contents",
    "xedit_query",
    "xedit_record",
    "xedit_element",
    "xedit_references",
    "xedit_check",
    "xedit_conflict",
    "xedit_conflicts",
    "xedit_snapshot",
    "xedit_proposal",
    "xedit_patch_preview",
    "xedit_merge",
    "xedit_redirect",
    "xedit_translate",
    "xedit_leveled_list",
    "xedit_recipe",
    "xedit_patch_commit",
    "xedit_verify_patch",
    "xedit_patch_create",
    "xedit_refresh",
    "xedit_admit_snapshot",
    "scan_asset_conflicts",
    "scan_asset_conflicts_json",
    "generate_bashed_patch",
    "validate_plugin_limit",
    "preview_chain",
    "diagnosticar_parallax_perfil",
    "evaluar_parallax_elegibilidad",
    # PR 4b2a (D-L): BodySlide desde la GUI. PR 4b2b: la lista de grupos de la vista de elección.
    "listar_grupos_bodyslide",
    "leer_eleccion_bodyslide",
    "guardar_preset_bodyslide",
    # PR 4c-2 (D-N7): guardar el outfit ganador de una clave en conflicto, sin gate (el clic confirma).
    "guardar_ganador_bodyslide",
    "run_bodyslide",
    "diagnosticar_crash",
]


def test_dependencias_tienen_campos_inmutables_y_exhaustivos() -> None:
    assert [campo.name for campo in dataclasses.fields(OrchestrationDispatcherDependencies)] == _CAMPOS_DEPENDENCIAS
    assert OrchestrationDispatcherDependencies.__dataclass_params__.frozen is True
    assert OrchestrationDispatcherDependencies.__slots__ == tuple(_CAMPOS_DEPENDENCIAS)


def test_modulos_de_la_frontera_no_conocen_supervisor_y_exponen_la_firma_nueva() -> None:
    rutas = [
        pathlib.Path(inspect.getfile(build_orchestration_dispatcher)),
        pathlib.Path(inspect.getfile(OrchestrationDispatcherDependencies)),
    ]
    for ruta in rutas:
        fuente = ruta.read_text(encoding="utf-8")
        ast.parse(fuente)
        assert "SupervisorAgent" not in fuente
    assert list(inspect.signature(build_orchestration_dispatcher).parameters) == [
        "dependencies",
        "hitl_gate",
        "loop_guardrail",
        "idempotency",
    ]


def test_builder_registra_exactamente_las_tools() -> None:
    dispatcher = build_orchestration_dispatcher(crear_dependencias_dispatcher())
    assert dispatcher.registered_tools() == _TOOLS


def test_gate_hitl_envuelve_exactamente_las_tools_destructivas() -> None:
    """Verifica que HitlGateMiddleware envuelva solo las tools destructivas y no generate_bashed_patch."""
    from sky_claw.app.orchestrator.tool_strategies.middleware import (
        DictResultGuardMiddleware,
        ErrorWrappingMiddleware,
        HitlGateMiddleware,
    )

    gate = HitlGateMiddleware(allow_unattended=True)
    dispatcher = build_orchestration_dispatcher(
        crear_dependencias_dispatcher(),
        hitl_gate=gate,
    )
    gated = {
        nombre for nombre, middleware in dispatcher._middleware.items() if any(item is gate for item in middleware)
    }
    assert gated == {
        "execute_loot_sorting",
        "resolve_conflict_with_patch",
        "generate_lods",
        "generate_animations",
        "quick_auto_clean",
        "generate_grass_cache",
        "activate_grass_cache",
        "deactivate_grass_cache",
        "admitir_plugin_nativo",
        "xedit_patch_create",
        "xedit_patch_commit",
        "xedit_refresh",
        "xedit_admit_snapshot",
        # PR 4b2a: solo la corrida; la lectura de la elección y el guardado del preset van sin gate.
        "run_bodyslide",
    }
    assert [type(item) for item in dispatcher._middleware["generate_bashed_patch"]] == [
        ErrorWrappingMiddleware,
        DictResultGuardMiddleware,
    ]


def test_strategies_retienen_las_mismas_instancias_y_callables() -> None:
    deps = crear_dependencias_dispatcher()
    dispatcher = build_orchestration_dispatcher(deps)

    assert dispatcher._strategies["query_mod_metadata"].scraper is deps.scraper
    assert dispatcher._strategies["execute_loot_sorting"].service is deps.loot_service
    assert dispatcher._strategies["execute_synthesis_pipeline"]._flow_provider is deps.synthesis_flow_provider
    assert dispatcher._strategies["execute_synthesis_pipeline"]._service_factory is deps.synthesis_service_factory
    assert dispatcher._strategies["execute_synthesis_pipeline"]._real_journal_provider is deps.real_journal_provider
    assert dispatcher._strategies["resolve_conflict_with_patch"].service is deps.xedit_service
    assert dispatcher._strategies["generate_lods"].service is deps.dyndolod_service
    assert dispatcher._strategies["generate_animations"].service is deps.pandora_service
    assert dispatcher._strategies["quick_auto_clean"].service is deps.xedit_service
    assert dispatcher._strategies["analyze_grass_prerequisites"].service is deps.grass_cache_service
    assert dispatcher._strategies["generate_grass_cache"].service is deps.grass_cache_service
    for nombre in ("grass_status", "activate_grass_cache", "deactivate_grass_cache"):
        assert dispatcher._strategies[nombre].service is deps.grass_cache_service
    assert dispatcher._strategies["scan_asset_conflicts"].scan_callable is deps.scan_asset_conflicts
    assert dispatcher._strategies["scan_asset_conflicts_json"].scan_json_callable is deps.scan_asset_conflicts_json
    assert dispatcher._strategies["generate_bashed_patch"].wrye_bash_pipeline is deps.wrye_bash_pipeline
    assert dispatcher._strategies["validate_plugin_limit"].plugin_limit_guard is deps.plugin_limit_guard
    assert dispatcher._strategies["preview_chain"]._service_provider is deps.preview_service_provider
    assert dispatcher._strategies["auditar_plugin_nativo"].service is deps.xedit_bridge_service
    assert dispatcher._strategies["admitir_plugin_nativo"].service is deps.xedit_bridge_service
    assert dispatcher._strategies["diagnosticar_parallax_perfil"]._raices_provider is deps.raices_mo2_provider
    assert dispatcher._strategies["diagnosticar_parallax_perfil"]._default_profile_getter is deps.default_profile_getter
    assert dispatcher._strategies["evaluar_parallax_elegibilidad"]._raices_provider is deps.raices_mo2_provider
    assert (
        dispatcher._strategies["evaluar_parallax_elegibilidad"]._default_profile_getter is deps.default_profile_getter
    )


def test_construir_dispatcher_no_resuelve_providers_ni_binarios() -> None:
    resolver = MagicMock()
    preview_provider = build_preview_chain_service_provider(
        path_resolver=resolver,
        path_validator=MagicMock(),
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        journal=MagicMock(),
        event_bus=MagicMock(),
    )
    synthesis_flow_provider = build_synthesis_flow_provider(
        path_resolver=resolver,
        profile_name="Perfil",
        hitl_guard=MagicMock(),
    )
    deps = crear_dependencias_dispatcher(
        preview_service_provider=preview_provider,
        synthesis_flow_provider=synthesis_flow_provider,
    )

    build_orchestration_dispatcher(deps)

    resolver.get_skyrim_path.assert_not_called()
    resolver.get_xedit_path.assert_not_called()
    resolver.get_loot_exe.assert_not_called()
    resolver.get_mo2_path.assert_not_called()
    resolver.get_mo2_instance_data_root.assert_not_called()


def test_preview_lazy_conserva_wiring_y_no_construye_loot() -> None:
    resolver = MagicMock()
    resolver.get_skyrim_path.return_value = pathlib.Path("/skyrim")
    resolver.get_xedit_path.return_value = pathlib.Path("/xedit.exe")
    resolver.get_loot_exe.return_value = None
    colaboradores = {
        "path_validator": MagicMock(),
        "lock_manager": MagicMock(),
        "snapshot_manager": MagicMock(),
        "journal": MagicMock(),
        "event_bus": MagicMock(),
    }
    # P0.2 (ADR 0011): la coordinación de etapa 9 tiene que ATRAVESAR el
    # provider hasta el servicio. Se inyecta un centinela en vez de `None` para
    # que el ancla distinga "se cableó" de "quedó en el default".
    coordinacion = MagicMock(name="stage9_coordination")
    # P2.2: el workspace del arranque también viaja; sin esto el preview nacería
    # con workspace=None y una ruta futura que mute no tendría ownership.
    workspace = MagicMock(name="workspace")
    provider = build_preview_chain_service_provider(
        path_resolver=resolver, stage9_coordination=coordinacion, workspace=workspace, **colaboradores
    )

    with (
        patch("sky_claw.local.loot.cli.LOOTConfig") as loot_config,
        patch("sky_claw.local.loot.cli.LOOTRunner") as loot_runner,
        patch("sky_claw.local.xedit.runner.XEditRunner") as xedit_runner,
        patch("sky_claw.local.xedit.conflict_analyzer.ConflictAnalyzer") as analyzer,
        patch("sky_claw.app.orchestrator.preview.chain_preview_service.ChainPreviewService") as chain,
    ):
        resultado = provider()

    assert resultado is chain.return_value
    # A3: el preview no simula LOOT; el provider ya no arma un runner a ciegas.
    loot_config.assert_not_called()
    loot_runner.assert_not_called()
    chain.assert_called_once_with(
        lock_manager=colaboradores["lock_manager"],
        snapshot_manager=colaboradores["snapshot_manager"],
        journal=colaboradores["journal"],
        path_resolver=resolver,
        path_validator=colaboradores["path_validator"],
        event_bus=colaboradores["event_bus"],
        xedit_runner=xedit_runner.return_value,
        conflict_analyzer=analyzer.return_value,
        stage9_coordination=coordinacion,
        workspace=workspace,
    )


def test_synthesis_lazy_conserva_sandbox_y_factory() -> None:
    resolver = MagicMock()
    # El sandbox clona profiles/overwrite: recibe la raíz de DATOS, no install.
    resolver.get_mo2_instance_data_root.return_value = pathlib.Path("/mo2")
    lock_manager = MagicMock()
    snapshot_manager = MagicMock()
    journal = MagicMock()
    event_bus = MagicMock()
    pipeline_config_path = pathlib.Path("pipeline.json")
    hitl_guard = MagicMock()
    flow_provider = build_synthesis_flow_provider(
        path_resolver=resolver,
        profile_name="Perfil",
        hitl_guard=hitl_guard,
    )
    service_factory = build_synthesis_service_factory(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        path_resolver=resolver,
        event_bus=event_bus,
        pipeline_config_path=pipeline_config_path,
    )

    with (
        patch("sky_claw.local.mo2.profile_sandbox.ProfileSandbox") as sandbox,
        patch("sky_claw.app.orchestrator.sandbox_promotion.SandboxPromotionFlow") as flow,
        patch("sky_claw.local.tools.synthesis_service.SynthesisPipelineService") as service,
    ):
        flow_result = flow_provider()
        service_result = service_factory(pathlib.Path("/clone/overwrite"), journal)

    assert flow_result is flow.return_value
    sandbox.assert_called_once_with(mo2_root=pathlib.Path("/mo2"), profile="Perfil")
    flow.assert_called_once_with(sandbox=sandbox.return_value, hitl_guard=hitl_guard)
    assert service_result is service.return_value
    service.assert_called_once_with(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        journal=journal,
        path_resolver=resolver,
        event_bus=event_bus,
        pipeline_config_path=pipeline_config_path,
        output_path=pathlib.Path("/clone/overwrite"),
        # PR-2b3: el backend llega cerrado a la factory; sin pedirlo, standalone.
        synthesis_backend="standalone",
        vfs_broker=None,
        instance_id=None,
        preparador_fase1=None,
    )


def test_synthesis_flow_provider_lanza_runtime_error_distinguiendo_raices() -> None:
    """Verifica que el error no asume ciegamente MO2_PATH y distingue la raíz de datos."""
    resolver = MagicMock()
    resolver.get_mo2_instance_data_root.return_value = None
    flow_provider = build_synthesis_flow_provider(
        path_resolver=resolver,
        profile_name="Perfil",
        hitl_guard=None,
    )
    import pytest

    with pytest.raises(RuntimeError) as exc_info:
        flow_provider()
    msg = str(exc_info.value)
    assert "the MO2 instance data root could not be resolved" in msg
    assert "Configure or select the MO2 installation if absent" in msg
    assert "base_directory" in msg


async def test_wrye_bash_callable_acepta_cero_args_y_preserva_fallback() -> None:
    """El callable de la superficie 1 enruta por fase y conserva el perfil de sesión.

    Re-pin de ADR 0016 (PR B): antes el doble espiaba ``execute_pipeline`` —el camino
    headless—, que es justo lo que la etapa asistida dejó de usar. Ahora espía
    ``ejecutar_fase_asistida``, el punto ÚNICO de enrutado, y las cuatro llamadas fijan
    la fase que viaja: sin ``fase`` el default debe ser ``preparar`` y el valor explícito
    (incluido el de la fase 2 con su testigo) no puede perderse en el adaptador.
    """
    service = MagicMock()
    service.ejecutar_fase_asistida = AsyncMock()

    async def ejecutar(**kwargs: object) -> dict[str, object]:
        service.kwargs = kwargs
        return {"success": True}

    service.ejecutar_fase_asistida.side_effect = ejecutar
    aprobar = AsyncMock()  # el canal del operador viaja intacto en las cuatro llamadas
    pipeline = build_wrye_bash_pipeline(
        service=service,
        default_profile="PerfilSesion",
        aprobar_construccion=aprobar,
    )

    assert await pipeline() == {"success": True}
    assert service.kwargs == {
        "profile": "PerfilSesion",
        "fase": "preparar",
        "validate_limit": True,
        "testigo_previo": None,
        "aprobar_construccion": aprobar,
    }
    await pipeline(profile="", validate_limit=False)
    assert service.kwargs == {
        "profile": "PerfilSesion",
        "fase": "preparar",
        "validate_limit": False,
        "testigo_previo": None,
        "aprobar_construccion": aprobar,
    }
    await pipeline(profile="Explicito", validate_limit=False)
    assert service.kwargs == {
        "profile": "Explicito",
        "fase": "preparar",
        "validate_limit": False,
        "testigo_previo": None,
        "aprobar_construccion": aprobar,
    }
    await pipeline(fase="verificar", testigo_previo={"sha256": "a" * 64})
    assert service.kwargs == {
        "profile": "PerfilSesion",
        "fase": "verificar",
        "validate_limit": True,
        "testigo_previo": {"sha256": "a" * 64},
        "aprobar_construccion": aprobar,
    }
