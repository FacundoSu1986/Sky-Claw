"""Construcción hermética del contrato de Grass Cache para acceptance BDD."""

from __future__ import annotations

import ast
import dataclasses
import inspect
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from tests._loot_evidencia import sembrar_sort_loot_commiteado

from sky_claw.app.db.journal import OperationJournal
from sky_claw.app.db.load_order_coordination import LoadOrderCoordination
from sky_claw.app.orchestrator.dispatcher_dependencies import (
    OrchestrationDispatcherDependencies,
)
from sky_claw.app.orchestrator.supervisor import SupervisorAgent
from sky_claw.app.orchestrator.tool_dispatcher import OrchestrationToolDispatcher, build_orchestration_dispatcher
from sky_claw.app.orchestrator.tool_strategies.middleware import HitlGateMiddleware
from sky_claw.app.security.hitl import Decision, HITLGuard
from sky_claw.local.mo2.grass_profile import EvidenciaI2
from sky_claw.local.tools.grass_cache_runner import GrassCacheRunResult
from sky_claw.local.tools.grass_cache_service import GrassCacheService

SUPERFICIE_DISPATCHER_DEPENDENCIES = frozenset(
    {
        # D-3: lo usa solo ``GenerateLodsStrategy`` (confirmación del operador de la GUI si faltan las etapas 6–8). Grass
        # Cache no lo toca, así que el doble de este harness lo deja en su default (``None``).
        "aprobar_sin_etapas_previas",
        # PR 4b2a (D-L): el cableado de BodySlide y los dueños del lock y del snapshot que reciben sus tres strategies.
        # Grass Cache no los toca: el doble los deja en su default (``None``).
        "bodyslide_cableado",
        "default_profile_getter",
        "dyndolod_service",
        "grass_cache_service",
        "lock_manager",
        "loot_service",
        "pandora_service",
        "plugin_limit_guard",
        "preview_service_provider",
        "raices_mo2_provider",
        "real_journal_provider",
        # ADR 0021: dónde están el juego y MO2, para explicar un crash. Lo usa solo ``DiagnosticarCrashStrategy``: el doble
        # lo deja en su default (``None``).
        "rutas_de_la_sesion",
        "scan_asset_conflicts",
        "scan_asset_conflicts_json",
        "scraper",
        "snapshot_manager",
        # PR-2b3 (ADR 0019): selector del backend de Synthesis; lo usa solo ``ExecuteSynthesisPipelineStrategy`` para
        # decidir el clon. Grass Cache no lo toca: el doble lo deja en su default (``standalone``).
        "synthesis_backend",
        "synthesis_flow_provider",
        "synthesis_service_factory",
        "wrye_bash_pipeline",
        # ADR 0018: auditoría nativa con el xEdit Bridge.
        "xedit_bridge_service",
        "xedit_service",
    }
)


def superficie_dispatcher_dependencies() -> frozenset[str]:
    """Enumera por AST todas las capacidades ``dependencies.*`` usadas."""
    modulo = inspect.getmodule(build_orchestration_dispatcher)
    assert modulo is not None
    arbol = ast.parse(inspect.getsource(modulo))
    return frozenset(
        nodo.attr
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Attribute) and isinstance(nodo.value, ast.Name) and nodo.value.id == "dependencies"
    )


def campos_dispatcher_dependencies() -> frozenset[str]:
    """Enumera los campos declarados en ``OrchestrationDispatcherDependencies``.

    Cruza con ``superficie_dispatcher_dependencies`` para que un campo
    agregado al dataclass y nunca cableado en ``build_orchestration_dispatcher``
    rompa el test, y un atributo ``dependencies.*`` usado por el dispatcher
    sin declarar también. Sin este ancla, los dos lados pueden divergir
    silenciosamente (regla "arreglar un hermano y no al otro").
    """
    return frozenset(campo.name for campo in dataclasses.fields(OrchestrationDispatcherDependencies))


