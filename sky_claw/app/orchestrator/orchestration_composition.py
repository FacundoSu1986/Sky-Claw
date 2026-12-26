"""Composición tipada del grafo de tools y servicios del Orchestrator.

PR2 del Strangler Fig: extrae la construcción de servicios, providers,
middleware, dependencias del dispatcher y dispatcher a una composition
tipada externa.

La clase que antes actuaba como composition root invoca
``build_orchestration_composition()`` y recibe un
:class:`OrchestrationComposition` con los objetos ya cableados. Tras PR3,
el seam de Grass vive en ``grass_runtime_deps.GrassRuntimeDepsProvider``
(deps explícitas, resolución lazy); tras PR4 el asset conflict scan vive en
``AssetConflictScanner`` (``asset_conflict_scan.py``); tras PR5 el gate
M-04 (plugin-limit) vive en ``PluginLimitGuard``
(``plugin_limit_guard.py``) y este builder recibe su ``.run`` como callable
estrecho — sin bound methods del supervisor.

Sin cambio funcional intencional.
"""

from __future__ import annotations

import pathlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sky_claw.app.comandos.construir_bashed_patch import aprobador_de_la_gui
from sky_claw.app.orchestrator.dispatcher_dependencies import (
    OrchestrationDispatcherDependencies,
    build_preview_chain_service_provider,
    build_synthesis_flow_provider,
    build_synthesis_service_factory,
    build_wrye_bash_pipeline,
)
from sky_claw.app.orchestrator.dyndolod_desatendido_hitl import AprobadorDesatendidoHITL
from sky_claw.app.orchestrator.dyndolod_readiness_hitl import ConfirmadorHITL
from sky_claw.app.orchestrator.tool_dispatcher import (
    OrchestrationToolDispatcher,
    build_orchestration_dispatcher,
)
from sky_claw.app.orchestrator.tool_state_machine import ToolStateMachine
from sky_claw.app.orchestrator.tool_strategies.middleware import (
    HitlGateMiddleware,
    IdempotencyMiddleware,
    LoopGuardrailMiddleware,
)
from sky_claw.config import SystemPaths
from sky_claw.local.loot.masterlist_provision import GatewayMasterlistFetcher
from sky_claw.local.tools.dyndolod_runner import (
    DataVisibilityDomainError,
    DynDOLODSpawnStrategy,
    resolve_data_visibility_domain,
)
from sky_claw.local.tools.dyndolod_service import DynDOLODPipelineService
from sky_claw.local.tools.dyndolod_uia_driver import CapacidadDesatendidaUIA
from sky_claw.local.tools.dyndolod_uia_driver_ejecutor import EjecutorDePasoPorHelper
from sky_claw.local.tools.dyndolod_uia_ejecutor import EjecutorGatePorHelper
from sky_claw.local.tools.dyndolod_uia_gate import CapacidadDeReadinessUIA
from sky_claw.local.tools.dyndolod_workspace import construir_coordinacion_de_etapa9
from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto
from sky_claw.local.tools.grass_cache_service import GrassCacheService
from sky_claw.local.tools.loot_service import LootSortingService
from sky_claw.local.tools.pandora_service import PandoraPipelineService
from sky_claw.local.tools.synthesis_service import SynthesisPipelineService
from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService
from sky_claw.local.tools.xedit_bridge_service import XEditBridgeService
from sky_claw.local.tools.xedit_service import XEditPipelineService

