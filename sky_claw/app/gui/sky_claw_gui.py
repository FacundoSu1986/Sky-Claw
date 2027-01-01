"""Sky-Claw NiceGUI Forge — assembly point.

Single-source-of-truth reactive composition: the wizard and the dashboard
share the process-wide :class:`ReactiveStore`, so a Wizard submission
that flips ``first_run`` immediately re-renders the page in the same
session via ``@ui.refreshable``.

Architecture
============
* MODEL  ``models.app_state.AppState`` (pure, thread-safe)
* STATE  ``state.reactive_store.ReactiveStore`` (subscribers + ui.refreshable)
* VIEWMODEL  ``ReactiveState`` (proxies that read/write the store)
* CONTROLLERS  ``controllers.*`` (business logic)
* VIEWS  ``views.*`` (pure visual code)

The module exposes :func:`setup_app` (registers controllers, EventBus,
static assets) and :func:`set_runtime_context` (called once by the entry
mode with the live ``AppContext`` so the page can resolve the config
path).
"""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nicegui import Client, app, ui

from sky_claw.app.core.database import DatabaseAgent
from sky_claw.app.gui.agent_communication import AgentCommunicationClient
from sky_claw.app.gui.controllers import (
    ChatController,
    ModController,
    NavigationController,
)
from sky_claw.app.gui.controllers.apariencia import (
    CLAVE_MODO_ENTERPRISE,
    CLAVE_TEMA,
    guardar_idioma,
    guardar_modo_enterprise,
    guardar_tema,
    modo_enterprise_vigente,
    tema_vigente,
)
from sky_claw.app.gui.controllers.arranque_controller import STORE_KEY_ARRANQUE
from sky_claw.app.gui.controllers.bodyslide_traba_controller import (
    STORE_KEY_BODYSLIDE_TRABA,
    descartar_avisos,
    mirar_traba,
    volver_a_la_config_anterior,
)
from sky_claw.app.gui.controllers.cierre_controller import pedir_cierre
from sky_claw.app.gui.controllers.copia_wb import Preparacion, copia_wb_disponible
from sky_claw.app.gui.controllers.cuarentena_controller import liberar_cuarentena
from sky_claw.app.gui.controllers.cutover_controller import (
    habilitar_orden_de_carga,
    leer_reserva_pendiente,
    recuperar_orden_de_carga,
)
from sky_claw.app.gui.controllers.etapa9_estado import (
    STORE_KEY_CHECKLIST_ETAPA9,
    leer_estado_de_la_etapa9,
    revisar_checklist,
)
from sky_claw.app.gui.controllers.ritual_runner import (
    STORE_KEY_BODYSLIDE_ELECCION,
    STORE_KEY_DIAGNOSTICO_CRASH,
    STORE_KEY_DIAGNOSTICO_PARALLAX,
    STORE_KEY_PENDING_HITL,
    STORE_KEY_RITUAL_EN_CURSO,
    STORE_KEY_RITUAL_FEEDBACK,
    STORE_KEY_RITUAL_IN_FLIGHT,
    STORE_KEY_RITUAL_LAST_RESULT,
    STORE_KEY_RITUAL_PREFLIGHT,
    payload_de_generar,
    resolve_pending_hitl_request,
    resolve_visible_pending_hitl,
    run_construir_bodyslide,
    run_descarga_por_id,
    run_diagnostico_crash,
    run_diagnostico_parallax,
    run_eleccion_bodyslide,
    run_grass,
    run_guardar_ganador_bodyslide,
    run_ritual,
    run_ritual_install,
    run_ritual_resume,
)
from sky_claw.app.gui.gui_event_adapter import (
    EventBus,
    EventType,
    SkyClawEvent,
    event_bus,
)
from sky_claw.app.gui.gui_helpers import _load_css
from sky_claw.app.gui.idioma import texto
from sky_claw.app.gui.models.app_state import AppState, enrich_conflicts, get_app_state
from sky_claw.app.gui.setup_wizard import SetupWizardModal
from sky_claw.app.gui.state import ReactiveStore, get_store
from sky_claw.app.gui.task_tracking import create_tracked_task, drain_tracked_tasks
from sky_claw.app.gui.views import render_dashboard
from sky_claw.app.gui.views.forge_dashboard import (
    CONFIG_KEY_DESCARGAS_AUTO,
    CONFIG_KEY_MODO_LOCAL_DEFECTO,
    PREFERENCIAS_DE_APROBACION,
    STORE_KEY_ENV,
    STORE_KEY_MODO_LOCAL_DEFECTO,
    _asistente_panel,
    _bodyslide_eleccion_panel,
    _fragua_panel,
    _hitl_modal_panel,
    _informe_de_crash,
    _parallax_diagnostico_panel,
    _ritual_feedback_panel,
    _ritual_loot_result_panel,
    _ritual_preflight_panel,
    _rituales,
    _selector_de_tema,
    current_tab_id,
    descargas_auto_enabled,
    modo_de_interaccion_del_cliente,
    modo_local_enabled,
)
from sky_claw.app.gui.views.sections.arranque import aviso_del_cierre, contenido_del_arranque, pantalla_de_arranque
from sky_claw.app.gui.views.sections.voz import BORRADOR, LEER
from sky_claw.config import Config, clave_generica_es_de, hay_clave_en_perfil_aislado
from sky_claw.local.mo2.version_de_mod import MOTIVO_SIN_COMPARAR

if TYPE_CHECKING:
    from sky_claw.app.orchestrator.sync_engine import UpdateScanResult

logger = logging.getLogger(__name__)


def _gui_dir() -> Path:
    """Resolve the GUI asset directory, handling PyInstaller onefile bundles.

    In a frozen exe the Python modules live inside the PYZ archive (no real
    directory on disk), so ``Path(__file__).parent`` points at a path that
    does not exist and ``add_static_files`` raises. Mirror the resolver in
    :mod:`sky_claw.app.web.app` and read the bundled assets from
    ``sys._MEIPASS`` instead (these are declared in ``sky_claw.spec`` datas).
    """
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "sky_claw" / "app" / "gui"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent


_CSS_PATH = _gui_dir() / "styles.css"
_ASSETS_PATH = _gui_dir() / "assets"
#: El de la ventana y la barra de tareas; el ``.exe`` lleva el mismo (``sky_claw.spec``). Lo dibuja
#: ``scripts/generar_icono.py``.
RUTA_ICONO = _ASSETS_PATH / "sky_claw.ico"

# Tipos que la tabla estricta de mimetypes no trae en Python 3.11. Sin esto, Starlette
# sirve el emblema y las fuentes como application/octet-stream donde el sistema no los
# registra (registro de Windows del .exe congelado, contenedores sin /etc/mime.types).
_MIME_DE_ASSETS: dict[str, str] = {
    ".js": "text/javascript",
    ".ps1": "application/octet-stream",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".woff2": "font/woff2",
}


def _registrar_mime_de_assets() -> None:
    """Registra en la tabla estricta los tipos de los archivos que sirve /assets."""
    for extension, tipo in _MIME_DE_ASSETS.items():
        mimetypes.add_type(tipo, extension, strict=True)


# ── Runtime context ───────────────────────────────────────────────────────────


@dataclass(slots=True)
class RuntimeContext:
    """Live runtime references injected by the launching mode."""

    app_context: Any
    config_path: Path
    supervisor: Any | None = None


_RUNTIME_KEY = "runtime"
_APP_CONTEXT_KEY = "app_context"
_FIRST_RUN_KEY = "first_run"


def set_runtime_context(
    app_context: Any,
    config_path: Path,
    supervisor: Any | None = None,
) -> None:
    """Publish the live AppContext + config path into the reactive store."""
    from sky_claw.app.gui.controllers.mo2_wb315 import ajustes_de_este_panel

    ajustes = ajustes_de_este_panel(app_context, config_path)
    store = get_store()
    store.set(
        _RUNTIME_KEY,
        RuntimeContext(app_context=app_context, config_path=ajustes, supervisor=supervisor),
    )


def get_runtime_context() -> RuntimeContext | None:
    return get_store().get(_RUNTIME_KEY)


def set_app_context(app_context: Any) -> None:
    """Publica el ``AppContext`` apenas arranca, antes de que haya menú.

    Desde ahí el agente atiende por Telegram y puede tener una corrida en curso, aunque el resto del arranque falle.
    """
    get_store().set(_APP_CONTEXT_KEY, app_context)


# ── Database (UI-side seed agent) ─────────────────────────────────────────────

_db_agent: DatabaseAgent | None = None


def get_db_agent() -> DatabaseAgent:
    """Lazy initialiser — avoids module-level instantiation outside async context."""
    global _db_agent
    if _db_agent is None:
        _db_agent = DatabaseAgent()
    return _db_agent


async def close_db_agent() -> None:
    """Cierra la conexión SQLite de la UI y suelta el global si el cierre fue limpio.

    Lo invoca ``_teardown_runtime`` como **último** paso del apagado, no
    ``_cleanup``. El orden importa: la GUI y el ``SupervisorAgent`` abren dos
    ``DatabaseAgent`` independientes sobre el MISMO ``sky_claw_state.db`` (el
    default de ``DatabaseAgent.__init__``), y el del supervisor recién cierra
    cuando ``ctx.stop()`` cancela la task ``supervisor-daemon``. SQLite solo
    borra ``-wal``/``-shm`` al cerrar la última conexión, así que cerrar la de
    la GUI antes dejaba los sidecars en disco y hacía que el paso 3 de
    ``DatabaseLifecycleManager.shutdown_all`` avisara "checkpoint incompleto"
    en todo apagado limpio — un falso positivo permanente.

    No propaga: ``shutdown_all`` re-lanza ``first_close_error`` por diseño, y un
    handler de apagado que lanza trunca la cadena. Si el cierre falla se conserva
    el agente (ownership) para que un shutdown posterior pueda reintentarlo.
    """
    global _db_agent
    db_agent = _db_agent
    if db_agent is None:
        return
    try:
        await db_agent.close()
    except Exception:
        logger.exception("No se pudo cerrar DatabaseAgent de la UI; se conserva para reintento")
    else:
        if _db_agent is db_agent:
            _db_agent = None


