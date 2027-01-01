from __future__ import annotations

import asyncio
import logging
import pathlib
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from sky_claw.app.comandos.construir_bashed_patch import aprobador_de_la_gui
from sky_claw.app.comms.interface import InterfaceAgent
from sky_claw.app.core.cutover_admission import AdmisionCutover, evaluar_admision
from sky_claw.app.core.database import DatabaseAgent
from sky_claw.app.core.event_bus import CoreEventBus, Event, create_bus_with_dlq
from sky_claw.app.core.models import HitlApprovalRequest
from sky_claw.app.core.path_resolver import PathResolutionService, resolver_perfil_activo
from sky_claw.app.core.windows_interop import ModdingToolsAgent
from sky_claw.app.db.rollback_manager import RollbackManager
from sky_claw.app.orchestrator.asset_conflict_scan import AssetConflictScanner
from sky_claw.app.orchestrator.grass_runtime_deps import GrassRuntimeDepsProvider
from sky_claw.app.orchestrator.maintenance_daemon import (
    MaintenanceDaemon,
)
from sky_claw.app.orchestrator.orchestration_composition import (
    build_orchestration_composition,
)
from sky_claw.app.orchestrator.plugin_limit_guard import PluginLimitGuard
from sky_claw.app.orchestrator.record_conflict_scan import RecordConflictScanner
from sky_claw.app.orchestrator.rollback_factory import (
    RollbackComponents,
    create_rollback_components,
)
from sky_claw.app.orchestrator.telemetry_daemon import TelemetryDaemon
from sky_claw.app.orchestrator.watcher_daemon import WatcherDaemon
from sky_claw.app.scraper.scraper_agent import ScraperAgent
from sky_claw.app.security.hitl import HITLGuard
from sky_claw.app.security.network_gateway import NetworkGateway
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.ai.patch_advisor_llm import LLMCallable
from sky_claw.local.assets import AssetConflictDetector, AssetConflictReport
from sky_claw.local.xedit.conflict_analyzer import ConflictReport

if TYPE_CHECKING:
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

logger = logging.getLogger(__name__)


security_logger = logging.getLogger(f"{__name__}.security")

# FASE 1.5: Constante para directorio de staging de backups. NO es exclusiva del
# record scan (el rollback la usa en _init_rollback_components), así que se queda
# acá; PR6 le inyecta al scanner el subdirectorio de patches ya calculado.
BACKUP_STAGING_DIR = ".skyclaw_backups/"


def _base_de_coordinacion() -> pathlib.Path:
    """Base DURABLE del estado de coordinación del rollback (``journal.db``/``locks.db``).

    D-01 (auditoría 2026-11-28): el journal y el lock se resolvían bajo
    ``BACKUP_STAGING_DIR``, relativo al cwd; dos instancias lanzadas desde
    directorios distintos abrían dos bases y la exclusión cross-process era
    imposible. Se resuelve al OPERAR (no al importar) contra el lugar cuya
    ubicación no depende de desde dónde se lanzó el proceso.

    NO se usa para ``snapshots/`` ni para ``patches/``: son artefactos, no
    estado de coordinación. Ver ``_base_de_snapshots`` y el wiring del scanner.
    """
    from sky_claw.config import SystemPaths

    return SystemPaths.lock_state_dir()


def _base_de_snapshots() -> pathlib.Path:
    """Ubicación CONSERVADA de ``snapshots/`` (artefacto, no coordinación).

    ``FileSnapshotManager`` purga por antigüedad (``cleanup_old_snapshots``,
    ``maintenance_daemon:140``, ``sync_engine:496``) y por política de tamaño
    (``_enforce_size_limit``). Mover los snapshots a la base de coordinación
    agruparía material de dominios distintos bajo una sola purga: retener o
    borrar en uno podría dejar sin material el rollback de otro. Se mantiene la
    ubicación original, que es la decisión aprobada.
    """
    return pathlib.Path(BACKUP_STAGING_DIR) / "snapshots"


# PR6: DEEP_SCAN_TIMEOUT_SECONDS se mudó a
# sky_claw/app/orchestrator/record_conflict_scan.py junto con la lógica que lo
# usaba — no tenía otro consumidor productivo.


