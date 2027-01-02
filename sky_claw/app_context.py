from __future__ import annotations

import argparse
import asyncio
import enum
import functools
import json
import logging
import os
import pathlib
import queue
import tempfile
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any, TypeVar

import aiohttp

from sky_claw.aislamiento import aplicar_aislamiento, perfil_aislado
from sky_claw.app.agent.providers import ProviderConfigError, create_provider
from sky_claw.app.agent.router import LLMRouter
from sky_claw.app.agent.tools_facade import AsyncToolRegistry
from sky_claw.app.cofre import ConfiguracionCofreError, ControladorCofre
from sky_claw.app.comms.golden_master_hitl import (
    CoordinadorTelegramGoldenMaster,
    ObjetivoTransicionGoldenMaster,
    asegurar_coordinador_golden_master,
    resolver_objetivo_golden_master_desde_config,
)
from sky_claw.app.comms.telegram import (
    TelegramHITLMessageRegistry,
    TelegramWebhook,
    build_hitl_callback_data,
    escape_html,
    format_hitl_request_id_for_telegram,
    invalidate_unregistered_hitl_message,
    register_hitl_message_cancellation_safe,
    terminalize_hitl_message,
    terminalize_unregistered_hitl_message_bounded,
)
from sky_claw.app.comms.telegram_polling import TelegramPolling, normalizar_operador_telegram_estricto
from sky_claw.app.comms.telegram_sender import TelegramSender
from sky_claw.app.core.cutover_admission import evaluar_admision
from sky_claw.app.core.metrics_server import (
    start_metrics_server,
    stop_metrics_server,
)
from sky_claw.app.core.path_resolver import (
    PERFIL_MO2_POR_DEFECTO,
    descubrir_metadata_instancia_mo2,
)
from sky_claw.app.core.tracing import configure_tracing, shutdown_tracing
from sky_claw.app.db.async_registry import AsyncModRegistry
from sky_claw.app.db.journal import OperationJournal
from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.app.orchestrator.sync_engine import SyncEngine, esperar_cambios_de_mods
from sky_claw.app.scraper.masterlist import MasterlistClient
from sky_claw.app.scraper.nexus_downloader import NexusDownloader
from sky_claw.app.security.agent_guardrail import construir_guardrail_del_agente
from sky_claw.app.security.auth_token_manager import AuthTokenManager
from sky_claw.app.security.credential_vault import CredentialVault
from sky_claw.app.security.hitl import Decision, HITLGuard, HITLRequest
from sky_claw.app.security.keyring_reader import leer_secreto_de_keyring
from sky_claw.app.security.network_gateway import GatewayTCPConnector, NetworkGateway
from sky_claw.app.security.path_validator import PathValidator, assert_safe_component
from sky_claw.app.security.prompt_armor import build_system_header
from sky_claw.config import SEARCH_TIMEOUT_SECONDS, Config, SystemPaths, clave_generica_es_de
from sky_claw.local.ai.patch_advisor_llm import LLMCallable
from sky_claw.local.auto_detect import AutoDetector, juego_declarado_por_la_instancia_mo2_async, run_off_loop
from sky_claw.local.local_config import escribir_campo, persistir_campo_bloqueante
from sky_claw.local.local_config import load as _load_legacy_json
from sky_claw.local.mo2.brokered_dyndolod import (
    DYNDOLOD_BACKEND_STANDALONE,
    BrokeredDynDOLODSpawnStrategy,
    VfsRequiredDynDOLODSpawnStrategy,
    resolve_dyndolod_spawn_strategy,
)
from sky_claw.local.mo2.brokered_loot import (
    BrokeredLootRunner,
    VfsRequiredLootRunner,
    build_vfs_loot_runner,
    loot_registrado_en_la_instancia_mo2,
)
from sky_claw.local.mo2.brokered_pandora import (
    PANDORA_BACKEND_STANDALONE,
    BrokeredPandoraLanzador,
    VfsRequiredPandoraLanzador,
    resolve_pandora_lanzador,
)
from sky_claw.local.mo2.vfs import MO2Controller
from sky_claw.local.mo2.vfs_broker import VfsBrokerError, VfsExecutionBroker, vfs_instance_id
from sky_claw.local.mo2.vfs_quarantine import como_liberar
from sky_claw.local.tools.bodyslide_cableado import CableadoDeBodySlide
from sky_claw.local.tools.dyndolod_workspace import construir_coordinacion_de_etapa9
from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto
from sky_claw.local.tools.synthesis_cableado import (
    CableadoDeSynthesis,
    raiz_de_cache_de_synthesis,
    resolver_cableado_de_synthesis,
    resolver_cli_guardado,
)
from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService
from sky_claw.local.tools_installer import LOOT_COMMON_PATHS, XEDIT_COMMON_PATHS, ToolsInstaller, scan_common_paths
from sky_claw.rutas_db import ruta_derivada_de_db


# Audit #190 / D-01: base de COORDINACIÓN compartida (locks.db y journal.db).
# Debe ser la MISMA que usa el orquestador para que el mundo de agent-tools
# (LLMRouter / Telegram / /api/chat) y el SupervisorAgent de la GUI serialicen
# el sort de load-order sobre el MISMO archivo.
#
# D-01 (auditoría 2026-11-28): antes era `pathlib.Path(".skyclaw_backups")`,
# RELATIVO al cwd. `DistributedLockManager` resuelve con `resolve()`, que ancla
# una ruta relativa al cwd del PROCESO: dos instancias lanzadas desde
# directorios distintos abrían dos locks.db y no se excluirían. Ahora resuelve
# al OPERAR (no al importar) contra `SystemPaths.lock_state_dir()`.
#
# Se mantiene como objeto de módulo —y no como función— porque los tests lo
# parchean por nombre. El descriptor conserva `/`, `mkdir()`, `__fspath__` e
# `is_absolute()`, así que esos parches siguen funcionando sin editarlos.
class _BaseDeCoordinacionDurable:
    """Base de coordinación que resuelve el estado durable en cada uso.

    Guarda el valor sustituido (tests) o delega en ``SystemPaths``. Evaluar
    ``lock_state_dir()`` al importar congelaría la base antes de que una
    fixture pueda redirigir ``runtime_state_dir``: el mismo defecto con otra
    cara, así que se resuelve siempre al operar.
    """

    def __init__(self) -> None:
        self._sustituto: pathlib.Path | None = None

    def _valor(self) -> pathlib.Path:
        if self._sustituto is not None:
            return self._sustituto
        from sky_claw.config import SystemPaths

        return SystemPaths.lock_state_dir()

    def __fspath__(self) -> str:
        return str(self._valor())

    def __truediv__(self, otro: str | pathlib.PurePath) -> pathlib.Path:
        return self._valor() / otro

    def __str__(self) -> str:
        return str(self._valor())

    def __repr__(self) -> str:
        return repr(self._valor())

    def mkdir(self, mode: int = 0o777, parents: bool = False, exist_ok: bool = False) -> None:
        self._valor().mkdir(mode=mode, parents=parents, exist_ok=exist_ok)

    def is_absolute(self) -> bool:
        return self._valor().is_absolute()

    def resolve(self) -> pathlib.Path:
        return self._valor().resolve()

    @property
    def name(self) -> str:
        return self._valor().name


_LOCK_STAGING_DIR = _BaseDeCoordinacionDurable()

#: Frontera de DOMINIO (D-01 / R-04). `snapshots/` NO sigue a la base de
#: coordinación: es un ARTEFACTO con retención por antigüedad
#: (`FileSnapshotManager.cleanup_old_snapshots`, `maintenance_daemon:140`,
#: `sync_engine:496`) y con política de tamaño (`_enforce_size_limit`). Agrupar
#: los snapshots de todos los dominios bajo una raíz común haría que la purga de
#: uno pudiera borrar el material de otro — y una TX cuyo rollback depende de un
#: snapshot se quedaría sin él. Se CONSERVA la ubicación original.
_SNAPSHOT_STAGING_DIR = pathlib.Path(".skyclaw_backups") / "snapshots"

if TYPE_CHECKING:
    from sky_claw.app.agent.tools.bodyslide_tools import GestorDeTrabajosDeBodySlide
    from sky_claw.app.agent.tools.grass_tools import EntradaGrass, GestorDeTrabajosDeGrass
    from sky_claw.app.agent.tools.lod_tools import GestorDeTrabajosDeLods
    from sky_claw.app.agent.tools.synthesis_tools import EntradaDeSynthesis, GestorDeTrabajosDeSynthesis
    from sky_claw.app.agent.tools.xedit_bridge_tools import GestorDeAdmisionesNativas
    from sky_claw.app.orchestrator.supervisor import SupervisorAgent
    from sky_claw.local.mo2.wb315_activacion import ActivacionWB315
    from sky_claw.local.tools.bodyslide_operador import EstadoParaLaVentana
    from sky_claw.local.tools.dyndolod_service import DynDOLODPipelineService
    from sky_claw.local.tools.dyndolod_workspace import Stage9Coordination, WorkspaceResuelto
    from sky_claw.local.tools.loot_service import LootSortingService

logger = logging.getLogger("sky_claw")

#: Cada cuánto la espera de la admisión D-01 mira si un stop() invalidó el arranque.
_SONDEO_DE_ADMISION_S = 0.1

_T = TypeVar("_T")
_CleanupCallback = Callable[[], Awaitable[None]]


def normalizar_nombre_de_proveedor(nombre: str | None) -> str:
    """Nombre canónico del proveedor LLM: sin espacios y en minúsculas.

    Lo usan el arranque y el hot-reload: un TOML editado a mano con
    ``" DeepSeek "`` no debe buscar otra key ni otro modelo que ``"deepseek"``
    (review CodeRabbit #1234).
    """
    return (nombre or "").strip().lower()


def proveedor_exige_api_key(nombre: str) -> bool:
    """Único lugar que decide si un proveedor LLM necesita API key.

    Ollama es local y no usa secreto; los proveedores en la nube sí. Lo consultan
    el arranque, el hot-reload y ``_is_configured``: antes cada uno comparaba
    contra ``"ollama"`` a mano y el arranque se lo olvidaba (review Codex #1234).
    """
    return normalizar_nombre_de_proveedor(nombre) != "ollama"


def resolver_api_key_de_arranque(local_cfg: Any, provider_name: str) -> str:
    """API key con la que arranca el proveedor elegido.

    La específica del proveedor (``<proveedor>_api_key``) y, si está vacía, la
    genérica ``llm_api_key``, solo si es del proveedor guardado: con ``--provider``
    se puede pedir otro, y no debe recibir la clave ajena ni quedar sembrada en
    la bóveda como propia. Un proveedor que no exige key (Ollama) arranca con
    ``""``; uno que la exige y no la tiene levanta ``ProviderConfigError``, y el
    arranque deja el router sin proveedor (nunca cae a otro).
    """
    if not proveedor_exige_api_key(provider_name):
        return ""
    provider_key_name = f"{provider_name}_api_key"
    api_key = getattr(local_cfg, provider_key_name, None)
    if not api_key and clave_generica_es_de(provider_name, getattr(local_cfg, "llm_provider", None)):
        api_key = local_cfg.llm_api_key
        if api_key:
            logger.info(
                "Using generic llm_api_key for provider '%s' (provider-specific key '%s' is empty).",
                provider_name,
                provider_key_name,
            )
    if not api_key:
        raise ProviderConfigError(
            f"No API key found for provider '{provider_name}'. "
            f"Checked keyring keys: '{provider_key_name}' and 'llm_api_key' "
            "(the generic key only counts for the provider saved in config.toml)."
        )
    return str(api_key)


def _es_mock_externo(valor: object) -> bool:
    """Evita importar ``unittest.mock`` en tiempo de arranque o binarios congelados."""
    return type(valor).__module__.startswith("unittest.mock")


def resolver_operador_telegram_efectivo(
    *,
    cli_operator: object = None,
    config_chat_id: object = None,
) -> int | None:
    """Resuelve la única identidad efectiva del operador Telegram (fail-closed).

    Política existente de startup:
    1. Si ``telegram_chat_id`` está configurado (no vacío), gobierna la
       identidad efectiva; si su valor es inválido o no positivo, falla cerrado
       a ``None`` sin degradar silenciosamente a ``--operator-chat-id``.
    2. Sin ``telegram_chat_id`` configurado, aplica ``--operator-chat-id``
       validado estrictamente como entero positivo.
    """
    config_presente = config_chat_id is not None and (
        not isinstance(config_chat_id, str) or bool(config_chat_id.strip())
    )
    if config_presente:
        operador_cfg = normalizar_operador_telegram_estricto(config_chat_id)
        if operador_cfg is None:
            logger.warning("Invalid telegram_chat_id in config (must be positive int); fail-closed")
            return None
        logger.info("Using operator_chat_id from config")
        return operador_cfg

    if cli_operator is not None:
        operador_cli = normalizar_operador_telegram_estricto(cli_operator)
        if operador_cli is None:
            logger.warning("Invalid operator_chat_id from CLI (must be positive int); fail-closed")
            return None
        return operador_cli

    return None


def resolver_operador_telegram_desde_contexto(ctx: Any) -> int | None:
    """Obtiene la identidad efectiva resuelta en ``AppContext`` o la deriva de sus fuentes."""
    if getattr(ctx, "_operator_chat_id_resuelto", False) is True:
        return normalizar_operador_telegram_estricto(getattr(ctx, "operator_chat_id", None))

    candidato_ctx = getattr(ctx, "operator_chat_id", None)
    if not _es_mock_externo(candidato_ctx):
        operador_ctx = normalizar_operador_telegram_estricto(candidato_ctx)
        if operador_ctx is not None:
            return operador_ctx

    args = getattr(ctx, "_args", None)
    cli_raw = getattr(args, "operator_chat_id", None) if args is not None else None
    cli_operator = None if _es_mock_externo(cli_raw) else cli_raw

    cfg_obj = getattr(ctx, "config", None)
    cfg_raw = getattr(cfg_obj, "telegram_chat_id", None) if cfg_obj is not None else None
    config_chat_id = None if _es_mock_externo(cfg_raw) else cfg_raw

    return resolver_operador_telegram_efectivo(
        cli_operator=cli_operator,
        config_chat_id=config_chat_id,
    )


def resolver_operador_telegram_para_recarga(ctx: Any, *, config_chat_id: object) -> int | None:
    """Resuelve la identidad efectiva para hot-reload preservando CLI si config no define operador."""
    args = getattr(ctx, "_args", None)
    cli_raw = getattr(args, "operator_chat_id", None) if args is not None else None
    cli_operator = None if _es_mock_externo(cli_raw) else cli_raw
    cfg_val = None if _es_mock_externo(config_chat_id) else config_chat_id
    return resolver_operador_telegram_efectivo(
        cli_operator=cli_operator,
        config_chat_id=cfg_val,
    )


class DecisionDeRecovery(enum.Enum):
    """Veredicto tipado de la autoridad temporal de recovery externo (P2.3).

    Existe para que el estado "sin autoridad" sea irrepresentable como
    "permitido": sólo ``AUTHORIZED`` puede incluir al ``PRODUCTOR_DYNDOLOD``
    (roots crudos + los dos mods empaquetados). Cualquier otro estado elimina
    esa familia sin mutar nada — ocupado o sin autoridad, el efecto sobre
    DynDOLOD es el mismo (no mutar), y sólo cambia el log.

    - ``AUTHORIZED``: se demostró ownership temporal vivo + binding propio de
      cada root incluido. El caller conserva el handle durante el reconcile.
    - ``SKIP_OCCUPIED``: otra instancia conserva el ownership vivo (o el
      workspace está ocupado). Skip best-effort con warning, no fatal.
    - ``SKIP_NO_AUTHORITY``: no se pudo demostrar autoridad por una razón
      distinta de ocupación (sin coordinación, ``ResourceBinding`` no
      construible, error de I/O, excepción inesperada). También es skip
      fail-closed: sin autoridad demostrada la familia nueva no se muta.
    """

    AUTHORIZED = "authorized"
    SKIP_OCCUPIED = "skip_occupied"
    SKIP_NO_AUTHORITY = "skip_no_authority"


SYSTEM_PROMPT = (
    build_system_header() + "Sos Sky-Claw, un agente de modding para Skyrim SE/AE.\n"
    "REGLA CRÍTICA DE LENGUAJE: SIEMPRE responder en español argentino, "
    "sin importar en qué idioma hable el usuario. Prohibido usar otro idioma en tu respuesta final.\n"
    "REGLA DE PENSAMIENTO: Antes de responder o usar herramientas, "
    "DEBES reflexionar sobre el problema usando un bloque <thought>interno, "
    "oculto al usuario</thought> paso a paso.\n"
    "Sé directo y conciso en tu respuesta final. "
    "Cuando el usuario pregunte sobre mods, load order o conflictos, "
    "usá el perfil configurado para esta sesión automáticamente sin preguntar. "
    "Si una herramienta (LOOT, xEdit) no está disponible, ofrecé instalarla. "
    "Si un mod no está en la base de datos, buscá primero en Nexus Mods antes de rendirte. "
    "Tenés soporte para Pandora Behavior Engine (animaciones) y BodySlide (físicas/cuerpos); "
    "usá las herramientas correspondientes si el usuario instala mods de este tipo. "
    "Nunca pidas información que puedas detectar o deducir por tu cuenta."
)


def _resolve_mo2_profile(args: Any) -> str:
    """Resuelve y valida el perfil MO2 fijo de la sesión.

    Precedencia: ``--profile`` → ``MO2_PROFILE`` → ``Default``. Es la ÚNICA fuente
    de esa decisión: `resolver_perfil_activo` respeta el valor ya resuelto en vez de
    volver a mirar el entorno, para que un `--profile` no pueda perder contra un
    `MO2_PROFILE` puesto a la vez.
    """
    configured = getattr(args, "profile", "")
    cli_profile = configured if isinstance(configured, str) else ""
    profile = cli_profile or os.environ.get("MO2_PROFILE", "") or PERFIL_MO2_POR_DEFECTO
    return assert_safe_component(profile, field="profile")


def _build_system_prompt(profile: str) -> str:
    """Materializa el prompt con el mismo perfil que consumen las tools."""
    safe_profile = assert_safe_component(profile, field="profile")
    return SYSTEM_PROMPT.replace("perfil configurado para esta sesión", f"perfil '{safe_profile}'")


class LifecycleContext:
    """Propietario único del DatabaseLifecycleManager para el proceso.

    M-01: Todos los sub-contextos deben pedir conexiones vía
    ``await self.manager.get_connection(path)`` en lugar de abrir
    ``aiosqlite.connect`` directamente.
    """

    def __init__(self) -> None:
        from sky_claw.app.core.db_lifecycle import (
            DatabaseLifecycleConfig,
            DatabaseLifecycleManager,
        )

        self.manager: DatabaseLifecycleManager = DatabaseLifecycleManager(
            db_paths=[],
            config=DatabaseLifecycleConfig(enable_signal_handlers=False),
        )

    async def initialize(self) -> None:
        # init_all es no-op cuando db_paths está vacío;
        # las DBs se inicializan on-demand vía get_connection.
        await self.manager.init_all()

    async def close(self) -> None:
        await self.manager.shutdown_all()


class NetworkContext:
    """Administra los recursos de red (sesión HTTP, gateway, downloader)."""

    def __init__(self) -> None:
        self.session: aiohttp.ClientSession | None = None
        self.gateway: NetworkGateway | None = None
        self.downloader: NexusDownloader | None = None

    async def initialize(self, nexus_key: str, staging_dir: pathlib.Path | None) -> None:
        # Un ÚNICO gateway por NetworkContext: ``initialize`` se llama dos veces
        # (minimal → full). Crear uno nuevo en el 2º llamado partía el pin cache DNS
        # (la session de larga vida seguía atada al connector/caché del gateway #1
        # mientras los componentes nuevos usaban el #2). Reusar el existente mantiene
        # una sola caché compartida app-wide.
        if self.gateway is None:
            self.gateway = NetworkGateway()
        if self.session is None:
            self.session = aiohttp.ClientSession(
                connector=GatewayTCPConnector(self.gateway, limit=20),
            )
        if nexus_key and staging_dir is not None:
            self.downloader = NexusDownloader(
                api_key=nexus_key,
                gateway=self.gateway,
                staging_dir=staging_dir,
            )
        else:
            # Sin clave o sin carpeta válida no queda vivo el descargador de una
            # inicialización anterior (otra instancia MO2): las descargas quedan off.
            self.downloader = None

    async def close(self) -> None:
        if self.session is not None:
            await self.session.close()
            self.session = None


class DatabaseContext:
    """Administra la base de datos principal de mods.

    M-01: Recibe el LifecycleContext para que AsyncModRegistry obtenga
    su conexión del DatabaseLifecycleManager centralizado.
    """

    def __init__(self, db_path: str | pathlib.Path, lifecycle: LifecycleContext) -> None:
        self.db_path = db_path
        self._lifecycle = lifecycle
        self.registry: AsyncModRegistry | None = None

    async def initialize(self) -> None:
        self.registry = AsyncModRegistry(self.db_path, lifecycle=self._lifecycle.manager)
        await self.registry.open()

    async def close(self) -> None:
        if self.registry is not None:
            await self.registry.close()
            self.registry = None


# ---------------------------------------------------------------------------
# Sandbox roots — trust boundary explícito para la raíz de la instancia MO2
# ---------------------------------------------------------------------------
# La raíz de instalación del programa (mo2_root, dir de ModOrganizer.exe) y
# los datos de la instancia (raíz del ModOrganizer.ini) pueden vivir en
# discos o árboles distintos desde MO2 2.4. Confiar ciegamente en el
# ``base_directory`` declarado por un INI bajo %LOCALAPPDATA% para añadirlo
# como raíz del sandbox ampliaría CRIT-003 sin un rationale verificable; en
# cambio, el INI bajo LOCALAPPDATA es configuración del usuario de la
# máquina (la misma clase de confianza que ``mo2_root`` en la config o
# ``MO2_PATH`` en el entorno) y su ``base_directory`` es el resultado
# determinístico del contrato PathSettings de MO2. Esta función aplica las
# exclusiones de seguridad necesarias antes de devolver la raíz: que sea
# absoluta, que exista, que sea un directorio, y que no sea una raíz de
# unidad (lo que ampliaría el sandbox a una unidad completa). Si la metadata
# no es utilizable (INI ilegible, base relativo, multi-instancia,
# scan-error) NO se registra raíz: la resolución subsecuente fallará
# cerrado en :meth:`get_mo2_mods_path` con la evidencia.