def preparar_entorno_mo2(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    """Crea rutas aisladas con un ejecutable de juego mínimo y overwrite de MO2."""
    game = tmp_path / "game"
    game.mkdir(exist_ok=True)
    (game / "SkyrimSE.exe").write_bytes(b"MZ")
    mo2_root = tmp_path / "mo2"
    (mo2_root / "overwrite").mkdir(parents=True, exist_ok=True)
    perfil = mo2_root / "profiles" / "Default"
    perfil.mkdir(parents=True, exist_ok=True)
    (perfil / "modlist.txt").write_text("# Perfil mínimo de la prueba\n", encoding="utf-8")
    return {"game": game, "mo2_root": mo2_root}


def _lock_tx_fake(resource_id: str, entradas: list[str]) -> MagicMock:
    """Async context manager no-op para observar los recursos solicitados."""
    tx = MagicMock()

    async def _entrar() -> MagicMock:
        entradas.append(resource_id)
        return tx

    tx.__aenter__ = AsyncMock(side_effect=_entrar)
    tx.__aexit__ = AsyncMock(return_value=False)
    # I5: el servicio verifica ownership con la primitiva REAL antes de mutar. El doble
    # debe responderla como el lock vigente, no como un atributo cualquiera de MagicMock.
    tx.assert_owned = AsyncMock(return_value=None)
    tx.rollback_completed = False
    return tx


def construir_servicio_grass(
    tmp_path: pathlib.Path, *, journal: OperationJournal | None
) -> tuple[GrassCacheService, dict[str, Any]]:
    """Construye el servicio con journal real y dobles sólo en boundaries externos."""
    rutas = preparar_entorno_mo2(tmp_path)

    profile_manager = AsyncMock()
    profile_manager.install_root = rutas["mo2_root"]
    profile_manager.data_root = rutas["mo2_root"]
    profile_manager.mods_dir = rutas["mo2_root"] / "mods"
    profile_manager.config_mod_path = rutas["mo2_root"] / "mods" / "SkyClaw-GrassCache-Config"
    profile_manager.clone_profile = "SkyClaw-GrassCache"
    profile_manager.data_root = rutas["mo2_root"]
    profile_manager.source_profile = "Default"
    profile_manager.teardown.return_value = []
    # PR-D: el clon queda sin proveedores de grass/ y sin GCH (invariante I-2 verificada).
    profile_manager.excluir_proveedores_de_grass.return_value = EvidenciaI2(
        perfil_origen="Default",
        perfil_clon="SkyClaw-GrassCache",
        mods_excluidos=(),
        proveedores=(),
        gch_habilitado=False,
        set_grass_load_create=None,
    )

    runner = AsyncMock()
    runner.neutralizacion = None
    runner.terminalidad_integral = True
    # P1: el doble modela un run CERTIFICADO (verdict + alcance). El BDD exige
    # success is True y message == ""; con la política nueva esos dos valores son la
    # CONSECUENCIA de la evidencia, así que el doble tiene que traerla.
    runner.run.return_value = GrassCacheRunResult(
        success=True,
        message="",
        outcome="completed",
        crash_count=3,
        cgid_count=120,
        cache_size_mb=45.5,
        elapsed_s=3600.0,
        verdict="completed_verified",
        certificado=True,
        alcance_certificado="corrida_completa",
        evidencia={"worldspaces_solicitados": [], "cobertura_usvfs": "no_verificada"},
    )
    runner_factory = MagicMock(return_value=runner)

    llamadas_lock: list[dict[str, Any]] = []
    entradas_lock: list[str] = []
    locks_creados: dict[str, MagicMock] = {}

    def _fabrica_lock(**kwargs: Any) -> MagicMock:
        llamadas_lock.append(kwargs)
        resource_id = str(kwargs["resource_id"])
        lock = _lock_tx_fake(resource_id, entradas_lock)
        locks_creados[resource_id] = lock
        return lock

    salida = runner.run.return_value

    async def _observar_admision() -> GrassCacheRunResult:
        import contextlib
        import sqlite3

        with contextlib.closing(sqlite3.connect(LoadOrderCoordination().db_path)) as con:
            recurso = con.execute(
                "SELECT resource_id FROM resource_locks WHERE agent_id=?", (GrassCacheService.AGENT_ID,)
            ).fetchone()
            titular = con.execute("SELECT agent FROM load_order_reservation").fetchone()
        assert recurso == ("load-order",) and titular == (GrassCacheService.AGENT_ID,)
        entradas_lock.append(recurso[0])
        return salida

    runner.run.side_effect = _observar_admision
    event_bus = AsyncMock()
    colaboradores: dict[str, Any] = {
        "profile_manager": profile_manager,
        "runner": runner,
        "runner_factory": runner_factory,
        "event_bus": event_bus,
        "llamadas_lock": llamadas_lock,
        "entradas_lock": entradas_lock,
        "locks_creados": locks_creados,
    }
    from sky_claw.local.tools.grass_preflight import ResultadoPreflightGrass

    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        journal=journal,
        event_bus=event_bus,
        profile_manager=profile_manager,
        mo2=MagicMock(),
        game_path=rutas["game"],
        overwrite_grass_dir=rutas["mo2_root"] / "overwrite" / "Grass",
        runner_factory=runner_factory,
        lock_factory=_fabrica_lock,
        preflight_runner=lambda _ctx: ResultadoPreflightGrass(),
    )
    return service, colaboradores