class SupervisorAgent:
    def __init__(
        self,
        # Perfil MO2 de la sesión. ``None`` (standalone/tests) deja que lo decida
        # ``MO2_PROFILE``; un valor inyectado manda sobre el entorno, porque quien
        # lo inyecta (``AppContext``) ya consultó esa variable con la precedencia
        # correcta. Ver `resolver_perfil_activo`.
        profile_name: str | None = None,
        *,
        hitl_guard: HITLGuard | None = None,
        lifecycle: DatabaseLifecycleManager | None = None,
        path_validator: PathValidator | None = None,
        gateway: NetworkGateway | None = None,
        # ``Any``, como los demás objetos de dominio de esta firma (ver ``stage9_coordination``).
        loot_runner: Any | None = None,
        require_vfs: bool = False,
        # Fase 1 AI-assisted: callable (system, user) -> respuesta para el
        # PatchAdvisorLLM. Lo arma AppContext.make_patch_advisor_llm() (resuelve
        # router/sesión perezosamente — el supervisor se construye antes de que
        # start_full monte el router). None = advisor no disponible: los
        # conflictos críticos sin script fallan closed con mensaje accionable.
        patch_advisor_llm: LLMCallable | None = None,
        # Instalación MO2 (directorio de ``ModOrganizer.exe``) que AppContext ya
        # seleccionó y con la que armó el sandbox. Se enhebra al
        # PathResolutionService para que la resolución de rutas reutilice la
        # MISMA instalación que el composition root, en vez de volver a decidir
        # vía MO2_PATH/auto-detección (split-brain instalación-seleccionada !=
        # instalación-usada). None (standalone/tests) mantiene el legacy.
        mo2_install_dir: pathlib.Path | None = None,
        skyrim_install_dir: pathlib.Path | None = None,
        # D-01 R7: admisión del cutover YA evaluada por un llamador async FUERA del
        # event loop (la GUI construye el supervisor dentro de `_bootstrap()`).
        # Con ella el ctor no vuelve a inventariar en el loop; sin ella (llamador
        # síncrono) evalúa como siempre. Debe ser una `AdmisionCutover` admisible.
        admision_del_cutover: AdmisionCutover | None = None,
        # P0 de ADR 0011: coordinación cross-process de etapa 9. Se INYECTA
        # (``AppContext`` ya construye la suya para el recovery de arranque y la
        # cierra en su cleanup) para que haya UNA sola por proceso, con dueño y
        # con cierre. Sin inyectarla, el composition root arma una de respaldo:
        # sigue excluyendo —es la misma DB durable— pero nadie la cierra, así que
        # el camino con dueño es éste. El supervisor sólo la pasa: no puede
        # construirla sin cruzar la frontera de dominio que
        # `tests/test_supervisor_architecture_boundary.py` custodia.
        # Anotado ``Any``: el tipo vive en `sky_claw.local`, y
        # nombrarlo acá —aun bajo TYPE_CHECKING— cruzaría la frontera que el
        # guardrail de arquitectura bloquea por AST sobre el árbol completo.
        stage9_coordination: Any | None = None,  # Stage9Coordination | None
        # P2.2 (ADR 0011): `WorkspaceResuelto` del arranque — root admitido + lease
        # de ownership vivo. `AppContext` es el dueño de la lease; el supervisor
        # sólo lo enhebra al composition root para que el pipeline administrado
        # mute el root correcto y su fence viva. ``Any`` por la misma frontera
        # de dominio que `stage9_coordination`.
        dyndolod_workspace: Any | None = None,  # WorkspaceResuelto | None
        # E3-R3: strategy de spawn de TexGen/DynDOLOD que `AppContext` resolvió
        # desde la configuración explícita (`dyndolod_backend`). `None` conserva
        # standalone; un guard fail-closed llega como cualquier otra strategy y
        # NO se reemplaza. El supervisor sólo la enhebra al composition root: no
        # la construye ni la inspecciona. ``Any`` por la misma frontera de
        # dominio que `stage9_coordination`/`dyndolod_workspace`.
        dyndolod_spawn_strategy: Any | None = None,  # DynDOLODSpawnStrategy | None
        stage6_service: Any | None = None,  # El composition root conserva la frontera de dominio.
        # PR-4a (ADR 0019): cableado del backend de Synthesis que `AppContext` resolvió
        # desde la config. `None` conserva standalone. El supervisor sólo lo desarma en los
        # kwargs del composition root: no lo construye ni lo reinterpreta. ``Any`` por la
        # misma frontera de dominio que `stage9_coordination`.
        synthesis_cableado: Any | None = None,  # CableadoDeSynthesis | None
        grass_vfs_broker: Any | None = None,  # VfsExecutionBroker | None
        # PR 4b2a (D-L): el cableado de BodySlide que publica el registry del agente LLM. El supervisor solo
        # lo pasa al composition root, igual que ``synthesis_cableado``. ``None`` = sin BodySlide en la GUI.
        bodyslide_cableado: Any | None = None,  # CableadoDeBodySlide | None
        # T-27: quién lanza a Pandora; el supervisor solo lo pasa. ``None`` = suelta.
        pandora_lanzador: Any | None = None,  # LanzadorDePandora | None
        # Servicio ÚNICO de LOOT que `AppContext` construye y comparte con el agente
        # LLM: el Ritual de la GUI usa ESA instancia (mismo lock, journal, snapshots,
        # preflight y guardia VFS). El supervisor sólo lo enhebra al composition root.
        # `None` (standalone/tests) deja que la composition arme su respaldo con
        # `loot_runner`/`require_vfs`. ``Any`` por la misma frontera de dominio que
        # `stage9_coordination`. Ancla: tests/test_loot_servicio_unico.py.
        loot_service: Any | None = None,  # LootSortingService | None
    ) -> None:
        self.db = DatabaseAgent()
        # C2: reutilizar el NetworkGateway del AppContext cuando se inyecta, para
        # NO duplicar caché DNS pinning ni reglas de egress (dos políticas que
        # podrían divergir). ``is not None`` explícito (no ``or``): un gateway
        # inyectado nunca debe descartarse por ser "falsy". None crea el propio
        # (tests/standalone — backward compat).
        self.gateway = gateway if gateway is not None else NetworkGateway()
        self.scraper = ScraperAgent(self.db, gateway=self.gateway)
        self.tools = ModdingToolsAgent()
        self.interface = InterfaceAgent()
        # Se resuelve UNA vez, con la misma primitiva que usa el PathResolver, para
        # que `self.profile_name` (rituales, clon de grass, modlist) y
        # `get_active_profile()` (LOOT, DynDOLOD, Pandora, Wrye Bash, Synthesis) no
        # puedan divergir. Guardamos también el valor crudo: es el que se le pasa al
        # resolver, y `None` ahí significa "que decida el entorno".
        self._profile_name_inyectado = profile_name
        self.profile_name = resolver_perfil_activo(profile_name)
        # M-01.1: lifecycle compartido para journal/locks/DLQ (DI opcional;
        # None conserva los fallbacks directos pre-M-01 en tests/standalone).
        self._db_lifecycle = lifecycle

        self._admision_del_cutover = admision_del_cutover
        # FASE 1.5: Inicializar componentes de rollback (también inicializa _path_validator)
        self._init_rollback_components()

        # Sprint-1.5: PathResolutionService — resolución stateless de rutas.
        # Blocker 3: MO2 path resolution must validate against the *modding*
        # sandbox (mo2_root/install_dir — the validator AppContext injects),
        # NOT the backup-only rollback validator above, which would reject
        # every real MO2 path and abort the GUI agent bootstrap.
        # La instalación MO2 seleccionada por AppContext se enhebra acá para que
        # el resolver no vuelva a decidir vía MO2_PATH/auto-detección.
        self._mo2_install_dir = mo2_install_dir
        self._path_resolver = self._make_path_resolver(
            path_validator,
            mo2_install_dir=mo2_install_dir,
            skyrim_install_dir=skyrim_install_dir,
            synthesis_exe=synthesis_cableado.cli_guardado if synthesis_cableado is not None else None,
        )

        # Resolver ruta de modlist: MO2_PATH env var > auto-detección > fallback WSL2
        self.modlist_path = str(self._path_resolver.resolve_modlist_path(self.profile_name))

        # Sprint-1 + P1.2: production-grade event bus via factory, so the
        # supervisor always boots with a real DLQ wired up.  The factory
        # constructs CoreEventBus(require_dlq=True, dlq=DLQManager(...)) — a
        # misconfiguration that returns dlq=None aborts at construction
        # instead of silently dropping events under backpressure.
        self._event_bus = create_bus_with_dlq(lifecycle=self._db_lifecycle)
        # ARC-01: Demonios extraídos del Supervisor
        # P0-3: el lifecycle inyectado también va al daemon. Sin él,
        # ``_checkpoint_tick`` retorna en su primera línea y el checkpoint
        # WAL periódico nunca corre (el WAL crece sin cota).
        self._maintenance_daemon = MaintenanceDaemon(
            snapshot_manager=self.snapshot_manager,
            lifecycle_manager=self._db_lifecycle,
        )
        self._telemetry_daemon = TelemetryDaemon(
            event_bus=self._event_bus,
        )
        self._watcher_daemon = WatcherDaemon(
            modlist_path=self.modlist_path,
            profile_name=self.profile_name,
            db=self.db,
            event_bus=self._event_bus,
        )

        # PR2 (Strangler Fig): la construcción del grafo de servicios, providers,
        # middleware, dependencias del dispatcher y dispatcher se delega a
        # build_orchestration_composition(). El supervisor conserva las
        # referencias que necesita para lifecycle y APIs existentes.
        #
        # PR3: las deps de Fases B/C del ritual de grass se extrajeron a
        # GrassRuntimeDepsProvider (sky_claw.app.orchestrator.grass_runtime_deps),
        # que recibe dependencias explícitas y se resuelve de forma lazy al
        # ejecutar el ritual. PR4: el scanner de conflictos de assets vive en
        # AssetConflictScanner (sky_claw/app/orchestrator/asset_conflict_scan.py).
        # PR5: el gate M-04 (plugin-limit) vive en PluginLimitGuard
        # (sky_claw/app/orchestrator/plugin_limit_guard.py). El supervisor
        # construye el guard y entrega su ``.run`` como callable estrecho —
        # ya no expone un bound method propio al builder.
        grass_runtime_deps_provider = GrassRuntimeDepsProvider(
            path_resolver=self._path_resolver,
            path_validator=self._modding_validator,
            profile_name=self.profile_name,
        )
        asset_conflict_scanner = AssetConflictScanner(
            path_resolver=self._path_resolver,
            path_validator=self._modding_validator,
        )
        self._asset_scanner = asset_conflict_scanner
        # PR5 (Strangler Fig): el seam de plugin-limit deja de ser un bound
        # method del Supervisor. Se construye el ``PluginLimitGuard`` acá
        # (mismo scope que ``asset_conflict_scanner``) y se entrega su ``.run``
        # al builder como callable estrecho; el supervisor no retiene el objeto
        # porque solo lo necesita durante la construcción de la composición.
        plugin_limit_guard = PluginLimitGuard(path_resolver=self._path_resolver)
        # PR6 (Strangler Fig): el análisis profundo de records vive en
        # RecordConflictScanner (sky_claw/app/orchestrator/record_conflict_scan.py).
        # A diferencia del guard M-04, el supervisor SÍ retiene el objeto: su
        # facade pública ``scan_record_conflicts`` (la que llama la GUI) delega
        # en él en runtime. El scanner NO recibe ``self``.
        #
        # ``output_dir`` se inyecta ya calculado para que el módulo extraído no
        # importe BACKUP_STAGING_DIR del supervisor (evita la circularidad). Se
        # mantiene RELATIVO a propósito: XEditRunner lo resuelve contra el cwd
        # del scan, igual que antes de la extracción — un ``.resolve()`` acá lo
        # anclaría al cwd de arranque y cambiaría dónde caen los patches.
        self._record_conflict_scanner = RecordConflictScanner(
            path_resolver=self._path_resolver,
            output_dir=pathlib.Path(BACKUP_STAGING_DIR) / "patches",
        )
        composition = build_orchestration_composition(
            scraper=self.scraper,
            lock_manager=self._lock_manager,
            snapshot_manager=self.snapshot_manager,
            journal=self.journal,
            path_resolver=self._path_resolver,
            # El sandbox de modding, no el validador del rollback: ése sólo admite backups
            # y snapshots, y el preview rechazaba el `plugins.txt` de todo perfil real.
            path_validator=self._modding_validator,
            event_bus=self._event_bus,
            profile_name=self.profile_name,
            hitl_guard=hitl_guard,
            loot_runner=loot_runner,
            require_vfs=require_vfs,
            patch_advisor_llm=patch_advisor_llm,
            grass_runtime_deps_provider=grass_runtime_deps_provider,
            plugin_limit_guard=plugin_limit_guard.run,
            scan_asset_conflicts=asset_conflict_scanner.scan,
            scan_asset_conflicts_json=asset_conflict_scanner.scan_json,
            stage9_coordination=stage9_coordination,
            dyndolod_workspace=dyndolod_workspace,
            dyndolod_spawn_strategy=dyndolod_spawn_strategy,
            synthesis_backend=synthesis_cableado.backend if synthesis_cableado is not None else "standalone",
            synthesis_vfs_broker=synthesis_cableado.vfs_broker if synthesis_cableado is not None else None,
            grass_vfs_broker=grass_vfs_broker,
            synthesis_instance_id=synthesis_cableado.instance_id if synthesis_cableado is not None else None,
            synthesis_preparador_fase1=(
                synthesis_cableado.preparador_fase1 if synthesis_cableado is not None else None
            ),
            # PR-B: el masterlist de LOOT sale por el MISMO gateway del daemon.
            gateway=self.gateway,
            wrye_bash_service=stage6_service,
            bodyslide_cableado=bodyslide_cableado,
            pandora_lanzador=pandora_lanzador,
            loot_service=loot_service,
        )
        self._synthesis_service = composition.synthesis_service
        self._dyndolod_service = composition.dyndolod_service
        #: #661: sube cuando `start()` inicializó DB, journal, snapshots, locks y
        #: bus. La superficie remota de etapa 9 no se publica antes (ver
        #: `esperar_listo`).
        self._listo = asyncio.Event()
        self._xedit_service = composition.xedit_service
        self._loot_service = composition.loot_service
        self._pandora_service = composition.pandora_service
        self._grass_cache_service = composition.grass_cache_service
        self._wrye_bash_service = composition.wrye_bash_service
        self._dispatcher_dependencies = composition.dispatcher_dependencies
        self._tool_dispatcher = composition.tool_dispatcher
        self._loop_guardrail_middleware = composition.loop_guardrail_middleware
        self._tool_state_machine = composition.tool_state_machine
        # Se retiene la que quedó cableada —la inyectada o la de respaldo— para
        # que sea alcanzable desde el dueño del supervisor. Una coordinación que
        # el grafo usa pero nadie referencia no se puede cerrar.
        self._stage9_coordination = composition.stage9_coordination
        # Quién construyó, cierra. La inyectada tiene dueño —`AppContext`, que la
        # registra en su cleanup— y cerrarla acá le sacaría la coordinación de
        # abajo al resto del proceso; la de respaldo NO tiene ninguno, así que su
        # conexión SQLite sobre la DB durable sobrevivía al supervisor. Se guarda
        # la RESPUESTA (¿la construyó el builder?) y no el objeto: preguntarle al
        # objeto si es propio no se puede.
        self._owns_stage9_coordination = stage9_coordination is None

        # Fail-closed: sin hitl_guard, las tools destructivas se DENIEGAN.
        if hitl_guard is None:
            logger.warning(
                "SupervisorAgent sin hitl_guard — las tools destructivas serán "
                "DENEGADAS (fail-closed). Inyectar AppContext.hitl para habilitar HITL."
            )
        # T-27b·2: el flow de promoción del sandbox necesita el guard crudo
        # (no solo el middleware) para la aprobación post-run del diff.
        self._hitl_guard = hitl_guard

    def _make_path_resolver(
        self,
        sandbox_validator: PathValidator | None,
        mo2_install_dir: pathlib.Path | None = None,
        skyrim_install_dir: pathlib.Path | None = None,
        synthesis_exe: pathlib.Path | None = None,
    ) -> PathResolutionService:
        """Build the MO2 path resolver.

        MO2 path resolution must validate against the *modding* sandbox roots
        (``mo2_root``, ``install_dir``, …) — the broad validator that
        ``AppContext`` constructs and injects. The rollback ``_path_validator``
        is intentionally scoped to the backup directory only and would reject
        every real MO2 path (Blocker 3: the GUI supervisor never bootstrapped).
        Prefer the injected sandbox validator; fall back to the rollback
        validator only when none is provided (standalone / tests).

        El resolver valida las instalaciones de MO2 y Skyrim elegidas por
        ``AppContext``. Solo consulta el entorno si falta la selección.
        """
        resolution_validator = sandbox_validator if sandbox_validator is not None else self._path_validator
        # El ritual de grass escribe en <MO2>/profiles y <MO2>/mods, así que
        # necesita el MISMO validator de modding que el resolver (no el rollback
        # backup-only, que rechazaría esos paths — review Codex #301).
        self._modding_validator = resolution_validator
        return PathResolutionService(
            path_validator=resolution_validator,
            profile_name=self.profile_name,
            mo2_install_dir=mo2_install_dir,
            skyrim_install_dir=skyrim_install_dir,
            synthesis_exe=synthesis_exe,
        )

    def _init_rollback_components(self) -> None:
        """FASE 1.5 + SUP-04: Inicializa los componentes de resiliencia para rollback.

        Delega la construcción al factory method ``create_rollback_components``
        para desacoplar ``SupervisorAgent`` de la creación concreta de dependencias.

        D-01 (F3): antes de construir componentes que ESCRIBEN (journal, locks,
        snapshots), se evalúa la admisión del cutover. Es la superficie directa
        que no pasa por ``AppContext``: si la compuerta viviera sólo en el ciclo
        de arranque de la GUI/CLI, este camino mutaría sin haberla consultado.
        Fail-closed: `exigir()` lanza y no se construye nada.

        R7: la compuerta sigue ACÁ —y no en ``start()``— porque el journal abre su
        base de forma perezosa: con la admisión diferida, un uso anterior a
        ``start()`` escribiría sin ella. Un llamador async entrega la admisión ya
        evaluada fuera del loop (``admision_del_cutover``) y se usa esa; sólo se
        acepta una ``AdmisionCutover`` real (otro objeto con ``exigir()`` no
        autoriza nada).
        """
        admision = self._admision_del_cutover
        if admision is None:
            admision = evaluar_admision()
        elif not isinstance(admision, AdmisionCutover):
            raise TypeError(f"admision_del_cutover debe ser AdmisionCutover, no {type(admision).__name__}")
        admision.exigir()
        components: RollbackComponents = create_rollback_components(
            _base_de_coordinacion(),
            snapshot_dir=_base_de_snapshots(),
            lifecycle=self._db_lifecycle,
        )
        self.journal = components.journal
        self.snapshot_manager = components.snapshot_manager
        self.rollback_manager = components.rollback_manager
        self._lock_manager = components.lock_manager
        self._path_validator = components.path_validator

    async def start(self) -> None:
        """Abre los recursos, corre demonios e interfaz, y al salir cierra TODO.

        H-2 / D-10: *lo que ``start()`` abre, ``start()`` lo cierra, salga por donde
        salga*. Cada conexión SQLite viva es un hilo no-daemon: una sola sin cerrar
        y el proceso queda colgado después de que el usuario cierra la ventana. Por
        eso toda apertura va en ``_abrir_recursos`` (adentro del ``try``).

        El primer error gana: un tropiezo del cierre no tapa por qué no arrancó.
        Ancla: `tests/test_supervisor_cierre_completo.py`.
        """
        try:
            await self._abrir_recursos()
            # ARC-01 + SUP-05 + H-2: supervisar los loops de los demonios JUNTO con la
            # interfaz. Antes, el TaskGroup envolvía daemon.start() (fire-and-forget):
            # sus hijos completaban en microsegundos y los loops reales quedaban
            # huérfanos, con sus excepciones perdidas en el handler del event loop.
            await self._run_daemons_and_interface()
        except BaseException:
            await self._cerrar_recursos()
            raise
        error_de_cierre = await self._cerrar_recursos()
        if error_de_cierre is not None:
            raise error_de_cierre

    async def _abrir_recursos(self) -> None:
        """Abre lo que ``_cerrar_recursos`` cierra y declara listo al supervisor."""
        await self.db.init_db()
        # FASE 1.5: Abrir journal de operaciones
        await self.journal.open()
        await self.snapshot_manager.initialize()
        # Sprint-2: Inicializar lock manager (requiere async init)
        await self._lock_manager.initialize()

        # Vincular con la señal de ejecución de la interfaz
        self.interface.register_command_callback(self.handle_execution_signal)

        logger.info("SupervisorAgent inicializado: IPC y Watcher listos. Lanzando TaskGroup de fondo...")

        # Sprint-1: Iniciar event bus y suscribir bridge de telemetría
        await self._event_bus.start()
        self._event_bus.subscribe(
            "system.telemetry.*",
            self._bridge_telemetry_to_ws,
        )
        # Sprint-1.5: Suscribir al evento de cambio en modlist
        self._event_bus.subscribe(
            "system.modlist.changed",
            self._trigger_proactive_analysis,
        )
        # #661: los servicios ya tienen sus recursos; recién ahora una superficie
        # que corre FUERA del supervisor (la tool remota de etapa 9) puede usarlos.
        self._listo.set()

    async def _cerrar_recursos(self) -> BaseException | None:
        """Corre todos los cierres hasta el final, aunque cancelen al supervisor.

        Devuelve la cancelación recibida durante el cierre o, si no hubo, el primer
        cierre que falló; quien llama decide si lo lanza. Los pasos corren en su
        propia task porque cerrar la app mientras el supervisor ya se estaba cerrando
        cancela esta: sin eso, el paso en curso quedaría a medias con su conexión
        abierta.
        """
        cierre = asyncio.create_task(self._correr_cierres(), name="supervisor-cierre")
        cancelacion: asyncio.CancelledError | None = None
        while not cierre.done():
            try:
                # `wait` no cancela `cierre` ni relanza su error: lo único que sale
                # de acá es una cancelación pedida sobre el supervisor.
                await asyncio.wait({cierre})
            except asyncio.CancelledError as error:
                cancelacion = cancelacion or error
        return cancelacion or cierre.result()

    async def _correr_cierres(self) -> BaseException | None:
        """Los pasos del apagado, en orden; devuelve el primer error y sigue con los demás.

        Mismo criterio que ``_teardown_runtime`` de la GUI, pero incluye
        ``BaseException``: un paso cancelado tampoco puede saltear a los siguientes.
        Cerrar algo que no llegó a abrirse es un no-op en todos ellos.
        """
        pasos: tuple[tuple[str, Callable[[], Awaitable[None]]], ...] = (
            # Review Codex #322 (P2): esperar los cleanups en background de las
            # strategies (resoluciones de journal post-cancelación) ANTES de
            # cerrar journal/DB — un undo corriendo contra un journal cerrado
            # dejaría la TX diferida sin estado final.
            ("trabajo en vuelo", self._tool_dispatcher.drain),
            # Sprint-1: Detener event bus después de los demonios
            ("event bus", self._event_bus.stop),
            # Sprint-2: Cerrar lock manager
            ("locks", self._lock_manager.close),
            # FASE 1.5: Cerrar journal al terminar
            ("journal", self.journal.close),
            ("base de estado", self.db.close),
            # Último, igual que se suelta último su lock: la coordinación de
            # etapa 9 es el eslabón MÁS EXTERNO del orden fijo
            # (`dyndolod_workspace.ORDEN_DE_ADQUISICION`).
            ("coordinación de etapa 9", self._cerrar_coordinacion_propia),
        )
        primer_error: BaseException | None = None
        for nombre, cerrar in pasos:
            try:
                await cerrar()
            except BaseException as error:  # noqa: BLE001 - se loguea y se devuelve, no se traga
                logger.error(
                    "Cierre del supervisor: falló '%s'; se sigue con los demás",
                    nombre,
                    exc_info=True,
                    extra={"event": "supervisor_close_step_failed", "step": nombre},
                )
                primer_error = primer_error or error
        return primer_error

    async def esperar_listo(self) -> None:
        """Espera a que ``start()`` haya inicializado los recursos de los servicios.

        El bootloader publica el servicio de etapa 9 para la tool remota recién
        después de esto: Telegram ya está escuchando durante el arranque, y un
        pedido que llegara antes encontraría el lock manager sin inicializar.
        """
        await self._listo.wait()

    async def _cerrar_coordinacion_propia(self) -> None:
        """Cierra la coordinación de etapa 9 **sólo si la construyó este grafo**.

        Método propio y no dos líneas dentro del cierre para que la regla
        —cerrar lo propio, nunca lo ajeno— se pueda ejercer sin levantar un
        supervisor entero. Ancla: `tests/test_dyndolod_workspace.py`.
        """
        if self._owns_stage9_coordination and self._stage9_coordination is not None:
            await self._stage9_coordination.close()

    async def _run_daemons_and_interface(self) -> None:
        """Corre los loops de los demonios + la interfaz con fail-fast real (H-2).

        Los tres loops de demonio y ``_run_interface_isolated`` corren como
        tareas supervisadas. Con ``FIRST_COMPLETED``:

        - Si un loop de demonio escapa su ``except`` interno (BaseException que no
          sea Cancelled, o bug en el propio handler), su tarea termina con
          excepción: cancelamos al resto y la propagamos (fail-fast colectivo).
        - Si la interfaz retorna normalmente (error de red recuperable ya
          absorbido por ``_run_interface_isolated``), cancelamos los demonios y
          salimos con gracia — preservando el apagado ordenado previo.
        """
        daemon_tasks = [
            asyncio.create_task(self._maintenance_daemon.run(), name="daemon-maintenance"),
            asyncio.create_task(self._telemetry_daemon.run(), name="daemon-telemetry"),
            asyncio.create_task(self._watcher_daemon.run(), name="daemon-watcher"),
        ]
        interface_task = asyncio.create_task(self._run_interface_isolated(), name="interface")
        all_tasks = [*daemon_tasks, interface_task]

        try:
            done, _pending = await asyncio.wait(all_tasks, return_when=asyncio.FIRST_COMPLETED)
            # Propagar la primera excepción real (no Cancelled) de las tareas
            # que terminaron. Un retorno normal de la interfaz no propaga nada.
            for task in done:
                if task.cancelled():
                    continue
                exc = task.exception()
                if exc is not None:
                    logger.critical(
                        "Supervisor task %s failed; propagating",
                        task.get_name(),
                        exc_info=(type(exc), exc, exc.__traceback__),
                        extra={
                            "event": "supervisor_task_failed",
                            "task_name": task.get_name(),
                        },
                    )
                    raise exc
        finally:
            for task in all_tasks:
                task.cancel()
            await asyncio.gather(*all_tasks, return_exceptions=True)

    async def _run_interface_isolated(self) -> None:
        """Run ``interface.connect()`` inside a TaskGroup, splitting recoverable
        network errors from programming bugs.

        P1 §3.1 — the previous blanket ``except* Exception`` absorbed everything
        and turned bugs (AttributeError, TypeError, ValueError) into silent log
        lines. Now:

        - Recoverable network-layer errors (ConnectionError, TimeoutError,
          OSError) are logged WARNING and swallowed so the supervisor's
          ``finally`` block can drain its daemons cleanly.
        - Anything else is a programming bug — logged CRITICAL and re-raised
          so the failure surfaces to the caller instead of being absorbed.
        """
        try:
            async with asyncio.TaskGroup() as tg:
                tg.create_task(self.interface.connect())
        except* (ConnectionError, TimeoutError, OSError) as eg:
            for exc in eg.exceptions:
                logger.warning(
                    "Supervisor interface — recoverable error: %s",
                    exc,
                    exc_info=exc,
                )
        except* Exception as inesperados:
            for error in inesperados.exceptions:
                logger.critical(
                    "Supervisor interface — unexpected error (re-raising): %s",
                    error,
                    exc_info=error,
                )
            raise

    async def _bridge_telemetry_to_ws(self, event: Event) -> None:
        """Strangler Fig: reenvía eventos del bus al transporte WebSocket legacy."""
        await self.interface.send_event("telemetry", event.payload)

    async def _trigger_proactive_analysis(self, event: Event | None = None) -> None:
        """Maneja eventos de cambio en modlist publicados por WatcherDaemon.

        Suscrito al tópico ``system.modlist.changed`` del CoreEventBus.
        Extrae el payload estructurado para logging y futura lógica de análisis.
        También puede ser invocado manualmente desde la GUI sin evento.

        Args:
            event: Evento con payload :class:`ModlistChangedPayload`, o None
                   cuando se dispara manualmente desde la GUI.
        """
        if event is not None:
            logger.info(
                "Analizando topología del Load Order por cambio detectado — profile=%s, mtime=%.1f->%.1f",
                event.payload.get("profile_name", "unknown"),
                event.payload.get("previous_mtime", 0.0),
                event.payload.get("current_mtime", 0.0),
            )
        else:
            logger.info("Análisis proactivo disparado manualmente desde la GUI (sin evento de bus).")
        # Aquí se inyectaría la llamada real a la herramienta de parsing local.

    async def handle_execution_signal(self, payload: dict[str, object]) -> None:
        """Reacciona a la señal de ignición forzada desde la GUI."""
        logger.info("Ignición forzada desde GUI detectada. Despertando demonio proactivo.")
        await self._trigger_proactive_analysis(Event(topic="system.manual.trigger", payload=payload))

    async def dispatch_tool(self, tool_name: str, payload_dict: dict[str, Any]) -> dict[str, Any]:
        """Enrutador estricto. Delega al OrchestrationToolDispatcher.

        El dispatcher mapea `tool_name` a una `ToolStrategy` registrada (ver
        :func:`sky_claw.app.orchestrator.tool_dispatcher.build_orchestration_dispatcher`)
        y aplica la cadena de middleware correspondiente (Pydantic dentro de
        la strategy, ErrorWrapping + DictResultGuard alrededor según se registren).

        Si el LLM alucina un `tool_name` no registrado, devuelve el contrato
        legacy preservado verbatim: ``{"status": "error", "reason": "ToolNotFound"}``.
        """
        return await self._tool_dispatcher.dispatch(tool_name, payload_dict)

    async def consultar_entrada_etapa6(self) -> dict[str, Any]:
        """Sólo lectura del guard de la instancia compuesta. No se registra como herramienta."""
        return await self._synthesis_service.consultar_entrada_etapa6()

    def reset_loop_guardrail(self) -> None:
        """F1a: rearma el cortacircuitos cognitivo del dispatcher.

        Lo invoca la GUI antes de un dispatch iniciado por el operador: un
        click humano ES intervención humana (contrato ``reset()`` del
        :class:`AgenticLoopGuardrail`), así que repetir el mismo ritual a mano
        no debe confundirse con un bucle del agente.
        """
        self._loop_guardrail_middleware.reset()

    def _create_hitl_request(self, hitl_request: dict[str, Any]) -> HitlApprovalRequest:
        """Convierte un dict de HITL plano a un HitlApprovalRequest validado.

        Bridge entre un ``hitl_request`` (dict plano con ``action_type`` /
        ``reason`` / ``context_data``) y el contrato Pydantic que espera
        :meth:`InterfaceAgent.request_hitl`. Seam puro y testeado (VULN-1).

        Args:
            hitl_request: Dict con ``action_type``, ``reason`` y metadatos
                opcionales como ``context_data`` inyectados por el llamador
                del grafo (``_on_dispatching``, etc.).

        Returns:
            Instancia validada de :class:`HitlApprovalRequest`.
        """
        payload = dict(hitl_request)
        payload.setdefault("action_type", "circuit_breaker_halt")
        payload.setdefault("reason", "")
        payload.setdefault("context_data", {})
        return HitlApprovalRequest.model_validate(payload)

    # FASE 1.5: Método para ejecutar rollback
    async def execute_rollback(self, agent_id: str) -> dict[str, Any]:
        """FASE 1.5: Ejecuta rollback de la última operación de un agente.

        Args:
            agent_id: ID del agente cuya operación debe revertirse

        Returns:
            Resultado del rollback con estado y detalles
        """
        logger.info("Iniciando rollback para agente: %s", agent_id)

        try:
            result = await self.rollback_manager.undo_last_operation(agent_id)

            if result.success:
                logger.info(
                    "Rollback exitoso: %d archivos restaurados, %d eliminados",
                    result.entries_restored,
                    result.files_deleted,
                )
            else:
                logger.error("Rollback falló para agente %s", agent_id)

            return {
                "success": result.success,
                "transaction_id": result.transaction_id,
                "entries_restored": result.entries_restored,
                "files_deleted": result.files_deleted,
                "errors": result.errors,
            }

        # SUP-06: Capturar Exception genérica para garantizar contrato dict de retorno
        except Exception as e:
            logger.exception("Error crítico durante rollback: %s", e)
            return {"success": False, "error": str(e)}

    # FASE 1.5: Obtener RollbackManager para inyección en SyncEngine
    def get_rollback_manager(self) -> RollbackManager:
        """Retorna el RollbackManager para inyección de dependencias."""
        return self.rollback_manager

    # =========================================================================
    # FASE 6: Wrye Bash Integration
    # =========================================================================

    # PR5: el gate M-04 (plugin-limit) vive en PluginLimitGuard
    # (sky_claw/app/orchestrator/plugin_limit_guard.py). El supervisor ya no
    # expone ``_run_plugin_limit_guard``: el orchestration builder recibe
    # directamente ``PluginLimitGuard.run`` desde ``__init__``.

    async def execute_wrye_bash_pipeline(
        self,
        profile: str | None = None,
        validate_limit: bool = True,
        # Literal y no `FASE_PREPARAR`: `SupervisorAgent` tiene prohibido importar
        # dominio (`sky_claw.local.*`), guardrail de #553. Que el literal no derive se
        # ancla en `test_wrye_bash_cableado_asistido.py`, contra la constante del módulo.
        fase: str = "preparar",
        testigo_previo: dict[str, object] | None = None,
    ) -> dict[str, Any]:
        """FASE 6: etapa asistida del Bashed Patch (ADR 0016).

        **Superficie 2 de 3 del cableado.** Delega en
        :meth:`WryeBashPipelineService.ejecutar_fase_asistida` —el punto ÚNICO de
        enrutado—, igual que el callable del dispatcher y que la tool del agente LLM.
        Antes del PR B llamaba a ``execute_pipeline``: el camino headless que no puede
        construir el parche, que tomaba los locks y abría una TX para fallar cerrado
        siempre.

        La vía asistida **no muta el parche ni el perfil** desde este método: ``preparar`` deja
        instrucciones y registra el testigo previo en el almacén por usuario (PR D), y
        ``verificar`` emite el veredicto por evidencia en disco. El preflight y el guard
        M-04 corren dentro de la fase 1 cuando corresponde (sin locks ni TX). El build
        headless experimental sí muta y pide aprobación por el ``HITLGuard`` del supervisor.

        Args:
            profile: Perfil MO2 a usar (default: self.profile_name).
            validate_limit: Si True, la fase 1 corre el guard M-04 antes de proceder.
            fase: ``preparar`` (default) o ``verificar``; cualquier otro valor falla
                cerrado con ``FaseInvalida``.
            testigo_previo: el campo homónimo que devolvió la fase 1, para probar
                frescura en la fase 2.

        Returns:
            dict serializable del contrato de la etapa (nunca propaga excepciones).
        """
        return await self._wrye_bash_service.ejecutar_fase_asistida(
            profile=profile or self.profile_name,
            fase=fase,
            validate_limit=validate_limit,
            testigo_previo=testigo_previo,
            aprobar_construccion=aprobador_de_la_gui(self._hitl_guard),
        )

    # =========================================================================
    # FASE 5: Asset Conflict Detection Integration
    #
    # PR4 (Strangler Fig): la lógica real vive en ``AssetConflictScanner``
    # (sky_claw/app/orchestrator/asset_conflict_scan.py). Estos métodos son
    # FACADES delegantes: existen callers externos reales — la GUI accede a
    # ``runtime.supervisor.asset_detector`` (sky_claw/app/gui/sky_claw_gui.py)
    # y tests/harness BDD monkeypatchean ``scan_asset_conflicts*`` sobre la
    # instancia con late-binding.
    # =========================================================================

    @property
    def dyndolod_service(self) -> Any:
        """El servicio de etapa 9 del composition root, de solo lectura (#661).

        Lo publica el bootloader de la GUI en el ``AppContext`` para que la tool
        remota del agente (``generate_lods``) delegue en EXACTAMENTE este
        servicio —mismo lock, coordinación y workspace— en vez de construir otro.
        Tipado ``Any`` a propósito: el Supervisor no importa dominio, ni siquiera
        bajo ``TYPE_CHECKING`` (``test_no_importa_dominio_de_herramientas``); el
        tipo concreto lo declara ``OrchestrationServices.dyndolod_service``.
        """
        return self._dyndolod_service

    @property
    def event_bus(self) -> CoreEventBus:
        """Acceso de solo lectura al CoreEventBus interno.

        Permite que consumidores externos (p. ej. el bridge de telemetría de la
        GUI) se suscriban a tópicos publicados por los demonios sin acoplarse al
        campo privado ``_event_bus``.
        """
        return self._event_bus

    @property
    def asset_detector(self) -> AssetConflictDetector:
        """FASE 5: facade del detector lazy (delega en el scanner extraído).

        Returns:
            AssetConflictDetector inicializado.

        Raises:
            RuntimeError: Si no se puede detectar la ruta de MO2.
        """
        return self._asset_scanner.detector

    def scan_asset_conflicts(self) -> list[AssetConflictReport]:
        """FASE 5: facade READ-ONLY del escaneo de conflictos de assets.

        Delega en ``AssetConflictScanner.scan()`` — ver ese docstring para el
        contrato completo (incluye la estricta read-only del detector).
        """
        return self._asset_scanner.scan()

    async def scan_record_conflicts(
        self,
        profile: str | None = None,
        plugins: list[str] | None = None,
    ) -> ConflictReport:
        """FASE 6: análisis PROFUNDO de conflictos a nivel record vía xEdit (read-only).

        PR6 (Strangler Fig): la lógica real vive en ``RecordConflictScanner``
        (sky_claw/app/orchestrator/record_conflict_scan.py). Esto es una FACADE
        delegante: existe un caller externo real — la GUI llama
        ``runtime.supervisor.scan_record_conflicts()`` en
        ``sky_claw/app/gui/sky_claw_gui.py``.

        A diferencia de ``scan_asset_conflicts`` (escaneo liviano del VFS), corre
        xEdit como subproceso — es lento y requiere SSEEdit instalado — y detecta
        los conflictos de records que causan CTDs. El puente
        ``persist_record_conflicts`` lleva el reporte a la tabla ``conflicts``.

        Args:
            profile: perfil MO2 a inspeccionar (por defecto, el activo).
            plugins: lista explícita de plugins; si es ``None`` se lee el load
                order del perfil (``loadorder.txt``, fallback ``plugins.txt``).

        Returns:
            ``ConflictReport`` con los pares de plugins en disputa (vacío si no
            hay plugins activos).

        Raises:
            RuntimeError: si faltan SKYRIM_PATH o XEDIT_PATH, o si xEdit falla.
        """
        return await self._record_conflict_scanner.scan(profile=profile, plugins=plugins)

    def scan_asset_conflicts_json(self) -> str:
        """FASE 5: facade READ-ONLY del reporte JSON de conflictos de assets.

        Delega en ``AssetConflictScanner.scan_json()``.
        """
        return self._asset_scanner.scan_json()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    # Entrypoint manual de desarrollo: no hay sesión de la que heredar el perfil, así
    # que se declara explícitamente que lo decide el entorno. El ancla de
    # `tests/test_perfil_sesion_invariante.py` exige que TODA construcción declare el
    # suyo — incluida esta, para que el próximo caller no lo dé por sobreentendido.
    supervisor = SupervisorAgent(profile_name=None)
    # asyncio.run(supervisor.start()) # En producción