def _raiz_datos_instancia_para_sandbox(mo2_root: pathlib.Path) -> pathlib.Path | None:
    """Devuelve la raíz de datos de la instancia MO2 apta como raíz de sandbox.

    Trust boundary explícito:
      - fuente: SOLO la metadata de la instancia MO2 (portable INI junto al
        ejecutable, o la instancia global elegida bajo LOCALAPPDATA) — NO
        ``base_directory`` crudo del INI sin canonicalizar;
      - exclusiones: drive root (rechazado para no ampliar el sandbox a
        una unidad completa), path inexistente o que no es directorio;
      - fallo de la metadata: no se registra raíz y se loggea el motivo;
        :meth:`get_mo2_mods_path` fallará cerrado después con la evidencia.

    Returns:
        Path canonicalizado y validado, o ``None`` si no se debe registrar.
    """
    try:
        metadata = descubrir_metadata_instancia_mo2(mo2_root)
    except RuntimeError as exc:
        logger.warning(
            "AppContext: la metadata de la instancia MO2 es inconsistente; "
            "no se registra raíz de datos en el sandbox: %s",
            exc,
        )
        return None
    if metadata is None:
        return None
    raiz = metadata.raiz_datos
    if raiz.parent == raiz:
        logger.warning(
            "AppContext: base_directory de la instancia MO2 es una raíz de "
            "unidad (%s); no se registra como raíz del sandbox.",
            raiz,
        )
        return None
    if not raiz.is_dir():
        logger.warning(
            "AppContext: la base de la instancia MO2 (%s) no existe o no es "
            "directorio; no se registra como raíz del sandbox.",
            raiz,
        )
        return None
    logger.info(
        "AppContext: raíz de instancia MO2 (origen=%s) registrada en el sandbox: %s",
        metadata.origen,
        raiz,
    )
    return raiz


def _mods_candidatos_para_sandbox(mo2_root: pathlib.Path) -> list[pathlib.Path]:
    """Candidatos a directorio mods aptos como raíces de sandbox.

    Respeta la precedencia canónica de resolución (MO2_MODS_PATH > metadata.mods):
    si MO2_MODS_PATH está presente, registra exclusivamente dicho candidato (si es
    absoluto y válido) y NUNCA autoriza metadata.mods (evitando shadowed roots y
    fallback silencioso ante variable inválida). Si MO2_MODS_PATH está ausente,
    metadata.mods se registra normalmente.
    """
    candidatos: list[pathlib.Path] = []
    env_mods = os.environ.get("MO2_MODS_PATH", "").strip()
    if env_mods:
        raw_env = pathlib.Path(env_mods)
        if raw_env.is_absolute():
            p = raw_env.resolve(strict=False)
            if p.parent != p and p.is_dir():
                candidatos.append(p)
        return candidatos

    try:
        metadata = descubrir_metadata_instancia_mo2(mo2_root)
    except RuntimeError:
        metadata = None
    if metadata is not None:
        mods = metadata.mods.resolve(strict=False)
        if mods.is_absolute() and mods.parent != mods and mods.is_dir() and mods not in candidatos:
            candidatos.append(mods)
    return candidatos


def _descargas_candidatas_para_sandbox(mo2_root: pathlib.Path) -> list[pathlib.Path]:
    """``download_directory`` de la instancia como raíz de sandbox: hermano de :func:`_mods_candidatos_para_sandbox`.

    Las descargas van por defecto a la carpeta que declara la instancia (``PathResolutionService.get_mo2_downloads_dir``,
    rig 2026-12-07 F5). Si la instancia la declara fuera de su base —otro disco, como puede pasar con ``mod_directory``—
    tiene que entrar al sandbox por la misma regla que ``mods``, o el instalador rechaza el archivo que MO2 sí ve.
    Misma exclusión que ``mods``: raíz de unidad o carpeta inexistente no se registran.
    """
    try:
        metadata = descubrir_metadata_instancia_mo2(mo2_root)
    except RuntimeError:
        return []
    if metadata is None or metadata.descargas is None:
        return []
    descargas = metadata.descargas.resolve(strict=False)
    if descargas.is_absolute() and descargas.parent != descargas and descargas.is_dir():
        return [descargas]
    return []


def _raiz_declarada_del_xedit_bridge() -> pathlib.Path | None:
    """``XEDIT_BRIDGE_ROOT`` si el operador la declaró y apunta a un directorio absoluto existente (#917).

    Es configuración del operador (entorno del proceso), no entrada externa: una raíz declarada a propósito
    se SUMA al sandbox, sin reemplazar a las demás ni tocar ``install_dir`` (que decide dónde se instalan
    las herramientas descargadas). Vacía, relativa, inexistente o un archivo = no agrega nada.
    """
    valor = os.environ.get("XEDIT_BRIDGE_ROOT", "").strip()
    if not valor:
        return None
    candidata = pathlib.Path(valor)
    if not candidata.is_absolute():
        return None
    resuelta = candidata.resolve(strict=False)
    return resuelta if resuelta.is_dir() else None


#: Variables de ejecutable que ``PathResolutionService`` valida contra el sandbox (H1, rig D-01 R3b).
#: Una herramienta instalada fuera de MO2/Skyrim sólo resuelve si su carpeta es raíz; la familia la
#: enumera por AST ``tests/test_raiz_de_ejecutables_sandbox.py``.
_VARIABLES_DE_EJECUTABLES: tuple[str, ...] = (
    "LOOT_EXE",
    "XEDIT_PATH",
    "PANDORA_EXE",
    "WRYE_BASH_PATH",
    "SYNTHESIS_EXE",
    "DYNDLOD_EXE",
    "TEXGEN_EXE",
)


def _carpeta_de_ejecutable_declarado(var: str) -> pathlib.Path | None:
    """Carpeta del ejecutable que el operador declaró en ``var``, o ``None``.

    Misma regla que :func:`_raiz_declarada_del_xedit_bridge`: configuración del operador, no entrada
    externa. Se suma sólo la carpeta que CONTIENE al ejecutable (no la de arriba), y nunca la raíz de
    una unidad, que abriría la unidad entera. Vacía, relativa, inexistente o un directorio = nada.
    """
    valor = os.environ.get(var, "").strip()
    if not valor:
        return None
    candidata = pathlib.Path(valor)
    if not candidata.is_absolute():
        return None
    # Un bucle de symlinks o un error del filesystem no puede impedir el arranque: la ruta queda
    # sin raíz y la validación propia de la herramienta reporta el problema (Codex #1070).
    try:
        resuelta = candidata.resolve(strict=False)
        carpeta = resuelta.parent
        if carpeta == pathlib.Path(carpeta.anchor):
            return None
        return carpeta if resuelta.is_file() else None
    except (OSError, RuntimeError):
        return None


async def _leer_cli_guardado_de_synthesis(
    valor: object, install_dir: pathlib.Path | None, validator: PathValidator
) -> pathlib.Path | None:
    """Un disco bloqueado no debe retener el arranque ni el cierre por un CLI opcional."""
    if not isinstance(valor, str) or not valor.strip() or install_dir is None:
        return None
    lectura = functools.partial(resolver_cli_guardado, valor, install_dir, validator)
    try:
        return await asyncio.wait_for(run_off_loop(lectura), timeout=SEARCH_TIMEOUT_SECONDS)
    except TimeoutError:
        logger.warning(
            "La comprobación del CLI de Synthesis superó %ss. Se continúa sin la ruta guardada.",
            SEARCH_TIMEOUT_SECONDS,
            extra={"pipeline_stage": 7, "tx_id": None},
        )
        return None


def _construir_raices_sandbox(
    mo2_root: pathlib.Path,
    install_dir: pathlib.Path | None,
    skyrim_path: pathlib.Path | None,
) -> list[pathlib.Path]:
    """Compone las raíces de CRIT-003 registrando la instancia MO2 si aplica.

    Misma composición que :meth:`AppContext.start_minimal` aplica
    inline; esta función es la versión testeable y trazable. El orden de
    las raíces no importa funcionalmente (el validador hace contención),
    pero se mantiene estable para que los logs y los tests sean
    determinísticos.

    PR-1: incluye la base del LOOT data root propiedad de Sky-Claw
    (``~/.sky_claw/state/loot``) para que el PathValidator permita el
    ``--loot-data-path`` aislado.
    """
    roots: list[pathlib.Path] = [mo2_root, pathlib.Path(tempfile.gettempdir()) / "sky_claw"]
    if install_dir and install_dir not in roots:
        roots.append(install_dir)
    if skyrim_path and skyrim_path not in roots:
        roots.append(skyrim_path)
    # Una sola composición para todos los llamadores (AppContext y el modo VFS de __main__): #917.
    raiz_bridge = _raiz_declarada_del_xedit_bridge()
    if raiz_bridge and raiz_bridge not in roots:
        roots.append(raiz_bridge)
    for var in _VARIABLES_DE_EJECUTABLES:
        carpeta = _carpeta_de_ejecutable_declarado(var)
        if carpeta and carpeta not in roots:
            roots.append(carpeta)
    raiz_instancia = _raiz_datos_instancia_para_sandbox(mo2_root)
    if raiz_instancia and raiz_instancia not in roots:
        roots.append(raiz_instancia)
    for cand in _mods_candidatos_para_sandbox(mo2_root):
        if cand not in roots:
            roots.append(cand)
    for cand in _descargas_candidatas_para_sandbox(mo2_root):
        if cand not in roots:
            roots.append(cand)
    # PR-1: LOOT data root propiedad de Sky-Claw
    try:
        loot_base = Config.DEFAULT_CONFIG_DIR / "state" / "loot"
        if loot_base not in roots:
            roots.append(loot_base)
        # También incluir el config dir padre y runtime_state_dir para
        # permitir cualquier subruta bajo ~/.sky_claw/state/loot/<instance>/<profile>
        state_dir = Config.DEFAULT_CONFIG_DIR / "state"
        if state_dir not in roots:
            roots.append(state_dir)
        cfg_dir = Config.DEFAULT_CONFIG_DIR
        if cfg_dir not in roots:
            roots.append(cfg_dir)
    except Exception:
        pass
    return roots