# ── Reactive proxies ──────────────────────────────────────────────────────────


class _StoreProxy:
    """Adapts ``store.get(key)/store.set(key, value)`` to ``.get()/.set(v)``.

    Preserves the API previously exposed by ``_ReactiveVar`` so existing
    call sites (counters, flags) keep working without changes.  The
    ``_value`` property lets NiceGUI's ``bind_text_from(var, "_value")``
    observe the current value via ``getattr`` polling.
    """

    __slots__ = ("_key", "_store")

    def __init__(self, store: ReactiveStore, key: str, initial: Any) -> None:
        self._store = store
        self._key = key
        if store.get(key) is None:
            store.set(key, initial)

    @property
    def _value(self) -> Any:
        return self._store.get(self._key)

    def get(self) -> Any:
        return self._store.get(self._key)

    def set(self, value: Any) -> None:
        self._store.set(self._key, value)


def cliente_con_socket_vivo(cliente: Any) -> bool:
    """El cliente NiceGUI tiene al menos un socket realmente vivo. Única definición: la usan el watchdog de cierre
    (``_bootloader.contar_clientes_con_socket_vivo``) y los avisos sin slot (:func:`avisar_a_los_clientes`).

    NO alcanza con ``Client.has_socket_connection``: en NiceGUI 3.12.1 es literalmente ``tab_id is not None``, y
    ``Client.handle_disconnect`` hace ``self.tab_id = None`` INCONDICIONALMENTE. En un reconnect solapado —el socket de
    reemplazo completa el handshake antes de que se procese la desconexión del viejo— ``_num_connections`` sigue
    positivo (hay socket vivo) pero ``tab_id`` ya quedó en None, y ``handle_handshake`` nunca lo restaura.

    ``_num_connections`` es privado, así que se degrada a la propiedad pública si una versión futura de NiceGUI lo saca.
    """
    conexiones = getattr(cliente, "_num_connections", None)
    if conexiones is not None:
        return any(n > 0 for n in conexiones.values())
    return bool(getattr(cliente, "has_socket_connection", False))


def avisar_a_los_clientes(message: str, *, type: str = "info") -> None:
    """``ui.notify`` en el slot actual o, si no hay (callback del EventBus), en cada cliente con socket vivo.

    Con slot el aviso es para ESE cliente a propósito: el handler corre por una acción suya. Sin slot no hay a quién
    atribuirlo, así que va a todos los conectados.
    """
    try:
        ui.notify(message, type=type)
        return
    except RuntimeError:
        pass  # sin slot: callback del EventBus o de un hilo

    for client in list(Client.instances.values()):
        if not cliente_con_socket_vivo(client):
            continue
        try:
            with client:
                ui.notify(message, type=type)
        except Exception:
            logger.warning("No se pudo avisar a un cliente de la GUI: %s", message, exc_info=True)


class ReactiveState:
    """ViewModel: proxies the reactive store and subscribes to the EventBus."""

    def __init__(
        self,
        app_state: AppState | None = None,
        event_bus_instance: EventBus | None = None,
        store: ReactiveStore | None = None,
    ) -> None:
        self._app_state = app_state or get_app_state_instance()
        self._store = store or get_store()

        self.active_mods = _StoreProxy(self._store, "active_mods", 0)
        self.pending_updates = _StoreProxy(self._store, "pending_updates", 0)
        self.conflicts_count = _StoreProxy(self._store, "conflicts_count", 0)
        self.storage_used = _StoreProxy(self._store, "storage_used", 0.0)
        self.is_agent_connected = _StoreProxy(self._store, "is_agent_connected", False)
        self.is_loading = _StoreProxy(self._store, "is_loading", False)
        # Parte 5: navegación y selección (escritos por los handlers de eventos)
        self.active_section = _StoreProxy(self._store, "active_section", "Dashboard")
        self.selected_mod = _StoreProxy(self._store, "selected_mod", None)

        if event_bus_instance:
            event_bus_instance.subscribe(EventType.MOD_ADDED, self.handle_mod_added)
            event_bus_instance.subscribe(EventType.CONFLICT_DETECTED, self.handle_conflict_detected)
            event_bus_instance.subscribe(EventType.LLM_RESPONSE, self._handle_llm_notification)
            event_bus_instance.subscribe(EventType.AGENT_STATUS_CHANGE, self._handle_agent_status)
            event_bus_instance.subscribe(EventType.NAVIGATION_REQUESTED, self._handle_navigation_requested)
            event_bus_instance.subscribe(EventType.MOD_SELECTED, self._handle_mod_selected)

    @property
    def is_thinking(self) -> bool:
        return self._app_state.is_thinking

    @property
    def wizard_step(self) -> int:
        return self._app_state.wizard_step

    @wizard_step.setter
    def wizard_step(self, value: int) -> None:
        self._app_state.wizard_step = value

    def add_chat_message(self, role: str, content: str) -> None:
        self._app_state.add_chat_message(role, content)

    def clear_chat_messages(self) -> None:
        self._app_state.clear_chat_messages()

    def get_chat_messages(self) -> list[dict[str, str]]:
        return self._app_state._chat_messages.copy()

    def get_message_count(self) -> int:
        return self._app_state.get_message_count()

    async def update_from_db(self) -> None:
        try:
            all_mods = await get_db_agent().get_mods()
            active = [m for m in all_mods if m.get("status") == "active"]
            self.active_mods.set(len(active))
            # `pending_updates` NO se calcula acá: no hay señal de "update
            # disponible" en la DB GUI (la clave needs_update nunca existió → 0
            # permanente). Su único escritor es el botón "Buscar actualizaciones"
            # (detect_pending_updates vía Nexus). Ver _on_check_updates.
            total_size = sum(m.get("size_mb", 0) for m in active)
            self.storage_used.set(round(total_size / 1024, 1))
        except Exception as exc:
            logger.error("Error actualizando estado desde DB: %s", exc)
        await self.refresh_conflicts()

    async def refresh_conflicts(self) -> None:
        """Refresca SOLO los datos de conflictos (contador + lista enriquecida).

        No toca ``active_mods``/``pending_updates``/``storage_used``: con un
        registry MO2 vivo esos los escribe ``_gui_mod_update_loop``, y pisarlos
        desde la DB GUI haría saltar las stats a valores viejos al resolver un
        conflicto (review Codex en #220). Los mods se leen solo para mapear
        nombres en ``enrich_conflicts``.
        """
        try:
            all_mods = await get_db_agent().get_mods()
            conflicts = await get_db_agent().get_conflicts(resolved=False)
            self.conflicts_count.set(len(conflicts))
            self._store.set("conflicts_list", enrich_conflicts(conflicts, all_mods))
            # F3: historial de resueltas con su nota, para la sección "Resueltas".
            resolved = await get_db_agent().get_conflicts(resolved=True)
            self._store.set("resolved_conflicts_list", enrich_conflicts(resolved, all_mods))
        except Exception as exc:
            logger.error("Error refrescando conflictos desde DB: %s", exc)

    def notify(self, message: str, type: str = "info") -> None:
        """Toast seguro también desde callbacks del EventBus (rig MVP 2026-12-07, P13).

        El EventBus despacha con ``call_soon_threadsafe``, fuera de cualquier slot de NiceGUI: ``ui.notify`` lanzaba
        ``RuntimeError`` y quedaba como «Unhandled event-loop exception» en cada evento. Sin slot, el aviso va a cada
        cliente conectado; un cliente que se cae a mitad no rompe a los demás.
        """
        avisar_a_los_clientes(message, type=type)

    def handle_mod_added(self, event: SkyClawEvent) -> None:
        self.active_mods.set(self.active_mods.get() + 1)
        self.notify(f"Mod '{event.data.get('name')}' added!", type="positive")

    def handle_conflict_detected(self, event: SkyClawEvent) -> None:
        # Refresca contador Y lista desde la DB (misma fuente) para que el badge
        # y la pantalla de Conflictos no diverjan (review Codex en #220). Es
        # seguro crear la tarea acá: el EventBus despacha los callbacks con
        # loop.call_soon_threadsafe, así que corren dentro del loop de NiceGUI.
        create_tracked_task(self.refresh_conflicts(), name="gui-conflicts-refresh")
        self.notify(
            f"Conflict: {event.data.get('description', 'Unknown')}",
            type="warning",
        )

    def on_connection_change(self, connected: bool) -> None:
        self.is_agent_connected.set(connected)

    def _handle_llm_notification(self, event: SkyClawEvent) -> None:
        # Sólo eventos nuevos, nunca el saludo ni el historial al repintar el panel.
        texto = event.data.get("response", event.data.get("text"))
        if not isinstance(texto, str) or not texto.strip():
            return
        for cliente in list(Client.instances.values()):
            if cliente_con_socket_vivo(cliente) and cliente.storage.get(LEER) is True:
                try:
                    cliente.run_javascript(f"window.skyClawVoz?.leer({json.dumps(texto)})")
                except RuntimeError:
                    logger.debug("Se cerró la ventana antes de leer la respuesta.")

    def _handle_agent_status(self, event: SkyClawEvent) -> None:
        self.is_loading.set(event.data.get("is_thinking", False))

    def _handle_navigation_requested(self, event: SkyClawEvent) -> None:
        """Parte 5: el store re-renderiza main_page (sidebar activo incluido)."""
        section = event.data.get("section")
        if section:
            self.active_section.set(section)

    def _handle_mod_selected(self, event: SkyClawEvent) -> None:
        """Parte 5: refleja la selección para la futura vista de detalle."""
        name = event.data.get("name")
        if name:
            self.selected_mod.set(name)
            self.notify(f"Mod seleccionado: {name}", type="info")