def construir_dispatcher_grass(
    service: GrassCacheService, *, con_guard: bool = True
) -> tuple[OrchestrationToolDispatcher, HITLGuard | None]:
    """Construye el dispatcher de producción con Grass Cache real y demás boundaries mockeados.

    ``con_guard=False`` deja ``hitl_guard=None``. El ``HitlGateMiddleware`` se
    construye SIEMPRE de forma explícita — igual que ``SupervisorAgent.__init__``
    (``tool_dispatcher.py:303-308``: ``hitl_gate=HitlGateMiddleware(hitl_guard=hitl_guard)``,
    nunca ``hitl_gate=None``) — y NO se delega en el fallback propio de
    ``build_orchestration_dispatcher`` (``gate = hitl_gate or HitlGateMiddleware()``).
    Ese fallback es el "hermano" que nunca corre en producción: el único caller
    real siempre pasa un ``HitlGateMiddleware`` armado, así que el fail-closed
    que importa anclar es el de ``HitlGateMiddleware(hitl_guard=None)`` — no el
    de ``build_orchestration_dispatcher`` ante un ``hitl_gate`` ausente (review
    #420: probar el segundo dejaba sin cubrir el primero, que es el que
    realmente se alcanza). NUNCA se pasa ``allow_unattended=True``, que
    desactivaría el fail-closed en vez de anclarlo.
    """
    assert campos_dispatcher_dependencies() == SUPERFICIE_DISPATCHER_DEPENDENCIES
    assert superficie_dispatcher_dependencies() == SUPERFICIE_DISPATCHER_DEPENDENCIES
    hitl_guard: HITLGuard | None = None
    if con_guard:
        hitl_guard = MagicMock(spec=HITLGuard)
        hitl_guard.request_approval = AsyncMock(return_value=Decision.DENIED)
    gate = HitlGateMiddleware(hitl_guard=hitl_guard)
    supervisor = SupervisorAgent.__new__(SupervisorAgent)
    supervisor.scraper = MagicMock()
    supervisor.snapshot_manager = MagicMock()
    supervisor.journal = MagicMock()
    supervisor._event_bus = MagicMock()
    supervisor._hitl_guard = hitl_guard
    supervisor._lock_manager = MagicMock()
    supervisor._path_resolver = MagicMock()
    supervisor._path_validator = MagicMock()
    supervisor._loot_service = MagicMock()
    supervisor._synthesis_service = MagicMock()
    supervisor._xedit_service = MagicMock()
    supervisor._dyndolod_service = MagicMock()
    supervisor._pandora_service = MagicMock()
    supervisor._grass_cache_service = service
    # PR5: el guard se inyecta al composition root; ``crear_dependencias_desde_doble``
    # usa ``getattr`` con fallback AsyncMock, así que el stub ya no es
    # estrictamente necesario, pero se conserva para que el doble siga siendo
    # awaitable si algún escenario toca ``validate_plugin_limit`` por la ruta
    # histórica. ``MagicMock()`` NO es awaitable.
    supervisor._run_plugin_limit_guard = AsyncMock(return_value={"valid": True})
    supervisor.execute_wrye_bash_pipeline = AsyncMock()
    supervisor.scan_asset_conflicts = AsyncMock()
    supervisor.scan_asset_conflicts_json = AsyncMock()
    supervisor.profile_name = "BDDProfile"
    from tests._orchestration_dispatcher_dependencies import crear_dependencias_desde_doble

    dispatcher = build_orchestration_dispatcher(
        crear_dependencias_desde_doble(supervisor),
        hitl_gate=gate,
    )
    return dispatcher, hitl_guard


async def abrir_journal_real(db_path: pathlib.Path) -> OperationJournal:
    """Abre un journal SQLite ligado al loop del escenario."""
    journal = OperationJournal(db_path)
    await journal.open()
    return journal


async def sembrar_loot_completado(journal: OperationJournal, perfil: pathlib.Path) -> None:
    """Registra manifiesto + FlightReport commiteado que satisfacen el guard Stage 5→8.

    ``perfil`` es el directorio del perfil de MO2 que el sort tocó: desde D-01
    el guard sólo cuenta operaciones de LOOT sobre el perfil de SU instalación.
    El informe sólo vale si el último manifiesto es de su misma transacción
    (``evaluar_evidencia_loot``), así que se siembran los dos.
    """
    await sembrar_sort_loot_commiteado(journal, perfil / "loadorder.txt", agent_id=GrassCacheService.LOOT_AGENT_ID)