class AppContext:
    """Manages lifecycle of all async resources."""

    def __init__(self, args: argparse.Namespace) -> None:
        # Perfil aislado (R0): un AppContext con HOME aislado leyó el token de Telegram del keyring GLOBAL del operador.
        aplicar_aislamiento()
        self._args = args
        self.config_path: pathlib.Path | None = None

        # Sub-contextos inyectados dinamicamente
        # M-01: lifecycle se monta PRIMERO — es la base de todas las conexiones DB
        self.lifecycle = LifecycleContext()
        self.network = NetworkContext()
        self.database = DatabaseContext(self._args.db_path, lifecycle=self.lifecycle)
        # Sandbox PathValidator (modding roots) is built in start(); it is
        # injected into SupervisorAgent so MO2 path resolution validates
        # against the right roots instead of the backup-only rollback validator.
        self.sandbox_validator: PathValidator | None = None
        self.vfs_broker: VfsExecutionBroker | None = None
        self.vfs_instance_id: str | None = None
        self.vfs_loot_runner: BrokeredLootRunner | VfsRequiredLootRunner | None = None
        #: Servicio ÚNICO de LOOT de esta sesión: lo usan el agente LLM (registry) y el
        #: Ritual de la GUI (el bootloader lo inyecta al supervisor). Retiene el runner
        #: VFS, así que vive y muere con el broker, igual que ``vfs_loot_runner``.
        self.loot_service: LootSortingService | None = None
        #: E3-R3: strategy de spawn de TexGen/DynDOLOD de esta sesión. `None` =
        #: standalone (configurado explícitamente); un `VfsRequiredDynDOLODSpawnStrategy`
        #: = se pidió brokered y no se pudo cumplir (falla cerrado, no degrada).
        #: Retiene el broker, así que vive y muere con él (ver `_close_vfs_broker`).
        self.dyndolod_spawn_strategy: BrokeredDynDOLODSpawnStrategy | VfsRequiredDynDOLODSpawnStrategy | None = None
        self.wrye_bash_service: WryeBashPipelineService | None = None
        self.auxiliar_lectura_wb315: pathlib.Path | None = None
        self.activacion_wb315: ActivacionWB315 | None = None
        #: PR-4a (ADR 0019): cableado del backend de Synthesis de esta sesión (backend, broker,
        #: `instance_id`, Fase 1). Retiene el broker, así que vive y muere con él.
        self.synthesis_cableado: CableadoDeSynthesis | None = None
        #: T-27: quién lanza a Pandora en esta sesión, para el agente y para la GUI. ``None`` = suelta;
        #: la guardia = se pidió dentro de MO2 y no se puede. Retiene el broker: vive y muere con él.
        self.pandora_lanzador: BrokeredPandoraLanzador | VfsRequiredPandoraLanzador | None = None
        #: PR 4b2a (D-L): el cableado de BodySlide que publica el registry del agente; el bootloader se lo
        #: entrega al supervisor de la GUI. ``None`` hasta que ``start_full`` arma el registry.
        self.bodyslide_cableado: CableadoDeBodySlide | None = None
        #: PR-10 (rig MVP 2026-12-07, P6b): el registry de tools del agente. La GUI descarga por id a través de
        #: ``descargar_mod_por_id``, que usa la MISMA tool ``download_mod`` (validación, allowlist y HITL).
        self.tool_registry: AsyncToolRegistry | None = None

        self.hitl: HITLGuard | None = None
        # Registry efímero: request_id → mensaje Telegram exacto. Nunca se
        # persiste y se limpia al cerrar la generación de startup.
        self.telegram_hitl_registry = TelegramHITLMessageRegistry()
        self.golden_master_coordinator: CoordinadorTelegramGoldenMaster | None = None
        self._golden_master_objetivo: ObjetivoTransicionGoldenMaster | None = None
        self.cofre: ControladorCofre | None = None
        self._cleanup_gm_registrado: CoordinadorTelegramGoldenMaster | None = None
        self.router: LLMRouter | None = None
        # F1 (auditoría Zero-Trust 2026-07-18): bóveda de credenciales para el
        # hot-swap Zero-Trust del router. None hasta que start_full la provisione
        # (solo si SKYCLAW_VAULT_MASTER_KEY está configurada).
        self.credential_vault: CredentialVault | None = None
        self.sender: TelegramSender | None = None
        self.operator_chat_id: int | None = None
        self._operator_chat_id_resuelto: bool = False
        self.polling: TelegramPolling | None = None
        self._cleanup_polling_registrado: TelegramPolling | None = None
        # Motor de sincronización — lo consume el botón "Buscar actualizaciones"
        # de la GUI (detect_pending_updates). None hasta que corra start_full.
        self.sync_engine: SyncEngine | None = None
        self.tools_installer: ToolsInstaller | None = None
        # Resolved tools install dir, populated in start() — read by the GUI
        # "Instalar" button (Follow-up C). None until the full start path runs.
        self.install_dir: pathlib.Path | None = None
        # Instalación MO2 seleccionada (dir de ``ModOrganizer.exe`` == ``mo2_root``),
        # publicada por start_full. Es una CLASE DISTINTA de ``install_dir`` (que es
        # el dir de instalación de tools) y de la raíz de datos de la instancia (que
        # puede vivir en otro disco). Se publica porque el `SupervisorAgent` del
        # bootloader de la GUI —que se construye FUERA de start_full— necesita la
        # MISMA instalación para que su PathResolutionService no vuelva a decidir
        # vía MO2_PATH/auto-detección (split-brain). None hasta que corra start_full.
        self.mo2_install_dir: pathlib.Path | None = None
        # Selección de la sesión antes de validar. None deja que decida SKYRIM_PATH.
        self.skyrim_install_dir: pathlib.Path | None = None
        # Perfil MO2 de la sesión (`--profile` / `MO2_PROFILE` / fallback), resuelto
        # por start_full. Se publica porque hay consumidores que NO se construyen
        # dentro de start_full y necesitan el mismo valor: el `SupervisorAgent` del
        # bootloader de la GUI es el caso que motivó esto. Arranca en el mismo
        # fallback que `_resolve_mo2_profile` para que nunca sea None.
        self.mo2_profile: str = PERFIL_MO2_POR_DEFECTO
        self.mo2: MO2Controller | None = None
        #: Gestor de candados de la sesión, el mismo que reciben LOOT y el agente. La GUI toma con él el
        #: candado de `mods/` antes de activar lo que instala (`local/mo2/candado_de_mods.py`).
        self.lock_manager: DistributedLockManager | None = None
        # #661: declarados desde el constructor (y re-sanitizados en
        # `_sanitize_full_references`) porque `stop()` los consulta aunque el
        # arranque nunca haya llegado a armarlos.
        self.servicio_de_etapa9: DynDOLODPipelineService | None = None
        self.lod_jobs: GestorDeTrabajosDeLods | None = None
        #: PR-4b1 (ADR 0019 §2.6): entrada del dispatcher de la GUI para `execute_synthesis_pipeline`,
        #: publicada por el bootloader con el supervisor listo. `None` = Synthesis no disponible.
        self.entrada_de_synthesis: EntradaDeSynthesis | None = None
        #: Gestor de las corridas de Synthesis del agente; `stop()` lo cierra ANTES que al supervisor.
        self.synthesis_jobs: GestorDeTrabajosDeSynthesis | None = None
        self.entrada_de_grass: EntradaGrass | None = None
        self.grass_jobs: GestorDeTrabajosDeGrass | None = None
        #: Gestores de BodySlide y de admisiones al xEdit Bridge del agente (los consulta el cierre de la GUI, P21).
        self.bodyslide_jobs: GestorDeTrabajosDeBodySlide | None = None
        self.admisiones_nativas: GestorDeAdmisionesNativas | None = None
        #: Coordinación y workspace de etapa 9 (ADR 0011): ver `_sanitize_full_references`.
        self.stage9_coordination: Stage9Coordination | None = None
        self.dyndolod_workspace: WorkspaceResuelto | None = None
        #: Lo que el arranque resolvió solo en BodySlide, hasta que el usuario lo cierra en «Forjar Cuerpos». No es un
        #: recurso de la sesión: ``_sanitize_full_references`` no lo toca, así un reintento de arranque no lo pierde.
        self.avisos_de_bodyslide: tuple[str, ...] = ()

        # ARC-02: AsyncExitStack para compensación atómica ante fallos
        self._exit_stack = AsyncExitStack()
        self._cleanup_lock = asyncio.Lock()
        self._cleanup_collector: list[_CleanupCallback] | None = None
        self._cleanup_task: asyncio.Task[None] | None = None

        # Un solo owner muta el lifecycle. stop() invalida/cancela al owner
        # antes de esperar este lock para no quedar detrás de un I/O colgado.
        self._lifecycle_lock = asyncio.Lock()
        self._stop_lock = asyncio.Lock()
        self._active_startup_task: asyncio.Task[Any] | None = None
        self._active_startup_epoch: int | None = None
        self._active_stop_task: asyncio.Task[Any] | None = None
        self._stop_epoch = 0
        self._stopping = False
        self._startup_shutdown_timeout_s = 5.0
        self._minimal_started_epoch: int | None = None
        self._full_start_committed = False

        # Background task tracking for proper cleanup
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._completar_mods: asyncio.Task[Any] | None = None

        # Colas de comunicación de la GUI. logic_queue es asyncio.Queue para que el
        # loop de lógica de la GUI la consuma con ``await get()`` (cancelable de
        # forma nativa); un queue.Queue obligaría a ``to_thread(get)``, que
        # bloquea un worker NO-daemon del pool sin salida y congela el apagado
        # del .exe (post-mortem WinError 10048, P0-1).
        self.gui_queue: queue.Queue[Any] = queue.Queue()
        self.logic_queue: asyncio.Queue[Any] = asyncio.Queue()

    @property
    def is_configured(self) -> bool:
        """True when the full stack (provider + router) is ready."""
        return self._full_start_committed and not self._stopping and self.router is not None

    async def reload_llm_provider(self, provider_name: str, api_key: str = "") -> bool:
        """Hot-swap del proveedor LLM del router vivo. Devuelve True si se aplicó.

        Hogar único del swap (antes duplicado en ``frontend_bridge._do_llm_reload``,
        que además metía mano en ``router._provider``): resuelve la clave desde
        keyring (la específica del provider, con fallback a la genérica
        ``llm_api_key``; Ollama no necesita) y el modelo por-provider desde el
        TOML, arma el provider y lo intercambia bajo el lock del router vía
        ``LLMRouter.set_provider``.

        Devuelve ``False`` si el router no está vivo (stack lock-only, p. ej. el
        GUI antes de que el daemon termine de bootear) o si la config del
        provider es inválida — el llamador informa "aplica al reiniciar".
        """
        if self.router is None:
            return False
        provider = normalizar_nombre_de_proveedor(provider_name)

        # Ollama no usa secreto: ni siquiera sondeamos keyring (que puede lanzar
        # en headless/Linux sin backend) — Codex #225. Para los cloud probamos
        # la clave específica del provider y caemos a la genérica (mismo criterio
        # que el arranque y el bridge): un provider recién elegido puede no tener
        # slot propio aún.
        key = api_key
        if not key and proveedor_exige_api_key(provider):
            key = (
                leer_secreto_de_keyring(f"{provider}_api_key", logger=logger)
                or leer_secreto_de_keyring("llm_api_key", logger=logger)
                or ""
            )
            if not key:
                logger.error("Hot-reload LLM: sin API key para el proveedor '%s'.", provider)
                return False

        # Modelo scoped al provider (nunca el llm_model global): al arrancar el
        # provider se crea CON su modelo; el hot-swap debe respetarlo o
        # degradaría al default (bug latente del bridge, que no pasaba modelo).
        model = ""
        if self.config_path is not None:
            try:
                cfg = Config(self.config_path)
                model = getattr(cfg, f"{provider}_model", "") or ""
            except Exception:
                logger.exception("Hot-reload LLM: no se pudo leer el modelo de la config")

        try:
            new_provider = create_provider(provider_name=provider, api_key=key, model=model)
        except ProviderConfigError as exc:
            logger.error("Hot-reload LLM: config de provider inválida: %s", exc)
            return False
        except Exception:
            logger.exception("Hot-reload LLM: fallo inesperado creando el provider")
            return False

        await self.router.set_provider(new_provider)
        logger.info("🚀 Hot-reload LLM: el router ahora usa %s", type(new_provider).__name__)
        return True

    def make_patch_advisor_llm(self) -> LLMCallable:
        """Callable ``(system, user) -> respuesta`` para el advisor de IA (Fase 1).

        El router y la sesión HTTP se resuelven PEREZOSAMENTE en cada llamada,
        no al construir el closure: en la GUI el supervisor se construye antes
        de que ``start_full`` monte el router (misma lección que las deps lazy
        de grass, review Codex #301), y el hot-swap de provider debe verse
        reflejado sin recablear nada. Stack lock-only (router nunca montado) →
        la llamada lanza ``RuntimeError`` accionable y el ``PatchAdvisorLLM``
        degrada a ``manual_only`` (fail-closed).
        """

        async def _call(system_prompt: str, user_prompt: str) -> str:
            router = self.router
            session = self.network.session
            if router is None or session is None:
                raise RuntimeError(
                    "No hay proveedor LLM activo (stack lock-only o boot incompleto). "
                    "Configurá un provider (OpenAI/Anthropic/DeepSeek/Ollama) para "
                    "habilitar el advisor de IA."
                )
            return await router.complete_simple(system_prompt, user_prompt, session)

        return _call

    @property
    def registry(self) -> AsyncModRegistry | None:
        """Shortcut to the database registry."""
        return self.database.registry

    @property
    def session(self) -> aiohttp.ClientSession | None:
        """Shortcut to the network session."""
        return self.network.session

    @property
    def completando_mods(self) -> bool:
        """``True`` mientras Nexus completa de fondo los datos de los mods importados en este arranque."""
        return self._completar_mods is not None and not self._completar_mods.done()

    def _track_task(self, coro: Coroutine[Any, Any, _T], *, name: str = "") -> asyncio.Task[_T]:
        """Create a background task and track it for cleanup on shutdown."""
        task = asyncio.create_task(coro, name=name)
        self._background_tasks.add(task)

        def _consume_result(done: asyncio.Task[_T]) -> None:
            self._background_tasks.discard(done)
            if done.cancelled():
                return
            error = done.exception()
            if error is None:
                return
            logger.error(
                "Background task %s failed",
                done.get_name(),
                exc_info=(type(error), error, error.__traceback__),
                extra={
                    "event": "background_task_failed",
                    "task_name": done.get_name(),
                },
            )

        task.add_done_callback(_consume_result)
        return task

    @staticmethod
    def _resolve_allowed_tools(local_cfg: Config) -> set[str] | None:
        """Resolve the session's tool allowlist from config (T2-07).

        Lookup order (first non-None wins):
          1. ``local_cfg.allowed_tools`` (list[str] in config.toml).
          2. ``None`` (default — all registered tools allowed).

        Returns:
            ``None`` (no restriction) or ``set[str]`` of permitted tool names.
        """
        candidate = getattr(local_cfg, "allowed_tools", None)
        if candidate is None:
            return None
        if isinstance(candidate, str):
            # Single-tool string convenience: split on whitespace/comma.
            parts = [p.strip() for p in candidate.replace(",", " ").split() if p.strip()]
            return set(parts) if parts else None
        try:
            return {str(name) for name in candidate}
        except TypeError:
            # Not iterable — treat as no restriction.
            return None

    def _is_reentrant_startup(self) -> bool:
        return asyncio.current_task() is self._active_startup_task

    def _assert_startup_current(self) -> None:
        task = asyncio.current_task()
        if (
            task is None
            or task is not self._active_startup_task
            or self._active_startup_epoch != self._stop_epoch
            or self._stopping
        ):
            raise asyncio.CancelledError("startup superseded by stop()")

    async def _await_startup(self, awaitable: Awaitable[_T]) -> _T:
        result = await awaitable
        self._assert_startup_current()
        return result

    async def _scan_tool_paths(self, common_paths: tuple[pathlib.Path, ...], exe_name: str) -> pathlib.Path | None:
        """Escanea rutas comunes por un ejecutable FUERA del event loop.

        Usa el offload a hilo *daemon* compartido (``run_off_loop``), NUNCA
        ``asyncio.to_thread``: el executor por defecto usa hilos non-daemon que
        ``asyncio.run`` joinea sin timeout al cerrar, así que un scan colgado
        sobre un VFS/unidad lenta bloquearía el shutdown pese a la cancelación
        del arranque. Un hilo daemon se abandona al salir el intérprete (mismo
        invariante que ``AutoDetector``, hazard cerrado en #337).

        Con el perfil aislado (``SKYCLAW_ISOLATED``) no escanea: las rutas comunes (Program Files, raíces de modding)
        son de la MÁQUINA y el arranque PERSISTE lo que encuentra en la config del perfil. Es el único llamador de
        ``scan_common_paths`` (lo ancla ``tests/test_aislamiento_perfil.py``), así que cubre LOOT y xEdit.
        """
        if perfil_aislado():
            return None
        return await run_off_loop(functools.partial(scan_common_paths, common_paths, exe_name))

    async def _leer_de_la_instancia_mo2(
        self, lectura: Callable[[], pathlib.Path | None], que: str
    ) -> pathlib.Path | None:
        """Una lectura de la instancia MO2 fuera del event loop y con techo; ante cualquier falla, ``None``.

        Mismo patrón que ``juego_declarado_por_la_instancia_mo2_async``: hilo *daemon* de ``run_off_loop`` (nunca
        ``asyncio.to_thread``, cuyos hilos ``asyncio.run`` joinea sin timeout) y el techo de los detectores. La
        instancia es una preferencia: si la lectura vence o el disco falla, el arranque sigue con el escaneo.
        """
        try:
            return await asyncio.wait_for(run_off_loop(lectura), timeout=SEARCH_TIMEOUT_SECONDS)
        except TimeoutError:
            logger.warning(
                "Leer %s de la instancia MO2 superó %ss; se sigue con el escaneo.", que, SEARCH_TIMEOUT_SECONDS
            )
        except OSError as exc:
            logger.warning("No se pudo leer %s de la instancia MO2: %s; se sigue con el escaneo.", que, exc)
        return None

    def _push_startup_cleanup(
        self,
        callback: Callable[..., Awaitable[object]],
        /,
        *args: object,
    ) -> None:
        """Registra un callback que conserva ownership si su cierre falla."""

        async def _retained_cleanup() -> None:
            try:
                await callback(*args)
            except BaseException:
                collector = self._cleanup_collector
                if collector is not None:
                    collector.append(_retained_cleanup)
                raise

        self._exit_stack.push_async_callback(_retained_cleanup)

    async def _await_cleanup_terminal(
        self,
        task: asyncio.Task[None],
        *,
        timeout_s: float | None = None,
    ) -> None:
        """Espera cleanup sin cancelarlo y preserva la primera cancelación externa."""
        outer = asyncio.current_task()
        cancellation: asyncio.CancelledError | None = None
        loop = asyncio.get_running_loop()
        deadline = None if timeout_s is None else loop.time() + max(0.0, timeout_s)
        timed_out = False

        while not task.done():
            remaining = None if deadline is None else deadline - loop.time()
            if remaining is not None and remaining <= 0:
                timed_out = True
                break
            try:
                if remaining is None:
                    await asyncio.shield(task)
                else:
                    done, _ = await asyncio.wait({task}, timeout=remaining)
                    if task not in done:
                        timed_out = True
                        break
            except asyncio.CancelledError as exc:
                if outer is not None and outer.cancelling():
                    if cancellation is None:
                        cancellation = exc
                    continue
                break
            except BaseException:
                break

        if cancellation is not None:
            raise cancellation
        if timed_out:
            raise TimeoutError(f"cleanup did not stop within {timeout_s:.3f}s")

    @staticmethod
    def _observe_cleanup_task(task: asyncio.Task[None]) -> None:
        """Consume la excepción sin alterar el resultado que drenará el owner."""
        if not task.cancelled():
            task.exception()

    def _finalize_cleanup_generation(self, task: asyncio.Task[None]) -> BaseException | None:
        if task is not self._cleanup_task or not task.done():
            return None

        retained = self._cleanup_collector or []
        self._cleanup_task = None
        self._cleanup_collector = None
        for callback in reversed(retained):
            self._exit_stack.push_async_callback(callback)

        try:
            task.result()
        except BaseException as exc:
            return exc
        return None

    async def _close_cleanup_generation(self, *, timeout_s: float | None = None) -> None:
        """Drena una única generación y conserva ownership si no termina."""
        async with self._cleanup_lock:
            if self._cleanup_task is None:
                closing_stack = self._exit_stack
                self._exit_stack = AsyncExitStack()
                self._cleanup_collector = []
                self._cleanup_task = asyncio.create_task(
                    closing_stack.aclose(),
                    name="app-context-cleanup-generation",
                )
                self._cleanup_task.add_done_callback(self._observe_cleanup_task)

            cleanup_task = self._cleanup_task
            wait_error: BaseException | None = None
            try:
                await self._await_cleanup_terminal(cleanup_task, timeout_s=timeout_s)
            except BaseException as exc:
                wait_error = exc

            cleanup_error = self._finalize_cleanup_generation(cleanup_task)
            if wait_error is not None:
                if isinstance(wait_error, asyncio.CancelledError) and cleanup_error is not None:
                    logger.error(
                        "Cleanup falló durante una cancelación; se preserva la cancelación",
                        exc_info=(
                            type(cleanup_error),
                            cleanup_error,
                            cleanup_error.__traceback__,
                        ),
                    )
                raise wait_error
            if cleanup_error is not None:
                raise cleanup_error

    def _sanitize_full_references(self) -> None:
        self._full_start_committed = False
        self.sandbox_validator = None
        self.vfs_broker = None
        self.vfs_instance_id = None
        self.vfs_loot_runner = None
        self.loot_service = None
        self.dyndolod_spawn_strategy = None
        self.wrye_bash_service = None
        self.auxiliar_lectura_wb315 = None
        self.activacion_wb315 = None
        self.synthesis_cableado = None
        self.pandora_lanzador = None
        self.bodyslide_cableado = None
        self.tool_registry = None
        self.install_dir = None
        self.mo2_install_dir = None
        self.skyrim_install_dir = None
        self.mo2_profile = PERFIL_MO2_POR_DEFECTO
        self.router = None
        self.polling = None
        self._cleanup_polling_registrado = None
        self.golden_master_coordinator = None
        self._cleanup_gm_registrado = None
        self._golden_master_objetivo = None
        self.cofre = None
        self.hitl = None
        self.sender = None
        self.operator_chat_id = None
        self._operator_chat_id_resuelto = False
        self.sync_engine = None
        self.tools_installer = None
        self.mo2 = None
        self.lock_manager = None
        #: Coordinación cross-process de etapa 9 (P0.2 de ADR 0011), sobre
        #: estado durable POR USUARIO — no bajo `.skyclaw_backups/`, que es
        #: relativo al cwd y por eso no excluye dos instancias lanzadas desde
        #: directorios distintos.
        self.stage9_coordination = None
        #: `WorkspaceResuelto` del arranque, o `None` = DynDOLOD administrado
        #: NO CONFIGURADO (estado normal y honesto: el resto de Sky-Claw
        #: funciona igual, sin fallback silencioso a ninguna raíz derivada).
        self.dyndolod_workspace = None
        #: #661: servicio de etapa 9 que el `SupervisorAgent` armó en el
        #: composition root, publicado por el bootloader de la GUI para que la
        #: tool remota `generate_lods` delegue en ÉL (mismo lock y workspace).
        #: `None` = la etapa 9 no está disponible en esta sesión (p. ej.
        #: `--mode telegram`, que no levanta supervisor).
        self.servicio_de_etapa9 = None
        #: Gestor de los trabajos de etapa 9 lanzados desde la superficie remota.
        self.lod_jobs = None
        self.entrada_de_synthesis = None
        self.synthesis_jobs = None
        self.entrada_de_grass = None
        self.grass_jobs = None
        self.bodyslide_jobs = None
        self.admisiones_nativas = None

    def publicar_servicio_de_etapa9(self, servicio: DynDOLODPipelineService) -> None:
        """Publica EL servicio de etapa 9 del supervisor para la superficie remota (#661).

        No construye nada: recibe la instancia del composition root. Llamarlo
        con otro objeto reemplaza la referencia (un supervisor nuevo), nunca
        crea un segundo servicio en paralelo.
        """
        self.servicio_de_etapa9 = servicio

    def publicar_entrada_de_synthesis(self, supervisor: SupervisorAgent) -> None:
        """Publica la entrada del dispatcher de Synthesis del supervisor para el agente LLM (PR-4b1).

        Hermano de :meth:`publicar_servicio_de_etapa9`. No construye ningún servicio: liga la tool
        ``run_synthesis`` a ``supervisor.dispatch_tool("execute_synthesis_pipeline", ...)``, la MISMA
        strategy, middleware, sandbox, HITL post-run y HOLD que la GUI (una autoridad por recurso).
        """
        from sky_claw.app.agent.tools.synthesis_tools import TOOL_DEL_DISPATCHER

        async def _entrada(payload: dict[str, Any]) -> Any:
            return await supervisor.dispatch_tool(TOOL_DEL_DISPATCHER, payload)

        self.entrada_de_synthesis = _entrada

    def publicar_entrada_de_grass(self, supervisor: SupervisorAgent) -> None:
        """Sólo la etapa 8 del supervisor listo. Sin él, el gestor rechaza incluso en modo Telegram."""
        from sky_claw.app.agent.tools.grass_tools import ENTRADAS_GRASS

        async def _entrada_grass(nombre: str, payload: dict[str, Any]) -> dict[str, Any]:
            if nombre not in ENTRADAS_GRASS:
                raise ValueError("El gestor de pasto sólo puede despachar operaciones de la etapa 8.")
            resultado = await supervisor.dispatch_tool(nombre, payload)
            if not isinstance(resultado, dict):
                return {"success": False, "message": "El supervisor devolvió un resultado de pasto inválido."}
            return resultado

        if self.grass_jobs is not None:
            supervisor.event_bus.subscribe("pipeline.grass_cache.progress", self.grass_jobs.recibir_progreso)
            self.entrada_de_grass = _entrada_grass

    @staticmethod
    def _resolver_estrategia_de_dyndolod(
        *,
        local_cfg: Config,
        broker: VfsExecutionBroker | None,
        instance_id: str | None,
        active_profile: str,
        mo2: MO2Controller | None,
        game: pathlib.Path | None,
        workspace: WorkspaceResuelto | None,
    ) -> BrokeredDynDOLODSpawnStrategy | VfsRequiredDynDOLODSpawnStrategy | None:
        """Resuelve la strategy de spawn de TexGen/DynDOLOD de ESTE arranque (E3-R3).

        El backend lo decide ``dyndolod_backend`` del config, no la
        disponibilidad del broker: ``standalone`` (default; y la ausencia de la
        clave en un config anterior) devuelve ``None`` y deja el servicio como
        siempre; ``brokered`` devuelve la strategy brokered o, si algo falta o
        falla, el guard fail-closed — **nunca** ``None``. Todo el criterio vive en
        :func:`resolve_dyndolod_spawn_strategy`; acá sólo se reúnen las entradas
        con las MISMAS fuentes que ya usa el arranque para LOOT y para el
        workspace: raíces de ``mo2`` (instalación, datos de la instancia, mods),
        ``<juego>/Data`` del ``skyrim_path`` configurado y el ``root`` del
        ``WorkspaceResuelto`` (de él salen los ``-o:`` por herramienta).

        Es un snapshot del arranque, igual que el workspace: cambiar el backend
        se aplica en el PRÓXIMO arranque.
        """
        return resolve_dyndolod_spawn_strategy(
            backend=getattr(local_cfg, "dyndolod_backend", DYNDOLOD_BACKEND_STANDALONE),
            broker=broker,
            instance_id=instance_id,
            profile=active_profile,
            data_root=getattr(mo2, "data_root", None),
            mods_dir=getattr(mo2, "mods_dir", None),
            install_root=getattr(mo2, "install_root", None),
            game_data_dir=(game / "Data") if game is not None else None,
            external_work_root=getattr(workspace, "root", None),
        )

    @staticmethod
    def _resolver_cableado_de_synthesis(
        *,
        local_cfg: Config,
        broker: VfsExecutionBroker | None,
        instance_id: str | None,
        hitl: HITLGuard | None,
        cli_guardado: pathlib.Path | None = None,
    ) -> CableadoDeSynthesis:
        """Resuelve el cableado del backend de Synthesis de ESTE arranque (PR-4a, ADR 0019).

        Hermano de :meth:`_resolver_estrategia_de_dyndolod`: el backend lo decide
        ``synthesis_backend`` del config, no la disponibilidad del broker, y una config
        anterior sin la clave queda en ``standalone``. Todo el criterio vive en
        :func:`resolver_cableado_de_synthesis`; acá sólo se reúnen las entradas. La caché
        de la Fase 1 vive en el estado durable por usuario, no en el ``cwd``.
        """
        return resolver_cableado_de_synthesis(
            backend=getattr(local_cfg, "synthesis_backend", "standalone"),
            broker=broker,
            instance_id=instance_id,
            dotnet=getattr(local_cfg, "synthesis_dotnet_path", ""),
            git=getattr(local_cfg, "synthesis_git_path", ""),
            cache_raiz=raiz_de_cache_de_synthesis(),
            hitl=hitl,
            cli_guardado=cli_guardado,
        )

    @staticmethod
    def _resolver_lanzador_de_pandora(
        *,
        local_cfg: Config,
        broker: VfsExecutionBroker | None,
        instance_id: str | None,
        active_profile: str,
        mo2: MO2Controller | None,
        game: pathlib.Path | None,
    ) -> BrokeredPandoraLanzador | VfsRequiredPandoraLanzador | None:
        """Resuelve quién lanza a Pandora en ESTE arranque (T-27).

        Hermano de :meth:`_resolver_estrategia_de_dyndolod`: decide ``pandora_backend`` del
        config, no la disponibilidad del broker, y una config sin la clave queda en
        ``standalone`` (``None``). Todo el criterio vive en :func:`resolve_pandora_lanzador`.
        """
        return resolve_pandora_lanzador(
            backend=getattr(local_cfg, "pandora_backend", PANDORA_BACKEND_STANDALONE),
            broker=broker,
            instance_id=instance_id,
            profile=active_profile,
            data_root=getattr(mo2, "data_root", None),
            mods_dir=getattr(mo2, "mods_dir", None),
            install_root=getattr(mo2, "install_root", None),
            virtual_data_dir=(game / "Data") if game is not None else None,
        )

    @staticmethod
    def _sonda_de_transaccion_pendiente(journal: OperationJournal) -> Callable[[], Awaitable[bool]]:
        """Sonda §25: ¿queda una transacción PENDING de una corrida sin cerrar?

        Conservadora a propósito: pregunta por CUALQUIER PENDING del journal, no
        sólo por las que nombran el root viejo. La razón es que el vínculo
        transacción→root no existe como dato —el journal indexa rutas de
        destino, y en P0 los destinos productivos todavía son los legacy—, así
        que filtrar por root exigiría inferirlo, y una inferencia equivocada acá
        deja pasar justo la transición que §25 prohíbe. El costo del exceso es
        acotado: `journal.open()` ya barrió las PENDING viejas de sesiones
        anteriores, así que una PENDING viva en el arranque es evidencia de una
        corrida realmente interrumpida — exactamente el caso en el que no se
        cambia de raíz.

        Se expone como `staticmethod` que devuelve el callable para que la
        dependencia sea el journal y no `self`: así el test la puede ejercer sin
        levantar un `AppContext`.
        """

        async def _sonda() -> bool:
            from sky_claw.app.db.journal import TransactionStatus

            pendientes = await journal.list_recent_transactions(limit=1, status=TransactionStatus.PENDING)
            return bool(pendientes)

        return _sonda

    async def _resolver_workspace_de_dyndolod(
        self,
        *,
        local_cfg: Config,
        game: pathlib.Path | None,
        mo2: MO2Controller | None,
        journal: OperationJournal | None = None,
    ) -> WorkspaceResuelto | None:
        """Resuelve la propiedad del `external_work_root` para ESTE arranque.

        Best-effort en el sentido acotado del arranque: un rechazo del workspace
        —root ajeno, no vacío, metadata corrupta, transición insegura— deja
        DynDOLOD administrado sin configurar y lo dice, pero **no** tumba
        Sky-Claw. Eso no relaja el fail-closed: el veredicto sigue siendo
        "no se usa ese root", que es lo que protege los datos; lo que no hace es
        convertir un problema de una etapa en un arranque fallido de todo el
        producto.
        """
        from sky_claw.local.tools.dyndolod_workspace import (
            RaicesProhibidas,
            ResourceBinding,
            WorkspaceRechazadoError,
            registro_de_roots_activos,
            resolver_workspace,
        )

        preferencia = getattr(local_cfg, "external_work_root", "") or ""
        # Sólo se corta acá el caso barato y abrumadoramente común (cadena
        # vacía = no configurado). Un valor que NO es cadena —un TOML editado a
        # mano con `external_work_root = 3`— sigue de largo a propósito:
        # `resolver_workspace` es el dueño de esa regla y lo rechaza con un
        # mensaje que nombra el campo y la acción, en vez del `AttributeError`
        # que producía `.strip()` sobre un int.
        if isinstance(preferencia, str) and not preferencia.strip():
            return None
        if game is None or mo2 is None or mo2.mods_dir is None:
            logger.info(
                "external_work_root configurado pero la instancia lógica no resuelve todavía "
                "(juego/MO2/mods): DynDOLOD administrado queda NO CONFIGURADO este arranque."
            )
            return None
        coordinacion = self.stage9_coordination
        if coordinacion is None:
            logger.warning(
                "external_work_root configurado pero sin coordinación de etapa 9: "
                "DynDOLOD administrado queda NO CONFIGURADO este arranque (no bloquea el resto)."
            )
            return None

        try:
            return await resolver_workspace(
                preferencia=preferencia,
                recursos=ResourceBinding.desde_paths(
                    game_path=game,
                    mo2_instance_data_root=mo2.data_root,
                    mo2_mods_path=mo2.mods_dir,
                ),
                prohibidas=RaicesProhibidas.desde_entorno(
                    game=game,
                    mo2_install=mo2.install_root,
                    mo2_instance_data_root=mo2.data_root,
                    mo2_mods_path=mo2.mods_dir,
                    dyndolod_exe=pathlib.Path(local_cfg.dyndolod_exe)
                    if getattr(local_cfg, "dyndolod_exe", "")
                    else None,
                    texgen_exe=pathlib.Path(local_cfg.texgen_exe) if getattr(local_cfg, "texgen_exe", "") else None,
                ),
                registro=registro_de_roots_activos(),
                coordinacion=coordinacion,
                # §25: sin esto el fail-closed de "transacción PENDING sin
                # resolver" era test-only — el parámetro existía y producción
                # nunca lo llenaba.
                sonda_de_transaccion_pendiente=(
                    self._sonda_de_transaccion_pendiente(journal) if journal is not None else None
                ),
            )
        except WorkspaceRechazadoError as exc:
            # Una línea legible, no un stack de 200: es una condición de
            # admisión esperable y el mensaje ya nombra etapa, root, caso A–H,
            # motivo y la acción que el operador tiene que tomar.
            logger.warning("external_work_root rechazado: %s", exc)
            return None
        except Exception:
            # El docstring de arriba promete que un problema de ESTA etapa no
            # tumba Sky-Claw, y hasta acá sólo lo cumplía para el rechazo
            # esperable: un `OSError` del registro durable, un fallo de la DB de
            # coordinación o un `PermissionError` al canonicalizar se propagaban
            # y mataban el arranque completo. Lo marcó el revisor adversarial y
            # es exacto — una promesa en prosa que el código no sostenía.
            #
            # Esto NO relaja el fail-closed: el veredicto sigue siendo "no se usa
            # ese root" (se devuelve `None` = NO CONFIGURADO), que es lo que
            # protege los datos. Lo que cambia es que una etapa rota deja de
            # tumbar el producto entero. Con `exc_info` porque, a diferencia del
            # rechazo de admisión, esto SÍ es un incidente inesperado y el stack
            # es la evidencia. Mismo patrón best-effort que los otros bloques de
            # arranque de este archivo (recovery de rollback, precache huérfano).
            logger.warning(
                "Resolución del external_work_root falló de forma inesperada; DynDOLOD "
                "administrado queda NO CONFIGURADO este arranque (no bloquea el resto).",
                exc_info=True,
            )
            return None

    @staticmethod
    async def _liberar_ownership_del_workspace(workspace: WorkspaceResuelto) -> None:
        """Libera la lease de ownership vivo del snapshot del arranque (P2.0).

        Se registra en el cleanup del `AppContext` para que la lease larga viva
        exactamente la vida del contexto que conserva el `WorkspaceResuelto`:
        se libera en el shutdown correspondiente, nunca con `__del__`, `atexit`
        ni un singleton informal. La liberación es idempotente y tolerante a
        lease ya perdida (ver `OwnershipDeWorkspaceVivo.liberar`).
        """
        ownership = getattr(workspace, "ownership", None)
        if ownership is not None:
            await ownership.liberar()

    @staticmethod
    def _roots_externos_para_recovery(
        *, game: pathlib.Path | None, mo2: MO2Controller | None
    ) -> tuple[pathlib.Path, ...]:
        """Roots externos REGISTRADOS y VALIDADOS para el barrido fenced (P2.3).

        El reconciliador de U-08 corre ANTES de resolver el `WorkspaceResuelto`
        (el orden de §25 exige que el barrido termine antes de la transición), así
        que la fuente de las raíces es el **registro durable** de P0.2, no el
        snapshot del arranque ni la preferencia del TOML. Se incluyen el root
        activo y el `desde` de una transición pendiente: los backups del root que
        se está dejando tampoco pueden quedar huérfanos, y editar la preferencia
        en el TOML no borra la referencia.

        P2.3 — un pathname en JSON nunca es autoridad para un `rename`. Cada
        candidato (``entrada.root`` y ``transicion_pendiente.desde``) debe
        demostrar, contra el binding REAL en disco, que pertenece a la MISMA
        instancia lógica de este arranque
        (``es_root_valido_para_recovery``): path válido, binding presente, schema
        válido, ``resource_binding`` idéntico, sin links prohibidos. El que falla
        se omite con warning y SIN mutar nada — no se adopta, no se repara
        metadata, no se reescribe el binding, no se borra nada.

        La autoridad de MUTAR (lifetime ownership temporal) NO se adquiere acá:
        la adquiere ``_autoridad_temporal_para_recovery_externo`` con el orden
        ``dyndolod-workspace → dyndolod-ownership → dyndolod-pipeline`` antes de
        llamar al reconciliador. Esta función sólo filtra por binding.

        Best-effort acotado, como el resto del hook: un registro ilegible devuelve
        `()` con warning — el barrido pierde esas raíces, pero un problema de una
        etapa no tumba el arranque. Un registro AUSENTE es el caso normal de una
        instalación que nunca inicializó el root externo: `()` sin incidente.
        """
        from sky_claw.local.tools.dyndolod_workspace import (
            ResourceBinding,
            WorkspaceRechazadoError,
            es_root_valido_para_recovery,
            registro_de_roots_activos,
        )

        if not isinstance(game, pathlib.Path) or mo2 is None:
            return ()
        data_root = getattr(mo2, "data_root", None)
        mods_dir = getattr(mo2, "mods_dir", None)
        if not isinstance(data_root, pathlib.Path) or not isinstance(mods_dir, pathlib.Path):
            return ()
        try:
            recursos = ResourceBinding.desde_paths(
                game_path=game,
                mo2_instance_data_root=data_root,
                mo2_mods_path=mods_dir,
            )
            entrada = registro_de_roots_activos().entrada(recursos.clave())
        except (WorkspaceRechazadoError, OSError):
            logger.warning(
                "No se pudo leer el registro de roots activos para el barrido de backups externos; "
                "esas raíces quedan sin reconciliar este arranque (no bloquea).",
                exc_info=True,
            )
            return ()
        if entrada is None:
            return ()
        candidatos = [pathlib.Path(entrada.root)]
        pendiente = entrada.transicion_pendiente
        if pendiente is not None and pendiente.desde:
            candidatos.append(pathlib.Path(pendiente.desde))
        validados: list[pathlib.Path] = []
        for candidato in candidatos:
            try:
                ok = es_root_valido_para_recovery(candidato, recursos)
            except OSError:
                logger.warning(
                    "No se pudo validar el root registrado %s para recovery; se omite sin mutar.",
                    candidato,
                    exc_info=True,
                )
                continue
            if ok:
                validados.append(candidato)
        return tuple(validados)

    async def _autoridad_temporal_para_recovery_externo(
        self, *, game: pathlib.Path | None, mo2: MO2Controller | None
    ) -> tuple[Any | None, tuple[pathlib.Path, ...], DecisionDeRecovery]:
        """Autoridad TEMPORAL de recovery para los ACTIVE_TARGET externos (P2.3).

        Secuencia conceptual fenced (orden congelado ``workspace → ownership →
        pipeline``, nunca al revés):

        ```text
        ResourceBinding actual
                ↓
        dyndolod-workspace
                ↓
        adquirir ownership temporal dyndolod-ownership-<clave>
                ↓
        leer RegistroDeRootActivo + validar cada root contra su binding
                ↓
        (el caller adquiere dyndolod-pipeline vía el reconciliador)
                ↓
        reconcile → liberar pipeline → liberar ownership temporal
        ```

        Reutiliza las primitivas P2.0 (``sostener_workspace``,
        ``adquirir_ownership_vivo``, ``OwnershipDeWorkspaceVivo``): NO crea otro
        lock, DB, heartbeat ni token. Es autoridad TEMPORAL de barrido, distinta
        del ``WorkspaceResuelto`` lifetime del ``AppContext`` que el resolver
        normal adquiere después.

        Returns:
            ``(ownership, roots_validados, decision)`` donde ``ownership`` es el
            handle vivo que el caller debe conservar durante el
            ``reconcile_orphan_rollback_backups`` y liberar después (``None`` si
            no se adquirió), ``roots_validados`` los externos con binding propio
            demostrado, y ``decision`` el veredicto tipado. Sólo
            ``DecisionDeRecovery.AUTHORIZED`` puede incluir a la familia
            ``dyndolod`` (roots crudos + los dos mods empaquetados); cualquier
            otro estado la elimina sin ``rename``/``mkdir``/``rmtree``/
            ``restore``. No es error fatal de startup.

        Fail-safe (nunca fail-open): ocupado → ``SKIP_OCCUPIED`` con warning y
        startup que continúa; sin coordinación / ``ResourceBinding`` no
        construible / error de I/O → ``SKIP_NO_AUTHORITY`` (también elimina la
        familia nueva); registro ausente con ownership adquirido →
        ``(ownership, (), AUTHORIZED)`` (los mods siguen fenced por el
        ownership); registro corrupto con ownership adquirido → no external
        recovery + warning pero se conserva el ownership para fencar los mods.

        **Transferencia de responsabilidad del handle (finding P1).** Hasta el
        ``return`` el dueño del ``OwnershipDeWorkspaceVivo`` es ESTA función;
        después lo es el caller. Un ``except BaseException`` —no ``Exception``:
        ``CancelledError`` es ``BaseException`` y no lo absorben los handlers de
        ``OSError``/``WorkspaceRechazadoError``— libera la lease si algo falla
        entre la adquisición y la entrega (incluido un ``__aexit__`` del lock
        corto levantando). Sin esa limpieza, un cancel dejaba el handle
        inalcanzable pero su heartbeat seguía renovando la lease
        INDEFINIDAMENTE: el próximo resolver o startup de esta instancia lógica
        quedaba OCUPADO por un ownership fantasma. Mismo patrón que
        ``resolver_workspace`` (§21).
        """
        from sky_claw.local.tools.dyndolod_workspace import (
            MotivoDeRechazo,
            ResourceBinding,
            WorkspaceRechazadoError,
        )

        if not isinstance(game, pathlib.Path) or mo2 is None:
            return None, (), DecisionDeRecovery.SKIP_NO_AUTHORITY
        data_root = getattr(mo2, "data_root", None)
        mods_dir = getattr(mo2, "mods_dir", None)
        if not isinstance(data_root, pathlib.Path) or not isinstance(mods_dir, pathlib.Path):
            return None, (), DecisionDeRecovery.SKIP_NO_AUTHORITY
        try:
            recursos = ResourceBinding.desde_paths(
                game_path=game,
                mo2_instance_data_root=data_root,
                mo2_mods_path=mods_dir,
            )
        except OSError:
            logger.warning(
                "No se pudo construir el ResourceBinding para el recovery externo; "
                "la familia DynDOLOD nueva queda sin reconciliar este arranque (no bloquea).",
                exc_info=True,
            )
            return None, (), DecisionDeRecovery.SKIP_NO_AUTHORITY

        coordinacion = self.stage9_coordination
        if coordinacion is None:
            logger.warning(
                "Sin coordinación de etapa 9 no hay autoridad temporal: "
                "la familia DynDOLOD nueva queda sin reconciliar este arranque (no bloquea)."
            )
            return None, (), DecisionDeRecovery.SKIP_NO_AUTHORITY

        # Orden workspace → ownership: el workspace serializa resolvers, el
        # ownership excluye a otra instancia viva. Nunca pipeline antes que
        # ownership (inversión/deadlock).
        #
        # `ownership` se declara acá para que el cleanup de abajo lo vea: la
        # ventana entre la adquisición y el `return` es de ESTA función, no del
        # caller (finding P1 de cancelación).
        ownership: Any | None = None
        try:
            async with coordinacion.sostener_workspace(agent_id="dyndolod-recovery-startup"):
                try:
                    ownership = await coordinacion.adquirir_ownership_vivo(recursos=recursos)
                except WorkspaceRechazadoError as exc:
                    if exc.motivo is MotivoDeRechazo.OCUPADO:
                        logger.warning(
                            "Recovery externo de DynDOLOD omitido por ownership vivo: "
                            "otra instancia conserva dyndolod-ownership-%s; "
                            "no se restaura ningún ACTIVE_TARGET ni mod asociado este arranque.",
                            recursos.clave(),
                        )
                        return None, (), DecisionDeRecovery.SKIP_OCCUPIED
                    raise
                # Todavía dentro del workspace: la lectura del registro y la
                # adquisición forman una unidad frente a otros resolvers.
                try:
                    roots = await asyncio.to_thread(self._roots_externos_para_recovery, game=game, mo2=mo2)
                except OSError:
                    logger.warning(
                        "No se pudieron validar los roots externos para recovery; se omite sin mutar (no bloquea).",
                        exc_info=True,
                    )
                    roots = ()
                # El workspace se libera al salir del `async with`; el ownership
                # TEMPORAL sobrevive y el caller lo libera tras el reconcile.
                # A partir del `return` el dueño del handle es el caller.
                return ownership, roots, DecisionDeRecovery.AUTHORIZED
        except WorkspaceRechazadoError as exc:
            if ownership is not None:
                await ownership.liberar()
            if exc.motivo is MotivoDeRechazo.OCUPADO:
                # Otro proceso está resolviendo el workspace ahora mismo: sin
                # exclusión demostrada no se muta la familia nueva.
                logger.warning(
                    "Recovery externo de DynDOLOD omitido: otro proceso está resolviendo "
                    "el workspace (dyndolod-workspace ocupado); no se muta este arranque."
                )
                return None, (), DecisionDeRecovery.SKIP_OCCUPIED
            logger.warning(
                "No se pudo adquirir autoridad temporal para el recovery externo; "
                "la familia DynDOLOD nueva queda sin reconciliar (no bloquea).",
                exc_info=True,
            )
            return None, (), DecisionDeRecovery.SKIP_NO_AUTHORITY
        except OSError:
            if ownership is not None:
                await ownership.liberar()
            logger.warning(
                "No se pudo adquirir autoridad temporal para el recovery externo; "
                "la familia DynDOLOD nueva queda sin reconciliar (no bloquea).",
                exc_info=True,
            )
            return None, (), DecisionDeRecovery.SKIP_NO_AUTHORITY
        except BaseException:
            # Incluye `asyncio.CancelledError`: sin esta limpieza el handle no
            # llegaba al caller y su heartbeat renovaba la lease sin dueño.
            if ownership is not None:
                await ownership.liberar()
            raise

    async def _rollback_startup(self) -> None:
        try:
            await self._close_cleanup_generation(
                timeout_s=self._startup_shutdown_timeout_s,
            )
        except BaseException:
            logger.exception("Rollback de startup incompleto; cleanup retenido para retry")
        finally:
            self._sanitize_full_references()

    async def _esperar_admision_del_cutover(self, requested_epoch: int) -> Any:
        """Corre la admisión D-01 fuera del loop y la abandona si stop() llega.

        Sondea la época cada ``_SONDEO_DE_ADMISION_S``: durante la espera
        todavía no hay ``_active_startup_task``, así que stop() no puede
        cancelar el arranque y sólo avanza la época. Lanzar ``CancelledError``
        libera ``_lifecycle_lock`` y deja a stop() continuar.
        """
        futuro = asyncio.ensure_future(run_off_loop(evaluar_admision))
        try:
            while True:
                hechos, _ = await asyncio.wait({futuro}, timeout=_SONDEO_DE_ADMISION_S)
                # La época se mira SIEMPRE, también con la admisión ya terminada:
                # un stop() que llegó entre que terminó y este punto invalida el
                # resultado, y el arranque no debe registrarse como dueño.
                if requested_epoch != self._stop_epoch or self._stopping:
                    raise asyncio.CancelledError("startup superseded during cutover admission")
                if hechos:
                    return futuro.result()
        finally:
            if not futuro.done():
                futuro.cancel()

    async def _run_startup(
        self,
        operation: Callable[[], Awaitable[None]],
        *,
        publishes_full: bool,
    ) -> None:
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("AppContext startup requiere un asyncio.Task")
        if task is self._active_startup_task:
            await operation()
            return

        requested_epoch = self._stop_epoch
        if self._stopping:
            raise asyncio.CancelledError("startup requested while stop() is active")

        async with self._lifecycle_lock:
            if requested_epoch != self._stop_epoch or self._stopping:
                raise asyncio.CancelledError("startup superseded before ownership")

            # D-01 (F3): compuerta ÚNICA del cutover. Se evalúa ANTES de que el
            # arranque construya cualquier cosa que escriba estado protegido
            # (locks.db / journal.db / snapshots). Cubre las cuatro superficies
            # que entran por acá: GUI, CLI interactivo, oneshot y Telegram. Es
            # fail-closed: si el estado legado no es admisible, `exigir()` lanza
            # y no se construye ninguna superficie mutante.
            #
            # `raices` inyectable para tests/rig; el default son las raíces
            # conocidas declaradas por SystemPaths (sin descubrimiento universal).
            #
            # R7: el inventario abre bases SQLite y recorre `snapshots/`; en el
            # loop congelaría stop(), cancelaciones y timeouts mientras dura. Va
            # al hilo DAEMON compartido (`run_off_loop`), nunca a
            # `asyncio.to_thread`, por el mismo motivo que `_scan_tool_paths`
            # (#337). Durante la espera todavía no hay `_active_startup_task`,
            # así que stop() no puede cancelar este arranque: se revalida la
            # época al volver y, si cambió, no se construye nada.
            #
            # Y la espera observa la época: si el inventario queda colgado
            # (unidad o VFS bloqueados), stop() —que espera este mismo lock—
            # no puede quedar colgado detrás. El hilo daemon se abandona; el
            # arranque cancela sin haber construido nada.
            admision = await self._esperar_admision_del_cutover(requested_epoch)
            admision.exigir()

            self._active_startup_task = task
            self._active_startup_epoch = requested_epoch
            self._minimal_started_epoch = None
            self._full_start_committed = False
            try:
                # Preflight queda fuera de la frontera que compensa adquisiciones
                # nuevas: un callback retenido se intenta una sola vez por start.
                try:
                    await self._close_cleanup_generation(
                        timeout_s=self._startup_shutdown_timeout_s,
                    )
                except BaseException:
                    self._sanitize_full_references()
                    raise
                self._sanitize_full_references()
                self._assert_startup_current()

                try:
                    await operation()
                    self._assert_startup_current()
                except BaseException:
                    logger.critical(
                        "startup FAILED — rolling back initialized services",
                        exc_info=True,
                    )
                    await self._rollback_startup()
                    raise

                if publishes_full:
                    self._full_start_committed = True
            finally:
                if self._active_startup_task is task:
                    self._active_startup_task = None
                    self._active_startup_epoch = None

    async def _start_minimal_inner(self) -> None:
        if self._minimal_started_epoch == self._active_startup_epoch:
            return
        self._resolve_config_path()
        self._migrate_legacy_json()
        # Registrar antes del primer await cubre adquisiciones parciales.
        self._push_startup_cleanup(self.lifecycle.close)
        await self._await_startup(self.lifecycle.initialize())
        self._push_startup_cleanup(self.network.close)
        await self._await_startup(self.network.initialize("", None))
        self._minimal_started_epoch = self._active_startup_epoch
        logger.info(
            "start_minimal complete — config_path=%s, session ready",
            self.config_path,
        )

    async def start_minimal(self) -> None:
        """Phase 1: resolve config path, migrate legacy JSON, create HTTP session."""
        if self._is_reentrant_startup():
            await self._start_minimal_inner()
            return
        await self._run_startup(self._start_minimal_inner, publishes_full=False)

    async def _start_full_with_base(self) -> None:
        if self._minimal_started_epoch != self._active_startup_epoch:
            await self._start_minimal_inner()
        await self._start_full_inner()

    async def start_full(self) -> None:
        """Phase 2: rebuild the full provider/router stack atomically."""
        if self._is_reentrant_startup():
            await self._start_full_with_base()
            return
        await self._run_startup(self._start_full_with_base, publishes_full=True)

    async def _start_full_inner(self) -> None:
        """Internal implementation of start_full (lock-free)."""
        assert self.config_path is not None, "start_minimal() must run first"

        try:
            config_path = self.config_path
            logger.info(
                "start_full — Config path: %s (exists=%s)",
                config_path,
                config_path.exists(),
            )

            local_cfg = Config(config_path)
            from sky_claw.app.modes.stage6_mode import validate_stage6_config

            lectura_wb315 = validate_stage6_config(local_cfg, config_path, self._args)
            # H-04: Eliminada mutación de os.environ. Los secretos se pasan explícitamente.
            active_profile = _resolve_mo2_profile(self._args)

            mo2_root = self._args.mo2_root
            config_changed = False

            _mo2_default = str(SystemPaths.get_base_drive() / "MO2Portable")
            if local_cfg.mo2_root and str(mo2_root) == _mo2_default:
                cfg_mo2 = pathlib.Path(local_cfg.mo2_root)
                mo2_root = cfg_mo2
                logger.info("Using mo2_root from config: %s", mo2_root)
            elif local_cfg.mo2_root:
                cfg_mo2 = pathlib.Path(local_cfg.mo2_root)
                if cfg_mo2.exists():
                    mo2_root = cfg_mo2
                    logger.info("Using mo2_root from config (exists): %s", mo2_root)

            if not mo2_root.exists():
                if getattr(self._args, "mode", None) == "stage6" or lectura_wb315 is not None:
                    raise ValueError("la instancia Stage6 seleccionada desapareció; autodetección bloqueada")
                detected_mo2 = await self._await_startup(AutoDetector.find_mo2())
                if detected_mo2 is not None:
                    mo2_root = detected_mo2
                    escribir_campo(local_cfg, "mo2_root", str(detected_mo2))
                    config_changed = True
                    logger.info("Zero-config: MO2 detected at %s", detected_mo2)

            if not local_cfg.skyrim_path:
                # Primero el juego que MO2 mismo lanza (rig 2026-12-07, P4); la autodetección es el respaldo.
                detected_skyrim = await self._await_startup(juego_declarado_por_la_instancia_mo2_async(mo2_root))
                if detected_skyrim is None:
                    detected_skyrim = await self._await_startup(AutoDetector.find_skyrim())
                if detected_skyrim is not None:
                    escribir_campo(local_cfg, "skyrim_path", str(detected_skyrim))
                    config_changed = True
                    logger.info("Zero-config: Skyrim detected at %s", detected_skyrim)

            provider_name = normalizar_nombre_de_proveedor(self._args.provider or local_cfg.llm_provider)
            # Definida antes del try: si falta la key, el vault se provisiona más abajo con "".
            api_key = ""
            try:
                # Extraer llave dinámicamente sin tocar os.environ. Ollama no exige
                # key (review Codex #1234); un cloud sin key levanta ProviderConfigError.
                api_key = resolver_api_key_de_arranque(local_cfg, provider_name)

                # Provider-scoped model: read THIS provider's configured model
                # (never the global llm_model), so switching providers never
                # carries a stale, incompatible model. Empty → provider DEFAULT.
                provider_model = getattr(local_cfg, f"{provider_name}_model", "") or ""
                provider = create_provider(
                    provider_name=provider_name,
                    model=provider_model,
                    api_key=api_key,
                )
                actual_model = getattr(provider, "model", provider_model) or "default"
                logger.info(
                    "Provider created: %s (model: %s)",
                    type(provider).__name__,
                    actual_model,
                )
            except ProviderConfigError as exc:
                # Sin fallback a Ollama: el usuario no lo eligió y hoy está bloqueado
                # por el gateway (P6). El router arranca sin proveedor, el chat avisa
                # que falta la API key y el hot-swap lo recupera sin reiniciar.
                logger.error("LLM provider config error: %s — el chat queda sin proveedor hasta configurarlo", exc)
                provider = None

            nexus_key = local_cfg.nexus_api_key or ""
            bot_token = local_cfg.telegram_bot_token or ""
            operator_chat_id = resolver_operador_telegram_efectivo(
                cli_operator=self._args.operator_chat_id,
                config_chat_id=local_cfg.telegram_chat_id,
            )

            self._push_startup_cleanup(self.database.close)
            await self._await_startup(self.database.initialize())

            # M-01 PR C: inyectar lifecycle al singleton GovernanceManager
            # para que is_scanned_and_clean / update_scan_result usen el
            # DatabaseLifecycleManager del proceso en lugar de abrir
            # conexiones efímeras propias. Cierra el contrato M-01.
            #
            # get_instance() puede lanzar RuntimeError si la whitelist está
            # corrupta (_load_whitelist). En ese caso loggeamos un warning y
            # continuamos: los security flows operarán fail-closed
            # (is_scanned_and_clean → False) en lugar de impedir el arranque
            # de modos no-seguridad.
            from sky_claw.app.security.governance import GovernanceManager

            try:
                GovernanceManager.get_instance().set_lifecycle(self.lifecycle.manager)
            except RuntimeError as exc:
                logger.warning(
                    "GovernanceManager lifecycle injection skipped (%s). "
                    "Security scans will operate fail-closed (no incremental cache).",
                    exc,
                )

            install_dir = getattr(self._args, "install_dir", None)
            if local_cfg.install_dir:
                install_dir = pathlib.Path(local_cfg.install_dir)

            skyrim_path: pathlib.Path | None = None
            if local_cfg.skyrim_path:
                skyrim_path = pathlib.Path(local_cfg.skyrim_path)

            # Las raíces se componen en :func:`_construir_raices_sandbox` para
            # que la misma lógica (incluyendo el registro de la raíz de la
            # instancia MO2 derivado de su metadata) sea testeable y trazable.
            sandbox_roots = _construir_raices_sandbox(
                mo2_root=mo2_root,
                install_dir=install_dir,
                skyrim_path=skyrim_path,
            )
            # --- DESPUÉS (Seguro - Zero Trust) ---
            # Solo definir las carpetas estrictamente necesarias
            # Se elimina explícitamente mo2_parent para evitar Path Traversal encubierto
            validator = PathValidator(roots=sandbox_roots)
            from sky_claw.app.core.path_resolver import PathResolutionService

            cli_guardado = await _leer_cli_guardado_de_synthesis(
                getattr(local_cfg, "synthesis_exe", ""), install_dir, validator
            )
            path_service = PathResolutionService(
                path_validator=validator,
                profile_name=active_profile,
                mo2_install_dir=mo2_root,
                skyrim_install_dir=skyrim_path,
                synthesis_exe=cli_guardado,
            )
            from sky_claw.app.orchestrator.plugin_limit_guard import PluginLimitGuard

            # Las raíces las deriva el resolver (una sola vez): la GUI pide las mismas al armar su dispatcher.
            raices_mo2 = path_service.raices_de_instancia_mo2(install_de_respaldo=mo2_root)
            from sky_claw.app.modes.stage6_mode import validate_stage6_roots

            validate_stage6_roots(raices_mo2, self._args)

            mo2 = MO2Controller(
                game_path=skyrim_path or path_service.get_skyrim_path(),
                install_root=raices_mo2.install_root,
                data_root=raices_mo2.data_root,
                mods_dir=raices_mo2.mods_dir,
                path_validator=validator,
            )
            self.mo2 = mo2

            # Sin --staging-dir, las descargas van a la carpeta que la instancia MO2 declara (download_directory o
            # <base>/downloads): es donde MO2 las busca para instalar, y ya está en el sandbox (rig 2026-12-07, F5).
            staging_dir = getattr(self._args, "staging_dir", None) or path_service.get_mo2_downloads_dir()
            if staging_dir is None:
                logger.warning(
                    "No hay carpeta de descargas: la instancia MO2 no declara una utilizable y no se pasó "
                    "--staging-dir. Las descargas de Nexus quedan deshabilitadas."
                )
            await self._await_startup(self.network.initialize(nexus_key, staging_dir))
            gateway, session = self.network.gateway, self.network.session
            if gateway is None or session is None:
                raise RuntimeError("La red quedó sin inicializar: falta el gateway o la sesión HTTP.")

            masterlist = MasterlistClient(gateway=gateway, api_key=nexus_key)

            sender: TelegramSender | None = None
            golden_master_coordinator: CoordinadorTelegramGoldenMaster | None = None
            self._golden_master_objetivo = resolver_objetivo_golden_master_desde_config(
                local_cfg,
                config_path=self.config_path,
            )
            if bot_token:
                sender = TelegramSender(
                    bot_token=bot_token,
                    gateway=gateway,
                    session=session,
                )
                golden_master_coordinator = await asegurar_coordinador_golden_master(
                    self,
                    sender=sender,
                    authorized_user_id=operator_chat_id,
                    local_cfg=local_cfg,
                )
                self._cleanup_gm_registrado = golden_master_coordinator
                self._push_startup_cleanup(self._cerrar_golden_master, golden_master_coordinator)

            hitl: HITLGuard
            full_published = False

            async def _hitl_terminal(req: HITLRequest, decision: Decision) -> None:
                await terminalize_hitl_message(
                    self.telegram_hitl_registry,
                    req.request_id,
                    decision,
                )

            async def _hitl_cancel(req: HITLRequest) -> None:
                await terminalize_hitl_message(
                    self.telegram_hitl_registry,
                    req.request_id,
                    None,
                )

            async def _hitl_notify(req: HITLRequest) -> None:
                active_sender = self.sender if full_published else sender
                if active_sender is None or operator_chat_id is None:
                    # Fail-closed: sin canal de operador ninguna solicitud HITL
                    # puede interpretarse como aprobada, independientemente de
                    # su categoría actual o futura.
                    logger.critical(
                        "HITL: no operator channel configured — DENYING "
                        "%s request %s (%s). Configure the Telegram bot and "
                        "operator chat id to approve it.",
                        req.category,
                        req.request_id,
                        req.reason,
                    )
                    await hitl.respond(req.request_id, False)
                    return
                try:
                    token = await self.telegram_hitl_registry.reserve_token(req.request_id)
                except Exception:
                    # Si otra interfaz resolvió durante la reserva, preservar la
                    # decisión del guard; una reserva que nunca existió no deja
                    # nada que limpiar ni debe transformar APPROVED en TIMEOUT.
                    if await hitl.terminal_decision(req.request_id) is not None:
                        return
                    raise
                if await hitl.terminal_decision(req.request_id) is not None:
                    await self.telegram_hitl_registry.release_token(token)
                    return
                try:
                    prompt_lines = [
                        "🛡️ <b>Se requiere aprobación HITL</b>",
                        "",
                        f"<b>ID:</b> <code>{format_hitl_request_id_for_telegram(req.request_id)}</code>",
                        f"<b>Motivo:</b> {escape_html(req.reason)}",
                    ]
                    if req.url:
                        prompt_lines.append(f"<b>URL:</b> <code>{escape_html(req.url)}</code>")
                    if req.detail:
                        prompt_lines.extend(["", escape_html(req.detail)])

                    message = await active_sender.send(
                        operator_chat_id,
                        "\n".join(prompt_lines),
                        reply_markup={
                            "inline_keyboard": [
                                [
                                    {
                                        "text": "✅ Aprobar",
                                        "callback_data": build_hitl_callback_data("approve", token),
                                    },
                                    {
                                        "text": "❌ Denegar",
                                        "callback_data": build_hitl_callback_data("deny", token),
                                    },
                                ]
                            ]
                        },
                    )
                    # El mapping sólo nace inmediatamente después de que
                    # Telegram devuelve la identidad del mensaje. No insertar
                    # awaits entre sendMessage y este registro: la cancelación
                    # debe poder encontrar el owner para quitar los botones. Un
                    # fallo, un None o una respuesta incompleta deja la request
                    # fail-closed sin mapping fantasma.
                    try:
                        await register_hitl_message_cancellation_safe(
                            self.telegram_hitl_registry,
                            req.request_id,
                            message,
                            active_sender,
                            token=token,
                        )
                    except Exception:
                        # Telegram ya creó el mensaje. Si otra interfaz resolvió
                        # durante sendMessage, on_terminal retiró la reserva y no
                        # habrá mapping que consumir: conservar la presentación
                        # terminal de esa decisión en vez de usar cancelación genérica.
                        decision = await hitl.terminal_decision(req.request_id)
                        if decision is not None:
                            await terminalize_unregistered_hitl_message_bounded(
                                active_sender,
                                message,
                                decision,
                            )
                            return
                        # En cualquier otro fallo, invalidar el prompt recién creado
                        # y conservar intactos los mappings pendientes anteriores.
                        await invalidate_unregistered_hitl_message(active_sender, message)
                        raise
                except asyncio.CancelledError:
                    # El guard ejecuta on_cancel para quitar botones; aquí sólo
                    # liberamos la reserva si la cancelación ocurrió antes del
                    # registro del mensaje.
                    await self.telegram_hitl_registry.release_token(token)
                    raise
                except Exception:
                    # send failure, builder failure y registration failure son
                    # fail-closed; la reserva nunca queda huérfana. Si otra
                    # interfaz ya comprometió una decisión mientras el envío
                    # estaba en vuelo, no convertirla en TIMEOUT.
                    await self.telegram_hitl_registry.release_token(token)
                    if await hitl.terminal_decision(req.request_id) is not None:
                        return
                    raise

                # Otra interfaz puede resolver la request mientras sendMessage
                # está en vuelo. En ese caso el hook del guard pudo ejecutarse
                # antes de existir el mapping; consumirlo ahora evita dejar el
                # prompt accionable o una entrada huérfana.
                terminal_decision = await hitl.terminal_decision(req.request_id)
                if terminal_decision is not None:
                    await terminalize_hitl_message(
                        self.telegram_hitl_registry,
                        req.request_id,
                        terminal_decision,
                    )

            async def _hitl_aviso(mensaje: str) -> None:
                # Superficie de AVISOS del guard (T5-v2.1): el aviso
                # post-final-MATCH del readiness de DynDOLOD/TexGen ("podés
                # continuar con Start") viaja por el MISMO chat de Telegram que
                # recibió el prompt HITL. Separación contractual con
                # ``_hitl_notify``: notify_fn recibe un HITLRequest (una
                # decisión, con pendiente y botones); notice_fn recibe un str
                # informativo — NO se fabrica un HITLRequest para un aviso.
                # Best-effort: ``HITLGuard.notify_operator`` absorbe el fallo,
                # así que un Telegram caído no puede convertir un MATCH ya
                # verificado en fallo del pipeline.
                active_sender = self.sender if full_published else sender
                if active_sender is None or operator_chat_id is None:
                    logger.info("HITL: sin canal de operador; aviso informativo no entregado")
                    return
                # El aviso es TEXTO plano (paths, mensajes de excepción con `<`/`&`)
                # y el sender usa parse_mode HTML por defecto: sin escapar, Telegram
                # rechaza el mensaje y el guard se traga el fallo — el operador
                # remoto nunca se entera de cómo terminó la corrida.
                await active_sender.send(operator_chat_id, escape_html(mensaje))

            hitl = HITLGuard(
                notify_fn=_hitl_notify,
                on_terminal=_hitl_terminal,
                on_cancel=_hitl_cancel,
                notice_fn=_hitl_aviso,
            )
            self._push_startup_cleanup(self.telegram_hitl_registry.clear)

            # Observability: configure distributed tracing first so spans from the
            # metrics server startup are captured.  NoOp when no OTLP endpoint is set.
            configure_tracing()

            async def _shutdown_tracing_async() -> None:
                shutdown_tracing()

            self._push_startup_cleanup(_shutdown_tracing_async)

            # Observability: best-effort Prometheus /metrics endpoint on 127.0.0.1.
            # Wrapped because a port collision must NOT abort the main app.
            try:
                metrics_token_dir = pathlib.Path.home() / ".sky_claw" / "tokens" / "metrics"
                metrics_auth = AuthTokenManager(token_dir=str(metrics_token_dir))
                metrics_auth.generate()
                await self._await_startup(metrics_auth.start_rotation())
                self._push_startup_cleanup(metrics_auth.stop_rotation)
                metrics_runner = await self._await_startup(start_metrics_server(validator=metrics_auth.validate))
                self._push_startup_cleanup(stop_metrics_server, metrics_runner)
                logger.info("metrics_endpoint_enabled")
            except Exception:
                logger.warning("metrics_endpoint_disabled", exc_info=True)

            # Guardado en self para que la GUI lo alcance (botón "Buscar
            # actualizaciones" → runtime.app_context.sync_engine), sin el
            # reach-around privado que usa Telegram (_router._tools._sync_engine).
            registry = self.database.registry
            if registry is None:
                raise RuntimeError("La base de mods quedó sin abrir: no hay registro para armar la sesión.")
            sync_engine = SyncEngine(mo2, masterlist, registry, hitl=hitl)

            # En cada arranque, porque los mods se instalan, apagan y quitan desde MO2. Sin red: Nexus puede tardar minutos
            # o cortar por límite de pedidos, y un mod que falle ahí no puede faltar en el panel. Se completa después.
            try:
                await self._await_startup(sync_engine.importar_lista(active_profile))
            except Exception as exc:
                logger.exception("No se pudo leer la lista de mods de MO2; queda la del último arranque: %s", exc)

            # En cada arranque, no sólo en el primero: completar tarda minutos y cerrar antes dejaba esos mods sin datos
            # para siempre.
            ids_sin_datos: set[int] = set()
            if nexus_key:
                ids_sin_datos = await self._await_startup(registry.ids_sin_datos_de_nexus())

            # T-31: lock cross-process de instalación. Se crea ANTES de
            # ToolsInstaller (que lo exige obligatorio) y apunta al MISMO
            # locks.db que serializa los rituales — la exclusión es por fila
            # SQLite, así que dos instancias del manager sobre el mismo .db
            # funcionan. Config de instalación: TTL largo (1 h) y espera total
            # real ~30 min (backoff 1+2+4+8 + 176×10 s = 1775 s) para que un
            # segundo llamador vea already_existed=True en vez de
            # LockAcquisitionError.
            _LOCK_STAGING_DIR.mkdir(parents=True, exist_ok=True)
            tools_installer_lock_manager = DistributedLockManager(
                db_path=_LOCK_STAGING_DIR / "locks.db",
                default_ttl=3600.0,
                max_retries=180,
                backoff_base=1.0,
                backoff_max=10.0,
                lifecycle=self.lifecycle.manager,
            )
            self._push_startup_cleanup(tools_installer_lock_manager.close)
            await self._await_startup(tools_installer_lock_manager.initialize())

            tools_installer = ToolsInstaller(
                hitl=hitl,
                gateway=gateway,
                path_validator=validator,
                lock_manager=tools_installer_lock_manager,
                # Factory LAZY (no la instancia): la API key de Nexus puede configurarse
                # o cambiar después del boot, y con una referencia congelada el
                # autoinstall de SKSE vía Nexus quedaría cortado hasta el próximo
                # arranque.
                nexus_downloader_factory=lambda: self.network.downloader,
            )

            loot_exe = self._args.loot_exe
            if local_cfg.loot_exe:
                cfg_loot = pathlib.Path(local_cfg.loot_exe)
                if cfg_loot.exists():
                    loot_exe = cfg_loot
            if loot_exe is None or not loot_exe.exists():
                if lectura_wb315 is not None:
                    raise ValueError("No está disponible el LOOT de la sesión de WB315.")
                # P10b (rig MVP del 2026-12-07): el LOOT que la instancia MO2 ya declara en [customExecutables] gana
                # sobre el que aparezca en la máquina. Sin esto, «Ordenar Mods» ofrecía instalar un LOOT que existía.
                found = await self._await_startup(
                    self._leer_de_la_instancia_mo2(
                        functools.partial(loot_registrado_en_la_instancia_mo2, mo2_root), "el LOOT"
                    )
                )
                if found is None:
                    found = await self._await_startup(self._scan_tool_paths(LOOT_COMMON_PATHS, "loot.exe"))
                if found:
                    loot_exe = found
                    escribir_campo(local_cfg, "loot_exe", str(found))
                    config_changed = True

            xedit_exe = getattr(self._args, "xedit_exe", None)
            if local_cfg.xedit_exe:
                cfg_xedit = pathlib.Path(local_cfg.xedit_exe)
                if cfg_xedit.exists():
                    xedit_exe = cfg_xedit
            if xedit_exe is None or not xedit_exe.exists():
                found = await self._await_startup(self._scan_tool_paths(XEDIT_COMMON_PATHS, "SSEEdit.exe"))
                if found:
                    xedit_exe = found
                    escribir_campo(local_cfg, "xedit_exe", str(found))
                    config_changed = True

            instance_id = vfs_instance_id(mo2_root)
            broker: VfsExecutionBroker | None = None
            if (mo2_root / "ModOrganizer.exe").is_file():
                broker = VfsExecutionBroker(
                    instance_id=instance_id,
                    state_dir=Config.DEFAULT_CONFIG_DIR / "vfs_bridge" / instance_id,
                    mo2_root=mo2_root,
                    perfil_lectura_wb315=active_profile if lectura_wb315 is not None else None,
                )
                self._push_startup_cleanup(self._close_vfs_broker, broker)
                await self._await_startup(broker.start())
                logger.info("VFS execution broker iniciado para la instancia %s", instance_id)
            else:
                logger.warning(
                    "F8 guard activo: no se inicio el broker porque falta ModOrganizer.exe bajo %s",
                    mo2_root,
                )

            configured_game = pathlib.Path(local_cfg.skyrim_path) if local_cfg.skyrim_path else None

            # ----------------------------------------------------------------
            # P0 de ADR 0011 — propiedad del `external_work_root`
            # ----------------------------------------------------------------
            # Se resuelve UNA vez, acá, y el resultado es un snapshot inmutable
            # del arranque: cambiar la preferencia persiste ahora y se aplica en
            # el PRÓXIMO arranque, nunca en caliente (§2.5 del ADR). Mutar el
            # root en vivo movería el piso debajo de `AppContext`, de las raíces
            # del `PathValidator`, del runner cacheado, del reconciliador y de
            # las transacciones activas.
            #
            # ATENCIÓN — esto es CAPACIDAD, no activación: el runner de etapa 9
            # sigue emitiendo su `-o:` productivo de siempre
            # (`output_targets.dyndolod_output_target`). Activar estos subroots
            # es PR-2, y reabre el gate de lanzamiento T5.
            # La coordinación se construye ACÁ porque el barrido de residuo de
            # rollback (más abajo) la necesita; la RESOLUCIÓN del workspace, en
            # cambio, corre después del journal — ver el bloque que la ejecuta.
            self.stage9_coordination = construir_coordinacion_de_etapa9(lifecycle=self.lifecycle.manager)
            self._push_startup_cleanup(self.stage9_coordination.close)

            # PR-1: resolver LOOT data root propiedad de Sky-Claw (persistente por instancia+perfil)
            loot_data_path_resolved: pathlib.Path | None = None
            try:
                from sky_claw.local.loot.data_root import ensure_loot_data_path_exists, resolve_loot_data_path

                if broker is not None and configured_game is not None and loot_exe is not None:
                    loot_data_path_resolved = resolve_loot_data_path(
                        instance_id=instance_id,
                        profile=active_profile,
                        base_dir=None,
                        game_path=configured_game,
                        loot_exe=loot_exe,
                        mods_dir=mo2.mods_dir,
                        data_root=mo2.data_root,
                    )
                    ensure_loot_data_path_exists(loot_data_path_resolved)
            except Exception as exc:
                logger.warning("PR-1: no se pudo resolver loot_data_path: %s", exc)
                loot_data_path_resolved = None

            vfs_loot_runner = build_vfs_loot_runner(
                broker=broker,
                instance_id=instance_id if broker is not None else None,
                install_root=mo2.install_root,
                data_root=mo2.data_root,
                mods_dir=mo2.mods_dir,
                game_path=configured_game,
                loot_exe=loot_exe,
                profile=active_profile,
                loot_data_path=loot_data_path_resolved,
            )
            if broker is not None and isinstance(vfs_loot_runner, VfsRequiredLootRunner):
                # P10d (rig MVP del 2026-12-07): el broker vive pero faltaban rutas (LOOT o Skyrim). La guardia se
                # rearma al ordenar con las rutas VIGENTES, así que el LOOT que el operador instala o registra después
                # del arranque se usa sin reiniciar. El reconstructor pasa por `build_vfs_loot_runner`, igual que acá:
                # no abre un camino standalone. Lo comparten la GUI y el agente (los dos reciben este runner).
                cli_loot = self._args.loot_exe

                def _loot_vigente() -> pathlib.Path | None:
                    # La GUI siembra LOOT_EXE al instalar; el agente escribe `loot_exe` en esta misma config.
                    candidatos = (
                        path_service.get_loot_exe(),
                        pathlib.Path(local_cfg.loot_exe) if local_cfg.loot_exe else None,
                        cli_loot,
                    )
                    for candidato in candidatos:
                        if candidato is not None and candidato.is_file():
                            return candidato
                    return loot_registrado_en_la_instancia_mo2(mo2_root)

                def _rearmar_runner_de_loot(perfil: str) -> BrokeredLootRunner | VfsRequiredLootRunner:
                    return build_vfs_loot_runner(
                        broker=broker,
                        instance_id=instance_id,
                        install_root=mo2.install_root,
                        data_root=mo2.data_root,
                        mods_dir=mo2.mods_dir,
                        game_path=pathlib.Path(local_cfg.skyrim_path) if local_cfg.skyrim_path else None,
                        loot_exe=_loot_vigente(),
                        profile=perfil,
                    )

                vfs_loot_runner = vfs_loot_runner.rearmable(_rearmar_runner_de_loot, perfil=active_profile)
            self.vfs_broker = broker
            self.vfs_instance_id = instance_id
            self.vfs_loot_runner = vfs_loot_runner

            if config_changed:
                local_cfg.save()

            # T2-07 (review fix PR #143): wire-through del allowlist desde
            # config/args al AsyncToolRegistry. Por defecto es None (todos
            # los tools permitidos) — backwards compat. Para restringir,
            # pasar `--allowed-tools search_mod download_mod` en CLI o
            # configurar en config.toml [agent.allowed_tools].
            allowed_tools = self._resolve_allowed_tools(local_cfg)
            session_id = getattr(self._args, "session_id", None) or "default"

            # Audit #190: shared distributed lock so the live run_loot_sort path
            # serializes on the same "load-order" lock as the GUI orchestrator /
            # dry-run preview (same locks.db file). target_files=[] in
            # LootSortingService means the snapshot manager is never exercised
            # here, but SnapshotTransactionLock requires the instance.
            _LOCK_STAGING_DIR.mkdir(parents=True, exist_ok=True)
            _SNAPSHOT_STAGING_DIR.mkdir(parents=True, exist_ok=True)
            lock_manager = DistributedLockManager(
                db_path=_LOCK_STAGING_DIR / "locks.db",
                lifecycle=self.lifecycle.manager,
            )
            self._push_startup_cleanup(lock_manager.close)
            await self._await_startup(lock_manager.initialize())
            self.lock_manager = lock_manager
            snapshot_manager = FileSnapshotManager(snapshot_dir=_SNAPSHOT_STAGING_DIR)
            await self._await_startup(snapshot_manager.initialize())

            # U-03: barrer un PrecacheGrass.txt huérfano de una muerte dura previa
            # (SIGKILL/OOM/corte de luz durante un precache). El finally del runner de
            # grass no corre en esos casos y el flag persistente hace que NGIO re-entre
            # en modo precache (800x400, crash-loop) la próxima vez que el usuario abra
            # el juego. Best-effort — NO debe abortar el arranque — e idempotente: respeta
            # el lock grass-cache, así que un ritual EN CURSO (aun en otra instancia) queda
            # intacto. Reusa el mismo lock_manager que serializa el ritual.
            if configured_game is not None:
                try:
                    from sky_claw.local.tools.grass_cache_service import (
                        reconcile_orphan_precache_flag,
                    )

                    await self._await_startup(reconcile_orphan_precache_flag(configured_game, lock_manager))
                except Exception:
                    logger.warning(
                        "Reconciliación de PrecacheGrass.txt huérfano falló (no bloquea el arranque)",
                        exc_info=True,
                    )

            # T-26 (ADR 0002, follow-up de #243): journal para que run_loot_sort
            # de este path del agente también emita+persista el ActionManifest
            # ("caja negra de vuelo") antes de mutar — cerrando el hueco donde la
            # emisión era un no-op fuera del path de la GUI/supervisor. Comparte
            # .skyclaw_backups/journal.db (mismo staging que locks.db, audit #190)
            # y toma la conexión del DatabaseLifecycleManager (WAL recovery +
            # pragmas hardenizadas + shutdown coordinado), igual que la history DB
            # del router más abajo.
            journal = OperationJournal(
                db_path=_LOCK_STAGING_DIR / "journal.db",
                lifecycle=self.lifecycle.manager,
            )
            self._push_startup_cleanup(journal.close)
            await self._await_startup(journal.open())

            # Todas las superficies reciben el mismo servicio y la misma coordinación.
            from sky_claw.local.mo2.wrye_bash_binding import PreparedWryeBackend

            headless_backend = None
            if broker is not None and configured_game is not None:
                headless_backend = PreparedWryeBackend(
                    install_root=mo2.install_root,
                    data_root=mo2.data_root,
                    mods_dir=mo2.mods_dir,
                    game_path=configured_game,
                    selected_profile=active_profile,
                    broker=broker,
                    lock_manager=lock_manager,
                    snapshot_manager=snapshot_manager,
                    journal=journal,
                    audit_case=getattr(self._args, "stage6_audit_case", "build"),
                    lectura=lectura_wb315,
                )
            if lectura_wb315 is not None and headless_backend is None:
                raise ValueError("La sesión de lectura de WB315 requiere el puente de la instancia seleccionada.")
            self.auxiliar_lectura_wb315 = lectura_wb315.auxiliar if lectura_wb315 is not None else None
            if lectura_wb315 is not None and headless_backend is not None:
                from sky_claw.local.mo2.wb315_activacion import ActivacionWB315

                self.activacion_wb315 = ActivacionWB315(headless_backend)
            self.wrye_bash_service = WryeBashPipelineService(
                path_resolver=path_service,
                plugin_limit_guard=PluginLimitGuard(path_resolver=path_service).run,
                testigo_store=almacen_por_defecto(),
                stage6_options=getattr(local_cfg, "stage6", None),
                headless_backend=headless_backend,
                # Guard Stage 5→6 (#1169): lee el MISMO journal canónico del arranque.
                journal=journal,
            )

            # D2 (PR #493): reconciliar el handoff durable de deployment contra el
            # filesystem ANTES de que cualquier resume lo consulte. El orden del
            # arranque está congelado por tests (test_startup_recovery_order.py):
            #
            #   1. journal.open() — incluye el stale sweep de TX PENDING;
            #   2. esta reconciliación de handoff (evidencia del journal);
            #   3. barrido de rollback_reconciler (U-08, más abajo).
            #
            # El barrido de residuos corre DESPUÉS a propósito: el reconciler
            # restaura/desplaza evidencia física (``mods/TexGen Output``,
            # ``managed_root/textures``) que ESTE oracle inspecciona. Ejecutarlo
            # primero restauraría la generación previa y el oracle —mirando ya el
            # artifact restaurado— fabricaría un INDETERMINATE espurio con la
            # identidad observada de la generación vieja y consumiría los receipts
            # sobre ese estado contaminado (reproducido en el post-push 0009).
            # Best-effort: nunca aborta el arranque. Sólo degrada a INDETERMINATE
            # con evidencia; jamás fabrica identidad autorizada.
            try:
                from sky_claw.app.db.handoffs import (
                    clave_de_artifact,
                    reconciliar_handoffs_de_deployment,
                )
                from sky_claw.local.tools.artifact_digest import digest_arbol
                from sky_claw.local.tools.dyndolod_runner import DynDOLODRunner

                mods_root = mo2.mods_dir
                game_path = configured_game if isinstance(configured_game, pathlib.Path) else None
                data_dir = game_path / "Data" if game_path is not None else None
                if game_path is not None and data_dir is not None and mods_root is not None:
                    await self._await_startup(
                        reconciliar_handoffs_de_deployment(
                            journal=journal,
                            # F-007: la fuente canónica del nombre del mod es
                            # DynDOLODRunner.TEXGEN_MOD_NAME — el ancla AST de
                            # tests exige que el wiring no hardcodee el literal.
                            mod_texgen=mods_root / DynDOLODRunner.TEXGEN_MOD_NAME,
                            game_key=clave_de_artifact(game_path),
                            mods_root_key=clave_de_artifact(mods_root),
                            data_key=clave_de_artifact(data_dir),
                            expected_profile=active_profile,
                            digest_arbol=digest_arbol,
                        )
                    )
                else:
                    logger.warning(
                        "Reconciliación del handoff de deployment omitida: no hay juego/MO2 "
                        "resolubles para ubicar el artifact físico (best-effort, no bloquea el arranque)"
                    )
            except Exception:
                logger.warning(
                    "Reconciliación del handoff de deployment falló (no bloquea el arranque)",
                    exc_info=True,
                )

            # U-08 (mitad 2): reconciliar el residuo de rollback que sobrevive a una
            # muerte dura. La mitad 1 (#378) cubrió la cancelación cooperativa en
            # clone(); un SIGKILL/OOM/corte de luz evade TODO finally e __aexit__, así
            # que la única red posible es al arrancar. Comparte hook y lock_manager con
            # la reconciliación de U-03 de arriba — mismo guard: si el ritual que
            # produce el residuo está en curso (aun en otra instancia), no se toca.
            # Best-effort: NO debe abortar el arranque.
            #
            # Corre DESPUÉS de la reconciliación de handoff de D2 (orden congelado
            # por test_startup_recovery_order.py): el oracle ya decidió sobre la
            # evidencia física PREVIA a la restauración, y recién ahora este
            # barrido devuelve la generación anterior a su lugar — convergiendo
            # con lo que el camino de cancelación cooperativa ya produce.
            try:
                from sky_claw.local.tools.rollback_reconciler import (
                    PRODUCTOR_DYNDOLOD,
                    construir_productores_de_move_aside,
                    reconcile_orphan_rollback_backups,
                )

                # P2.3 fenced — el startup recovery NO muta la familia DynDOLOD
                # nueva sin demostrar autoridad temporal P2.0. Orden congelado:
                # dyndolod-workspace → dyndolod-ownership → dyndolod-pipeline.
                # `_autoridad_temporal_para_recovery_externo` adquiere workspace +
                # ownership temporal y valida cada root contra su binding real;
                # el reconciliador adquiere DESPUÉS el pipeline. Nunca al revés.
                # Sólo AUTHORIZED incluye a PRODUCTOR_DYNDOLOD; SKIP_OCCUPIED y
                # SKIP_NO_AUTHORITY la eliminan (fail-closed: ownership None =>
                # no se ejecuta la familia nueva).
                ownership_temporal = None
                decision_recovery = DecisionDeRecovery.SKIP_NO_AUTHORITY
                external_roots_validados: tuple[pathlib.Path, ...] = ()
                try:
                    ownership_temporal, external_roots_validados, decision_recovery = await self._await_startup(
                        self._autoridad_temporal_para_recovery_externo(
                            game=configured_game,
                            mo2=mo2,
                        )
                    )
                except Exception:
                    logger.warning(
                        "Autoridad temporal para el recovery externo falló; "
                        "la familia DynDOLOD nueva queda sin reconciliar (no bloquea el arranque).",
                        exc_info=True,
                    )
                    ownership_temporal = None
                    external_roots_validados = ()
                    decision_recovery = DecisionDeRecovery.SKIP_NO_AUTHORITY

                try:
                    productores_base = construir_productores_de_move_aside(
                        mo2_root=mo2.install_root,
                        mods_dir=mo2.mods_dir,
                        game=configured_game,
                        # P2.3: los ACTIVE_TARGET externos salen del registro
                        # durable VALIDADO (el workspace todavía no está resuelto).
                        # Un pathname en JSON sin binding propio demostrado nunca
                        # llega acá.
                        external_work_roots=external_roots_validados,
                    )
                    if decision_recovery is not DecisionDeRecovery.AUTHORIZED or ownership_temporal is None:
                        # Sin autoridad demostrada no se ejecuta la familia
                        # DynDOLOD nueva (ni roots crudos ni los dos mods
                        # empaquetados). El legacy recovery-only, Pandora,
                        # BodySlide y sandbox siguen con su política propia.
                        productores = [p for p in productores_base if p.nombre != PRODUCTOR_DYNDOLOD]
                        if decision_recovery is DecisionDeRecovery.SKIP_OCCUPIED:
                            logger.warning(
                                "Recovery externo de DynDOLOD omitido por ownership vivo "
                                "(familia dyndolod salteada sin mutar; no bloquea el arranque)."
                            )
                        else:
                            logger.warning(
                                "Recovery de la familia DynDOLOD nueva omitido sin autoridad "
                                "demostrada (familia dyndolod salteada sin mutar; no bloquea el arranque)."
                            )
                    else:
                        productores = productores_base
                    await self._await_startup(
                        reconcile_orphan_rollback_backups(
                            # Las raíces y el lock de CADA ritual salen del constructor, no
                            # de acá: barrer el residuo de un ritual mirando el lock de otro
                            # restauraría un backup con la corrida todavía en vuelo. Pandora
                            # además NO deja su residuo bajo `<mo2>/mods` sino junto al
                            # juego, así que sin esa raíz su backup queda huérfano para
                            # siempre.
                            productores=productores,
                            sandbox_root=mo2.data_root / ".skyclaw_sandbox",
                            lock_manager=lock_manager,
                            # P0.2 (ADR 0011): desde P0 el ritual de etapa 9 se toma en
                            # la base durable por usuario. Sin esto el guard de DynDOLOD
                            # miraría el `locks.db` relativo al cwd y vería LIBRE un
                            # ritual en vuelo en otra instancia.
                            coordinacion_etapa9=self.stage9_coordination,
                        )
                    )
                finally:
                    # La autoridad temporal vive SÓLO durante el barrido: se libera
                    # siempre, también por excepción o cancelación, para no wedgiar
                    # el próximo recovery tras una muerte dura.
                    if ownership_temporal is not None:
                        try:
                            await self._await_startup(ownership_temporal.liberar())
                        except Exception:
                            logger.warning(
                                "No se pudo liberar el ownership temporal del recovery "
                                "(la lease expira sola; no bloquea).",
                                exc_info=True,
                            )
            except Exception:
                logger.warning(
                    "Reconciliación de backups de rollback huérfanos falló (no bloquea el arranque)",
                    exc_info=True,
                )

            # BodySlide PR 2c-1 — consumidor `bodyslide-config` del journal de la config
            # (brief D5/C1/P-4). Corre DESPUÉS del barrido de move-aside y bajo el lock
            # `bodyslide-meshes`: restaura sólo con identidad de máquina e instancia,
            # dueño muerto, carpeta física idéntica, terminalidad probada y bytes
            # esperados; si falta algo queda en HOLD y se reporta. Best-effort: nunca
            # bloquea el arranque. Sin `bodyslide_exe` no hay instalación que recuperar.
            config_salteada = False
            try:
                exe_bodyslide = getattr(local_cfg, "bodyslide_exe", None)
                if exe_bodyslide:
                    from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal, identidad_actual
                    from sky_claw.local.tools.rollback_reconciler import reconcile_bodyslide_config_journals

                    exe_dir_bodyslide = pathlib.Path(exe_bodyslide).parent
                    resultado_bodyslide = await self._await_startup(
                        reconcile_bodyslide_config_journals(
                            almacen=AlmacenDeJournal(),
                            exe_dir=exe_dir_bodyslide,
                            identidad_actual=await asyncio.to_thread(identidad_actual, exe_dir_bodyslide),
                            lock_manager=lock_manager,
                        )
                    )
                    config_salteada = resultado_bodyslide.omitido_por_lock
                    for informe in resultado_bodyslide.informes:
                        logger.info(
                            "Journal de BodySlide '%s': %s %s",
                            informe.journal.name,
                            informe.veredicto.value,
                            informe.detalle,
                        )
            except Exception:
                logger.warning(
                    "Recuperación del journal de config de BodySlide falló (no bloquea el arranque)",
                    exc_info=True,
                )

            # BodySlide PR 2d-2c — consumidor `bodyslide-publicacion` del journal de
            # publicación del mod de salida (brief C2/D10). Hermano del de arriba, en su
            # PROPIO try: un fallo de uno no saltea al otro. Mismo lock
            # `bodyslide-meshes`; restaura o descarta el backup sólo con la máquina, la
            # carpeta física de `mods_dir` y el dueño muerto probados, si no HOLD. No
            # depende de `bodyslide_exe`: un journal pendiente protege un mod habilitado
            # aunque la herramienta ya no esté configurada. Sin journals es un no-op.
            try:
                from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal, identidad_de_maquina
                from sky_claw.local.tools.bodyslide_operador import (
                    avisos_de_publicaciones_recuperadas,
                    avisos_de_recuperacion_salteada,
                )
                from sky_claw.local.tools.rollback_reconciler import reconcile_bodyslide_publicaciones

                resultado_publicacion = await self._await_startup(
                    reconcile_bodyslide_publicaciones(
                        almacen=AlmacenDeJournal(),
                        mods_dir=mo2.mods_dir,
                        maquina=await asyncio.to_thread(identidad_de_maquina),
                        lock_manager=lock_manager,
                    )
                )
                self.avisos_de_bodyslide += avisos_de_publicaciones_recuperadas(resultado_publicacion.informes)
                # Las dos toman el mismo lock en momentos distintos: puede soltarse entre la de la config y ésta.
                self.avisos_de_bodyslide += await asyncio.to_thread(
                    avisos_de_recuperacion_salteada,
                    AlmacenDeJournal(),
                    config_salteada or resultado_publicacion.omitido_por_lock,
                )
                for informe in resultado_publicacion.informes:
                    logger.info(
                        "Publicación de BodySlide '%s': %s %s",
                        informe.journal.name,
                        informe.veredicto.value,
                        informe.detalle,
                    )
            except Exception:
                logger.warning(
                    "Recuperación de publicaciones de BodySlide falló (no bloquea el arranque)",
                    exc_info=True,
                )

            # Grass Cache PR-K — consumidor `grass-publicacion` del journal de publicación del
            # caché de pasto por perfil (D-K2). Hermano del de BodySlide, en su PROPIO try y con
            # su PROPIO almacén. Corre bajo el lock `grass-cache` (el del ritual y la publicación);
            # todo `grass-*` que no corresponda a un único perfil de `profiles/` queda en HOLD sin
            # tocarlo. Sin journals es un no-op.
            try:
                from sky_claw.local.tools.bodyslide_journal import identidad_de_maquina
                from sky_claw.local.tools.grass_publicacion import almacen_de_grass
                from sky_claw.local.tools.rollback_reconciler import reconcile_grass_publicaciones

                resultado_grass = await self._await_startup(
                    reconcile_grass_publicaciones(
                        almacen=almacen_de_grass(),
                        mods_dir=mo2.mods_dir,
                        profiles_dir=mo2.data_root / "profiles",
                        maquina=await asyncio.to_thread(identidad_de_maquina),
                        lock_manager=lock_manager,
                    )
                )
                for informe in resultado_grass.informes:
                    logger.info(
                        "Publicación de Grass Cache '%s': %s %s",
                        informe.journal.name,
                        informe.veredicto.value,
                        informe.detalle,
                    )
            except Exception:
                logger.warning(
                    "Recuperación de publicaciones de Grass Cache falló (no bloquea el arranque)",
                    exc_info=True,
                )

            # Grass Cache PR-L — apartados de `overwrite/Grass` que una activación dejó a medias
            # (D-L2/D-L6). Hermano del anterior, en su PROPIO try y DESPUÉS de él: una publicación
            # se recupera antes de devolver el caché al overwrite. Mismo lock `grass-cache`.
            try:
                from sky_claw.local.tools.bodyslide_journal import identidad_de_maquina
                from sky_claw.local.tools.rollback_reconciler import reconcile_grass_apartados

                resultado_apartados = await self._await_startup(
                    reconcile_grass_apartados(
                        data_root=mo2.data_root,
                        maquina=await asyncio.to_thread(identidad_de_maquina),
                        lock_manager=lock_manager,
                    )
                )
                for informe in resultado_apartados.informes:
                    logger.info(
                        "Apartado de Grass Cache '%s': %s %s",
                        informe.journal.name,
                        informe.veredicto.value,
                        informe.detalle,
                    )
            except Exception:
                logger.warning(
                    "Recuperación de apartados de Grass Cache falló (no bloquea el arranque)",
                    exc_info=True,
                )

            # P0 de ADR 0011 — propiedad del `external_work_root`.
            #
            # Corre DESPUÉS del journal y del barrido de residuo, y las dos cosas
            # son requisitos de la transición (§25), no preferencias de orden:
            #
            #   * la sonda de transacción PENDING necesita el journal ABIERTO —
            #     resolver antes dejaba el fail-closed de §25 sin sonda en
            #     producción, o sea sólo vivo en los tests;
            #   * el barrido restaura/descarta el residuo de move-aside, y la
            #     transición se niega a dejar un root viejo con backups sin
            #     reconciliar. Resolver antes rechazaría por una condición que el
            #     paso siguiente del mismo arranque acababa de limpiar.
            #
            # El resultado es un snapshot inmutable del arranque: cambiar la
            # preferencia persiste ahora y se aplica en el PRÓXIMO arranque, nunca
            # en caliente (§2.5 del ADR). Mutar el root en vivo movería el piso
            # debajo de `AppContext`, de las raíces del `PathValidator`, del runner
            # cacheado, del reconciliador y de las transacciones activas.
            #
            # ATENCIÓN — esto es CAPACIDAD, no activación: el runner de etapa 9
            # sigue emitiendo su `-o:` productivo de siempre
            # (`output_targets.dyndolod_output_target`). Activar estos subroots es
            # PR-2, y reabre el gate de lanzamiento T5.
            self.dyndolod_workspace = await self._await_startup(
                self._resolver_workspace_de_dyndolod(
                    local_cfg=local_cfg,
                    game=configured_game,
                    mo2=mo2,
                    journal=journal,
                )
            )

            # P2.0 — la lease LARGA de ownership del snapshot vivo se conserva
            # mientras este contexto viva y se libera en su shutdown. El push va
            # DESPUÉS de la resolución y ANTES del cierre de la coordinación
            # (que se registró más arriba): el LIFO del exit stack hace que la
            # liberación corra después de cerrar los consumidores del runtime y
            # antes de que la DB de la lease se cierre. `WorkspaceResuelto` sin
            # ownership (`None`) no ocurre en este camino: toda resolución
            # exitosa adquirió su lease; el `None` del resolver (NO CONFIGURADO)
            # no registra nada.
            if self.dyndolod_workspace is not None:
                self._push_startup_cleanup(self._liberar_ownership_del_workspace, self.dyndolod_workspace)

            # E3-R3 — backend de spawn de TexGen/DynDOLOD. Corre DESPUÉS de resolver
            # el workspace porque los `-o:` por herramienta salen de su root, y con
            # el broker YA iniciado (arriba). Siempre se ASIGNA: `None` significa
            # "standalone pedido", nunca "no se llegó a resolver" — pedir brokered y
            # no poder cumplirlo produce el guard fail-closed, no `None`.
            self.dyndolod_spawn_strategy = self._resolver_estrategia_de_dyndolod(
                local_cfg=local_cfg,
                broker=broker,
                instance_id=instance_id,
                active_profile=active_profile,
                mo2=mo2,
                game=configured_game,
                workspace=self.dyndolod_workspace,
            )

            # PR-4a (ADR 0019) — backend de Synthesis. Mismo momento y mismas fuentes que
            # DynDOLOD: broker YA iniciado y el `HITLGuard` de esta generación (la Fase 1
            # pide aprobación de egress). Siempre se ASIGNA.
            self.synthesis_cableado = self._resolver_cableado_de_synthesis(
                local_cfg=local_cfg,
                broker=broker,
                instance_id=instance_id,
                hitl=hitl,
                cli_guardado=cli_guardado,
            )

            # T-27 — quién lanza a Pandora. Mismo momento y mismas fuentes. Siempre se ASIGNA, y
            # antes del registry del agente, que recibe el mismo objeto que la GUI.
            self.pandora_lanzador = self._resolver_lanzador_de_pandora(
                local_cfg=local_cfg,
                broker=broker,
                instance_id=instance_id,
                active_profile=active_profile,
                mo2=mo2,
                game=configured_game,
            )

            # Auditoría FOMOD: el motor (parser/resolver/installer) existía pero
            # nunca se cableó — las tools preview_mod_installer /
            # install_mod_from_archive / resolve_fomod respondían "not configured".
            # Comparte el PathValidator de la app: todo I/O del instalador queda
            # sandboxeado contra mo2_root / staging / install_dir.
            from sky_claw.local.fomod.installer import FomodInstaller
            from sky_claw.local.fomod.plugin_state import MO2PluginStateProvider

            fomod_installer = FomodInstaller(
                path_validator=validator,
                # Estado de plugins/mods instalados para evaluar fileDependency
                # de FOMOD (parches condicionados a mods presentes/ausentes).
                file_state_provider=MO2PluginStateProvider(
                    data_root=mo2.data_root,
                    mods_dir=mo2.mods_dir,
                    profile=active_profile,
                ),
            )

            # #661: la etapa 9 desde Telegram / `/api/chat` corre como TRABAJO en
            # segundo plano (el round del router corta a 120 s) y delega en el
            # servicio que la GUI publique después; el aviso de fin viaja por la
            # superficie de avisos del guard (Telegram). El cleanup va DESPUÉS de
            # la lease del workspace en el stack: corre antes de liberarla, así
            # que un trabajo vivo se cancela y limpia con el ownership todavía
            # tomado.
            from sky_claw.app.agent.tools.lod_tools import GestorDeTrabajosDeLods
            from sky_claw.app.orchestrator.dyndolod_desatendido_hitl import AprobadorDesatendidoHITL

            # El override del guard de etapas previas (SOP §5.2) es del operador,
            # por el MISMO guard remoto y con la categoría no auto-aprobable.
            lod_jobs = GestorDeTrabajosDeLods(
                proveedor_de_servicio=lambda: self.servicio_de_etapa9,
                notificar=hitl.notify_operator,
                aprobar_sin_etapas_previas=AprobadorDesatendidoHITL(hitl_guard=hitl).aprobar_sin_etapas_previas,
                consultar_cuarentena=self.estado_de_cuarentena_vfs,
            )
            self.lod_jobs = lod_jobs
            self._push_startup_cleanup(lod_jobs.cerrar)

            # ADR 0018: la admisión al xEdit Bridge desde el agente espera una decisión
            # humana y copia hasta 900 s, más que el round del router (120 s): corre como
            # trabajo en segundo plano y avisa por el MISMO canal del guard. Su cleanup
            # cancela una admisión viva al apagar (la cancelación mata el proceso del bridge).
            from sky_claw.app.agent.tools.xedit_bridge_tools import GestorDeAdmisionesNativas

            admisiones_nativas = GestorDeAdmisionesNativas(notificar=hitl.notify_operator)
            self.admisiones_nativas = admisiones_nativas
            self._push_startup_cleanup(admisiones_nativas.cerrar)

            # PR 2c-2a (R-8): BodySlide desde el agente corre como trabajo en segundo plano: el
            # round del router cancela a los 120 s y, desde 2c-1, cancelar con el proceso
            # lanzado deja la config en HOLD. El cleanup cancela la corrida viva al apagar
            # (misma regla: HOLD si estaba lanzada, nunca una restauración a ciegas).
            from sky_claw.app.agent.tools.bodyslide_tools import GestorDeTrabajosDeBodySlide

            bodyslide_jobs = GestorDeTrabajosDeBodySlide(notificar=hitl.notify_operator)
            self.bodyslide_jobs = bodyslide_jobs
            self._push_startup_cleanup(bodyslide_jobs.cerrar)

            # PR-4b1 (ADR 0019 §2.6): Synthesis desde el agente corre como trabajo en segundo plano
            # sobre la entrada del dispatcher que el bootloader publica después (misma strategy que la
            # GUI). El cleanup cancela la corrida viva al apagar; la strategy resuelve su TX diferida.
            from sky_claw.app.agent.tools.synthesis_tools import GestorDeTrabajosDeSynthesis

            synthesis_jobs = GestorDeTrabajosDeSynthesis(
                proveedor_de_entrada=lambda: self.entrada_de_synthesis,
                notificar=hitl.notify_operator,
            )
            self.synthesis_jobs = synthesis_jobs
            self._push_startup_cleanup(synthesis_jobs.cerrar)

            # GUI y agente comparten la ranura. El supervisor publica la entrada tras abrir el journal.
            from sky_claw.app.agent.tools.grass_tools import GestorDeTrabajosDeGrass

            grass_jobs = GestorDeTrabajosDeGrass(
                proveedor_de_entrada=lambda: self.entrada_de_grass,
                notificar=hitl.notify_operator,
            )
            self.grass_jobs = grass_jobs
            self._push_startup_cleanup(grass_jobs.cerrar)

            # Servicio ÚNICO de LOOT (ancla: tests/test_loot_servicio_unico.py). La
            # propiedad: lock, journal, snapshots, preflight, masterlist y guardia
            # VFS protegen igual a la GUI y al agente sólo si los DOS usan la MISMA
            # instancia. Antes la GUI armaba la suya en el composition root y el
            # agente otra en cada llamada (sin `require_vfs` ni `path_resolver`), y
            # cada argumento nuevo había que cablearlo dos veces (#190, #240, #243,
            # A3 #1176, PR-B). Los cimientos son los que ya compartían: mismo
            # locks.db/journal.db (base durable), mismos snapshots, mismo runner VFS,
            # mismo gateway; el resolver es el de la sesión (mismo perfil e
            # instalación que el del supervisor).
            from sky_claw.local.loot.masterlist_provision import GatewayMasterlistFetcher
            from sky_claw.local.tools.loot_service import LootSortingService

            loot_service = LootSortingService(
                lock_manager=lock_manager,
                snapshot_manager=snapshot_manager,
                path_resolver=path_service,
                path_validator=validator,
                loot_runner=vfs_loot_runner,
                # Productivo: nunca degrada a un subprocess LOOT standalone.
                require_vfs=True,
                journal=journal,
                # A3 (#1176): el perfil de la sesión también para el resolver de
                # load order, aunque el `path_resolver` no pueda resolver la raíz.
                profile=active_profile,
                masterlist_fetcher=(
                    GatewayMasterlistFetcher(self.network.gateway) if self.network.gateway is not None else None
                ),
            )
            self.loot_service = loot_service

            from sky_claw.app.agent.tools.xedit_sesion import ProveedorXEditLectura

            # --xedit-exe también trae el valor inicial del TOML. No resucitarlo si la
            # configuración lo retira mientras el chat sigue abierto.
            xedit_cli = str(xedit_exe) if xedit_exe and not local_cfg.xedit_exe else ""
            tool_registry = AsyncToolRegistry(
                registry=self.database.registry,
                xedit_runner_provider=ProveedorXEditLectura(
                    resolver=path_service,
                    validator=validator,
                    ruta_configurada=lambda: str(local_cfg.xedit_exe or xedit_cli),
                ),
                mo2=mo2,
                sync_engine=sync_engine,
                loot_service=loot_service,
                hitl=hitl,
                downloader=self.network.downloader,
                fomod_installer=fomod_installer,
                tools_installer=tools_installer,
                install_dir=install_dir,
                # Consolidation (obs #187): AnimationHub was removed. run_pandora /
                # run_bodyslide resolve their M-02/M-03 runners lazily from
                # local_cfg.pandora_exe / bodyslide_exe at call time. The
                # validator sandboxes those config-supplied exe paths (PR #171).
                path_validator=validator,
                local_cfg=local_cfg,
                config_path=config_path,
                # Audit #190: lock compartido con el orquestador (instalación, Pandora, BodySlide).
                lock_manager=lock_manager,
                snapshot_manager=snapshot_manager,
                # T-26 (follow-up de #243): caja negra de vuelo de las tools mutantes del agente.
                journal=journal,
                # TASK-013 P1: thread the NetworkGateway so all egress tools enforce
                # Zero-Trust allow-list policy (fixes Copilot review comment on PR #78).
                gateway=self.network.gateway,
                # T2-07: per-session tool allowlist (None = all tools permitted).
                allowed_tools=allowed_tools,
                session_id=session_id,
                mo2_profile=active_profile,
                vfs_broker=broker,
                vfs_instance_id=instance_id if broker is not None else None,
                pandora_lanzador=self.pandora_lanzador,
                lod_jobs=lod_jobs,
                admisiones_nativas=admisiones_nativas,
                bodyslide_jobs=bodyslide_jobs,
                synthesis_jobs=synthesis_jobs,
                grass_jobs=grass_jobs,
                # ADR 0016 (H-1, PR B): el MISMO resolver que arma el dispatcher de la
                # GUI. Sin esto la etapa 6 asistida del agente LLM no puede ubicar el
                # `plugins.txt` del perfil ni la superposición del artefacto.
                path_resolver=path_service,
                wrye_bash_service=self.wrye_bash_service,
            )
            # PR 4b2a (D-L): la GUI usa los MISMOS resolvedores de BodySlide que este registry.
            self.bodyslide_cableado = tool_registry.bodyslide_cableado
            self.tool_registry = tool_registry

            history_db = str(ruta_derivada_de_db(self._args.db_path, "_history"))
            mo2_profile_path = mo2.data_root / "profiles" / active_profile

            # F1: provisionar el vault (si SKYCLAW_VAULT_MASTER_KEY está seteada)
            # y cablearlo al router para habilitar el hot-swap Zero-Trust de
            # credenciales. Sin la env var, vault=None y el router se comporta
            # como hasta ahora (reload_provider → False).
            vault_db = str(ruta_derivada_de_db(self._args.db_path, "_vault"))
            credential_vault = await self._await_startup(
                self._provision_credential_vault(provider_name, api_key or "", vault_db)
            )

            router = LLMRouter(
                provider=provider,
                tool_registry=tool_registry,
                db_path=history_db,
                system_prompt=_build_system_prompt(active_profile),
                registry_db=str(self._args.db_path),
                mo2_profile=str(mo2_profile_path),
                gateway=self.network.gateway,
                vault=credential_vault,
                # Falta la API key → router sin proveedor (el chat lo avisa), nunca Ollama.
                arrancar_sin_proveedor=True,
                nombre_proveedor=provider_name,
                # Inyección y PII sobre el mensaje del usuario en vivo; sin el
                # detector de rutas, que bloquearía respuestas con rutas de MO2.
                guardrail=construir_guardrail_del_agente(),
                # M-01.1: history DB via DatabaseLifecycleManager (WAL recovery,
                # hardened pragmas, coordinated shutdown_all checkpoint).
                lifecycle=self.lifecycle.manager,
            )
            self._push_startup_cleanup(self._close_router, router)
            await self._await_startup(router.open())

            polling: TelegramPolling | None = None
            if sender is not None and getattr(self._args, "mode", "cli") != "telegram":
                webhook_handler = TelegramWebhook(
                    router=router,
                    sender=sender,
                    session=session,
                    hitl=hitl,
                    authorized_user_id=operator_chat_id,
                    hitl_registry=self.telegram_hitl_registry,
                    golden_master_coordinator=golden_master_coordinator,
                )
                polling = TelegramPolling(
                    token=bot_token,
                    webhook_handler=webhook_handler,
                    gateway=gateway,
                    session=session,
                    authorized_chat_id=operator_chat_id,
                )
                self._cleanup_polling_registrado = polling
                self._push_startup_cleanup(self._stop_polling, polling)
                await self._await_startup(polling.start())
                logger.info("Telegram polling started")

            logger.info("start_full complete")
            self.sandbox_validator = validator
            # Perfil MO2 de la sesión, publicado para que los consumidores que se
            # construyen FUERA de start_full lo reciban — el `SupervisorAgent` del
            # bootloader de la GUI, sobre todo: sin esto quedaba en "Default" y la
            # GUI corría sus rituales sobre otro perfil que el agente.
            self.mo2_profile = active_profile
            self.install_dir = install_dir
            # Instalación MO2 seleccionada (mo2_root), publicada por la misma razón
            # que mo2_profile: el `SupervisorAgent` del bootloader se construye FUERA
            # de start_full y debe recibir esta MISMA instalación para que su
            # PathResolutionService no re-decida vía MO2_PATH/auto-detección.
            self.mo2_install_dir = mo2_root
            self.skyrim_install_dir = skyrim_path
            self.sender = sender
            self.operator_chat_id = operator_chat_id
            self._operator_chat_id_resuelto = True
            self.hitl = hitl
            self.sync_engine = sync_engine
            self.tools_installer = tools_installer
            self.router = router
            self.polling = polling
            self.cofre = ControladorCofre(
                lambda: self._golden_master_objetivo,
                lambda: self.golden_master_coordinator,
                configurar=self._configurar_cofre,
            )
            self._full_start_committed = True
            full_published = True
            if ids_sin_datos:
                # Recién con el arranque publicado: desde acá la cancela stop(), antes de cerrar la base y la red.
                self._completar_mods = self._track_task(
                    sync_engine.run(session, profile=active_profile, solo=ids_sin_datos),
                    name="completar-mods-con-nexus",
                )

        except BaseException:
            raise

    async def _start_all_inner(self, al_completar_base: Callable[[], None] | None = None) -> None:
        # Estas llamadas públicas son parte del contrato observable. Al correr
        # desde el owner son reentrantes y no vuelven a tomar el lock.
        await self.start_minimal()
        if al_completar_base is not None:
            al_completar_base()
        await self.start_full()

    async def start(self, *, al_completar_base: Callable[[], None] | None = None) -> None:
        """Initialize all components.

        ``al_completar_base`` avisa que terminó :meth:`start_minimal`: la pantalla de carga de la GUI pasa de etapa.
        """
        operacion = functools.partial(self._start_all_inner, al_completar_base)
        if self._is_reentrant_startup():
            await operacion()
            return
        await self._run_startup(operacion, publishes_full=True)

    async def _configurar_cofre(self, opciones: dict[str, str]) -> None:
        if not self._full_start_committed or self._stopping or self.config_path is None:
            raise ConfiguracionCofreError("Esperá a que Sky-Claw termine de arrancar.")
        config_path = self.config_path
        config = await asyncio.to_thread(Config, config_path)
        if config.as_dict.get("golden_master") or self._golden_master_objetivo is not None:
            raise ConfiguracionCofreError("Ya hay ubicaciones guardadas para el cofre.")
        datos = {"golden_master": opciones}
        objetivo = resolver_objetivo_golden_master_desde_config(datos, config_path=config_path)
        if objetivo is None:
            raise ConfiguracionCofreError("No se pudo comprobar la configuración del cofre.")
        origen = objetivo.outgoing_manual_runtime_root or objetivo.managed_source_root
        if not config.skyrim_path or pathlib.Path(config.skyrim_path) != origen:
            raise ConfiguracionCofreError("Elegí la instancia de MO2 que apunta al Skyrim configurado en Sky-Claw.")
        await persistir_campo_bloqueante(config_path, "golden_master", opciones)
        self._golden_master_objetivo = objetivo
        if self.sender is not None:
            await asegurar_coordinador_golden_master(
                self,
                sender=self.sender,
                authorized_user_id=self.operator_chat_id,
                local_cfg=datos,
            )

    async def _cerrar_golden_master(self, coordinador: CoordinadorTelegramGoldenMaster) -> None:
        """Callback for AsyncExitStack: cierra el coordinador HITL de Golden Master."""
        try:
            await coordinador.cerrar()
        finally:
            if self.golden_master_coordinator is coordinador:
                self.golden_master_coordinator = None
            if self._cleanup_gm_registrado is coordinador:
                self._cleanup_gm_registrado = None

    async def _stop_polling(self, polling: TelegramPolling) -> None:
        """Callback for AsyncExitStack: stop Telegram polling."""
        try:
            await polling.stop()
        finally:
            if self.polling is polling:
                self.polling = None
            if self._cleanup_polling_registrado is polling:
                self._cleanup_polling_registrado = None

    async def descargar_mod_por_id(self, nexus_id: int, file_id: int | None = None) -> dict[str, Any]:
        """PR-10 (P6b): pide una descarga de Nexus por la MISMA puerta que el agente LLM.

        Pasa por ``AsyncToolRegistry.execute("download_mod", ...)``: validación estricta de parámetros, allowlist de la
        sesión y la aprobación HITL obligatoria de ``nexus_tools.download_mod``. Nunca lanza: un registry ausente o un
        rechazo vuelve como ``{"success": False, "message": ...}`` para que la GUI lo muestre.
        """
        registry = self.tool_registry
        if registry is None:
            return {
                "success": False,
                "message": "El agente todavía no está listo para descargar (falta el registro de herramientas).",
            }
        argumentos: dict[str, Any] = {"nexus_id": nexus_id}
        if file_id is not None:
            argumentos["file_id"] = file_id
        try:
            crudo = await registry.execute("download_mod", argumentos)
        except Exception as exc:  # noqa: BLE001 — allowlist, validación o fallo de la tool: se informa, no se propaga
            logger.warning("Descarga por id rechazada: nexus_id=%s file_id=%s: %s", nexus_id, file_id, exc)
            return {"success": False, "message": str(exc) or type(exc).__name__}
        try:
            resultado = json.loads(crudo)
        except (TypeError, ValueError):
            return {"success": False, "message": f"Respuesta inesperada de download_mod: {str(crudo)[:200]}"}
        return resultado if isinstance(resultado, dict) else {"success": False, "message": str(resultado)[:200]}

    def estado_de_cuarentena_vfs(self) -> dict[str, Any] | None:
        """H-4: la cuarentena del broker VFS tal como la ven el agente (``lods_status``) y la GUI (``None`` si no hay).

        ``liberable``: es la del lock huérfano sin trabajos en curso, la única que la GUI deja liberar con el broker
        vivo (rig MVP 2026-12-07, P12). El resto se libera con ``--mode vfs-quarantine`` y Sky-Claw cerrado.
        """
        broker = self.vfs_broker
        razon = None if broker is None else broker.quarantine_reason
        if razon is None:
            return None
        liberable = getattr(broker, "cuarentena_liberable_por_el_operador", False) is True
        return {
            "activa": True,
            "razon": razon,
            "liberable": liberable,
            "como_liberar": como_liberar(self.mo2_install_dir, sin_trabajo=liberable),
        }

    def avisar_cierre_de_sky_claw(self) -> None:
        """Publica el apagado al broker común de la GUI y del agente antes de drenar."""
        if self.vfs_broker is not None:
            self.vfs_broker.avisar_cierre_de_sky_claw()

    def operacion_externa_en_curso(self) -> str | None:
        """Qué operación de esta instancia no puede cortarse al cerrar, o ``None`` (rig MVP P21).

        Cubre las dos superficies (GUI y agente LLM) porque mira los recursos, no quién los pidió: el lock de
        instancia del broker VFS (todo job y sesión, también los que el agente deja en segundo plano) y las mutaciones
        de load-order en vuelo.
        """
        from sky_claw.app.db.load_order_coordination import hay_mutacion_de_load_order_en_vuelo

        coordinador = self.golden_master_coordinator
        if coordinador is not None and (aviso := coordinador.aviso_cierre_cofre):
            return aviso
        # Corridas en segundo plano del agente: no todas pasan por el broker (DynDOLOD standalone es un subproceso
        # local). Se enumeran TODOS los gestores; el ancla ``test_el_cierre_consulta_todos_los_gestores_del_agente``
        # rompe si aparece uno nuevo sin consultarse acá.
        for gestor, que in (
            (self.lod_jobs, "una generación de LODs (etapa 9) del agente"),
            (self.synthesis_jobs, "una corrida de Synthesis del agente"),
            (self.grass_jobs, "una operación de caché de pasto"),
            (self.bodyslide_jobs, "una corrida de BodySlide del agente"),
            (self.admisiones_nativas, "una admisión al xEdit Bridge del agente"),
        ):
            consulta = getattr(gestor, "en_curso", None)
            if callable(consulta) and consulta():
                return que
        servicio = self.servicio_de_etapa9
        if servicio is not None and getattr(servicio, "corrida_en_curso", False) is True:
            return "una generación de LODs (etapa 9)"
        broker = self.vfs_broker
        if broker is not None and broker.trabajo_en_curso:
            return "una herramienta corriendo dentro de MO2"
        if hay_mutacion_de_load_order_en_vuelo():
            return "una escritura del orden de carga"
        return None

    async def liberar_cuarentena_vfs(self, evidencia: str) -> None:
        """Libera desde la GUI la cuarentena del lock huérfano (rig MVP 2026-12-07, P12). Fail-closed.

        Hermano de ``--mode vfs-quarantine release``: los dos exigen evidencia no vacía y dejan el registro
        ``CRITICAL`` (acá lo escribe ``release_quarantine`` del broker vivo, que además limpia su estado en memoria;
        la CLI no puede, porque corre sin broker). Cualquier cuarentena que no sea la liberable se rechaza.
        """
        if not isinstance(evidencia, str) or not evidencia.strip():
            raise VfsBrokerError("se requiere evidencia explícita (qué verificaste) para levantar la cuarentena")
        broker = self.vfs_broker
        if broker is None or broker.quarantine_reason is None:
            raise VfsBrokerError("la instancia de MO2 no está en cuarentena: no hay nada que liberar")
        if not broker.cuarentena_liberable_por_el_operador:
            raise VfsBrokerError(f"esta cuarentena no se libera desde la GUI: {como_liberar(self.mo2_install_dir)}")
        await broker.release_quarantine(evidence=evidencia.strip())

    def _exe_de_bodyslide(self) -> pathlib.Path | None:
        """El ``BodySlide.exe`` que usan las corridas de esta sesión. Puede tocar el disco: llamar en un hilo."""
        runner = None if self.bodyslide_cableado is None else self.bodyslide_cableado.runner()
        return None if runner is None else runner.config.bodyslide_exe

    async def estado_de_bodyslide(self) -> EstadoParaLaVentana:
        """Qué dejó pendiente BodySlide y si el botón de «Forjar Cuerpos» puede resolverlo ahora. No escribe.

        Una corrida en curso también tiene su journal abierto, y no es una traba. Por eso se mira el lock del recurso
        antes y después de leer: con el recurso tomado no hay nada que decir.
        """
        from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal
        from sky_claw.local.tools.bodyslide_operador import EstadoParaLaVentana, estado_para_la_ventana
        from sky_claw.local.tools.output_targets import BODYSLIDE_MESHES_RESOURCE_ID

        lock_manager, mo2 = self.lock_manager, self.mo2
        if lock_manager is None:
            return EstadoParaLaVentana()

        async def _en_uso() -> bool:
            info = await lock_manager.get_lock_info(BODYSLIDE_MESHES_RESOURCE_ID)
            # Un candado de un Sky-Claw que ya no existe no es una corrida en curso: el botón tiene que verse, y su
            # restauración lo suelta con la misma pregunta (``_bajo_el_lock_del_ritual``).
            return info is not None and not info.is_expired and not info.de_un_proceso_muerto

        def _leer() -> EstadoParaLaVentana:
            mods_dir = None if mo2 is None else mo2.mods_dir
            return estado_para_la_ventana(AlmacenDeJournal(), exe=self._exe_de_bodyslide(), mods_dir=mods_dir)

        if await _en_uso():
            return EstadoParaLaVentana()
        estado = await asyncio.to_thread(_leer)
        return EstadoParaLaVentana() if await _en_uso() else estado

    async def restaurar_config_de_bodyslide(self, evidencia: str) -> str:
        """Vuelve BodySlide a la configuración de antes de construir y dice dónde quedó la copia. Fail-closed.

        Hermano de ``--mode bodyslide-recovery --bodyslide-recovery-action restore-original``: las mismas pruebas y el
        mismo registro ``CRITICAL``, pero restaura en el acto en vez de esperar al próximo arranque. También cierra la
        corrida que se cortó con BodySlide en marcha, que en la terminal pide antes ``confirm-terminal``: que no quede
        ningún proceso lo comprueba Sky-Claw.
        """
        from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal
        from sky_claw.local.tools.bodyslide_operador import AccionDelOperadorRechazadaError
        from sky_claw.local.tools.rollback_reconciler import restaurar_config_de_bodyslide_por_operador

        exe = await asyncio.to_thread(self._exe_de_bodyslide)
        if exe is None or self.lock_manager is None:
            raise AccionDelOperadorRechazadaError("BodySlide no está configurado, o Sky-Claw no terminó de arrancar")
        autorizada = await restaurar_config_de_bodyslide_por_operador(
            almacen=AlmacenDeJournal(), exe=exe, lock_manager=self.lock_manager, evidencia=evidencia
        )
        copia = "" if autorizada.copia is None else f" La que había quedó copiada en '{autorizada.copia}'."
        return f"Listo: BodySlide volvió a la configuración que tenía antes de construir.{copia}"

    async def _close_vfs_broker(self, broker: VfsExecutionBroker) -> None:
        """Cierra IPC VFS y retira referencias publicadas por esta generacion."""
        try:
            await broker.close()
        finally:
            if self.vfs_broker is broker:
                self.vfs_broker = None
                self.vfs_instance_id = None
                self.vfs_loot_runner = None
                self.loot_service = None
                self.dyndolod_spawn_strategy = None
                self.synthesis_cableado = None
                self.pandora_lanzador = None

    async def _close_router(self, router: LLMRouter) -> None:
        """Callback for AsyncExitStack: close LLM router."""
        try:
            await router.close()
        finally:
            if self.router is router:
                self.router = None

    # ------------------------------------------------------------------
    # F1 — CredentialVault: hot-swap Zero-Trust de credenciales LLM
    # ------------------------------------------------------------------

    @staticmethod
    def _read_vault_master_key() -> str:
        """Master-key del vault, leído UNA vez en el boundary (directiva H-04).

        Fuente: env var ``SKYCLAW_VAULT_MASTER_KEY`` (prefijo ``SKYCLAW_``, no
        ``SKY_CLAW_``, para no ser barrido por los overrides de ``Config``).
        Vacío/whitespace ⇒ ausente (hot-swap deshabilitado, backward-compatible).
        """
        return (os.environ.get("SKYCLAW_VAULT_MASTER_KEY") or "").strip()

    def _construct_credential_vault(self, master_key: str, db_path: str) -> CredentialVault:
        """Construye el vault SIN inicializar (salt junto al DB para aislar).

        No adquiere conexión: el constructor solo hace el hardening del salt y
        arma el pool (lazy — la conexión se crea en el primer ``acquire``). Esto
        permite registrar la compensación de cierre ANTES de ``initialize()``.
        """
        salt_dir = pathlib.Path(db_path).parent / "vault_salt"
        return CredentialVault(db_path=db_path, master_key=master_key, salt_dir=salt_dir)

    async def _build_credential_vault(self, master_key: str, db_path: str) -> CredentialVault:
        """Construye e inicializa el vault (salt colocado junto al DB para aislar)."""
        vault = self._construct_credential_vault(master_key, db_path)
        await vault.initialize()
        return vault

    async def _provision_credential_vault(
        self, provider_name: str, api_key: str, db_path: str
    ) -> CredentialVault | None:
        """Provisiona el vault si hay master-key; None si no (comportamiento actual).

        Cuando se provisiona: registra el cierre ordenado y **siembra** la clave
        del provider activo bajo ``{provider}_api_key`` para que ``reload_provider``
        sea funcional (no solo alcanzable) — sin la semilla, ``get_secret`` daría
        ``None`` y el hot-swap seguiría devolviendo ``False``.

        La siembra es **seed-if-absent**: la bóveda es la fuente de verdad del
        secreto vivo, así que una clave rotada en caliente sobrevive a los
        reinicios en vez de ser pisada por la de ``Config`` (que solo bootstrapea
        la primera vez).
        """
        master_key = self._read_vault_master_key()
        if not master_key:
            logger.info("Hot-swap de credenciales Zero-Trust deshabilitado: SKYCLAW_VAULT_MASTER_KEY no configurada.")
            return None
        vault = self._construct_credential_vault(master_key, db_path)
        # Registrar la compensación ANTES del primer await de adquisición:
        # initialize() abre una conexión en el pool, así que si falla a mitad
        # (DB read-only/locked, o salt débil en Windows) el rollback de startup
        # debe poder cerrar el vault igual. Invariante de #338 (registrar antes
        # de adquirir); antes se registraba después de initialize → fuga.
        self._push_startup_cleanup(self._close_vault, vault)
        await vault.initialize()
        if api_key:
            # La bóveda es la fuente de verdad del secreto vivo: solo se siembra
            # si NO existe (seed-if-absent). Un set_secret incondicional
            # (INSERT OR REPLACE) pisaría una credencial rotada en caliente con
            # la de Config en cada arranque — pudiendo re-inyectar una revocada,
            # que es justo lo que el hot-swap Zero-Trust existe para evitar.
            secret_name = f"{provider_name}_api_key"
            if await vault.get_secret(secret_name) is None:
                await vault.set_secret(secret_name, api_key)
            else:
                # La bóveda ya tiene la credencial: es la fuente de verdad, no se
                # re-siembra desde Config (una rotación en caliente sobrevive al
                # reinicio). Se loguea SOLO el provider — nunca el nombre del
                # secreto ni su valor — para no exponer datos sensibles.
                logger.info(
                    "La bóveda ya tiene la credencial de '%s'; se conserva (fuente de verdad) y "
                    "no se re-siembra desde Config. Para imponer una clave nueva, rotá vía la "
                    "bóveda o limpiá el secreto.",
                    provider_name,
                )
        self.credential_vault = vault
        logger.info("🔐 CredentialVault cableado al router — hot-swap Zero-Trust habilitado.")
        return vault

    async def _close_vault(self, vault: CredentialVault) -> None:
        """Callback para AsyncExitStack: cierra el vault y nulea la referencia."""
        try:
            await vault.close()
        finally:
            if self.credential_vault is vault:
                self.credential_vault = None

    async def stop(self) -> None:
        """Invalida el startup activo y cierra recursos sin esperar I/O infinito."""
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("AppContext stop requiere un asyncio.Task")
        if task is self._active_stop_task:
            return
        if task is self._active_startup_task:
            raise RuntimeError("stop() no puede ejecutarse desde el startup owner")

        async with self._stop_lock:
            self._active_stop_task = task
            self._stopping = True
            self.avisar_cierre_de_sky_claw()
            if self.sync_engine is not None:
                self.sync_engine.cerrar_admision_de_mods()
            self._full_start_committed = False
            self._stop_epoch += 1
            active_startup = self._active_startup_task
            try:
                if active_startup is not None and not active_startup.done():
                    active_startup.cancel()
                    done, _ = await asyncio.wait(
                        {active_startup},
                        timeout=self._startup_shutdown_timeout_s,
                    )
                    if active_startup not in done:
                        raise TimeoutError(f"startup did not stop within {self._startup_shutdown_timeout_s:.3f}s")

                if active_startup is not None and active_startup.done():
                    try:
                        active_startup.result()
                    except asyncio.CancelledError:
                        pass
                    except BaseException:
                        logger.warning(
                            "Startup terminó con error durante stop(); se continúa el cleanup",
                            exc_info=True,
                        )

                async with self._lifecycle_lock:
                    # #661 (review CodeRabbit, PR #740): el trabajo remoto de etapa
                    # 9 NO es una task de fondo de este contexto, y su cancelación
                    # hace rollback y publica el evento terminal contra el journal,
                    # los locks y el bus DEL SUPERVISOR — que sí es task de fondo y
                    # los cierra al cancelarse. Por eso va primero.
                    lods_timeout = await self._cerrar_trabajos_de_lods()
                    # PR-4b1 (review Codex #1045, P1): hermano de la etapa 9. La corrida de Synthesis del
                    # agente corre la strategy del dispatcher DEL SUPERVISOR (journal, locks, TX diferida):
                    # cancelarla después de cerrar el supervisor resolvería su TX contra recursos cerrados.
                    synthesis_timeout = await self._cerrar_trabajos_de_synthesis()
                    grass_timeout = await self._cerrar_trabajos_de_grass()
                    background_tasks = set(self._background_tasks)
                    for background_task in background_tasks:
                        background_task.cancel()
                    # P0-2: el timeout NO puede abortar acá. Con un raise directo,
                    # UNA sola task que tarda en morir salteaba
                    # _close_cleanup_generation() y el AsyncExitStack entero quedaba
                    # sin desenrollar: WAL sin checkpoint, locks distribuidos sin
                    # liberar, broker / sesión HTTP / vault abiertos. Se difiere:
                    # primero se libera lo que sí se puede, después se propaga.
                    tasks_timeout: TimeoutError | None = lods_timeout or synthesis_timeout or grass_timeout
                    if background_tasks:
                        done, pending = await asyncio.wait(
                            background_tasks,
                            timeout=self._startup_shutdown_timeout_s,
                        )
                        if pending:
                            tasks_timeout = TimeoutError(
                                f"background tasks did not stop within {self._startup_shutdown_timeout_s:.3f}s"
                            )
                        await asyncio.gather(*done, return_exceptions=True)
                        self._background_tasks.difference_update(done)

                    # El chat o el panel pueden haber terminado antes que el reemplazo y la relectura.
                    mods_timeout = await esperar_cambios_de_mods(self.sync_engine, self._startup_shutdown_timeout_s)
                    tasks_timeout = tasks_timeout or mods_timeout

                    try:
                        if (
                            self.golden_master_coordinator is not None
                            and self.golden_master_coordinator is not self._cleanup_gm_registrado
                        ):
                            self._cleanup_gm_registrado = self.golden_master_coordinator
                            self._push_startup_cleanup(
                                self._cerrar_golden_master,
                                self.golden_master_coordinator,
                            )
                        if self.polling is not None and self.polling is not self._cleanup_polling_registrado:
                            self._cleanup_polling_registrado = self.polling
                            self._push_startup_cleanup(self._stop_polling, self.polling)
                        await self._close_cleanup_generation(
                            timeout_s=self._startup_shutdown_timeout_s,
                        )
                    except BaseException:
                        if tasks_timeout is not None:
                            logger.warning(
                                "El cleanup también falló durante stop(); el timeout de tasks "
                                "de fondo queda solo en el log: %s",
                                tasks_timeout,
                            )
                        raise
                    finally:
                        self._sanitize_full_references()

                    if tasks_timeout is not None:
                        raise tasks_timeout

                    self._minimal_started_epoch = None
                    self._stopping = False
            finally:
                if self._active_stop_task is task:
                    self._active_stop_task = None

    async def _cerrar_trabajos_de_lods(self) -> TimeoutError | None:
        """Cancela el trabajo remoto de etapa 9 (#661) con el plazo de ``stop()``.

        Devuelve el ``TimeoutError`` diferido si el trabajo no terminó a tiempo:
        igual que con las tasks de fondo (P0-2), un trabajo que tarda en morir no
        puede saltear el resto del apagado, pero quien llama tiene que enterarse.
        """
        lod_jobs = self.lod_jobs
        if lod_jobs is None:
            return None
        try:
            await asyncio.wait_for(lod_jobs.cerrar(), timeout=self._startup_shutdown_timeout_s)
        except TimeoutError:
            return TimeoutError(
                f"el trabajo de etapa 9 no terminó en {self._startup_shutdown_timeout_s:.3f}s durante stop()"
            )
        except Exception:  # noqa: BLE001 -- shutdown best-effort: el resto del apagado sigue
            logger.warning("el cierre del trabajo de etapa 9 falló durante stop()", exc_info=True)
        return None

    async def _cerrar_trabajos_de_grass(self) -> TimeoutError | None:
        """La etapa 8 necesita el supervisor vivo hasta terminar la limpieza del clon y el cierre del journal."""
        gestor = getattr(self, "grass_jobs", None)
        if gestor is None:
            return None
        try:
            await asyncio.wait_for(gestor.cerrar(), timeout=self._startup_shutdown_timeout_s)
        except TimeoutError:
            return TimeoutError(f"la etapa 8 no terminó en {self._startup_shutdown_timeout_s:.3f}s durante stop()")
        except Exception:  # noqa: BLE001 — un fallo al cerrar no impide drenar los demás recursos
            logger.warning("Falló el cierre de la operación de pasto.", exc_info=True)
        return None

    async def _cerrar_trabajos_de_synthesis(self) -> TimeoutError | None:
        """Cancela la corrida remota de Synthesis (PR-4b1) con el plazo de ``stop()``; hermano de la etapa 9."""
        synthesis_jobs = getattr(self, "synthesis_jobs", None)
        if synthesis_jobs is None:
            return None
        try:
            await asyncio.wait_for(synthesis_jobs.cerrar(), timeout=self._startup_shutdown_timeout_s)
        except TimeoutError:
            return TimeoutError(
                f"la corrida de Synthesis no terminó en {self._startup_shutdown_timeout_s:.3f}s durante stop()"
            )
        except Exception:  # noqa: BLE001 -- shutdown best-effort: el resto del apagado sigue
            logger.warning("el cierre de la corrida de Synthesis falló durante stop()", exc_info=True)
        return None

    def _resolve_config_path(self) -> None:
        """Always resolves to the canonical TOML config path."""
        self.config_path = Config.DEFAULT_CONFIG_FILE

    def _migrate_legacy_json(self) -> None:
        """CFG-01: Atomic migration from legacy JSON to TOML (Single Source of Truth).

        If sky_claw_config.json exists, reads all values, merges them into
        the TOML Config, saves the TOML, and ONLY THEN deletes the JSON.
        This ensures no data loss — the JSON is purged only after a
        successful TOML write AND only if every legacy secret was persisted
        (keyring accepted it): otherwise the JSON is the sole copy and is kept
        for the next startup to retry.
        """
        legacy_path = pathlib.Path.cwd() / "sky_claw_config.json"
        if not legacy_path.exists():
            return

        logger.info("CFG-01: Legacy JSON detected at %s — migrating to TOML", legacy_path)
        legacy = _load_legacy_json(legacy_path)

        # Instantiate the TOML config (creates defaults if file doesn't exist)
        toml_cfg = Config(self.config_path)

        # Map non-secret fields (only overwrite if the legacy value is non-empty
        # and the TOML hasn't already been configured with a different value)
        field_map = {
            "loot_exe": "loot_exe",
            "xedit_exe": "xedit_exe",
            "mo2_root": "mo2_root",
            "install_dir": "install_dir",
            "skyrim_path": "skyrim_path",
            "pandora_exe": "pandora_exe",
            "bodyslide_exe": "bodyslide_exe",
            "wrye_bash_exe": "wrye_bash_exe",
            "telegram_chat_id": "telegram_chat_id",
            "ngio_mods": "ngio_mods",
            "community_shaders_mods": "community_shaders_mods",
        }

        list_fields = {"ngio_mods", "community_shaders_mods"}

        for legacy_field, toml_field in field_map.items():
            legacy_val = getattr(legacy, legacy_field, None)
            if legacy_val:
                current_toml_val = toml_cfg._data.get(toml_field, "")
                if not current_toml_val:
                    if legacy_field in list_fields:
                        if isinstance(legacy_val, list) and all(isinstance(item, str) for item in legacy_val):
                            toml_cfg._data[toml_field] = list(legacy_val)
                        else:
                            logger.warning("CFG-01: Ignoring malformed legacy list field %s.", legacy_field)
                    else:
                        toml_cfg._data[toml_field] = str(legacy_val)

        # Migrate first_run flag
        if not legacy.first_run:
            toml_cfg._data["first_run"] = False

        # Migrate secrets: decode from base64 and store in keyring via Config.save()
        secret_map = {
            "get_api_key": "llm_api_key",
            "get_nexus_api_key": "nexus_api_key",
            "get_telegram_bot_token": "telegram_bot_token",
        }
        for getter_name, toml_key in secret_map.items():
            getter = getattr(legacy, getter_name, None)
            if getter is None:
                continue
            try:
                secret_val = getter()
                if secret_val:
                    current = toml_cfg._data.get(toml_key, "")
                    if not current:
                        toml_cfg._data[toml_key] = secret_val
            except Exception as exc:
                logger.warning(
                    "CFG-01: Failed to migrate a legacy credential (%s).",
                    type(exc).__name__,
                )

        # Atomic: save TOML first, then delete JSON
        toml_cfg.save()
        logger.info("CFG-01: TOML config saved to %s", self.config_path)

        # Fail-closed en las dos direcciones (AGENTS.md, «Secretos en Config.save()»): `save()` NO baja un secreto nuevo
        # al TOML cuando el keyring no lo acepta y lo deja pendiente. Si queda alguno, el JSON legado es la ÚNICA copia
        # (con el perfil aislado, o en un Linux sin backend): se conserva y la migración se reintenta en el próximo
        # arranque. Perder el secreto es tan malo como filtrarlo.
        if toml_cfg._secretos_pendientes:
            logger.warning(
                "CFG-01: %d credencial(es) legada(s) no se pudieron guardar (keyring no disponible); "
                "se CONSERVA %s y la migración se reintenta en el próximo arranque.",
                len(toml_cfg._secretos_pendientes),
                legacy_path,
            )
            return

        legacy_path.unlink(missing_ok=True)
        logger.info("CFG-01: Legacy JSON purged — single source of truth established")


async def start_full(args: argparse.Namespace, *, al_completar_base: Callable[[], None] | None = None) -> AppContext:
    """Helper for NiceGUI to initialize the full stack."""
    ctx = AppContext(args)
    await ctx.start(al_completar_base=al_completar_base)
    return ctx


def _is_configured(config_path: pathlib.Path) -> bool:
    """Verifica si las credenciales minimas existen para saltar el setup."""
    try:
        cfg = Config(config_path)
        if cfg._data.get("first_run", True):
            return False
        provider = cfg._data.get("llm_provider", "ollama")
        if not proveedor_exige_api_key(provider):
            return True
        nombre_de_clave = f"{provider}_api_key"
    except Exception:
        return False
    return bool(leer_secreto_de_keyring(nombre_de_clave, logger=logger))


def _resolve_config_path_static(args: argparse.Namespace) -> pathlib.Path:
    """Resuelve config path sin instanciar AppContext."""
    return Config.DEFAULT_CONFIG_FILE