# ── Singletons ────────────────────────────────────────────────────────────────

_app_state: AppState | None = None
_state: ReactiveState | None = None
_chat_controller: ChatController | None = None
_mod_controller: ModController | None = None
_nav_controller: NavigationController | None = None


def get_app_state_instance() -> AppState:
    global _app_state
    if _app_state is None:
        _app_state = get_app_state()
    return _app_state


def get_state() -> ReactiveState:
    global _state, _app_state
    if _state is None:
        if _app_state is None:
            _app_state = get_app_state_instance()
        _state = ReactiveState(
            app_state=_app_state,
            event_bus_instance=event_bus,
            store=get_store(),
        )
    return _state


# ── Daemon WebSocket bridge ───────────────────────────────────────────────────


def _handle_daemon_message(data: dict[str, Any]) -> None:
    msg_type = data.get("type", "")

    if msg_type == "agent_result":
        action = data.get("action", "")
        if action == "install_complete":
            event_bus.publish(
                SkyClawEvent(
                    type=EventType.MOD_ADDED,
                    data=data.get("payload", {}),
                    source="daemon",
                )
            )
        elif action == "conflict_found":
            event_bus.publish(
                SkyClawEvent(
                    type=EventType.CONFLICT_DETECTED,
                    data=data.get("payload", {}),
                    source="daemon",
                )
            )
    elif msg_type == "response":
        event_bus.publish(
            SkyClawEvent(
                type=EventType.LLM_RESPONSE,
                data=data.get("payload", {}),
                source="daemon",
            )
        )
    elif msg_type == "chat_reset":
        # Tanto el botón como /nueva pasan por la confirmación del daemon.
        for cliente in list(Client.instances.values()):
            cliente.storage.pop(BORRADOR, None)
            if cliente_con_socket_vivo(cliente):
                try:
                    cliente.run_javascript("window.skyClawVoz?.cancelar()")
                except RuntimeError:
                    logger.debug("Se cerró la ventana al cambiar de charla.")
        event_bus.publish(SkyClawEvent(type=EventType.CHAT_RESET, data={}, source="daemon"))
    elif msg_type == "broadcast":
        event_bus.publish(
            SkyClawEvent(
                type=EventType.EVENT_BROADCAST,
                data=data,
                source="daemon",
            )
        )


_DEFAULT_DAEMON_WS_URL = "ws://localhost:8765/ws/ui"
DAEMON_WS_URL = _DEFAULT_DAEMON_WS_URL

agent_client: AgentCommunicationClient | None = None


def get_agent_client() -> AgentCommunicationClient:
    global agent_client
    if agent_client is None:
        agent_client = AgentCommunicationClient(
            daemon_url=DAEMON_WS_URL,
            on_message=_handle_daemon_message,
            on_connection_change=get_state().on_connection_change,
        )
    return agent_client


# ── Wizard / Dashboard gate ───────────────────────────────────────────────────


def _is_first_run(config_path: Path) -> bool:
    """Resolve ``first_run`` once and mirror it in the reactive store."""
    store = get_store()
    cached = store.get(_FIRST_RUN_KEY)
    if cached is not None:
        return bool(cached)
    try:
        cfg = Config(config_path)
        first = bool(cfg._data.get("first_run", True))
    except Exception:
        logger.exception("Could not read config at %s; assuming first_run=True", config_path)
        first = True
    store.set(_FIRST_RUN_KEY, first)
    return first


async def _on_wizard_complete() -> None:
    """Wizard ``on_complete`` callback: flip the flag and refresh the page."""
    get_store().set(_FIRST_RUN_KEY, False)
    ui.notify("Configuración guardada — bienvenido a Sky-Claw", type="positive")


# ── Sección Ajustes ───────────────────────────────────────────────────────────

_IDENTITY_LOADED_KEY = "identity_loaded"


def _ensure_identity_loaded(config_path: Path) -> None:
    """Carga el tema y la identidad del usuario desde el TOML una sola vez.

    Cierra A3 de punta a punta: el header es data-driven desde AppState y acá
    AppState se puebla desde la config persistida (editable en Ajustes).
    """
    store = get_store()
    if store.get(_IDENTITY_LOADED_KEY):
        return
    try:
        cfg = Config(config_path)
        state = get_app_state_instance()
        state.user_display_name = str(cfg._data.get("user_display_name") or state.user_display_name)
        state.user_role = str(cfg._data.get("user_role") or state.user_role)
        store.set(CLAVE_MODO_ENTERPRISE, modo_enterprise_vigente(cfg._data.get(CLAVE_MODO_ENTERPRISE)))
        store.set(CLAVE_TEMA, tema_vigente(cfg._data.get(CLAVE_TEMA)))
    except Exception:
        logger.exception("No se pudo cargar la identidad desde %s; se usan los defaults", config_path)
    store.set(_IDENTITY_LOADED_KEY, True)


def cargar_modo_local_defecto(config_path: Path, store: ReactiveStore, *, forzar: bool = False) -> None:
    """Publica en el store TODAS las preferencias de aprobación del TOML.

    Itera ``PREFERENCIAS_DE_APROBACION`` («Modo local por defecto» y descargas):
    las dos viajan juntas, así que no puede cargarse una y quedar la otra vieja.

    Una lectura por proceso (``main_page`` re-renderiza seguido y no debe releer
    el disco cada vez); ``forzar=True`` tras guardar Ajustes. Fail-closed: si la
    config no se puede leer, o el valor no es exactamente ``True``, queda en
    ``False`` y los rituales siguen pidiendo confirmación.
    """
    if not forzar and store.get(STORE_KEY_MODO_LOCAL_DEFECTO) is not None:
        return
    datos: dict[str, Any] = {}
    try:
        datos = Config(config_path)._data
    except Exception:
        logger.exception(
            "No se pudieron leer las preferencias de aprobación desde %s; se pide confirmación", config_path
        )
    for clave_config, clave_store in PREFERENCIAS_DE_APROBACION.items():
        store.set(clave_store, datos.get(clave_config) is True)


#: Texto → booleano de la preferencia en el payload de Ajustes. Vocabulario
#: cerrado: cualquier otro valor se rechaza antes de persistir nada.
_MODO_LOCAL_DEFECTO_VALORES: dict[str, bool] = {"true": True, "false": False}


def save_settings(
    config_path: Path,
    payload: dict[str, str],
    app_state: AppState | None = None,
) -> str | None:
    """Valida y persiste los Ajustes; devuelve el mensaje de error o ``None``.

    Convenciones (mismas del hub de configuración clásico y el wizard):
    - Secretos ("" = no cambiar): solo los valores no vacíos van a keyring.
    - Provider / chat id / identidad van al TOML vía ``Config.save()``.
    - La identidad se refleja en ``AppState`` para que el header (A3) la pinte
      en el próximo render sin reiniciar.
    """
    import keyring

    from sky_claw.aislamiento import mensaje_de_claves_con_perfil_aislado, perfil_aislado
    from sky_claw.app.gui.setup_wizard import validate_credentials

    provider = (payload.get("llm_provider") or "").strip()
    api_key = (payload.get("llm_api_key") or "").strip()
    telegram_token = (payload.get("telegram_bot_token") or "").strip()
    telegram_chatid = (payload.get("telegram_chat_id") or "").strip()
    nexus_key = (payload.get("nexus_api_key") or "").strip()
    search_key = (payload.get("search_api_key") or "").strip()

    error = validate_credentials(provider, api_key, telegram_token, telegram_chatid, require_api_key=False)
    if error is not None:
        return error

    # Perfil aislado: el keyring falla a propósito. Con una clave tipeada no se guarda NADA (ni el TOML) y se dice a
    # dónde va la clave; sin claves, lo que no es secreto se sigue guardando (rig 2026-12-07, P5).
    if perfil_aislado() and any((api_key, nexus_key, search_key, telegram_token)):
        return mensaje_de_claves_con_perfil_aislado("Ajustes", config_path)

    # Preferencias de aprobación: ausente = no cambiar; presente = sólo
    # "true"/"false". Se validan TODAS antes de tocar keyring o TOML.
    preferencias: dict[str, bool] = {}
    for clave in PREFERENCIAS_DE_APROBACION:
        if clave not in payload:
            continue
        crudo = str(payload.get(clave) or "").strip().lower()
        if crudo not in _MODO_LOCAL_DEFECTO_VALORES:
            return texto("ajustes.invalido")
        preferencias[clave] = _MODO_LOCAL_DEFECTO_VALORES[crudo]

    # Cambiar a un provider cloud requiere su clave: la tipeada ahora o el slot
    # {provider}_api_key ya guardado. Sin esto, AppContext caería a la
    # llm_api_key genérica — la del provider ANTERIOR — y el arranque fallaría
    # (review Codex en #221). Excepción legacy: si el provider NO cambia
    # respecto del persistido, la llm_api_key genérica cuenta como clave válida
    # — AppContext ya la usa como fallback (app_context._make_llm_provider /
    # reload_llm_provider) y en ese caso pertenece al provider actual.
    if provider in ("anthropic", "deepseek", "openai") and not api_key:
        try:
            has_slot = bool(keyring.get_password("sky_claw", f"{provider}_api_key"))
        except Exception:
            has_slot = False
        if not has_slot:
            guardada: Config | None = None
            current_provider = ""
            try:
                guardada = Config(config_path)
                current_provider = str(guardada._data.get("llm_provider") or "")
            except Exception:
                logger.exception("No se pudo leer el provider actual desde %s", config_path)
            try:
                has_generic = bool(keyring.get_password("sky_claw", "llm_api_key"))
            except Exception:
                has_generic = False
            if not (
                has_generic and clave_generica_es_de(provider, current_provider)
            ) and not hay_clave_en_perfil_aislado(provider, guardada):
                return f"Ingresá la API Key de {provider}: no hay una clave guardada para ese proveedor"

    # Secretos → keyring, solo si el usuario tipeó algo (vacío = conservar).
    secrets_map = {
        "llm_api_key": api_key,
        f"{provider}_api_key": api_key,
        "nexus_api_key": nexus_key,
        "search_api_key": search_key,
        "telegram_bot_token": telegram_token,
    }
    try:
        for key, value in secrets_map.items():
            if value:
                keyring.set_password("sky_claw", key, value)
    except Exception as exc:
        logger.exception("Error guardando secretos en keyring")
        return f"Error guardando claves: {exc}"

    # Config (TOML): provider + chat id + identidad.
    name = (payload.get("user_display_name") or "").strip()
    role = (payload.get("user_role") or "").strip()
    try:
        cfg = Config(config_path)
        cfg._data["llm_provider"] = provider
        # El chat id NO es secreto: se persiste siempre, vacío incluido, para
        # poder quitar el destino de notificaciones desde Ajustes (Codex #221).
        cfg._data["telegram_chat_id"] = telegram_chatid.replace("@", "")
        if name:
            cfg._data["user_display_name"] = name
        if role:
            cfg._data["user_role"] = role
        for clave, valor in preferencias.items():
            cfg._data[clave] = valor
        cfg.save()
    except Exception as exc:
        logger.exception("Error guardando configuración de Ajustes")
        return f"Error guardando configuración: {exc}"

    state = app_state or get_app_state_instance()
    if name:
        state.user_display_name = name
    if role:
        state.user_role = role
    return None