if TYPE_CHECKING:
    from sky_claw.app.core.event_bus import CoreEventBus
    from sky_claw.app.core.path_resolver import PathResolutionService
    from sky_claw.app.db.journal import OperationJournal
    from sky_claw.app.db.locks import DistributedLockManager
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.app.scraper.scraper_agent import ScraperAgent
    from sky_claw.app.security.hitl import HITLGuard
    from sky_claw.app.security.network_gateway import NetworkGateway
    from sky_claw.app.security.path_validator import PathValidator
    from sky_claw.local.ai.patch_advisor_llm import LLMCallable
    from sky_claw.local.assets import AssetConflictReport
    from sky_claw.local.mo2.brokered_synthesis import VfsBrokerProtocol
    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker
    from sky_claw.local.tools.bodyslide_cableado import CableadoDeBodySlide
    from sky_claw.local.tools.dyndolod_workspace import Stage9Coordination, WorkspaceResuelto
    from sky_claw.local.tools.grass_cache_service import GrassRuntimeDeps
    from sky_claw.local.tools.loot_service import LootRunnerProtocol
    from sky_claw.local.tools.pandora_lanzador import LanzadorDePandora
    from sky_claw.local.tools.synthesis_fase1 import PreparadorFase1Protocol

#: Directorio de staging de backups (compartido con supervisor.py).
# Nota: duplicado intencional para evitar que orchestration_composition
# importe a supervisor.py (invariante arquitectónico). El servicio de
# Synthesis también tiene su copia local.
_BACKUP_STAGING_DIR = ".skyclaw_backups/"


@dataclass(frozen=True, slots=True)
class OrchestrationComposition:
    """Composición tipada del grafo de tools del Orchestrator.

    Contiene los objetos finales que el lifecycle coordinator necesita
    conservar después de construir el grafo, sin conocer cómo se construyeron.
    """

    # Servicios de pipeline
    synthesis_service: SynthesisPipelineService
    dyndolod_service: DynDOLODPipelineService
    xedit_service: XEditPipelineService
    loot_service: LootSortingService
    pandora_service: PandoraPipelineService
    grass_cache_service: GrassCacheService
    wrye_bash_service: WryeBashPipelineService

    # Dependencias del dispatcher (cableadas con los servicios de arriba)
    dispatcher_dependencies: OrchestrationDispatcherDependencies

    # Dispatcher construido
    tool_dispatcher: OrchestrationToolDispatcher

    # Middleware global (conservado para reset manual desde GUI)
    loop_guardrail_middleware: LoopGuardrailMiddleware

    # Máquina de estados de tools (conservada para introspección)
    tool_state_machine: ToolStateMachine

    # P0 de ADR 0011: la coordinación de etapa 9 que quedó cableada al grafo —la
    # inyectada, o la de respaldo que este builder construyó. Se devuelve porque
    # abre una conexión SQLite sobre la DB durable: sin exponerla, la de respaldo
    # quedaba viva y sin dueño, imposible de cerrar por quien arma el grafo.
    stage9_coordination: Stage9Coordination