def _llm_reload_feedback(ok: bool, provider: str) -> dict[str, str]:
    """Seam puro: texto/tipo del toast según el resultado del hot-reload del LLM."""
    nombre = provider.capitalize() or texto("ajustes.generico")
    if ok:
        return {"text": texto("ajustes.cambiado", nombre=nombre), "type": "positive"}
    return {
        "text": texto("ajustes.pendiente", nombre=nombre),
        "type": "warning",
    }


def _updates_feedback(result: UpdateScanResult) -> dict[str, str]:
    """Seam puro: texto/tipo del aviso de «Buscar actualizaciones»."""
    tipo = "warning"
    if result.updates:
        texto = f"{len(result.updates)} mod(s) con actualización disponible."
    elif result.failed:
        # Distingue "todo al día" de "no pude consultar" (típicamente falta la Nexus API key o Nexus está caído).
        texto = f"No se pudieron consultar {len(result.failed)} mod(s) — revisá la Nexus API key en Ajustes."
    elif result.unknown and not result.up_to_date:
        texto = "No se pudo comparar ningún mod con Nexus."
    elif result.unknown:
        texto, tipo = f"{result.up_to_date} mod(s) al día.", "positive"
    else:
        texto, tipo = f"Todos los mods están al día ({result.checked} consultados).", "positive"
    if result.unknown:
        texto = f"{texto} Sin comparar: {len(result.unknown)}. {MOTIVO_SIN_COMPARAR}."
    return {"text": texto, "type": tipo}


def _build_settings_data(config_path: Path) -> dict[str, Any]:
    """Arma los datos que la pantalla de Ajustes muestra (view pura).

    Provider/chat id salen del TOML; el estado de cada secreto (badge
    Configurada/Sin clave) se consulta en keyring sin exponer el valor.
    """
    import keyring

    app_state = get_app_state_instance()
    provider, chat_id, modo_local_defecto, descargas_auto = "deepseek", "", False, False
    try:
        cfg = Config(config_path)
        provider = str(cfg._data.get("llm_provider") or "deepseek")
        chat_id = str(cfg._data.get("telegram_chat_id") or "")
        modo_local_defecto = cfg._data.get(CONFIG_KEY_MODO_LOCAL_DEFECTO) is True
        descargas_auto = cfg._data.get(CONFIG_KEY_DESCARGAS_AUTO) is True
    except Exception:
        logger.exception("No se pudo leer la config para Ajustes; se muestran defaults")

    def _configured(key: str) -> bool:
        try:
            return bool(keyring.get_password("sky_claw", key))
        except Exception:
            return False

    key_status: dict[str, bool] = {
        key: _configured(key) for key in ("nexus_api_key", "search_api_key", "telegram_bot_token")
    }
    # El resto del sistema considera configurado el slot {provider}_api_key
    # (p. ej. app_context._is_configured), así que el badge también lo mira —
    # no solo la clave genérica llm_api_key (review Copilot en #221).
    key_status["llm_api_key"] = _configured("llm_api_key") or _configured(f"{provider}_api_key")
    return {
        "identity": {"name": app_state.user_display_name, "role": app_state.user_role},
        "provider": provider,
        "telegram_chat_id": chat_id,
        "modo_local_defecto": modo_local_defecto,
        "descargas_auto": descargas_auto,
        "key_status": key_status,
    }


def _load_downloads_history() -> None:
    """Carga el ``task_log`` del registry en el store de la sección Descargas.

    Se dispara desde suscriptores del store (navegar a "Downloads" o mover la
    puerta HITL estando ahí), NUNCA desde el render: cargar en ``main_page``
    repetía la query en cada refresh y duplicaba la carga al entrar (review
    Copilot #224). El set del store re-renderiza vía la suscripción condicional
    de ``downloads_history``; el dedupe por igualdad corta el ciclo.
    """
    runtime = get_runtime_context()
    registry = getattr(runtime.app_context, "registry", None) if runtime is not None else None
    if registry is None:
        return

    async def _load() -> None:
        get_store().set("downloads_history", await registry.get_task_log(50))

    create_tracked_task(_load(), name="gui-downloads-history")


def _dispatch_hitl_response(
    request_id: str,
    approved: bool,
    *,
    store: ReactiveStore,
    tab_id: str | None,
    guard: Any,
    scheduler: Any = create_tracked_task,
) -> Any:
    """Valida ownership y agenda la respuesta para el ID capturado por la UI."""
    if resolve_pending_hitl_request(store, tab_id, request_id) is None:
        return None
    # Sin guard no hay lifecycle autoritativo que comprometa la decisión: la
    # entrada permanece visible para no perder una aprobación pendiente.
    if guard is None:
        return None
    # La entrada se retira únicamente desde compose_gui_hitl_lifecycle cuando
    # ``respond``/timeout/cancelación ya comprometió el resultado.
    return scheduler(guard.respond(request_id, approved), name="gui-hitl-respond")


def _revisar_checklist_de_la_etapa9() -> None:
    """#997: revisa el checklist de la etapa 9 en una tarea de fondo (nunca en el render ni bloqueando el loop).

    Lo disparan «Revisar de nuevo», la publicación del runtime (el supervisor ya existe) y el fin de cada ritual. Sin
    loop corriendo (un ``store.set`` desde otro hilo) no hace nada: la próxima revisión lo cubre.
    """
    runtime = get_runtime_context()
    if runtime is None:
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    create_tracked_task(
        revisar_checklist(supervisor=runtime.supervisor, store=get_store(), run_texgen=True),
        name="gui-etapa9-checklist",
    )


def _loot_local_only_en_config(config_path: Path) -> bool:
    """Lee ``loot_local_only`` del TOML de esta sesión (fail-closed: ``False``)."""
    try:
        return Config(config_path)._data.get("loot_local_only") is True
    except Exception:
        logger.warning("No se pudo leer loot_local_only desde %s", config_path)
        return False


def _operacion_externa_en_curso() -> str | None:
    consulta = getattr(get_store().get(_APP_CONTEXT_KEY), "operacion_externa_en_curso", None)
    return consulta() if callable(consulta) else None


def _cerrar_sky_claw() -> bool:
    """P21 (rig MVP 11/12): «Cerrar Sky-Claw», en el sidebar y en la pantalla de arranque que falló.

    Pide el MISMO apagado que el ExitWatchdog, pero nunca a mitad de un ritual ni de una corrida del agente
    (``pedir_cierre`` se niega y dice por qué).
    """
    return pedir_cierre(
        store=get_store(),
        apagar=app.shutdown,
        operacion_en_curso=_operacion_externa_en_curso,
    )


@ui.refreshable
def main_page() -> None:
    """Single page that gates between Wizard and Dashboard via the store."""
    ui.dark_mode().enable()
    # Wire the Nordic theme on BOTH the wizard and the dashboard. Previously only
    # the wizard called _load_css(), so the dashboard rendered with the bare
    # Quasar defaults — the entire Skyrim stylesheet was absent. Idempotent, so
    # the @ui.refreshable re-runs don't stack duplicate <style> tags.
    _load_css()

    runtime = get_runtime_context()
    if runtime is None:
        pantalla_de_arranque(on_cerrar=_cerrar_sky_claw)
        return

    if _is_first_run(runtime.config_path):
        wizard = SetupWizardModal(
            config_path=runtime.config_path,
            on_complete=_on_wizard_complete,
        )
        wizard.build()
        return

    state = get_state()
    stats = {
        "active_mods": state.active_mods,
        "pending_updates": state.pending_updates,
        "conflicts_count": state.conflicts_count,
        "storage_used": state.storage_used,
    }

    # Use live mod data from the store (written by _gui_mod_update_loop). Sin datos todavía, lista vacía: el panel
    # muestra un estado vacío honesto en vez de mods de ejemplo (rig MVP 2026-12-07, P15a).
    mods: list[dict[str, Any]] = get_store().get("mods_list") or []

    chat_messages = (
        _chat_controller.prepare_messages_for_view(state._app_state._chat_messages)
        if _chat_controller is not None
        else []
    )

    callbacks: dict[str, Any] = {}

    gestor_grass = getattr(runtime.app_context, "grass_jobs", None)
    if gestor_grass is not None:
        callbacks["leer_grass"] = gestor_grass.resumen
        callbacks["on_grass"] = lambda nombre, payload: run_grass(
            nombre,
            payload,
            gestor=gestor_grass,
            supervisor=runtime.supervisor,
            store=get_store(),
            tab_id=current_tab_id(),
        )

    cofre = getattr(runtime.app_context, "cofre", None)
    if cofre is not None:
        callbacks["on_cofre_estado"] = cofre.estado
        callbacks["on_cofre_accion"] = cofre.solicitar
        callbacks["on_cofre_configurar"] = cofre.configurar

    def _leer_chat() -> tuple[list[dict[str, Any]], bool]:
        # P20: el panel del chat lee los mensajes frescos en cada refresco propio.
        mensajes = (
            _chat_controller.prepare_messages_for_view(state._app_state._chat_messages)
            if _chat_controller is not None
            else []
        )
        return mensajes, state.is_thinking

    callbacks["leer_chat"] = _leer_chat
    if _chat_controller is not None:
        # «Modo local», solo en la PC: el toggle de ESTA ventana se lee al enviar (el handler tiene
        # contexto de cliente) y viaja con el mensaje; el daemon lo arma solo para ese turno del agente.
        callbacks["on_send_message"] = lambda msg: create_tracked_task(
            _chat_controller.handle_send_message(msg, modo_local=modo_local_enabled()), name="gui-send-message"
        )
        callbacks["on_new_chat"] = lambda: create_tracked_task(_chat_controller.handle_new_chat(), name="gui-new-chat")
    if _mod_controller is not None:
        callbacks["on_view_all_mods"] = _mod_controller.handle_view_all_mods
        callbacks["on_mod_click"] = _mod_controller.handle_mod_click
    if _nav_controller is not None:
        callbacks["on_navigate"] = _nav_controller.handle_navigation
        callbacks["on_cta_primary"] = _nav_controller.handle_cta_primary
        callbacks["on_cta_secondary"] = _nav_controller.handle_cta_secondary
        callbacks["on_feature_click"] = _nav_controller.handle_feature_click

        # A1: buscar desde el header guarda el término y navega a "Mods"; la
        # pantalla lo lee del store y pre-filtra la lista (reusa _filter_mods).
        def _on_search(query: str) -> None:
            get_store().set("mods_search_query", query)
            _nav_controller.handle_navigation("Mods")

        callbacks["on_search"] = _on_search

    # Fase 2: Rituales dispatch through the supervisor (HITL-gated); approvals are
    # answered from the GUI modal. Both are fire-and-forget tracked tasks.
    # Read THIS client's Modo local toggle at click time (the click handler has
    # client context); run_ritual arms it for just this dispatch.
    # P1-7: el client id se lee acá por el mismo motivo que el Modo local — es el
    # único punto con contexto de cliente. run_ritual lo arma para este dispatch
    # y la aprobación queda parkeada bajo ESTE cliente, no en una clave global
    # que cualquier otra pestaña abierta podría accionar.
    callbacks["on_ritual_run"] = lambda tool_key: create_tracked_task(
        run_ritual(
            tool_key,
            supervisor=runtime.supervisor,
            store=get_store(),
            auto_approve=modo_local_enabled(),
            tab_id=current_tab_id(),
            # H-12: el modo de la etapa 9 lo elige el operador en la tarjeta; se lee ACÁ, con contexto de cliente.
            payload=payload_de_generar(
                tool_key,
                modo_de_interaccion_del_cliente(),
                solo_masterlist_local=(
                    os.environ.get("SKY_CLAW_GUI_LOOT_LOCAL") == "1" or _loot_local_only_en_config(runtime.config_path)
                ),
            ),
        ),
        name="gui-ritual-run",
    )

    # P-3c-2 (H-11 y H-4): progreso de la etapa 9 y cuarentena del broker VFS. UNA lectura, la misma fuente y los mismos
    # hechos que ``lods_status``. Liberar es ``--mode vfs-quarantine`` con Sky-Claw cerrado, salvo el lock huérfano (P12).
    callbacks["on_etapa9_estado"] = lambda: leer_estado_de_la_etapa9(
        supervisor=runtime.supervisor,
        consultar_cuarentena=getattr(runtime.app_context, "estado_de_cuarentena_vfs", None),
        ahora=time.time(),
    )
    # #997: «Revisar de nuevo» de la guía de la etapa 9 — el MISMO checklist que corre el servicio, en segundo plano.
    callbacks["on_etapa9_revisar"] = _revisar_checklist_de_la_etapa9
    # Rig MVP 2026-12-07 (P12): «Liberar cuarentena» del lock huérfano; el contexto vuelve a comprobar que es liberable.
    callbacks["on_cuarentena_liberar"] = lambda evidencia: create_tracked_task(
        liberar_cuarentena(evidencia, store=get_store(), app_context=runtime.app_context),
        name="gui-cuarentena-liberar",
    )

    # F-001 (post-D2) / ADR 0016 §6: el botón de continuación del toast de
    # feedback. Es el MISMO dispatcher/supervisor que "Generar" — la vista sólo
    # expresa la intención resume. El payload **no** es fijo: lo derivó
    # ``resume_action_from_result`` del resultado estructural (``run_texgen=False``
    # para el handoff de DynDOLOD, ``fase="verificar"`` + testigo para la etapa 6
    # asistida), y esta función sólo lo transporta. La validación durable del
    # handoff queda en el servicio de cada etapa.
    from sky_claw.app.gui.controllers import activacion_wb315_panel as activacion
    from sky_claw.app.gui.controllers import asistente_wb315, mo2_wb315
    from sky_claw.app.gui.views import activacion_wb315_dialogos as dialogos

    servicio_wb = getattr(runtime.app_context, "activacion_wb315", None)

    def reanudar(tool_key: str, payload: dict[str, Any]) -> Any:
        tab_id = current_tab_id()
        store = get_store()

        def verificar() -> Any:
            return run_ritual_resume(
                tool_key,
                payload=payload,
                supervisor=runtime.supervisor,
                store=store,
                auto_approve=modo_local_enabled(),
                tab_id=tab_id,
            )

        if tool_key == "wrye_bash" and servicio_wb is not None and "run_id_esperado" in payload:
            ventana = activacion.Ventana.capturar(ui.context.client)
            return create_tracked_task(
                activacion.verificar_y_ofrecer(ventana, store, servicio_wb, payload, verificar, dialogos.confirmar),
                name="gui-wb315-verificar",
            )
        return create_tracked_task(verificar(), name="gui-ritual-resume")

    callbacks["on_ritual_resume"] = reanudar
    if servicio_wb is not None:
        callbacks["on_comprobar_wb315"] = lambda: create_tracked_task(
            activacion.comprobar(
                activacion.Ventana.capturar(ui.context.client),
                servicio_wb,
                runtime.supervisor,
                dialogos.mostrar_control,
            ),
            name="gui-wb315-comprobar",
        )
    if mo2_wb315.copia_de_este_panel(runtime.app_context) is not None:
        callbacks["on_abrir_mo2_wb315"] = lambda: create_tracked_task(
            mo2_wb315.abrir_mo2(runtime.app_context, get_store()), name="gui-wb315-mo2"
        )
    else:
        # El idioma se aplica al reabrir, cuando la copia ya descartó sus ajustes.
        callbacks["on_idioma"] = lambda codigo: guardar_idioma(runtime.config_path, codigo, get_store())

    # Follow-up C: the "Instalar" button (Ritual in "No instalado" state) downloads
    # the tool via ToolsInstaller. Download approval is parked in the GUI modal
    # (category="download") and never auto-approved by Modo local.
    callbacks["on_ritual_install"] = lambda tool_key: create_tracked_task(
        run_ritual_install(
            tool_key,
            app_context=runtime.app_context,
            store=get_store(),
            # P1-7: la descarga es egress de red; cuando pide confirmación, tiene
            # que quedar marcada con la pestaña que la pidió — si no, era
            # accionable desde cualquier otra.
            tab_id=current_tab_id(),
            # Preferencia propia de Ajustes (no «Modo local»): se lee acá, en el
            # click, y run_ritual_install la arma sólo para su task.
            auto_approve_downloads=descargas_auto_enabled(),
        ),
        name="gui-ritual-install",
    )

    # NP-A0i (#817): el botón «Diagnosticar parallax» de cada fila de la lista de mods. SOLO LECTURA: no pide aprobación ni usa el
    # single-flight de los rituales. Llega al dispatcher por el mismo camino que ellos (ritual_runner) y publica el resultado en el slot de
    # ESTA pestaña, para que lo dibuje el panel descartable.
    callbacks["on_mod_diagnose"] = lambda mod_name: create_tracked_task(
        run_diagnostico_parallax(
            mod_name,
            supervisor=runtime.supervisor,
            store=get_store(),
            tab_id=current_tab_id(),
        ),
        name="gui-parallax-diagnostico",
    )

    callbacks["on_mod_evaluate_eligibility"] = lambda mod_name: create_tracked_task(
        run_diagnostico_parallax(
            mod_name,
            supervisor=runtime.supervisor,
            store=get_store(),
            tab_id=current_tab_id(),
            elegibilidad=True,
        ),
        name="gui-parallax-elegibilidad",
    )

    callbacks["on_crash_diagnosticar"] = lambda crash_id: create_tracked_task(
        run_diagnostico_crash(
            crash_id,
            supervisor=runtime.supervisor,
            store=get_store(),
            tab_id=current_tab_id(),
        ),
        name="gui-crash-diagnostico",
    )

    # BodySlide PR 4b2b: la tarjeta abre la elección (grupos), el select lee la elección del grupo y «Guardar» /
    # «Guardar y forjar» confirman el preset. Todo por ``ritual_runner`` (único llamador de ``dispatch_tool`` de la
    # GUI); la corrida es ``run_ritual`` con grupo y preset explícitos, así que lleva el Modo local de ESTE cliente.
    def _abrir_bodyslide() -> None:
        # Con la elección se mira si BodySlide quedó trabado: el panel lo dice antes de que el usuario elija.
        create_tracked_task(mirar_traba(store=get_store(), app_context=runtime.app_context), name="gui-bodyslide-traba")
        create_tracked_task(
            run_eleccion_bodyslide(supervisor=runtime.supervisor, store=get_store(), tab_id=current_tab_id()),
            name="gui-bodyslide-abrir",
        )

    callbacks["on_bodyslide_abrir"] = _abrir_bodyslide
    callbacks["on_bodyslide_restaurar"] = lambda: create_tracked_task(
        volver_a_la_config_anterior(store=get_store(), app_context=runtime.app_context),
        name="gui-bodyslide-restaurar",
    )
    callbacks["on_bodyslide_descartar_avisos"] = lambda: descartar_avisos(
        store=get_store(), app_context=runtime.app_context
    )
    callbacks["on_bodyslide_grupo"] = lambda grupo: create_tracked_task(
        run_eleccion_bodyslide(supervisor=runtime.supervisor, store=get_store(), tab_id=current_tab_id(), group=grupo),
        name="gui-bodyslide-grupo",
    )
    callbacks["on_bodyslide_ganador"] = lambda grupo, clave, outfit: create_tracked_task(
        run_guardar_ganador_bodyslide(
            grupo,
            clave,
            outfit,
            supervisor=runtime.supervisor,
            store=get_store(),
            tab_id=current_tab_id(),
        ),
        name="gui-bodyslide-ganador",
    )
    callbacks["on_bodyslide_confirmar"] = lambda grupo, preset, construir: create_tracked_task(
        run_construir_bodyslide(
            grupo,
            preset,
            construir=construir,
            supervisor=runtime.supervisor,
            store=get_store(),
            tab_id=current_tab_id(),
            auto_approve=modo_local_enabled(),
        ),
        name="gui-bodyslide-confirmar",
    )

    # PR-10 (rig MVP 2026-12-07, P6b): pedir una descarga de Nexus por id. Misma tool que el agente (`download_mod`,
    # vía AppContext.descargar_mod_por_id): la aprobación es obligatoria, queda a nombre de esta pestaña y NO se
    # auto-aprueba con la preferencia de Ajustes (esa es para las herramientas de los rituales).
    callbacks["on_descarga_por_id"] = lambda texto_id, texto_archivo: create_tracked_task(
        run_descarga_por_id(
            texto_id,
            texto_archivo,
            app_context=runtime.app_context,
            store=get_store(),
            tab_id=current_tab_id(),
        ),
        name="gui-descarga-por-id",
    )
    # P11 (rig MVP 2026-12-07): «Habilitar orden de carga» del panel de LOOT, con la evidencia que el operador escribió
    # en el modal. Llama a la MISMA primitiva que ``--mode load-order-cutover --cutover-action provision``; Modo local
    # no la aprueba sola (sin evidencia no hay habilitación).
    callbacks["on_cutover_habilitar"] = lambda evidencia: create_tracked_task(
        habilitar_orden_de_carga(evidencia, store=get_store(), tab_id=current_tab_id()),
        name="gui-cutover-habilitar",
    )
    # P24 (rig MVP 10/12): «Recuperar orden de carga» del panel de LOOT. Misma primitiva que
    # ``--cutover-action reservation-release``; sin evidencia no recupera nada.
    callbacks["on_reserva_leer"] = lambda: leer_reserva_pendiente(store=get_store(), tab_id=current_tab_id())
    callbacks["on_reserva_recuperar"] = lambda evidencia, token: create_tracked_task(
        recuperar_orden_de_carga(evidencia, token, store=get_store(), tab_id=current_tab_id()),
        name="gui-reserva-recuperar",
    )

    if copia_wb_disponible():
        callbacks["on_copia_wb"] = lambda: Preparacion(
            current_tab_id(),
            get_store(),
            cerrar=_cerrar_sky_claw,
            puede_cerrar=_operacion_externa_en_curso,
        )

    if asistente_wb315.disponible():
        callbacks["on_asistente_wb315"] = lambda: asistente_wb315.obtener(
            get_store(),
            lambda: asistente_wb315.Asistente(
                get_store(),
                instaladas=lambda: asistente_wb315.habitual(runtime.app_context),
                ocupado=_operacion_externa_en_curso,
                cerrar=_cerrar_sky_claw,
            ),
        )

    callbacks["on_cerrar"] = _cerrar_sky_claw

    def _on_hitl_respond(request_id: str, approved: bool) -> None:
        _dispatch_hitl_response(
            request_id,
            approved,
            store=get_store(),
            tab_id=current_tab_id(),
            guard=getattr(runtime.app_context, "hitl", None),
        )

    callbacks["on_hitl_respond"] = _on_hitl_respond

    # Sección Conflictos: "Resolver" marca el conflicto como resuelto en la DB y
    # refresca SOLO los datos de conflictos (refresh_conflicts) — no las stats de
    # mods, que con registry vivo las escribe _gui_mod_update_loop (Codex #220).
    def _on_conflict_resolve(conflict_id: int, resolution: str = "") -> None:
        async def _resolve() -> None:
            # La nota (F3) es opcional: "" → NULL en la DB (resuelto sin nota).
            await get_db_agent().resolve_conflict(conflict_id, resolution or None)
            await get_state().refresh_conflicts()

        create_tracked_task(_resolve(), name="gui-conflict-resolve")

    callbacks["on_conflict_resolve"] = _on_conflict_resolve

    # F5: "Detectar disputas" corre el escaneo liviano de assets del VFS
    # (AssetConflictDetector, sin xEdit) en un thread, persiste los pares
    # nuevos en la tabla conflicts y refresca la pantalla. El resultado se
    # informa por el toast de rituales (panel refreshable existente).
    def _on_conflict_scan() -> None:
        async def _scan() -> None:
            import asyncio

            from sky_claw.app.core.conflict_persistence import (
                persist_asset_conflicts,
                release_scan_slot,
            )

            store = get_store()
            try:
                detector = runtime.supervisor.asset_detector  # lazy; valida paths de MO2
                # El detector traga FileNotFoundError del modlist y devuelve []
                # (misma cara que "sin conflictos") — chequear antes para que un
                # perfil mal configurado sea un fallo visible (Codex #223).
                await asyncio.to_thread(detector.parse_modlist)
                reports = await asyncio.to_thread(detector.detect_conflicts)
                nuevos = await persist_asset_conflicts(reports, get_db_agent())
                await get_state().refresh_conflicts()
            except Exception as exc:
                logger.exception("Fallo la detección de disputas de assets")
                store.set(
                    STORE_KEY_RITUAL_FEEDBACK,
                    {"text": f"La detección de disputas falló: {exc}", "type": "negative"},
                )
                return
            finally:
                release_scan_slot(store)
            texto = (
                f"{nuevos} disputa(s) nueva(s) detectada(s)."
                if nuevos
                else f"Sin disputas nuevas ({len(reports)} solapamiento(s) ya registrados o ninguno)."
            )
            store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": texto, "type": "positive" if not nuevos else "warning"})

        from sky_claw.app.core.conflict_persistence import claim_scan_slot

        if runtime.supervisor is None:
            ui.notify("El daemon no está inicializado todavía.", type="warning")
            return
        # Single-flight: dos escaneos concurrentes verían el mismo snapshot de
        # pendientes e insertarían duplicados (Copilot/Codex #223).
        if not claim_scan_slot(get_store()):
            ui.notify("Ya hay una detección de disputas en curso.", type="warning")
            return
        create_tracked_task(_scan(), name="gui-conflict-scan")

    callbacks["on_conflict_scan"] = _on_conflict_scan

    # F6: "Análisis profundo (xEdit)" corre el análisis de records vía xEdit
    # (subproceso lento, requiere SSEEdit) en el supervisor, persiste los pares
    # nuevos con persist_record_conflicts y refresca. Comparte el slot
    # single-flight con el escaneo liviano: ambos escriben la tabla conflicts,
    # así que nunca deben correr en paralelo (verían el mismo snapshot pendiente).
    def _on_deep_conflict_scan() -> None:
        async def _scan() -> None:
            from sky_claw.app.core.conflict_persistence import (
                persist_record_conflicts,
                release_scan_slot,
            )

            store = get_store()
            try:
                report = await runtime.supervisor.scan_record_conflicts()
                nuevos = await persist_record_conflicts(report, get_db_agent())
                await get_state().refresh_conflicts()
            except Exception as exc:
                logger.exception("Fallo el análisis profundo de conflictos")
                store.set(
                    STORE_KEY_RITUAL_FEEDBACK,
                    {"text": f"El análisis profundo falló: {exc}", "type": "negative"},
                )
                return
            finally:
                release_scan_slot(store)
            texto = (
                f"{nuevos} disputa(s) de records nueva(s) detectada(s)."
                if nuevos
                else f"Sin disputas de records nuevas ({report.total_conflicts} conflicto(s) analizados)."
            )
            store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": texto, "type": "warning" if nuevos else "positive"})

        from sky_claw.app.core.conflict_persistence import claim_scan_slot

        if runtime.supervisor is None:
            ui.notify("El daemon no está inicializado todavía.", type="warning")
            return
        if not claim_scan_slot(get_store()):
            ui.notify("Ya hay una detección de disputas en curso.", type="warning")
            return
        ui.notify("Análisis profundo en curso — xEdit puede tardar varios minutos…", type="info")
        create_tracked_task(_scan(), name="gui-deep-conflict-scan")

    callbacks["on_deep_conflict_scan"] = _on_deep_conflict_scan

    # "Buscar actualizaciones": chequeo on-demand de updates en Nexus (read-only,
    # sin descargar) vía SyncEngine.detect_pending_updates; setea el badge
    # pending_updates del sidebar. Single-flight con clave propia; el resultado
    # va por el panel de feedback (refreshable), que no reinicia el chat.
    _updates_in_flight = "updates_scan_in_flight"

    def _on_check_updates() -> None:
        ctx = getattr(runtime, "app_context", None)
        engine = getattr(ctx, "sync_engine", None) if ctx is not None else None
        if engine is None:
            ui.notify("El daemon no está inicializado todavía.", type="warning")
            return
        store = get_store()
        if store.get(_updates_in_flight):
            ui.notify("Ya hay una búsqueda de actualizaciones en curso.", type="warning")
            return
        store.set(_updates_in_flight, True)

        # Refrescar la Nexus key desde keyring por si el usuario la cambió en
        # Ajustes en esta misma sesión: el MasterlistClient se creó en start_full
        # con la key vieja y seguiría fallando hasta reiniciar (review Codex #228).
        try:
            import keyring

            nexus_key = keyring.get_password("sky_claw", "nexus_api_key") or ""
            if nexus_key:
                engine.set_nexus_api_key(nexus_key)
        except Exception:
            logger.exception("No se pudo refrescar la Nexus API key desde keyring")

        async def _scan() -> None:
            try:
                result = await engine.detect_pending_updates(ctx.network.session)
                get_state().pending_updates.set(len(result.updates))
            except Exception as exc:
                logger.exception("Fallo la búsqueda de actualizaciones")
                store.set(
                    STORE_KEY_RITUAL_FEEDBACK,
                    {"text": f"La búsqueda de actualizaciones falló: {exc}", "type": "negative"},
                )
                return
            finally:
                store.set(_updates_in_flight, False)
            store.set(STORE_KEY_RITUAL_FEEDBACK, _updates_feedback(result))

        ui.notify("Buscando actualizaciones en Nexus…", type="info")
        create_tracked_task(_scan(), name="gui-check-updates")

    callbacks["on_check_updates"] = _on_check_updates

    # Sección Ajustes: guardar valida + persiste (keyring/TOML) y re-renderiza
    # para que el header refleje la identidad nueva al instante.
    def _on_settings_save(payload: dict[str, str]) -> None:
        error = save_settings(runtime.config_path, payload)
        if error is not None:
            ui.notify(error, type="negative")
            return
        # Antes del refresh: el toggle del header se re-renderiza leyendo el store.
        cargar_modo_local_defecto(runtime.config_path, get_store(), forzar=True)
        main_page.refresh()

        # Hot-reload del proveedor LLM: si el daemon ya tiene router vivo, se
        # aplica en caliente (sin reiniciar); si no (stack lock-only o booteo en
        # curso), el toast lo dice honestamente. El resultado es async, así que
        # va por el panel de feedback (refreshable) — no reinicia el input del chat.
        provider = (payload.get("llm_provider") or "").strip()
        ctx = getattr(runtime, "app_context", None)
        if ctx is not None and getattr(ctx, "router", None) is not None:
            api_key = (payload.get("llm_api_key") or "").strip()

            async def _reload() -> None:
                ok = await ctx.reload_llm_provider(provider, api_key)
                get_store().set(STORE_KEY_RITUAL_FEEDBACK, _llm_reload_feedback(ok, provider))

            ui.notify(texto("ajustes.recargando"), type="positive")
            create_tracked_task(_reload(), name="gui-llm-reload")
        else:
            ui.notify(
                texto("ajustes.reinicio"),
                type="positive",
            )

    callbacks["on_settings_save"] = _on_settings_save
    callbacks["on_tema"] = lambda tema: guardar_tema(runtime.config_path, tema, get_store())
    callbacks["on_modo_enterprise"] = lambda modo: guardar_modo_enterprise(runtime.config_path, modo, get_store())

    # A3: identidad del header data-driven desde el estado, sembrado desde el
    # TOML la primera vez (editable en Ajustes).
    _ensure_identity_loaded(runtime.config_path)
    cargar_modo_local_defecto(runtime.config_path, get_store())
    app_state = get_app_state_instance()
    identity = {"name": app_state.user_display_name, "role": app_state.user_role}

    active_section = get_store().get("active_section") or "Dashboard"

    # Sección Descargas: la Puerta de Aprobación muestra la solicitud HITL
    # parkeada (única fuente viva) y el Registro lista el task_log real del
    # registry. El render solo LEE el store: cargar acá repetiría la query en
    # cada refresh de la página y duplicaría la carga al entrar (review Copilot
    # #224). La carga la disparan los suscriptores de setup_app (navegar a la
    # sección / mover la puerta HITL) vía _load_downloads_history.
    downloads: dict[str, Any] | None = None
    if active_section == "Downloads":
        downloads = {
            "pending": resolve_visible_pending_hitl(get_store(), current_tab_id(), category="download"),
            "history": get_store().get("downloads_history") or [],
        }

    render_dashboard(
        stats=stats,
        mods=mods,
        chat_messages=chat_messages,
        is_thinking=state.is_thinking,
        callbacks=callbacks,
        active_section=active_section,
        identity=identity,
        search_query=get_store().get("mods_search_query") or "",
        conflicts_list=get_store().get("conflicts_list") or [],
        resolved_conflicts=get_store().get("resolved_conflicts_list") or [],
        settings=_build_settings_data(runtime.config_path) if active_section == "Settings" else None,
        downloads=downloads,
        # El perfil sobre el que operan los rituales de ESTA sesión (no el del escaneo).
        perfil_mo2=getattr(runtime.app_context, "mo2_profile", None),
    )