def build_orchestration_composition(
    *,
    # Infraestructura compartida
    scraper: ScraperAgent,
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal: OperationJournal,
    path_resolver: PathResolutionService,
    path_validator: PathValidator,
    event_bus: CoreEventBus,
    profile_name: str,
    # Seguridad
    hitl_guard: HITLGuard | None,
    # Parámetros específicos de servicios
    loot_runner: LootRunnerProtocol | None,
    require_vfs: bool,
    patch_advisor_llm: LLMCallable | None,
    # Seam de plugin-limit (extraído en PR5 a PluginLimitGuard); el provider
    # de Grass llega extraído desde PR3 y el asset scan desde PR4
    # (AssetConflictScanner entrega sus callables estrechos al supervisor).
    grass_runtime_deps_provider: Callable[[], GrassRuntimeDeps | None],
    plugin_limit_guard: Callable[[str], Awaitable[dict[str, Any]]],
    scan_asset_conflicts: Callable[[], list[AssetConflictReport]],
    scan_asset_conflicts_json: Callable[[], str],
    # P0 de ADR 0011: coordinación cross-process de etapa 9 (estado durable por
    # usuario). Se INYECTA cuando el llamador ya tiene una viva —`AppContext`
    # construye la suya para el recovery de arranque— y se construye acá cuando
    # no: el composition root es quien arma el grafo, y el `SupervisorAgent` no
    # puede construirla sin cruzar la frontera de dominio que
    # `tests/test_supervisor_architecture_boundary.py` custodia.
    stage9_coordination: Stage9Coordination | None = None,
    # P2.2 (ADR 0011): `WorkspaceResuelto` del arranque — root admitido + lease
    # de ownership vivo. Se inyecta desde `AppContext` (dueño de la lease) y es
    # la ÚNICA fuente del `-o:` productivo del pipeline administrado. `None`
    # (tests/standalone) deja el runner NO CONFIGURADO, sin fallback legacy.
    dyndolod_workspace: WorkspaceResuelto | None = None,
    # Seam PR-586B: el composition root puede inyectar una strategy brokered
    # construida con la instancia MO2 explícita. ``None`` conserva standalone.
    dyndolod_spawn_strategy: DynDOLODSpawnStrategy | None = None,
    # PR-B: egress del daemon para el masterlist de LOOT (updateMasterlist=false).
    # ``None`` = sin red: el sort sólo corre con una copia previa vigente.
    gateway: NetworkGateway | None = None,
    wrye_bash_service: WryeBashPipelineService | None = None,
    # PR-2b3 (ADR 0019): backend de Synthesis elegido EXPLÍCITAMENTE por el llamador (nunca por la
    # presencia del broker). Llega igual al servicio base, a la factory por corrida y a la strategy.
    # ``brokered`` pasa por la barrera ``_CONTENCION_SYNTHESIS_VERIFICADA`` (levantada con evidencia de
    # rig, ADR 0019 §4); quien lo alimenta desde la config (``AppContext``) es PR-4a.
    synthesis_backend: str = "standalone",
    synthesis_vfs_broker: VfsBrokerProtocol | None = None,
    grass_vfs_broker: VfsExecutionBroker | None = None,
    synthesis_instance_id: str | None = None,
    synthesis_preparador_fase1: PreparadorFase1Protocol | None = None,
    # PR 4b2a (D-L): el cableado de BodySlide que publica el registry del agente; la GUI lo usa tal cual.
    bodyslide_cableado: CableadoDeBodySlide | None = None,
    # T-27: quién lanza a Pandora, resuelto por ``AppContext`` y compartido con el agente LLM.
    # ``None`` = suelta, como siempre.
    pandora_lanzador: LanzadorDePandora | None = None,
    # Servicio ÚNICO de LOOT que AppContext construye y comparte con el agente LLM.
    # Inyectado, el Ritual de la GUI usa ESA instancia y no se construye otra;
    # ``None`` (supervisor standalone / tests) arma el respaldo con
    # ``loot_runner``/``require_vfs``. Las dos cosas a la vez se rechazan.
    loot_service: LootSortingService | None = None,
) -> OrchestrationComposition:
    """Construye el grafo completo de servicios, providers, middleware y dispatcher.

    Construye **en orden** los servicios (porque ``GrassCacheService`` necesita
    ``xedit_service.ensure_xedit_runner``), luego los providers lazy, luego
    las dependencias del dispatcher, luego el dispatcher mismo.

    **NO** resuelve paths de Skyrim/xEdit/LOOT/MO2 durante la construcción:
    todos los servicios usan construcción perezosa de runners.
    **NO** invoca los seams residuales (grass, plugin-limit, asset scan).
    """

    # H11 (audit PR #649): validar el contrato de backend ANTES de construir
    # recursos del grafo. Una strategy inyectada sin dominio conocido es un
    # error de composición y falla cerrado, pero el diagnóstico debe nombrar
    # explícitamente a DynDOLOD.
    try:
        resolve_data_visibility_domain(dyndolod_spawn_strategy)
    except DataVisibilityDomainError as exc:
        raise DataVisibilityDomainError(f"Configuración de DynDOLOD inválida en el composition root: {exc}") from exc

    # P0.2 (ADR 0011): la coordinación de etapa 9 vive en estado durable POR
    # USUARIO, no bajo `_BACKUP_STAGING_DIR` — que es relativo al cwd, y por eso
    # dos instancias lanzadas desde directorios distintos abrirían dos
    # `locks.db` y no se excluirían. Se inicializa sola en el primer uso, así
    # que este composition root sigue siendo síncrono.
    if stage9_coordination is None:
        stage9_coordination = construir_coordinacion_de_etapa9()

    # ------------------------------------------------------------------
    # 1. Ruta de configuración compartida de Synthesis
    # ------------------------------------------------------------------
    synthesis_pipeline_config_path = pathlib.Path(_BACKUP_STAGING_DIR) / "synthesis_pipeline.json"

    # ------------------------------------------------------------------
    # 2. Servicios de pipeline
    # ------------------------------------------------------------------
    synthesis_service = SynthesisPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        journal=journal,
        path_resolver=path_resolver,
        event_bus=event_bus,
        pipeline_config_path=synthesis_pipeline_config_path,
        synthesis_backend=synthesis_backend,
        vfs_broker=synthesis_vfs_broker,
        instance_id=synthesis_instance_id,
        preparador_fase1=synthesis_preparador_fase1,
    )

    # T5-v2.1: capacidad del protocolo de readiness (gate UIA read-only sobre el
    # Output de la GUI + confirmación humana mid-run). Se arma UNA vez acá, en el
    # composition root, y se inyecta explícitamente al servicio → runner: el
    # runner ya no acepta un default silencioso, y el censo de constructores
    # existe para que un call site nuevo no pueda salir sin gate.
    #
    # El EJECUTOR es el helper descartable: la observación COM corre en un
    # proceso que el padre puede matar y reapear cuando una llamada se cuelga.
    # `ejecutar_gate_sincrono` en un hilo del padre NO cancela el hilo
    # subyacente, y esa era la cota falsa que T5-v2.1 cierra. Armar la capacidad
    # no toca COM ni spawnea nada: el helper nace por observación.
    dyndolod_readiness = CapacidadDeReadinessUIA(
        ejecutor=EjecutorGatePorHelper(),
        confirmador=ConfirmadorHITL(hitl_guard=hitl_guard),
    )

    # #661: capacidad del modo DESATENDIDO (operable de forma remota). Se arma
    # junto a la de readiness y por el mismo motivo: un solo sitio productivo, y
    # el censo de constructores exige ambas. El ejecutor es el helper MUTANTE
    # descartable (no el del gate read-only); el aprobador es el canal remoto del
    # guard, y el estado durable de los presets vive en `runtime_state_dir()`
    # —por usuario, independiente del cwd— como la coordinación de etapa 9.
    # Armarla no toca COM ni disco: el helper nace por paso.
    dyndolod_desatendido = CapacidadDesatendidaUIA(
        ejecutor=EjecutorDePasoPorHelper(),
        aprobador=AprobadorDesatendidoHITL(hitl_guard=hitl_guard),
        directorio_de_presets=SystemPaths.runtime_state_dir() / "dyndolod_presets",
    )

    # D2 (PR #493): mo2_profile es la identidad esperada del dueño del
    # handoff durable de DynDOLOD.
    # P2.2: el workspace del arranque aporta el root productivo y el fence de
    # ownership vivo; no se reconstruye ni se re-resuelve acá.
    dyndolod_service = DynDOLODPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        journal=journal,
        path_resolver=path_resolver,
        event_bus=event_bus,
        mo2_profile=profile_name,
        stage9_coordination=stage9_coordination,
        workspace=dyndolod_workspace,
        readiness=dyndolod_readiness,
        spawn_strategy=dyndolod_spawn_strategy,
        desatendido=dyndolod_desatendido,
    )

    xedit_service = XEditPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        journal=journal,
        path_resolver=path_resolver,
        event_bus=event_bus,
        llm=patch_advisor_llm,  # Fase 1 AI-assisted (None = fail-closed)
    )

    # Audit #190: LOOT --sort reescribe el load order compartido, así que la
    # corrida real va bajo el lock de load-order (LOOTRunner construido
    # perezosamente desde el resolver, como los otros servicios de tools).
    # T-26 (review Codex PR #243): el journal se cablea acá (path
    # GUI/dispatcher) para que el Ritual de LOOT emita el ActionManifest antes
    # de mutar — sin esto el guard era test-only.
    # Servicio único (ver ``tests/test_loot_servicio_unico.py``): con el servicio
    # inyectado, recibir además las piezas para construir otro es ambiguo —¿cuál
    # manda?—, así que falla cerrado en vez de ignorar una de las dos en silencio.
    if loot_service is not None:
        if loot_runner is not None or require_vfs:
            raise ValueError(
                "build_orchestration_composition: se recibió loot_service y además "
                "loot_runner/require_vfs; con el servicio inyectado esas piezas no aplican."
            )
    else:
        loot_service = LootSortingService(
            lock_manager=lock_manager,
            snapshot_manager=snapshot_manager,
            path_resolver=path_resolver,
            path_validator=path_validator,
            loot_runner=loot_runner,
            require_vfs=require_vfs,
            journal=journal,
            # Mismo perfil que el servicio de ``AppContext`` (A3, #1176; revisión PR #1192).
            profile=profile_name,
            masterlist_fetcher=GatewayMasterlistFetcher(gateway) if gateway is not None else None,
        )

    # Follow-up A: Pandora regenera behavior graphs, así que la corrida real va
    # bajo el lock de behavior-graphs (runner perezoso desde el resolver).
    # T-26/T-28 (ADR 0002): el journal se cablea acá (path GUI/dispatcher) para
    # emitir la caja negra de vuelo — el path del agente (system_tools.
    # run_pandora) NO lo cablea (honesto).
    pandora_service = PandoraPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        path_resolver=path_resolver,
        journal=journal,
        lanzador=pandora_lanzador,
    )

    # Grass cache: orquestador del Stage 8 (NGIO). El runner de xEdit de la
    # Fase A se resuelve perezosamente vía xedit_service.ensure_xedit_runner;
    # las dependencias de Fases B/C (perfil MO2, game path, overwrite/Grass)
    # llegan como PROVIDER LAZY (grass_runtime_deps_provider): se resuelven al
    # ejecutar el ritual, no en construcción, porque en la GUI MO2_PATH/
    # SKYRIM_PATH se hidratan DESPUÉS de construir el supervisor (review
    # Codex #301). El servicio devuelve error accionable del contrato si
    # todavía no están configuradas.
    grass_cache_service = GrassCacheService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        journal=journal,
        event_bus=event_bus,
        xedit_runner_provider=xedit_service.ensure_xedit_runner,
        runtime_deps_provider=grass_runtime_deps_provider,
        vfs_broker=grass_vfs_broker,
    )

    # Etapa 6 ASISTIDA (ADR 0016). El servicio prepara y verifica sin mutar el parche ni
    # el perfil, así que NO recibe lock ni snapshot manager. El journal se lee únicamente
    # para el guard fail-closed LOOT→Wrye Bash; no se abre ninguna TX. El guard M-04
    # compartido y el almacén por usuario del testigo previo también se inyectan acá.
    # Un servicio inyectado (RC6: el de ``AppContext``) ya trae su propio journal.
    if wrye_bash_service is None:
        wrye_bash_service = WryeBashPipelineService(
            path_resolver=path_resolver,
            plugin_limit_guard=plugin_limit_guard,
            testigo_store=almacen_por_defecto(),
            journal=journal,
        )

    # ------------------------------------------------------------------
    # 3. Middleware y máquina de estados
    # ------------------------------------------------------------------
    loop_guardrail_middleware = LoopGuardrailMiddleware()
    tool_state_machine = ToolStateMachine()

    # ------------------------------------------------------------------
    # 4. Providers lazy
    # ------------------------------------------------------------------
    synthesis_flow_provider = build_synthesis_flow_provider(
        path_resolver=path_resolver,
        profile_name=profile_name,
        hitl_guard=hitl_guard,
    )
    synthesis_service_factory = build_synthesis_service_factory(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        path_resolver=path_resolver,
        event_bus=event_bus,
        pipeline_config_path=synthesis_pipeline_config_path,
        synthesis_backend=synthesis_backend,
        vfs_broker=synthesis_vfs_broker,
        instance_id=synthesis_instance_id,
        preparador_fase1=synthesis_preparador_fase1,
    )
    preview_chain_service_provider = build_preview_chain_service_provider(
        path_resolver=path_resolver,
        path_validator=path_validator,
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        journal=journal,
        event_bus=event_bus,
        stage9_coordination=stage9_coordination,
        # P2.2: el preview es plan-only (nunca corre `execute` sin dry_run), pero
        # se le pasa el mismo workspace para que una ruta futura que mute no
        # nazca sin ownership — el mismo criterio que ya se aplicó con la
        # coordinación.
        workspace=dyndolod_workspace,
    )

    # ------------------------------------------------------------------
    # 5. Dependencias del dispatcher (callable estrecho para Wrye Bash)
    # ------------------------------------------------------------------
    default_profile = profile_name
    dispatcher_dependencies = OrchestrationDispatcherDependencies(
        scraper=scraper,
        loot_service=loot_service,
        synthesis_flow_provider=synthesis_flow_provider,
        synthesis_service_factory=synthesis_service_factory,
        real_journal_provider=lambda: journal,
        xedit_service=xedit_service,
        dyndolod_service=dyndolod_service,
        pandora_service=pandora_service,
        grass_cache_service=grass_cache_service,
        scan_asset_conflicts=scan_asset_conflicts,
        scan_asset_conflicts_json=scan_asset_conflicts_json,
        wrye_bash_pipeline=build_wrye_bash_pipeline(
            service=wrye_bash_service,
            default_profile=default_profile,
            aprobar_construccion=aprobador_de_la_gui(hitl_guard),
        ),
        plugin_limit_guard=plugin_limit_guard,
        default_profile_getter=lambda: default_profile,
        preview_service_provider=preview_chain_service_provider,
        # NP-A0h: las MISMAS raíces que arma AppContext para el MO2Controller del agente LLM (un solo resolver).
        raices_mo2_provider=path_resolver.raices_de_instancia_mo2,
        # ADR 0018: el mismo resolver que usa el agente LLM; construirlo no exige el bridge presente.
        xedit_bridge_service=XEditBridgeService(path_resolver=path_resolver),
        # D-3: la GUI (este dispatcher) también verifica las etapas previas en modo ASISTIDO y le pide la
        # confirmación al operador por SU canal (modal de la GUI, categoría propia, nunca auto-aprobada). El agente
        # remoto tiene el suyo en AppContext, sobre el mismo guard.
        aprobar_sin_etapas_previas=AprobadorDesatendidoHITL(hitl_guard=hitl_guard).aprobar_sin_etapas_previas_asistido,
        synthesis_backend=synthesis_backend,
        bodyslide_cableado=bodyslide_cableado,
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        rutas_de_la_sesion=path_resolver,
    )

    # ------------------------------------------------------------------
    # 6. Dispatcher con middleware
    # ------------------------------------------------------------------
    tool_dispatcher = build_orchestration_dispatcher(
        dispatcher_dependencies,
        hitl_gate=HitlGateMiddleware(hitl_guard=hitl_guard),
        loop_guardrail=loop_guardrail_middleware,
        idempotency=IdempotencyMiddleware(state_machine=tool_state_machine),
    )

    # ------------------------------------------------------------------
    # 7. Composición
    # ------------------------------------------------------------------
    return OrchestrationComposition(
        stage9_coordination=stage9_coordination,
        synthesis_service=synthesis_service,
        dyndolod_service=dyndolod_service,
        xedit_service=xedit_service,
        loot_service=loot_service,
        pandora_service=pandora_service,
        grass_cache_service=grass_cache_service,
        wrye_bash_service=wrye_bash_service,
        dispatcher_dependencies=dispatcher_dependencies,
        tool_dispatcher=tool_dispatcher,
        loop_guardrail_middleware=loop_guardrail_middleware,
        tool_state_machine=tool_state_machine,
    )