@ui.page("/")
def _page_root() -> None:
    main_page()


# ── App setup ─────────────────────────────────────────────────────────────────


def setup_app() -> None:
    """Configure NiceGUI app: assets, controllers, EventBus, store wiring."""
    global _chat_controller, _mod_controller, _nav_controller

    # H-01: NO se registra "/static" apuntando a _CSS_PATH.parent (el directorio
    # del paquete gui/). Servía TODO el árbol source (sky_claw_gui.py,
    # _bootloader.py, controllers/…) sobre HTTP sin filtro de extensión, y nunca se
    # referenciaba desde el cliente. El CSS se inyecta inline vía _load_css()
    # (ui.add_css) y los fonts se sirven desde "/assets"; "/static" era pura
    # superficie de exposición.
    _registrar_mime_de_assets()
    app.add_static_files("/assets", str(_ASSETS_PATH))

    async def _init_db() -> None:
        # Rig MVP 2026-12-07 (P15a): con la DB vacía se sembraban tres mods de ejemplo que la GUI mostraba como reales.
        # Ahora la DB arranca vacía y el panel lo dice; los datos llegan del registro de MO2 (_gui_mod_update_loop).
        await get_db_agent().init_db()
        await get_state().update_from_db()

    app.on_startup(_init_db)

    # Defer EventBus.start() into the running NiceGUI loop. Calling it eagerly
    # here (before ui.run()) leaves _loop=None, so the processor thread silently
    # drops every event — navigation, chat rendering and the thinking spinner
    # all go dead. Subscriptions below are loop-independent and stay eager.
    app.on_startup(event_bus.start)

    app_state = get_app_state_instance()
    _chat_controller = ChatController(
        app_state=app_state,
        event_bus=event_bus,
        agent_client_factory=get_agent_client,
    )
    _mod_controller = ModController(app_state=app_state, event_bus=event_bus)
    _nav_controller = NavigationController(app_state=app_state, event_bus=event_bus)

    # Subscribe the page to the gate-driving keys so the Wizard→Dashboard
    # transition is instantaneous in the same session.
    # Also refresh on is_loading changes so the chat panel re-renders
    # when the user sends a message or the assistant responds.
    store = get_store()
    store.subscribe(_FIRST_RUN_KEY, main_page.refresh)
    store.subscribe(_RUNTIME_KEY, main_page.refresh)
    store.subscribe(STORE_KEY_ARRANQUE, contenido_del_arranque.refresh)
    store.subscribe(STORE_KEY_RITUAL_FEEDBACK, aviso_del_cierre.refresh)
    # P20 (rig MVP 2026-12-10): el chat se repinta solo; refrescar la página entera llevaba el scroll arriba.
    store.subscribe("is_loading", _asistente_panel.refresh)
    store.subscribe("mods_list", main_page.refresh)
    # Parte 5: re-render al navegar (el sidebar pinta la sección activa).
    store.subscribe("active_section", main_page.refresh)
    # En otra ventana de Ajustes también cambia la opción marcada, sin perder lo escrito.
    store.subscribe(CLAVE_TEMA, _selector_de_tema.refresh)
    # A1: re-render cuando cambia el término de búsqueda del header, aun si la
    # sección activa no cambia (buscar estando ya en "Mods").
    store.subscribe("mods_search_query", main_page.refresh)
    # Conflictos: re-render de la pantalla al refrescar la lista (alta/resolución).
    store.subscribe("conflicts_list", main_page.refresh)
    # "Buscar actualizaciones": re-render del sidebar/stats cuando el chequeo
    # actualiza el conteo, si no el badge quedaría con el valor viejo hasta una
    # navegación (review Codex #228). Cambia rara vez (solo al apretar el botón),
    # así que un refresh completo es seguro — mismo criterio que conflicts_list.
    store.subscribe("pending_updates", main_page.refresh)
    # F3: re-render al cambiar el historial de resueltas (sección "Resueltas").
    store.subscribe("resolved_conflicts_list", main_page.refresh)
    # Re-render el indicador "DAEMON CONECTADO" del sidebar cuando el WS conecta/cae.
    store.subscribe("is_agent_connected", main_page.refresh)
    # Phase 1: re-render los Rituales cuando el escaneo de entorno publica el
    # snapshot (Disponible / No instalado).
    #
    # Las claves de telemetría (sys_cpu/gpu/ram) siguen SIN suscribirse a
    # main_page.refresh a propósito: refrescar la página entera a 1 Hz reiniciaría
    # el input del chat. El latido en vivo de las vitals/HUD se resuelve a nivel de
    # componente — un ``ui.timer`` en render_forge_dashboard refresca solo los
    # @ui.refreshable de Vitalidad y del HUD cada LIVE_REFRESH_SECONDS, sin tocar el
    # chat (cierra el follow-up de Codex #3 en #209).
    store.subscribe(STORE_KEY_ENV, main_page.refresh)

    # Fase 2: refresh the HITL modal, the result toast, and the "Modo local" toggle
    # through their own @ui.refreshable panels — NOT main_page.refresh — so opening
    # a prompt or showing a result never resets the chat input.
    store.subscribe(STORE_KEY_PENDING_HITL, _hitl_modal_panel.refresh)
    store.subscribe(STORE_KEY_RITUAL_FEEDBACK, _ritual_feedback_panel.refresh)
    # La grilla de rituales también tiene refreshable propio: pinta «Ejecutando» /
    # «Instalando» y bloquea los botones mientras el single-flight está tomado, y
    # muestra la acción de resume (Fase 2 de Wrye Bash, handoff de DynDOLOD) en la
    # tarjeta. Las tres claves la despiertan; ninguna refresca la página.
    for clave_ritual in (STORE_KEY_RITUAL_IN_FLIGHT, STORE_KEY_RITUAL_EN_CURSO, STORE_KEY_RITUAL_LAST_RESULT):
        store.subscribe(clave_ritual, _rituales.refresh)
    # El cartel «ESTADO DE LA FORJA» arde mientras algo corre: las dos claves de «en curso», igual que la grilla.
    for clave_en_curso in (STORE_KEY_RITUAL_IN_FLIGHT, STORE_KEY_RITUAL_EN_CURSO):
        store.subscribe(clave_en_curso, _fragua_panel.refresh)
    # #997: la guía de DynDOLOD y su botón se repintan con cada checklist nuevo, y el checklist se vuelve a
    # revisar cuando el runtime queda publicado y cuando termina un ritual (lo que el operador arregló o lo que la
    # corrida cambió). La revisión escribe SOLO su clave, que no está suscripta a revisar: no hay bucle.
    store.subscribe(STORE_KEY_CHECKLIST_ETAPA9, _rituales.refresh)
    store.subscribe(_RUNTIME_KEY, _revisar_checklist_de_la_etapa9)
    store.subscribe(STORE_KEY_RITUAL_LAST_RESULT, _revisar_checklist_de_la_etapa9)
    # T-16b: el semáforo de preflight que el dispatch adjunta se surface en su
    # propio @ui.refreshable, sin resetear el chat (mismo patrón que el toast).
    store.subscribe(STORE_KEY_RITUAL_PREFLIGHT, _ritual_preflight_panel.refresh)
    # H-02: resumen estructurado del último sort de LOOT para esta pestaña.
    store.subscribe(STORE_KEY_RITUAL_LAST_RESULT, _ritual_loot_result_panel.refresh)
    # NP-A0i: el diagnóstico de parallax también va por su propio @ui.refreshable (no resetea el chat).
    store.subscribe(STORE_KEY_DIAGNOSTICO_PARALLAX, _parallax_diagnostico_panel.refresh)
    store.subscribe(STORE_KEY_DIAGNOSTICO_CRASH, _informe_de_crash.refresh)
    # BodySlide PR 4b2b: la elección de grupo y preset va por su propio @ui.refreshable (no resetea el chat).
    store.subscribe(STORE_KEY_BODYSLIDE_ELECCION, _bodyslide_eleccion_panel.refresh)
    store.subscribe(STORE_KEY_BODYSLIDE_TRABA, _bodyslide_eleccion_panel.refresh)

    # Descargas: la carga del historial se dispara al navegar a la sección (no
    # en el render — review Copilot #224), y todos los refresh de esta pantalla
    # son condicionales a que la sección activa sea "Downloads": refrescar sin
    # condición reiniciaría el input del chat del home cada vez que un ritual
    # pide aprobación o cuando la carga termina tarde (mismo motivo por el que
    # el modal HITL tiene su propio panel refreshable).
    def _refresh_if_on_downloads() -> None:
        if store.get("active_section") == "Downloads":
            main_page.refresh()

    store.subscribe("downloads_history", _refresh_if_on_downloads)

    def _load_downloads_on_enter() -> None:
        if store.get("active_section") == "Downloads":
            _load_downloads_history()

    store.subscribe("active_section", _load_downloads_on_enter)

    def _refresh_downloads_gate() -> None:
        if store.get("active_section") == "Downloads":
            # Aprobar/denegar puede escribir en el task_log; recargar el
            # historial junto con el re-render de la puerta.
            _load_downloads_history()
            main_page.refresh()

    store.subscribe(STORE_KEY_PENDING_HITL, _refresh_downloads_gate)
    # The "Modo local" toggle now lives in per-client app.storage.client, so it
    # refreshes from its own click/F8 handlers (client context) — no store key.

    app.on_startup(lambda: get_agent_client().start())

    async def _cleanup() -> None:
        """Handler #1 de ``app.on_shutdown``: cada paso corre aunque el anterior falle.

        NiceGUI 3.12.1 despacha los ``on_shutdown`` en un bucle secuencial **sin
        ``try/except``** (``nicegui/app/app.py``, ``App.stop``; y
        ``normalize_lifecycle_handler`` devuelve el callable tal cual, no lo
        envuelve). Una excepción acá se lleva puestos todos los handlers
        siguientes — incluido el que corre ``_teardown_runtime``, que libera el
        8765 y llama ``ctx.stop()``. Es el mismo modo de falla que P1-1 blindó
        DENTRO de ``_teardown_runtime``, pero un nivel más arriba, donde el
        blindaje no llegaba. ``AgentCommunicationClient.stop()`` no atrapa nada,
        así que un WebSocket ya roto al apagar bastaba para truncar la cadena.

        El ``DatabaseAgent`` de la UI **no** se cierra acá a propósito: es el
        último paso de ``_teardown_runtime``. Ver ``close_db_agent``.

        El ORDEN importa (Codex P1 en #371): los productores se acallan **antes**
        de drenar. ``ReactiveState.handle_conflict_detected`` crea
        ``gui-conflicts-refresh`` (que toca la DB), así que un evento entregado
        después de la foto del drenado dejaría una task que nadie espera y
        ``_teardown_runtime`` cerraría la DB debajo suyo. Primero el cliente
        (productor aguas arriba, que publica en el bus), después el bus (join de
        su hilo despachador) y recién entonces el drenado.
        """
        # El segundo handler cierra AppContext después del drenado. Para entonces
        # una Pandora en curso ya podría haber publicado un éxito durante el apagado.
        try:
            contexto = store.get(_APP_CONTEXT_KEY)
            if contexto is not None:
                contexto.avisar_cierre_de_sky_claw()
        except Exception:
            logger.exception("Apagado: falló el aviso de cierre al contexto, se continúa")

        client = agent_client
        if client is not None:
            try:
                await client.stop()
            except Exception:
                logger.exception("Apagado: AgentCommunicationClient.stop() falló; se continúa")

        try:
            event_bus.stop()
        except Exception:
            logger.exception("Apagado: event_bus.stop() falló; se continúa")

        # ``_process_events`` despacha con ``loop.call_soon_threadsafe``: al
        # volver el join puede quedar una tanda de callbacks ya encolada en el
        # loop y todavía sin correr. Un tick los ejecuta, de modo que las tasks
        # que creen existan ANTES de que el drenado saque su foto.
        await asyncio.sleep(0)

        try:
            # Con la DB todavía abierta (el cierre llega en _teardown_runtime),
            # así las escrituras en vuelo aterrizan.
            await drain_tracked_tasks()
        except Exception:
            logger.exception("Apagado: el drenado de tasks de la GUI falló; se continúa")

    app.on_shutdown(_cleanup)


def cleanup() -> None:
    event_bus.stop()
